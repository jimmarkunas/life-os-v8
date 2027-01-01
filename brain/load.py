"""Loads companies, TGP and Bytalos into V8's own area of the graph (AREA_V8).

Runs in the refresh job on Oracle, where the lifeos package is installed: V7 is imported only inside functions. Rows are
checked here against FIELDS and LINKS of contract.py, written with V7's fixed statements and read back and compared. Only
AREA_V8 is ever written. A link whose end is not a record of the load is dropped. Ids are V7's: `<ws>/<Kind>:<key>`.

`readers` is one object with the raw calls notion(path, body=None), drive(file_id), jira(path, params), today(). The
source list (sources.py) says which Notion tables and which Jira project to read. A source that fails to read keeps the rows
last loaded for it and is named in the counts; a source the list no longer holds is hidden. The area is never emptied."""

import http.client
import os
import re
import types
from collections import Counter

from brain import sources, states
from brain.contract import (
    AREA_V7,
    AREA_V8,
    FIELDS,
    KINDS,
    LINKS,
    WORKSPACES,
    decode_conflicts,
    encode_conflicts,
    merge_versions,
)

MAX_RECORDS, MAX_LINKS = 45000, 90000
# a database is known by the columns it has, never by its name in the source list
SHAPES = {
    "companies": ("Company", "Visa Route", "Search Tier", "Markets"),
    "meetings": ("Meeting", "Meeting date", "Filed to"),
    "decisions": ("Decision", "Decision Date", "Category", "Rationale"),
    "skills": ("Name", "Tag", "Featured", "Overview text"),
    "evidence": ("Employer or client", "Role and level", "Programs delivered", "Systems and tools", "Status", "On resume"),
}
# the columns a Career Evidence table must have before any of its rows is used, as V7 requires them
_EVIDENCE = frozenset(("Employer or client", "Role and level", "Industry", "Programs delivered", "Outcomes", "Source links",
                       "Systems and tools", "Status", "On resume", "Dates (start and end)", "Scale (team size, budget, users)",
                       "Jim's review"))  # fmt: skip
# two tables that career.py loads, under the source names V7 gives them, so that both areas hold one and the same record
CAREER = {"skills": "notion:skills-and-tools", "evidence": "notion:career-evidence"}
NO_ROUTE = "other / unknown"
FOLLOWUPS = "followup:personal"  # V7's name for the store, so that both areas hold one and the same promise
COMMITMENT_TYPES = ("Commitment", "Milestone")  # a dated promise: this ticket type only, never a guess from words
_NUMBER = (
    r"(?:\d[\d.,]*|(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty"
    r"|sixty|seventy|eighty|ninety|hundred|several|few))"
)
_MONEY = (
    re.compile(  # a sign before a number, a code before a number, or a number (in digits or words) before a currency
        r"[$€£¥]\s?\d|\d\s?[$€£¥]|\b(?:usd|eur|gbp|cad|aud|chf)\s?\d"
        rf"|\b{_NUMBER}(?:[\s-]+(?:hundred|thousand|million|billion))*\s?(?:k|m|bn)?\s?"
        r"(?:usd|eur|gbp|cad|aud|dollars?|euros?|pounds?|cents?)\b",
        re.IGNORECASE,
    )
)
_JIRA_REF = re.compile(r"^jira:project ([A-Z][A-Z0-9]+)$")
_JFM_REF = "jira:project JFM"
_JFM_QUARTER = re.compile(r"^goals-20\d\d-q[1-4]$")
_META = ("name", "day", "decided")  # a `meta` row keeps its title, its day and its workspace only
_SPLIT, _DAY = re.compile(r"[,;/\n]+"), re.compile(r"^20\d\d-\d\d-\d\d$")
_SUPERSEDED = re.compile(r"\bsuperseded by\b", re.IGNORECASE)
_SOURCE = re.compile(r"^[a-z]+:[A-Za-z0-9][A-Za-z0-9._/#-]{0,119}$")
_OWN = re.compile(
    r"own product \(([^)]*)\)", re.IGNORECASE
)  # in the source list's rules: the epics that are Bytalos's own


def _v7():
    """V7's fixed statements and key functions: the only place that imports lifeos."""
    from lifeos.platform.graph import graph_index as gi
    from lifeos.platform.graph import graph_workspace as gw
    from lifeos.platform.graph import graph_workspace_exclude
    from lifeos.platform.graph.graph_life_key import id_key, key, term

    def jfm_reason(issue):
        checked = graph_workspace_exclude.jira_without_link_addresses(issue)
        return ("WORKSPACE_UNCLEAR" if graph_workspace_exclude.names_bytalos(checked)
                else graph_workspace_exclude.ticket_left_out(checked))

    return types.SimpleNamespace(
        gw=gw, jfm_reason=jfm_reason,
        totals=(gi.READ_TOTAL_NODES, gi.READ_TOTAL_RELS), id_key=id_key, key=key, term=term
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
_COMMON = ("kind", "ws", "key", "source", "source_version", "suppressed", "conflicts")


def check_record(rec):
    """A record is allowed when its kind, workspace and fields are those of FIELDS; else ValueError with a fixed word."""
    if rec.get("kind") not in KINDS or rec.get("ws") not in WORKSPACES or not rec.get("key"):
        raise ValueError("RECORD_NOT_ALLOWED")
    if not _SOURCE.match(rec.get("source", "")) or not _DAY.match(rec.get("source_version", "")):
        raise ValueError("SOURCE_NOT_ALLOWED")
    fields = {f.rstrip("[]"): f.endswith("[]") for f in FIELDS.get(rec["kind"], ())}
    if "conflicts" in rec and (
        not isinstance(rec["conflicts"], list)
        or any(
            not isinstance(item, dict)
            or set(item) != {"field", "value", "source", "date"}
            or not all(isinstance(item.get(k), str) for k in ("field", "source", "date"))
            for item in rec["conflicts"]
        )
    ):
        raise ValueError("FIELD_NOT_ALLOWED")
    for name, value in rec.items():
        if name in _COMMON:
            continue
        listed = isinstance(value, list) and all(isinstance(v, str) for v in value)
        if (name != "name" and name not in fields) or listed != fields.get(name, False):
            raise ValueError("FIELD_NOT_ALLOWED")
        if not listed and not isinstance(value, str):
            raise ValueError("FIELD_NOT_ALLOWED")
        if name in ("due", "day", "decided", "connected_on") and not _DAY.match(value):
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
    def __init__(self, v7, label, day, notes, pages=()):
        self.v7, self.label, self.day, self.notes = v7, label, day, notes
        self.pages = dict(pages)  # {page id: (workspace, title)} of the source list: the only pages a link may name
        self.records, self.links = {}, {}

    def node(self, kind, ws, key, **fields):
        rec = {"kind": kind, "ws": ws, "key": key, "source": self.label, "source_version": self.day}
        rec.update({k: v for k, v in fields.items() if v not in (None, "", [])})
        rid = self.v7.gw.record_id(rec)
        self.records[rid] = {**self.records.get(rid, {}), **rec}
        return rid

    def link(self, kind, src, dst, basis="confirmed", version=None):
        ws = src.split("/", 1)[0]
        link = {"type": kind, "src": src, "dst": dst, "ws": ws, "true_from": "unknown", "true_until": "unknown",
                "seen_on": self.day, "source": self.label, "source_version": version or self.day, "basis": basis,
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


def _own_products(rules):
    return [n.strip().lower() for r in rules for m in _OWN.findall(r) for n in m.split(",") if n.strip()]


def _ticket_spaces(rows, rules):
    """{ticket: workspace} of the active epics and the open tickets below them; no other ticket is in it."""
    own = _own_products(rules)
    epics = {r["key"]: r for r in rows if r.get("type") == "Epic" and r.get("active") is True}
    base = {k: "Bytalos" if any(n in str(r.get("summary")).lower() for n in own) else "TGP" for k, r in epics.items()}
    kept = [r for r in rows if r.get("type") != "Epic" and r.get("open") is True and r.get("epic") in epics]
    return {r["key"]: sources.workspace(None, r.get("summary"), default=base[r["epic"] if r in kept else r["key"]])
            for r in (*epics.values(), *kept)}  # fmt: skip


def workspaces(readers, ref, rules):
    """{Jira key or Notion page id without dashes: workspace} for text.py, by the same rules as the graph. What is not in it
    is not indexed: a closed ticket, a retired epic, a meeting that is filed nowhere."""
    name = _kind(readers, ref)
    if name in CAREER:
        pages = _pages(readers, ref.split(":", 1)[1])
        return {p["id"].replace("-", ""): "Personal" for p in pages if name == "skills" or vetted(p, readers.today())}
    rows = _read(name, ref, readers)
    if name == "jira":
        return _ticket_spaces(rows, rules)
    default = {"companies": "Personal", "decisions": "Bytalos"}.get(name)
    found = {r["id"].replace("-", ""): sources.workspace(r.get("ws"), r["title"], r["all"], default=default)
             for r in rows if str(r.get("status")).strip().lower() != "deleted"}  # fmt: skip
    return {k: ws for k, ws in found.items() if ws}


def _jira(rows, build, rules=()):
    v7 = build.v7
    if not _own_products(rules):
        build.notes["own_rule_missing"] = 1  # the rule line is not there: every ticket stays TGP
    ws_of = _ticket_spaces(rows, rules)
    epics = {r["key"]: r for r in rows if r["key"] in ws_of and r.get("type") == "Epic"}
    ids = {k: build.node("Project", ws_of[k], v7.id_key("project", k), name=_text(r.get("summary")),
                         status=_text(r.get("status"), 40), due=_day(r.get("due")), ticket=k)
           for k, r in epics.items()}  # fmt: skip
    kept = [r for r in rows if r["key"] in ws_of and r.get("type") != "Epic"]
    for r in kept:
        k = r["key"]
        ws = ws_of[k]
        if r.get("type") in COMMITMENT_TYPES:
            ids[k] = build.node("Commitment", ws, v7.id_key("commitment", k), status="open", due=_day(r.get("due")),
                                owed="unknown", due_basis="source", ticket=k)  # fmt: skip
        else:
            ids[k] = build.node("Task", ws, v7.id_key("task", k), name=_text(r.get("summary")),
                                status=_text(r.get("status"), 40), due=_day(r.get("due")), ticket=k)  # fmt: skip
    for r in kept:
        # the contract lets a Commitment sit below a Project only: below a Task or a Commitment it goes to its epic
        up = None if "/Commitment:" in ids[r["key"]] else ids.get(r.get("parent"))
        build.link("PART_OF", ids[r["key"]], up or ids[r["epic"]])
        for other in r.get("blocks") or ():
            if other in ids and "/Task:" in ids[other] and "/Task:" in ids[r["key"]]:
                build.link("BLOCKS", ids[r["key"]], ids[other])


def _jfm(rows, build):
    """JFM Epics are V7-compatible Projects and Goals; their child issues are Tasks in Personal."""
    v7 = build.v7
    projects, goals, allowed_epics, direct_tasks, tasks = {}, {}, set(), {}, {}

    def leave(reason):
        if reason:
            build.notes[f"jfm_left_out:{reason}"] += 1

    for row in rows:
        if row.get("type") != "Epic":
            continue
        key = row.get("key")
        if not isinstance(key, str) or not key.startswith("JFM-"):
            raise ValueError("JFM_SOURCE_SHAPE")
        reason = v7.jfm_reason(row.get("raw_issue") or {})
        if reason:
            leave(reason)
            continue
        quarters = sorted(label for label in row.get("labels", ()) if isinstance(label, str) and _JFM_QUARTER.fullmatch(label))
        project = build.node("Project", "Personal", v7.id_key("project", key), name=_text(row.get("summary")),
                             status=_text(row.get("status"), 40), due=_day(row.get("due")), ticket=key)
        goal = build.node("Goal", "Personal", v7.id_key("goal", key), name=_text(row.get("summary")),
                          status=_text(row.get("status"), 40), quarter=quarters[-1] if quarters else None)
        projects[key], goals[key] = project, goal
        allowed_epics.add(key)

    # Jira's second reader asks direct children of kept epics, then one level of children below those tasks.
    for row in rows:
        parent, epic = row.get("parent"), row.get("epic")
        key = row.get("key")
        if row.get("type") == "Epic" or parent not in allowed_epics or epic not in allowed_epics:
            continue
        if not isinstance(key, str) or not key.startswith("JFM-"):
            raise ValueError("JFM_SOURCE_SHAPE")
        reason = v7.jfm_reason(row.get("raw_issue") or {})
        if reason:
            leave(reason)
            continue
        task = build.node("Task", "Personal", v7.id_key("task", key), name=_text(row.get("summary")),
                          status=_text(row.get("status"), 40), due=_day(row.get("due")), ticket=key)
        tasks[key] = task
        direct_tasks[key] = row

    subtasks = {}
    for row in rows:
        key, parent = row.get("key"), row.get("parent")
        if row.get("type") == "Epic" or key in tasks or parent not in direct_tasks:
            continue
        if not isinstance(key, str) or not key.startswith("JFM-"):
            raise ValueError("JFM_SOURCE_SHAPE")
        reason = v7.jfm_reason(row.get("raw_issue") or {})
        if reason:
            leave(reason)
            continue
        subtasks[key] = build.node("Task", "Personal", v7.id_key("task", key), name=_text(row.get("summary")),
                                   status=_text(row.get("status"), 40), due=_day(row.get("due")), ticket=key)

    for key, row in direct_tasks.items():
        epic = row["epic"]
        task = tasks[key]
        build.link("PART_OF", task, projects[epic])
        build.link("PART_OF", task, goals[epic])
    for row in rows:
        key, parent = row.get("key"), row.get("parent")
        if key in subtasks and parent in tasks:
            build.link("PART_OF", subtasks[key], tasks[parent])


def _decisions(rows, build, _rules=()):
    """TGP when anything of the row names TGP, else Bytalos. A row with a money amount never enters the graph. Links only
    where the row itself holds one: to a page of the source list, and to the row that superseded it. None for TGP."""
    ids = {}
    for r in rows:
        if _MONEY.search(f"{r.get('title')} {r.get('all')}") or not r.get("id"):
            continue
        ws = sources.workspace(None, r.get("title"), r.get("all"), default="Bytalos")
        ids[r["id"].replace("-", "")] = rid = build.node(
            "Decision", ws, build.v7.id_key("decision", r["id"]), name=_text(r.get("title")),
            decided=_day(r.get("day")), status=_text(r.get("status"), 40))  # fmt: skip
        for page in dict.fromkeys(r.get("cites") or ()) if ws != "TGP" else ():
            listed, title = build.pages.get(page, (None, None))
            if listed == ws:  # V8's own copy of the page, under the ref that opens it
                build.link("DOCUMENTED_IN", rid, build.node("Page", ws, build.v7.id_key("page", page), name=title, source=f"notion:{page}"))
            else:
                build.notes["cited_page_not_listed"] += 1
    for r in rows:
        old, new = ids.get(str(r.get("id")).replace("-", "")), r.get("superseded_by") or ()
        if old and new and str(r.get("status")).strip().lower() == "superseded" and not old.startswith("TGP/"):
            other = ids.get(new[0]) if len(new) == 1 else None  # two rows named: which one replaced it is not said
            if other and other != old and other.split("/")[0] == old.split("/")[0]:
                build.link("REPLACES", other, old)
            else:
                build.notes["superseded_by_no_row_here"] += 1


def _meetings(rows, build, _rules=()):
    """Title and day only. The workspace is Filed to, else File as, but anything naming TGP is TGP; Status Deleted is
    out; a row that is neither filed nor names TGP is left out and counted."""
    for r in rows:
        if str(r.get("status")).strip().lower() == "deleted" or not r.get("id"):
            continue
        ws = sources.workspace(r.get("ws"), r.get("title"), r.get("all"))
        if ws is None:
            build.notes["meetings_left_out"] += 1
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


def _mentions(p):
    """[(where in the text, page id without dashes)] of the pages a text cell links to; a linked database is none."""
    out, at = [], 0
    for part in p.get("rich_text") or ():
        mention = part.get("mention") or {}
        if mention.get("type") == "page":
            out.append((at, mention["page"]["id"].replace("-", "")))
        at += len(part.get("plain_text", ""))
    return out


def _words(value):
    """The words of a Notion value, as V7 collects them for its exclusion rules: texts, option names, column names,
    formula results and the words inside links and addresses. Never its ids."""
    from lifeos.platform.graph import graph_workspace_exclude as exclude

    if isinstance(value, list):
        return [word for item in value for word in _words(item)]
    if not isinstance(value, dict):
        return []
    found = [exclude.address_words(value[n]) for n in ("plain_text", "name", "string", "url", "href", "email") if isinstance(value.get(n), str)]
    found += [str(name) for name, item in value.items() if isinstance(item, dict) and "type" in item]
    return found + [word for item in value.values() if isinstance(item, (dict, list)) for word in _words(item)]


def vetted(page, day):
    """Which Career Evidence row may be used: reviewed, on the resume, with an employer, nothing private and nothing of
    Bytalos. V7's exclusion rules decide the last two. A row or a table of another shape fails."""
    from lifeos.platform.graph import graph_workspace_exclude as exclude

    props = page.get("properties") if isinstance(page, dict) else None
    if not isinstance(props, dict) or not isinstance(page.get("id"), str):
        raise ValueError("SOURCE_INCOMPLETE")
    words = _words(page)
    if exclude.names_bytalos(words) or exclude.career_left_out(words):
        return False
    if not _EVIDENCE.issubset(props):
        raise ValueError("SOURCE_INCOMPLETE")
    choice = lambda cell: str(((cell or {}).get("select") or (cell or {}).get("status") or {}).get("name") or "").strip().casefold()
    if choice(props["Status"]) != "reviewed" or choice(props["On resume"]) == "no":
        return False
    cell = props["Employer or client"]
    text = cell if isinstance(cell, str) else "".join(
        str(part.get("plain_text") or "") for part in (cell or {}).get("title") or (cell or {}).get("rich_text") or ()
    )
    return bool(text.strip())


def _pages(readers, source_id):
    """The rows of a Notion database as Notion gives them."""
    out, cursor = [], None
    for _ in range(100):
        body = {"page_size": 100, **({"start_cursor": cursor} if cursor else {})}
        data = readers.notion(f"data_sources/{source_id}/query", body)
        out += data["results"]
        cursor = data.get("next_cursor")
        if data.get("has_more") and not cursor:
            raise ValueError("PAGING")  # more rows are said to follow, but no way to get them
        if not data.get("has_more"):
            return out
    raise ValueError("too many rows")


def _database(readers, source_id):
    out = []
    for page in _pages(readers, source_id):
        props = {n: _prop(p) for n, p in page["properties"].items()}
        title = next((props[n] for n, p in page["properties"].items() if p.get("type") == "title"), "")
        mentions = {n: _mentions(p) for n, p in page["properties"].items()}
        out.append({"id": page["id"], "props": props, "title": title, "mentions": mentions})
    return out


def _issues(readers, project):
    out, token = [], None
    for _ in range(100):
        jql = f"project = {project}" if project == "JFM" else f"project = {project} AND (issuetype = Epic OR statusCategory != Done)"
        fields = "summary,status,duedate,parent,issuetype,issuelinks" + (",labels,description" if project == "JFM" else "")
        params = {"jql": jql, "maxResults": 100, "fields": fields,
                  **({"nextPageToken": token} if token else {})}  # fmt: skip
        data = readers.jira("/rest/api/3/search/jql", params)
        out += data["issues"]
        token = data.get("nextPageToken")
        if data.get("isLast", not token):
            break
        if not token:
            raise ValueError("PAGING")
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
        row = {"key": i["key"], "type": f["issuetype"]["name"], "summary": f.get("summary"),
               "due": f.get("duedate"), "status": (f.get("status") or {}).get("name"),
               "parent": parent[i["key"]], "epic": up, "active": live, "open": live,
               "blocks": [x["outwardIssue"]["key"] for x in links if x.get("outwardIssue")]}  # fmt: skip
        if project == "JFM":
            row["labels"] = f.get("labels") or []
            row["raw_issue"] = i
        rows.append(row)
    return rows


def _kind(readers, ref):
    """What a load ref is, from its kind and, for a database, from its columns; None when no code recognises it."""
    if _JIRA_REF.match(ref):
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
                     text=" ".join(flat(p.get(c, "")) for c in ("Decision", "Rationale", "Implications")),
                     cites=[i for _, i in r["mentions"].get("Evidence / Links", ())])  # fmt: skip
            said = [(_SUPERSEDED.search(flat(p[c])), found) for c, found in r["mentions"].items() if found]
            r["superseded_by"] = sorted({i for at, found in said if at for where, i in found if where >= at.end()})
        else:
            r.update(
                day=p.get("Meeting date", ""), ws=p.get("Filed to") or p.get("File as", ""), status=p.get("Status", "")
            )
    return rows


def _label(ref):
    found = _JIRA_REF.match(ref)
    return "jira:jfm" if found and found.group(1) == "JFM" else "jira:" + found.group(1) if found else ref


# ------------------------------------------------------------------------------------------------ rows and the load
def _checked(records, notes):
    """The records that are allowed; one that is not is left out and counted by reason. Never stops a source."""
    out = {}
    for rid, rec in records.items():
        try:
            check_record(rec)
        except Exception as error:  # noqa: BLE001 - the reason is a fixed word of this file, never a value
            notes["rejected:" + (str(error) if isinstance(error, ValueError) else "ROW_SHAPE")] += 1
        else:
            out[rid] = rec
    return out


def _collect(readers, v7, day, listing, extra=None, labels=None):
    """-> (done, failed, notes, uses): done {source: (records, links)}, failed {source: code}, notes counts by name, uses
    {ref: use} of the source list. `listing` is sources.read(readers), read once by the caller. `extra` is career.py's
    (records, links, failed), every row carrying its ref as `source`. A source that builds no rows is failed.
    `labels`, when given, is filled with {ref: the source name of its rows} for the tables that career.py reads."""
    table, rules = listing
    notes, done, failed = Counter(), {}, {}
    uses = {}
    for row in table:
        ref, use = row["ref"].strip("` "), row["use"].strip().lower()
        # JFM keeps its existing text row and receives a separate load row. `load` also feeds text.py.
        if ref == _JFM_REF and uses.get(ref) in ("load", "text") and use in ("load", "text"):
            uses[ref] = "load" if "load" in (uses[ref], use) else "text"
        else:
            uses[ref] = use
    pages = {ref.split(":", 1)[1].replace("-", ""): (r["workspace"].strip(), _text(r["what"]))
             for r in table if (ref := r["ref"].strip("` ")).startswith("notion:") and uses[ref] in ("load", "text")}  # fmt: skip
    for ref, use in uses.items():
        if not ref.startswith(("jira:", "notiondb:")) or use not in ("load", "meta"):
            continue
        label = _label(ref)
        try:
            name = _kind(readers, ref)
            if name is None:
                failed[label] = "UNKNOWN_REF"
                continue
            if name in CAREER:
                if labels is not None:
                    labels[ref] = CAREER[name]
                continue  # career.py reads it
            build = _Build(v7, label, day, notes, pages)
            rows = _read(name, ref, readers)
            if name == "jira" and ref == _JFM_REF:
                _jfm(rows, build)
            else:
                BUILDERS[name](rows, build, rules)
            records, links = _checked(build.records, notes), build.links
            if use == "meta":  # title, day and workspace only
                records = {i: {k: v for k, v in r.items() if k in (*_COMMON, *_META)} for i, r in records.items()}
                links = {}
            if not records:
                failed[label] = "EMPTY_SOURCE"
                continue
        except Exception:  # noqa: BLE001 - a reader may fail in any way; the code is fixed and carries no value
            failed[label] = "SOURCE_UNAVAILABLE"
        else:
            done[label] = (records, links)
    records, links, bad = extra or ((), (), ())
    for ref in bad:
        failed[ref] = "SOURCE_UNAVAILABLE"
    dated = lambda v: v if _DAY.match(str(v)) else day  # a row with no date of its own gets the day of the run
    groups = {}
    for rec in records:
        try:
            rec = {**{k: v for k, v in rec.items() if k != "id"}, "source_version": dated(rec.get("source_version"))}
            groups.setdefault(rec["source"], {})[v7.gw.record_id(rec)] = rec
        except Exception:  # noqa: BLE001
            notes["rejected:ROW_SHAPE"] += 1
    for source, recs in groups.items():
        done[source] = (_checked(recs, notes), {})
    for link in links:
        try:
            link = {**link, "source_version": dated(link.get("source_version"))}
            done.setdefault(link["source"], ({}, {}))[1][v7.gw.link_id(link)] = link
        except Exception:  # noqa: BLE001
            notes["rejected:LINK_NOT_ALLOWED"] += 1
    return done, failed, notes, uses


def _merge(done, held=None, notes=None):
    """Keep held rows when a source failed; merge matching ids by owner/date with the later reader as fallback.
    A link that is not allowed, or has an end that is not here, is left out and counted; it never stops the load."""
    notes = Counter() if notes is None else notes
    held_records, held_links = (held or ({}, {}))
    replace_ids = set()
    for source, (recs, _) in done.items():
        for rid, rec in recs.items():
            old = held_records.get(rid)
            if old and old.get("source") == source and not set(rec) <= set(_COMMON):
                if not ("claimed" in old and "claimed" not in rec):
                    replace_ids.add(rid)
    records = {rid: rec for rid, rec in held_records.items() if rid not in replace_ids}
    links, fresh = dict(held_links), set()
    for recs, lks in done.values():
        for rid, rec in recs.items():
            if rid in records and set(rec) <= set(_COMMON):
                continue  # the bare end of a link (commitments.py): it never takes the place or the source of a full row
            if rid not in fresh and "claimed" in records.get(rid, {}) and "claimed" not in rec:
                continue  # his skills table could not be read: another source of the same skill does not undo his claim
            records[rid] = merge_versions(records[rid], rec) if rid in records else rec
            fresh.add(rid)
        links.update(lks)
    good = {}
    for i, link in links.items():
        try:
            check_link(link, records)
            good[i] = link
        except Exception:  # noqa: BLE001
            notes["rejected:LINK_NOT_ALLOWED"] += 1
    if len(records) > MAX_RECORDS or len(good) > MAX_LINKS:
        raise ValueError("CAP_EXCEEDED")
    return records, good


def rows(readers, day=None, v7=None):
    """-> (records, links) of the sources that could be read, as lists. Nothing is written."""
    v7 = v7 or _v7()
    records, links = _merge(_collect(readers, v7, day or readers.today(), sources.read(readers))[0])
    return list(records.values()), list(links.values())


def _area(drv, v7):
    """What the area holds, hidden rows too: ({id: record}, {id: link})."""
    gw, nodes, links = v7.gw, {}, {}
    for row in drv._run(gw.READ_AREA_NODES, {"ns": AREA_V8}):
        props = {k: v for k, v in row["p"].items() if k not in ("ns", "id")}
        if "conflicts" in props:
            props["conflicts"] = decode_conflicts(props["conflicts"])
            if not props["conflicts"]:
                props.pop("conflicts")
        nodes[row["p"]["id"]] = props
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
        batch = []
        for ident, node in nodes.items():
            if node["kind"] != kind:
                continue
            props = {**node}
            if "conflicts" in props:
                if props["conflicts"]:
                    props["conflicts"] = encode_conflicts(props["conflicts"])
                else:
                    props.pop("conflicts")
            batch.append({"id": ident, "p": props})
        for at in range(0, len(batch), 500):
            drv._run(text, {"ns": ns, "rows": batch[at : at + 500]})
    for kind, text in gw.LINK_WRITE.items():
        batch = [{"id": i, "src": e["src"], "dst": e["dst"], "p": {k: e[k] for k in gw.LINK_FIELDS}}
                 for i, e in links.items() if e["type"] == kind]  # fmt: skip
        for at in range(0, len(batch), 500):
            drv._run(text, {"ns": ns, "rows": batch[at : at + 500]})
    drv._run(gw.LOAD_BUMP, {"ns": ns})


def load(driver, collected, v7):
    """Writes AREA_V8 from `collected` of _collect, reads it back and compares. A source that failed, built no rows or fewer
    than half of those it holds, or that career.py did not try, keeps its earlier rows; a source the list no longer
    holds is hidden. -> counts: records, links, written, hidden, held, failed, notes."""
    done, failed, notes, uses = collected
    have_nodes, have_links = _area(driver, v7)
    # a page is no source's own row: it is the end of a decision's link, and stays as long as that link does
    now = Counter(n["source"] for n in have_nodes.values() if not n.get("suppressed") and n["kind"] != "Page")
    keep = set(failed)
    career = lambda label: label.startswith(("notion:", "drive:"))
    broken = any(career(ref) for ref in failed)  # pages below a page that failed are not known, so nothing of career is hidden
    for label, was in now.items():
        if label in done:
            if len(done[label][0]) * 2 < was and label != FOLLOWUPS:  # promises may all be kept in one day
                failed[label] = "EMPTY_SOURCE"
                keep.add(label)
        elif label not in keep and career(label) and uses.get(label, "load") == "load":
            if label in uses:
                keep.add(label)
                failed[label] = "EMPTY_SOURCE"
            elif broken:
                keep.add(label)
                notes["career_not_tried"] += 1
    held_links = {i: e for i, e in have_links.items()
                  if (e["source"] in keep or (broken and career(e["source"]))) and not e.get("suppressed")}  # fmt: skip
    out = {ref.replace("-", "") for ref, use in uses.items() if use == "out"}
    cited = {e["dst"] for e in held_links.values() if e["type"] == "DOCUMENTED_IN"}
    held = (
        {i: n for i, n in have_nodes.items() if not n.get("suppressed")
         and (n["source"] in keep or (i in cited and n["kind"] == "Page" and n["source"] not in out))},
        held_links,
    )  # fmt: skip
    records, links = _merge(done, held, notes)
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
            "hidden": hidden, "held": sorted(keep), "failed": dict(failed), "notes": dict(notes)}  # fmt: skip


def _store(login, v7):
    """A driver that sends only the fixed statements of the load and the two database totals. A read whose answer was cut off
    on its way is asked once more: V7's driver lets that error through. A write is never repeated."""
    from lifeos.platform.graph.graph_aura import HttpDriver

    gw = v7.gw
    reads = frozenset({gw.READ_AREA_NODES, gw.READ_AREA_LINKS, *v7.totals})

    class Store(HttpDriver):
        def __init__(self, uri, user, password):
            super().__init__(uri, user, password, read_only=False)
            self._allowed = reads | {gw.LOAD_BUMP, *gw.NODE_WRITE.values(), *gw.LINK_WRITE.values()}

        def _run(self, text, params):
            try:
                return super()._run(text, params).data()
            except http.client.IncompleteRead:
                if text not in reads:
                    raise
            return super()._run(text, params).data()

    return Store(*login)


def _people(collected, readers, table, driver, v7):
    """The LinkedIn export as one more source; a failure of any kind keeps the rows last loaded for it."""
    from brain import people

    done, failed, notes, _ = collected
    try:
        export = people.export(readers, table)
        if export is None:
            return
        found = people.records(*export, v7, people.held(driver, v7) if driver else None, notes)
        done[people.SOURCE] = (_checked(found, notes), {})
        if not done[people.SOURCE][0]:
            raise ValueError("EMPTY_SOURCE")
    except Exception:  # noqa: BLE001
        done.pop(people.SOURCE, None)
        failed[people.SOURCE] = "SOURCE_UNAVAILABLE"


def _commitments(collected, table, driver, v7, day):
    """Who owes whom, from the follow-up store: one more source, switched by its row in the source list. A failure of any
    kind keeps the rows last loaded for it."""
    from brain import commitments

    done, failed, notes, _ = collected
    if not commitments.listed(table):
        return
    try:
        build = _Build(v7, FOLLOWUPS, day, notes)
        commitments.build(build, driver)
        done[FOLLOWUPS] = (_checked(build.records, notes), build.links)
    except (Exception, SystemExit) as error:  # noqa: BLE001 - V7's login loader ends with SystemExit
        notes["followups:" + commitments.reason(error)] += 1
        failed[FOLLOWUPS] = "SOURCE_UNAVAILABLE"


def refresh(readers, career, login=None, day=None, v7=None):
    """The refresh job's call. Reads the source list once, gives its rows to career.rows(readers, rows) and builds the rows
    of this file; written when `login` = (uri, user, password) is given.
    -> counts per source, kind and workspace, and the load's own counts when written. Only the state of each row of the
    source list leaves it too: when written by the service, for the gateway (states.py)."""
    from brain import people

    v7 = v7 or _v7()
    listing, day = sources.read(readers), day or readers.today()
    labels, tops = {}, {}
    collected = _collect(readers, v7, day, listing, career.rows(readers, listing[0], tops), labels)
    driver = _store(login, v7) if login else None
    _people(collected, readers, listing[0], driver, v7)
    _commitments(collected, listing[0], driver, v7, day)
    done, failed, notes, uses = collected
    counts = {"sources": {k: [len(r), len(e)] for k, (r, e) in done.items()}}
    if driver:
        counts["load"] = load(driver, collected, v7)
        labels = {ref: people.SOURCE if use == "people" else _label(ref) for ref, use in uses.items()} | labels
        found = states.of_refresh(uses, done, failed, labels, tops)
        counts["states"] = dict(Counter(state for state, _ in found.values()))
        found |= states.by_source(done, failed, counts["load"]["held"])
        if folder := os.environ.get("STATE_DIRECTORY", "").split(":")[0]:
            try:
                states.write(found, folder)
            except OSError:  # the load itself is done; the gateway then says how old the last result is
                notes["states_not_written"] += 1
    records, links = _merge(done, None, notes)
    claimed = {i for i, r in records.items() if r.get("claimed") == "yes"}
    shown = {e["dst"] for e in links.values() if e["type"] == "DEMONSTRATES"}
    counts["claimed skills"] = {"all": len(claimed), "no experience": len(claimed - shown)}
    counts["people"] = {f: sum(f in r for r in records.values() if r["kind"] == "Person") for f in FIELDS["Person"]}
    counts["links"] = dict(sorted(Counter(f"{e['ws']} {e['type']} {e['basis']}" for e in links.values()).items()))
    for key, name in (("kind", "kinds"), ("ws", "workspaces")):
        counts[name] = {
            k: sum(r[key] == k for r in records.values()) for k in sorted({r[key] for r in records.values()})
        }
    return {**counts, "failed": dict(failed), "notes": dict(notes)}
