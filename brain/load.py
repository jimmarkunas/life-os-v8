"""Loads companies, TGP and Bytalos into V8's own area of the graph (AREA_V8), through V7's own writer.

Runs in the refresh job on Oracle, where the lifeos package is installed: V7 is imported only inside functions.
Only AREA_V8 is ever written; V7's area is never touched and no link leaves the area (a link whose end is not a record of
this load is dropped). Ids are V7's: `<ws>/<Kind>:<key>` with V7's own key functions.

`readers` maps a source name to a function that returns its raw rows (plain dicts; the refresh job builds them from V7's
clients). A reader that raises, or is missing, keeps the rows last loaded for that source, and `load` says so.
  companies  {name, visa_route, search_tier, markets, industry}
  jira       epics {key, type: "Epic", summary, status, due, active, own}; others {key, type, summary, status, due, epic,
             parent, open, blocks: [keys]}. Only active epics and open tickets enter; `own` marks Bytalos's own product.
  decisions  {id, title, day, text}
  meetings   {id, title, day, people: [names]}
`extra` holds the rows of career.py as (label, records, links); records None means that source failed."""

import datetime
import re
import types

from brain.contract import AREA_V7, AREA_V8

MAX_RECORDS, MAX_LINKS = 45000, 90000
LABELS = {
    "companies": "notion:target-companies",
    "jira": "jira:bad",
    "decisions": "notion:bytalos-decisions",
    "meetings": "notion:meetings-meta",
}
COMMITMENT_TYPES = (
    "Commitment",
    "Milestone",
)  # a ticket of these types is a Commitment, the others are Tasks
_TGP, _BYTALOS = (
    re.compile(r"\bTGP\b", re.IGNORECASE),
    re.compile(r"\bBytalos\b", re.IGNORECASE),
)
# a money amount: a currency sign before a number, or a number before a currency word or code
_MONEY = re.compile(
    r"[$€£¥]\s?\d|\d\s?[$€£¥]|\b\d[\d.,]*\s?(?:k|m|bn|usd|eur|gbp|cad|dollars?|euros?|pounds?)\b",
    re.IGNORECASE,
)
_SPLIT = re.compile(r"[,;/\n]+")


def _v7():
    """V7's writer and key functions; this is the only place that imports lifeos."""
    from lifeos.platform.graph import graph_workspace as gw
    from lifeos.platform.graph.graph_life_key import id_key, key, term

    return types.SimpleNamespace(
        record_id=gw.record_id,
        link_id=gw.link_id,
        apply=gw.apply,
        area=gw.AuraArea,
        id_key=id_key,
        key=key,
        term=term,
    )


def _text(value, limit=200):
    return " ".join(str(value or "").split())[:limit]


def _list(value):
    items = (
        value if isinstance(value, (list, tuple)) else _SPLIT.split(str(value or ""))
    )
    return [t for t in (_text(i, 60) for i in items) if t][:12]


def _strings(row):
    for value in row.values():
        if isinstance(value, str):
            yield value
        elif isinstance(value, (list, tuple)):
            yield from (v for v in value if isinstance(v, str))


def _day(value):
    value = str(value or "")[:10]
    return value if re.fullmatch(r"20\d\d-\d\d-\d\d", value) else None


class _Build:
    """The records and links of one source."""

    def __init__(self, v7, label, day):
        self.v7, self.label, self.day = v7, label, day
        self.records, self.links = {}, {}

    def node(self, kind, ws, key, **fields):
        rec = {
            "kind": kind,
            "ws": ws,
            "key": key,
            "source": self.label,
            "source_version": self.day,
        }
        rec.update({k: v for k, v in fields.items() if v not in (None, "", [])})
        rid = self.v7.record_id(rec)
        self.records[rid] = {**self.records.get(rid, {}), **rec}
        return rid

    def link(self, kind, src, dst, basis="confirmed"):
        ws = src.split("/", 1)[0]
        if ws != dst.split("/", 1)[0]:
            return
        link = {
            "type": kind, "src": src, "dst": dst, "ws": ws, "true_from": "unknown", "true_until": "unknown",
            "seen_on": self.day, "source": self.label, "source_version": self.day, "basis": basis,
            "confidence": "high" if basis == "confirmed" else "medium", "suppressed": False,
        }  # fmt: skip
        self.links[self.v7.link_id(link)] = link


def _companies(rows, build):
    v7 = build.v7
    for row in rows:
        name = _text(row.get("name"))
        if not name:
            continue
        rid = build.node(
            "Company", "Personal", v7.key("company", name), name=name, visa_route=_list(row.get("visa_route")),
            search_tier=_text(row.get("search_tier"), 40), markets=_list(row.get("markets")),
        )  # fmt: skip
        industry = _text(row.get("industry"), 80)
        if (
            industry
        ):  # the row names the company's industry: a guess of the loader, so inferred
            ind = build.node(
                "Industry",
                "Personal",
                v7.key("industry", v7.term(industry)),
                name=industry,
            )
            build.link("IN_INDUSTRY", rid, ind, "inferred")


def _jira(rows, build):
    v7 = build.v7
    epics = {
        r["key"]: r
        for r in rows
        if r.get("type") == "Epic" and r.get("active") is True and r.get("key")
    }
    ws_of = {k: "Bytalos" if r.get("own") else "TGP" for k, r in epics.items()}
    ids = {}
    for key, epic in epics.items():
        ids[key] = build.node(
            "Project", ws_of[key], v7.id_key("project", key), name=_text(epic.get("summary")),
            status=_text(epic.get("status"), 40), due=_day(epic.get("due")), ticket=key,
        )  # fmt: skip
    kept = [
        r
        for r in rows
        if r.get("type") != "Epic" and r.get("open") is True and r.get("epic") in epics
    ]
    for row in kept:
        key, ws = row["key"], ws_of[row["epic"]]
        if row.get("type") in COMMITMENT_TYPES:
            ids[key] = build.node(
                "Commitment", ws, v7.id_key("commitment", key), status="open", due=_day(row.get("due")),
                owed="unknown", due_basis="source", ticket=key,
            )  # fmt: skip
        else:
            ids[key] = build.node(
                "Task", ws, v7.id_key("task", key), name=_text(row.get("summary")),
                status=_text(row.get("status"), 40), due=_day(row.get("due")), ticket=key,
            )  # fmt: skip
    for row in kept:
        build.link(
            "PART_OF", ids[row["key"]], ids.get(row.get("parent")) or ids[row["epic"]]
        )
        for other in row.get("blocks") or ():
            both = ids[row["key"]], ids.get(other)
            if other in ids and all("/Task:" in i for i in both):
                build.link("BLOCKS", *both)


def _decisions(rows, build):
    """A row naming TGP is TGP, the others Bytalos. A row with a money amount never enters the graph."""
    for row in rows:
        text = " ".join(_strings(row))
        if _MONEY.search(text) or not row.get("id"):
            continue
        ws = "TGP" if _TGP.search(text) else "Bytalos"
        build.node(
            "Decision", ws, build.v7.id_key("decision", row["id"]), name=_text(row.get("title")),
            decided=_day(row.get("day")),
        )  # fmt: skip


def _meetings(rows, build):
    """Title, day and people only. A meeting naming TGP is TGP, one naming Bytalos is Bytalos, the rest Personal."""
    v7 = build.v7
    for row in rows:
        if not row.get("id"):
            continue
        text = _text(row.get("title"))
        ws = (
            "TGP"
            if _TGP.search(text)
            else "Bytalos"
            if _BYTALOS.search(text)
            else "Personal"
        )
        meeting = build.node(
            "Meeting",
            ws,
            v7.id_key("meet", row["id"]),
            name=text,
            day=_day(row.get("day")),
        )
        for person in row.get("people") or ():
            name = _text(person)
            if name:
                build.link(
                    "ATTENDED",
                    build.node("Person", ws, v7.key("person", name), name=name),
                    meeting,
                )


_SOURCES = {
    "companies": _companies,
    "jira": _jira,
    "decisions": _decisions,
    "meetings": _meetings,
}


def _collect(readers, v7, day, extra=()):
    """-> ({label: (records, links)}, {label: SOURCE_UNAVAILABLE for each source that failed}). Reads nothing twice."""
    done, failed = {}, {}
    for name, build_rows in _SOURCES.items():
        label, build = LABELS[name], _Build(v7, LABELS[name], day)
        try:
            build_rows(readers[name](), build)
        except Exception:  # noqa: BLE001 - a reader may fail in any way; the code is fixed
            failed[label] = "SOURCE_UNAVAILABLE"
        else:
            done[label] = (build.records, build.links)
    for label, records, links in extra:
        if records is None:
            failed[label] = "SOURCE_UNAVAILABLE"
        else:
            done[label] = (
                {v7.record_id(r): r for r in records},
                {v7.link_id(e): e for e in links},
            )
    return done, failed


def _merge(done):
    records, links = {}, {}
    for recs, lks in done.values():
        for rid, rec in recs.items():
            records[rid] = {**records.get(rid, {}), **rec}
        links.update(lks)
    return records, links


def _check(records, links):
    """Drop a link whose end is not in this load, and refuse a load over the caps."""
    links = {
        i: e for i, e in links.items() if e["src"] in records and e["dst"] in records
    }
    if len(records) > MAX_RECORDS or len(links) > MAX_LINKS:
        raise ValueError("CAP_EXCEEDED")
    return records, links


def rows(readers, day=None, v7=None):
    """-> (records, links) of the sources that could be read, as lists. Nothing is written."""
    v7 = v7 or _v7()
    day = day or datetime.date.today().isoformat()
    records, links = _check(*_merge(_collect(readers, v7, day)[0]))
    return list(records.values()), list(links.values())


def _held(client, labels):
    """The rows last loaded (and not hidden) for each source in `labels`."""
    have_nodes, have_links, _ = client.read_area(AREA_V8)
    nodes = {
        i: n
        for i, n in have_nodes.items()
        if n["source"] in labels and not n.get("suppressed")
    }
    links = {
        i: e
        for i, e in have_links.items()
        if e["source"] in labels and not e.get("suppressed")
    }
    return nodes, links


def load(driver, readers, extra=(), day=None, v7=None):
    """Writes AREA_V8 and returns counts: records, links, `held` (sources that failed and kept their last rows) and the
    fixed code of each. The area is never emptied: a failed source's last rows go back into the load."""
    assert AREA_V8 != AREA_V7
    v7 = v7 or _v7()
    day = day or datetime.date.today().isoformat()
    done, failed = _collect(readers, v7, day, extra)
    client = v7.area(driver)
    if failed:
        nodes, links = _held(client, set(failed))
        done["held"] = (nodes, links)
    records, links = _check(*_merge(done))
    counts = v7.apply(client, AREA_V8, list(records.values()), list(links.values()))
    return {
        **counts,
        "records": len(records),
        "links": len(links),
        "held": sorted(failed),
        "failed": failed,
    }
