"""Loads companies, TGP and Bytalos into V8's own area of the graph (AREA_V8).

Runs in the refresh job on Oracle, where the lifeos package is installed: V7 is imported only inside functions. Rows are
checked here against FIELDS and LINKS of contract.py, written with V7's fixed statements and read back and compared. Only
AREA_V8 is ever written. A link whose end is not a record of the load is dropped. Ids are V7's: `<ws>/<Kind>:<key>`.

`readers` is one object with the raw calls notion(path, body=None), drive(file_id), jira(path, params), today(). The
source list (sources.py) says which Notion tables and which Jira project to read. A source that fails to read keeps the rows
last loaded for it and is named in the counts; a source the list no longer holds is hidden. The area is never emptied."""

import re
import types

from brain import sources
from brain.contract import AREA_V7, AREA_V8, FIELDS, KINDS, LINKS, WORKSPACES

MAX_RECORDS, MAX_LINKS = 45000, 90000
# a database is known by the columns it has, never by its name in the source list
SHAPES = {
    "companies": ("Company", "Visa Route", "Search Tier", "Markets"),
    "meetings": ("Meeting", "Meeting date", "Filed to"),
    "decisions": ("Decision", "Decision Date", "Category", "Rationale"),
}
NO_ROUTE = "other / unknown"
COMMITMENT_TYPES = ("Commitment", "Milestone")  # a dated promise: this ticket type only, never a guess from words
_TGP = re.compile(r"\bTGP\b", re.IGNORECASE)
_MONEY = re.compile(
    r"[$€£¥]\s?\d|\d\s?[$€£¥]|\b\d[\d.,]*\s?(?:k|m|bn|usd|eur|gbp|cad|dollars?|euros?|pounds?)\b", re.IGNORECASE
)
_SPLIT, _DAY = re.compile(r"[,;/\n]+"), re.compile(r"^20\d\d-\d\d-\d\d$")
_SOURCE = re.compile(r"^[a-z]+:[A-Za-z0-9][A-Za-z0-9._/#-]{0,119}$")
_OWN = re.compile(
    r"own product \(([^)]*)\)", re.IGNORECASE
)  # in the source list's rules: the epics that are Bytalos's own


def _v7():
    """V7's fixed statements and key functions: the only place that imports lifeos."""
    from lifeos.platform.graph import graph_index as gi
    from lifeos.platform.graph import graph_workspace as gw
    from lifeos.platform.graph.graph_life_key import id_key, key, term

    return types.SimpleNamespace(
        gw=gw, totals=(gi.READ_TOTAL_NODES, gi.READ_TOTAL_RELS), id_key=id_key, key=key, term=term
    )


def _text(value, limit=200):
    return " ".join(str(value or "").split())[:limit]


def _list(value):
    items = value if isinstance(value, (list, tuple)) else _SPLIT.split(str(value or ""))
    return [t for t in (_text(i, 60) for i in items) if t][:12]


def _day(value):
    return str(value or "")[:10] if _DAY.match(str(value or "")[:10]) else None


# ------------------------------------------------------------------------------------------------ the checks
def _pairs(spec):
    out = set()
    for clause in spec.split(";"):
        left, right = clause.split(">")
        out |= {(a.strip(), b.strip()) for a in left.split(",") for b in right.split(",")}
    return out


_PAIRS = {name: _pairs(spec) for name, spec in LINKS.items()}
_COMMON = ("kind", "ws", "key", "source", "source_version", "suppressed")


def check_record(rec):
    """A record is allowed when its kind, workspace and fields are those of FIELDS; else ValueError with a fixed word."""
    if rec.get("kind") not in KINDS or rec.get("ws") not in WORKSPACES or not rec.get("key"):
        raise ValueError("RECORD_NOT_ALLOWED")
    if not _SOURCE.match(rec.get("source", "")) or not _DAY.match(rec.get("source_version", "")):
        raise ValueError("SOURCE_NOT_ALLOWED")
    fields = {f.rstrip("[]"): f.endswith("[]") for f in FIELDS.get(rec["kind"], ())}
    for name, value in rec.items():
        if name in _COMMON:
            continue
        listed = isinstance(value, list) and all(isinstance(v, str) for v in value)
        if (name != "name" and name not in fields) or listed != fields.get(name, False):
            raise ValueError("FIELD_NOT_ALLOWED")
        if not listed and not isinstance(value, str):
            raise ValueError("FIELD_NOT_ALLOWED")
        if name in ("due", "day", "decided") and not _DAY.match(value):
            raise ValueError("FIELD_NOT_ALLOWED")


def check_link(link, records):
    ends = (link["src"], link["dst"])
    if link["type"] not in LINKS or any(e not in records for e in ends):
        raise ValueError("LINK_NOT_ALLOWED")
    kinds = tuple(records[e]["kind"] for e in ends)
    if kinds not in _PAIRS[link["type"]] or {records[e]["ws"] for e in ends} != {link["ws"]}:
        raise ValueError("LINK_NOT_ALLOWED")
    if link["basis"] not in ("confirmed", "inferred") or not _SOURCE.match(link["source"]):
        raise ValueError("LINK_NOT_ALLOWED")


# ------------------------------------------------------------------------------------------------ the rows
class _Build:
    def __init__(self, v7, label, day):
        self.v7, self.label, self.day = v7, label, day
        self.records, self.links, self.left = {}, {}, 0

    def node(self, kind, ws, key, **fields):
        rec = {"kind": kind, "ws": ws, "key": key, "source": self.label, "source_version": self.day}
        rec.update({k: v for k, v in fields.items() if v not in (None, "", [])})
        rid = self.v7.gw.record_id(rec)
        self.records[rid] = {**self.records.get(rid, {}), **rec}
        return rid

    def link(self, kind, src, dst, basis="confirmed"):
        ws = src.split("/", 1)[0]
        link = {"type": kind, "src": src, "dst": dst, "ws": ws, "true_from": "unknown", "true_until": "unknown",
                "seen_on": self.day, "source": self.label, "source_version": self.day, "basis": basis,
                "confidence": "high" if basis == "confirmed" else "medium", "suppressed": False}  # fmt: skip
        self.links[self.v7.gw.link_id(link)] = link


def _companies(rows, build, _rules=()):
    v7 = build.v7
    for row in rows:
        name = _text(row.get("name"))
        if name:
            routes = [r for r in _list(row.get("visa_route")) if r.lower() != NO_ROUTE]
            build.node("Company", "Personal", v7.key("co", name), name=name, visa_route=routes,
                       search_tier=_text(row.get("search_tier"), 40), markets=_list(row.get("markets")))  # fmt: skip


def _jira(rows, build, rules=()):
    v7 = build.v7
    own = [n.strip().lower() for r in rules for m in _OWN.findall(r) for n in m.split(",") if n.strip()]
    epics = {r["key"]: r for r in rows if r.get("type") == "Epic" and r.get("active") is True}
    ws_of = {k: "Bytalos" if any(n in str(r.get("summary")).lower() for n in own) else "TGP" for k, r in epics.items()}
    ids = {k: build.node("Project", ws_of[k], v7.id_key("project", k), name=_text(r.get("summary")),
                         status=_text(r.get("status"), 40), due=_day(r.get("due")), ticket=k)
           for k, r in epics.items()}  # fmt: skip
    kept = [r for r in rows if r.get("type") != "Epic" and r.get("open") is True and r.get("epic") in epics]
    for r in kept:
        ws, k = ws_of[r["epic"]], r["key"]
        if r.get("type") in COMMITMENT_TYPES:
            ids[k] = build.node("Commitment", ws, v7.id_key("commitment", k), status="open", due=_day(r.get("due")),
                                owed="unknown", due_basis="source", ticket=k)  # fmt: skip
        else:
            ids[k] = build.node("Task", ws, v7.id_key("task", k), name=_text(r.get("summary")),
                                status=_text(r.get("status"), 40), due=_day(r.get("due")), ticket=k)  # fmt: skip
    for r in kept:
        build.link("PART_OF", ids[r["key"]], ids.get(r.get("parent")) or ids[r["epic"]])
        for other in r.get("blocks") or ():
            if other in ids and "/Task:" in ids[other] and "/Task:" in ids[r["key"]]:
                build.link("BLOCKS", ids[r["key"]], ids[other])


def _decisions(rows, build, _rules=()):
    """TGP when the title, rationale or implications name TGP or the Category is Client, else Bytalos. A row with a money
    amount never enters the graph."""
    for r in rows:
        if _MONEY.search(str(r.get("all"))) or not r.get("id"):
            continue
        tgp = _TGP.search(str(r.get("text"))) or str(r.get("category")).strip().lower() == "client"
        build.node("Decision", "TGP" if tgp else "Bytalos", build.v7.id_key("decision", r["id"]),
                   name=_text(r.get("title")), decided=_day(r.get("day")), status=_text(r.get("status"), 40))  # fmt: skip


def _meetings(rows, build, _rules=()):
    """Title and day only. The workspace is Filed to, else File as (Interview is Personal); Status Deleted is out; a row
    with neither is left out and counted. Never decided by the title."""
    for r in rows:
        ws = {"tgp": "TGP", "bytalos": "Bytalos", "personal": "Personal", "interview": "Personal"}.get(
            str(r.get("ws")).strip().lower()
        )
        if str(r.get("status")).strip().lower() == "deleted" or not r.get("id"):
            continue
        if ws is None:
            build.left += 1
            continue
        build.node("Meeting", ws, build.v7.id_key("meet", r["id"]), name=_text(r.get("title")), day=_day(r.get("day")))


BUILDERS = {"companies": _companies, "jira": _jira, "decisions": _decisions, "meetings": _meetings}


# ------------------------------------------------------------------------------------------------ the raw calls
def _prop(p):
    """A Notion property as text, or a list of names for people and multi-selects."""
    kind = p.get("type")
    value = p.get(kind)
    if kind in ("title", "rich_text"):
        return "".join(t.get("plain_text", "") for t in value or ())
    if kind in ("select", "status"):
        return (value or {}).get("name", "")
    if kind == "multi_select":
        return [o["name"] for o in value or ()]
    if kind == "people":
        return [o.get("name", "") for o in value or ()]
    return (value or {}).get("start", "") if kind == "date" else str(value) if kind in ("number", "url") else ""


def _database(readers, source_id):
    out, cursor = [], None
    for _ in range(100):
        body = {"page_size": 100, **({"start_cursor": cursor} if cursor else {})}
        data = readers.notion(f"data_sources/{source_id}/query", body)
        for page in data["results"]:
            props = {n: _prop(p) for n, p in page["properties"].items()}
            title = next((props[n] for n, p in page["properties"].items() if p.get("type") == "title"), "")
            out.append({"id": page["id"], "props": props, "title": title})
        cursor = data.get("next_cursor")
        if not data.get("has_more") or not cursor:
            return out
    raise ValueError("too many rows")


def _issues(readers, project):
    out, token = [], None
    for _ in range(100):
        params = {"jql": f"project = {project} AND (issuetype = Epic OR statusCategory != Done)", "maxResults": 100,
                  "fields": "summary,status,duedate,parent,issuetype,issuelinks",
                  **({"nextPageToken": token} if token else {})}  # fmt: skip
        data = readers.jira("/rest/api/3/search/jql", params)
        out += data["issues"]
        token = data.get("nextPageToken")
        if data.get("isLast", not token) or not token:
            break
    else:
        raise ValueError("too many issues")
    epics = {i["key"] for i in out if i["fields"]["issuetype"]["name"] == "Epic"}
    parent = {i["key"]: (i["fields"].get("parent") or {}).get("key") for i in out}
    rows = []
    for i in out:
        f, up = i["fields"], parent[i["key"]]
        for _ in range(5):  # a sub-task belongs to the epic of its parent
            if up in epics or up not in parent:
                break
            up = parent[up]
        live = (f.get("status") or {}).get("statusCategory", {}).get("key") != "done"
        links = [x for x in f.get("issuelinks") or () if x.get("type", {}).get("name") == "Blocks"]
        rows.append({"key": i["key"], "type": f["issuetype"]["name"], "summary": f.get("summary"),
                     "due": f.get("duedate"), "status": (f.get("status") or {}).get("name"),
                     "parent": parent[i["key"]], "epic": up, "active": live, "open": live,
                     "blocks": [x["outwardIssue"]["key"] for x in links if x.get("outwardIssue")]})  # fmt: skip
    return rows


def _kind(readers, ref):
    """What a load ref is, from its kind and, for a database, from its columns; None when no code recognises it."""
    if ref.startswith("jira:project"):
        return "jira"
    if ref.startswith("notiondb:"):
        have = readers.notion(f"data_sources/{ref.split(':', 1)[1]}")["properties"]
        return next((name for name, cols in SHAPES.items() if all(c in have for c in cols)), None)
    return None


def _read(name, ref, readers):
    if name == "jira":
        return _issues(readers, ref.split()[-1])
    rows = _database(readers, ref.split(":", 1)[1])
    flat = lambda v: v if isinstance(v, str) else " ".join(v)
    for r in rows:
        r["all"], p = " ".join(flat(v) for v in r["props"].values()), r["props"]
        if name == "companies":
            r.update(name=r["title"], visa_route=p.get("Visa Route", ""), search_tier=p.get("Search Tier", ""),
                     markets=p.get("Markets", ""))  # fmt: skip
        elif name == "decisions":
            r.update(day=p.get("Decision Date", ""), category=p.get("Category", ""), status=p.get("Status", ""),
                     text=" ".join(flat(p.get(c, "")) for c in ("Decision", "Rationale", "Implications")))  # fmt: skip
        else:
            r.update(
                day=p.get("Meeting date", ""), ws=p.get("Filed to") or p.get("File as", ""), status=p.get("Status", "")
            )
    return rows


def _label(ref):
    return "jira:" + ref.split()[-1] if ref.startswith("jira:project") else ref


# ------------------------------------------------------------------------------------------------ rows and the load
def _collect(readers, v7, day, extra=None):
    """-> ({source: (records, links)}, {source: code}, {source: meetings left out}). `extra` is career.py's
    (records, links, failed), every row carrying its ref as `source`. An unproven source list refuses the whole run."""
    table, rules = sources.read(readers)
    done, failed, left = {}, {}, {}
    for ref in (
        r["ref"] for r in table if r["use"] in ("load", "meta") and r["ref"].startswith(("jira:", "notiondb:"))
    ):
        label = _label(ref)
        try:
            name = _kind(readers, ref)
            if name is None:
                failed[label] = "UNKNOWN_REF"
                continue
            build = _Build(v7, label, day)
            BUILDERS[name](_read(name, ref, readers), build, rules)
        except Exception:  # noqa: BLE001 - a reader may fail in any way; the code is fixed and carries no value
            failed[label] = "SOURCE_UNAVAILABLE"
        else:
            done[label] = (build.records, build.links)
            left[label] = build.left
    records, links, bad = extra or ((), (), ())
    for ref in bad:
        failed[ref] = "SOURCE_UNAVAILABLE"
    dated = lambda v: v if _DAY.match(str(v)) else day  # a row with no date of its own gets the day of the run
    for rec in records:
        rec = {**{k: v for k, v in rec.items() if k != "id"}, "source_version": dated(rec.get("source_version"))}
        done.setdefault(rec["source"], ({}, {}))[0][v7.gw.record_id(rec)] = rec
    for link in links:
        link = {**link, "source_version": dated(link.get("source_version"))}
        done.setdefault(link["source"], ({}, {}))[1][v7.gw.link_id(link)] = link
    return done, failed, left


def _merge(done):
    records, links = {}, {}
    for recs, lks in done.values():
        for rid, rec in recs.items():
            records[rid] = {**records.get(rid, {}), **rec}
        links.update(lks)
    links = {i: e for i, e in links.items() if e["src"] in records and e["dst"] in records}
    if len(records) > MAX_RECORDS or len(links) > MAX_LINKS:
        raise ValueError("CAP_EXCEEDED")
    for rec in records.values():
        check_record(rec)
    for link in links.values():
        check_link(link, records)
    return records, links


def rows(readers, day=None, v7=None):
    """-> (records, links) of the sources that could be read, as lists. Nothing is written."""
    v7 = v7 or _v7()
    records, links = _merge(_collect(readers, v7, day or readers.today())[0])
    return list(records.values()), list(links.values())


def _area(drv, v7):
    """What the area holds, hidden rows too: ({id: record}, {id: link})."""
    gw, nodes, links = v7.gw, {}, {}
    for row in drv._run(gw.READ_AREA_NODES, {"ns": AREA_V8}):
        nodes[row["p"]["id"]] = {k: v for k, v in row["p"].items() if k not in ("ns", "id")}
    for row in drv._run(gw.READ_AREA_LINKS, {"ns": AREA_V8}):
        rest = {k: v for k, v in row["p"].items() if k not in ("ns", "id")}
        links[row["p"]["id"]] = {"type": row["t"], "src": row["src"], "dst": row["dst"], **rest}
    return nodes, links


def _write(drv, v7, ns, nodes, links):
    """Only V7's fixed statements, only in AREA_V8, refused before the first write otherwise."""
    if ns != AREA_V8 or ns == AREA_V7:
        raise ValueError("NAMESPACE_NOT_ALLOWED")
    gw = v7.gw
    drv._run(gw.LOAD_BUMP, {"ns": ns})
    for kind, text in gw.NODE_WRITE.items():
        batch = [{"id": i, "p": n} for i, n in nodes.items() if n["kind"] == kind]
        for at in range(0, len(batch), 500):
            drv._run(text, {"ns": ns, "rows": batch[at : at + 500]})
    for kind, text in gw.LINK_WRITE.items():
        batch = [{"id": i, "src": e["src"], "dst": e["dst"], "p": {k: e[k] for k in gw.LINK_FIELDS}}
                 for i, e in links.items() if e["type"] == kind]  # fmt: skip
        for at in range(0, len(batch), 500):
            drv._run(text, {"ns": ns, "rows": batch[at : at + 500]})
    drv._run(gw.LOAD_BUMP, {"ns": ns})


def load(driver, collected, v7):
    """Writes AREA_V8 from `collected` of _collect, reads it back and compares.
    -> counts: records, links, written, hidden, held, failed."""
    done, failed, _ = collected
    have_nodes, have_links = _area(driver, v7)
    if failed:  # a failed source keeps what was last loaded for it
        done["held"] = ({i: n for i, n in have_nodes.items() if n["source"] in failed and not n.get("suppressed")},
                        {i: e for i, e in have_links.items() if e["source"] in failed and not e.get("suppressed")})  # fmt: skip
    records, links = _merge(done)
    want_nodes = {i: {**n, "suppressed": False} for i, n in records.items()}
    want_links = {i: {**e, "suppressed": False} for i, e in links.items()}
    hidden = 0
    for have, want in ((have_nodes, want_nodes), (have_links, want_links)):
        for i, row in have.items():
            if i not in want and not row.get("suppressed"):
                want[i], hidden = {**row, "suppressed": True}, hidden + 1
    new_nodes = {i: n for i, n in want_nodes.items() if have_nodes.get(i) != n}
    new_links = {i: e for i, e in want_links.items() if have_links.get(i) != e}
    nodes_now, links_now = (driver._run(s, {})[0]["c"] for s in v7.totals)
    if nodes_now + len(new_nodes) + 1 > MAX_RECORDS or links_now + len(new_links) > MAX_LINKS:
        raise ValueError("DATABASE_LIMIT")
    if new_nodes or new_links:
        _write(driver, v7, AREA_V8, new_nodes, new_links)
    after_nodes, after_links = _area(driver, v7)
    if any(after_nodes.get(i) != n for i, n in want_nodes.items()) or any(
        after_links.get(i) != e for i, e in want_links.items()
    ):
        raise ValueError("READBACK_MISMATCH")
    return {"records": len(records), "links": len(links), "written": len(new_nodes) + len(new_links),
            "hidden": hidden, "held": sorted(failed), "failed": failed}  # fmt: skip


def _store(login, v7):
    """A driver that sends only the fixed statements of the load and the two database totals."""
    from lifeos.platform.graph.graph_aura import HttpDriver

    gw = v7.gw

    class Store(HttpDriver):
        def __init__(self, uri, user, password):
            super().__init__(uri, user, password, read_only=False)
            self._allowed = frozenset({gw.LOAD_BUMP, gw.READ_AREA_NODES, gw.READ_AREA_LINKS, *v7.totals,
                                       *gw.NODE_WRITE.values(), *gw.LINK_WRITE.values()})  # fmt: skip

        def _run(self, text, params):
            return super()._run(text, params).data()

    return Store(*login)


def refresh(readers, career, login=None, day=None, v7=None):
    """The refresh job's call: rows of this file and of career.py; written when `login` = (uri, user, password) is given.
    -> counts per source, kind and workspace, and the load's own counts when written. Nothing else leaves it."""
    v7 = v7 or _v7()
    collected = _collect(readers, v7, day or readers.today(), career.rows(readers))
    done, failed, left = collected
    counts = {
        "sources": {k: [len(r), len(e)] for k, (r, e) in done.items()},
        "failed": dict(failed),
        "meetings_left_out": sum(left.values()),
    }
    if login:
        counts["load"] = load(_store(login, v7), collected, v7)
    records, _ = _merge(done)
    for key, name in (("kind", "kinds"), ("ws", "workspaces")):
        counts[name] = {
            k: sum(r[key] == k for r in records.values()) for k in sorted({r[key] for r in records.values()})
        }
    return counts
