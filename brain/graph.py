"""brain_map and brain_find: exact answers from the graph. A query is checked in full before anything is read, then run on a
copy of the caller's workspaces held in memory. What the graph does not hold is counted and said in `not_recorded`."""

import json
import re
import threading
import time
from collections import Counter
from datetime import date, timedelta

from brain import contract as c, states

PAGE = 1000  # rows of one read
SHOWN = 150  # linked records in one answer, shared by its rows: one row with all of them must fit server.MAX_REPLY
MAX_QUERY = 20000  # characters
ANALYZE, SECONDS = ("hubs", "bridges", "path", "alone"), 5  # an analysis that takes longer is refused
GROUPS = 5  # groups shown of one bridge
COMMON = ("id", "kind", "ws", "key", "name", "source", "source_version")
DATES = ("due", "day", "decided", "connected_on")
LISTS = frozenset(f[:-2] for fields in c.FIELDS.values() for f in fields if f.endswith("[]"))
VALUED = ("status", "search_tier", "visa_route", "markets", "owed", "due_basis", "quarter", "claimed")  # listed in the map
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_TODAY = re.compile(r"today([+-]\d{1,4})?")
_CACHE = {}  # (area, workspace) -> (load number, records, links)
_READING = {}  # (area, workspace) -> its lock: one read of it at a time, a second call waits and finds it held
WAIT = 60  # seconds for the lock, then TIMEOUT


def _joins(text):
    """ "A, B > C; D > E" -> {(A, C), (B, C), (D, E)}"""
    parts = [[side.split(",") for side in part.split(">")] for part in text.split(";")]
    return {(a.strip(), b.strip()) for left, right in parts for a in left for b in right}


JOINS = {link: _joins(text) for link, text in c.LINKS.items()}


def _fields(kind):
    return [f.removesuffix("[]") for f in c.FIELDS.get(kind, ())]


# ---- reading


def _scope(host, caller, need=frozenset()):
    """The caller's workspaces now; `need`: those already read, whose right may have ended while the answer was made."""
    scope = frozenset(host.scope(caller)) & frozenset(c.WORKSPACES)
    if not scope or not need <= scope:
        raise c.Refused("NOT_ALLOWED")
    return scope


def _aura(host, statement, **params):
    try:
        return host.aura(statement, **params)
    except Exception as error:  # noqa: BLE001  the provider's words may hold a value, so they go no further
        raise c.Refused("TIMEOUT" if isinstance(error, TimeoutError) else "SOURCE_UNAVAILABLE") from None


def _loads(host):
    return {r["ns"]: r["load"] for r in _aura(host, c.READ_LOAD, ns=list(c.AREAS)) if r["ns"] in c.AREAS}


def _pages(host, statement, area, ws, check):
    after = ""
    while True:
        check()  # a right that ended meanwhile stops the next page
        rows = _aura(host, statement, ns=area, ws=ws, after=after, limit=PAGE)
        yield from rows
        if len(rows) < PAGE:
            return
        after = rows[-1]["p"]["id"]


def _clean(props):
    """Only what is known: V7 writes "unknown" for a gap, and a list as text with commas."""
    row = {}
    for name, value in props.items():
        if name == "conflicts":
            value = c.decode_conflicts(value)
        if name in LISTS:
            items = value if isinstance(value, (list, tuple)) else re.split(r"[,;]", str(value or ""))
            value = [str(i).strip() for i in items if str(i).strip().lower() not in ("", "unknown")]
        if name not in ("ns", "suppressed") and value not in (None, "", [], "unknown"):
            row[name] = value
    return row


def _read(host, area, ws, check):
    records = {}
    for row in _pages(host, c.READ_RECORDS, area, ws, check):
        record = _clean(row["p"])
        if record.get("ws") == ws and record.get("kind") in c.KINDS and record["id"].startswith(ws + "/"):
            records[record["id"]] = record
    links = {}
    for row in _pages(host, c.READ_LINKS, area, ws, check):
        link = _clean(row["p"])
        kind = row["type"]
        if kind == "ATTENDED" and not str(link.get("source")).startswith("granola:"):
            kind = "INVITED_TO"  # V7 makes this link for every invitee and keeps no answer: only a meeting note shows more
        if link.get("ws") == ws and kind in JOINS:
            links[kind, row["src"], row["dst"], link.get("true_from"), link.get("source")] = link
    return records, links


_LEGAL = re.compile(r"[\s,.]+(?:ltd|limited|plc|llp|llc|inc|corp|corporation|gmbh|pte|co)\.?$", re.IGNORECASE)
_TRADES = re.compile(r"\(?\bt/a\s+([^()]+)\)?", re.IGNORECASE)  # other text in brackets may be a place: "(UK)"
_WIDE = {"analytics", "technologies", "technology", "tech", "labs", "software", "solutions", "platforms", "systems", "global",
         "group", "holdings", "uk"}  # fmt: skip


def _brands(name):
    """The names one company goes by: without its legal form, and its trading name ("Made Up Limited T/A Kite")."""
    traded = _TRADES.findall(name)
    found = []
    for one in (_TRADES.sub("", name), *traded):
        while one != (one := _LEGAL.sub("", one.strip())):
            pass
        found.append(" ".join(one.casefold().split()))
    return [f for f in found if f]


def _namesakes(companies):
    """[(company of the target list, the same company under another name, sure)]: a contact's employer is written "Kite" where
    the list has "Kite Analytics Limited". Not sure: only wide words differ, and no other company starts with that word."""
    known, first = {}, {}
    for r in companies:
        for brand in _brands(r.get("name", "")):
            known.setdefault((r["ws"], brand), []).append(r["id"])
        first.setdefault((r["ws"], r.get("name", "").casefold().split(" ")[0]), set()).add(r["id"])
    for r in (r for r in companies if any(r.get(f) for f in ("visa_route", "search_tier", "markets"))):
        for brand in _brands(r.get("name", "")):
            yield from ((r["id"], other, True) for other in known[r["ws"], brand] if other != r["id"])
            word, *rest = brand.split(" ")
            if rest and set(rest) <= _WIDE and len(word) > 4:
                others = [o for o in known.get((r["ws"], word), ()) if o != r["id"]]
                if len(first[r["ws"], word] - {r["id"], *others}) == 0:
                    yield from ((r["id"], other, False) for other in others)


class _Graph:
    """The caller's workspaces, both areas made one: matching records merge by owner and date; V8 breaks ties."""

    def __init__(self, parts, missing, refreshed=None, old=None, ours=frozenset()):
        """`refreshed`: states.held(). `old`: the day of V7's copy of JFM where it stands in for V8's. `ours`: the sources of
        the rows in V8's own area, which its refresh wrote; a source that is only in V7's it never records."""
        self.records, self.links, self.near, self.missing, self.old = {}, {}, {}, missing, old
        for _, records, links in parts:  # V7's area first, so V8's goes on top
            for mine, theirs in ((self.records, records), (self.links, links)):
                for key, row in theirs.items():
                    mine[key] = c.merge_versions(mine[key], row) if key in mine else row
        self.kinds = {kind: [] for kind in c.KINDS}
        self.records = {i: r for i, r in self.records.items() if r["kind"] != "Person" or r.get("name")}  # see people.py
        for record in self.records.values():
            self.kinds[record["kind"]].append(record)
        self.links = {k: v for k, v in self.links.items() if k[1] in self.records and k[2] in self.records}
        sources = {row.get("source") for row in (*self.records.values(), *self.links.values())} - {None}
        never = {s for s in sources - ours if not states.recorded(refreshed or {}, s)} - ({"jira:jfm"} if old else set())
        self.never = sorted(never)  # no refresh failure: only brain_map says it
        self.stale = states.stale(refreshed or {}, sources - never) | ({"jira:jfm": old} if old else {})
        self.twins = list(_namesakes(self.kinds["Company"]))
        for target, other, sure in self.twins:  # who works at the one works at the other
            for (name, src, dst, *rest), link in list(self.links.items()):
                if dst == other and self.records[src]["kind"] == "Person":
                    self.links.setdefault((name, src, target, *rest), link if sure else {**link, "basis": "inferred"})
        for (name, src, dst, *_), link in self.links.items():
            self.near.setdefault((name, "out", src), []).append((dst, link))
            self.near.setdefault((name, "in", dst), []).append((src, link))

    def say(self, sources):
        """What to say of an answer that has rows of these sources."""
        unknown = [s for s, day in self.stale.items() if not day and s in sources]
        return [
            f"jira:jfm rows are V7's old copy of {day}: V8 has not loaded JFM yet" if source == "jira:jfm" and self.old
            else f"{source} rows are stale: the last good load was {day}"
            for source, day in sorted(self.stale.items())
            if day and source in sources
        ] + ([f"refresh state unknown for {states.named(unknown)}"] if unknown else [])

    def around(self, step, rid):
        """-> [(id at the other end, link)] of the kind the step asks for"""
        near = self.near.get((step["link"], step["dir"], rid), ())
        return [(other, link) for other, link in near if self.records[other]["kind"] == step["to"]["kind"]]

    def fresh(self, today):
        found = {}  # workspace -> {source: newest date seen}
        for row in (*self.records.values(), *self.links.values()):
            for value in (row.get("seen_on"), row.get("source_version")):
                day = _DAY.match(str(value or ""))
                if day and day.group() <= today and row.get("source"):
                    held = found.setdefault(row["ws"], {})
                    held[row["source"]] = max(held.get(row["source"], ""), day.group())
        return found

    def as_of(self, today):
        return max((day for held in self.fresh(today).values() for day in held.values()), default="unknown")


def warm(host, held_scopes):
    """Reads the workspaces that held_scopes() gives into the held copy, so that no caller waits for it: one area of one workspace at a time, each kept as
    soon as it is read, so that one that fails loses no other and a caller waits only for what it needs itself. Nothing of
    it is given to anyone: a call is served from the copy only after its own caller's right was checked. A right that ends
    meanwhile stops the part of its workspace, and nothing of it is kept."""
    scopes = held_scopes()
    if not scopes:
        return

    def still(ws):
        if ws not in held_scopes():
            raise c.Refused("NOT_ALLOWED")

    loads, failed = _loads(host), None
    for ws in sorted(scopes):
        for area in (a for a in c.AREAS if a in loads):
            try:
                _part(host, area, ws, loads[area], lambda: still(ws))
            except Exception as error:  # noqa: BLE001  the other parts are still read
                failed = error
    if failed:
        raise failed


def _without_old_jfm(parts, loaded=False):
    """-> (the areas of one workspace, V7's first; the day of V7's copy of JFM where it is the one shown, else None).
    V7's copy stays as it was last loaded, and V8's load can hide only its own rows. So once V8 holds JFM, a goal, project
    or task that V8 does not hold is gone from Jira, and a task is part of what V8 says. V8 holds it when its links are
    there, or when `loaded`: the refresh says that it loaded JFM well once. V8 writes its links after all records: a first
    load that broke off before them takes nothing away."""
    jfm = lambda row: row.get("source") == "jira:jfm"
    part_of = lambda links: {src for (name, src, *_), link in links.items() if name == "PART_OF" and jfm(link)}
    whole = len(parts) == len(c.AREAS)
    moved = part_of(parts[1][2]) if whole else set()
    if not whole or not (moved or loaded):
        days = (str(r.get("source_version", "")) for _, records, _ in parts[:1] for r in records.values() if jfm(r))
        return parts, None if loaded else max(days, default=None)
    (load, records, links), (_, ours, _) = parts
    moved = moved or part_of(links)
    records = {i: r for i, r in records.items() if i in ours or r["kind"] not in ("Goal", "Project", "Task") or not jfm(r)}
    links = {k: v for k, v in links.items() if k[0] != "PART_OF" or k[1] not in moved or not jfm(v)}
    return [(load, records, links), parts[1]], None


def _part(host, area, ws, load, check):
    """One area of one workspace at this load: the held one, or read once for all who need it at the same moment. It is kept
    only when no other load began meanwhile."""
    lock = _READING.setdefault((area, ws), threading.Lock())
    if not lock.acquire(timeout=WAIT):
        raise c.Refused("TIMEOUT")
    try:
        held = _CACHE.get((area, ws))
        if held and held[0] == load:
            return held
        held = (load, *_read(host, area, ws, check))
        check()
        if _loads(host).get(area) == load:
            _CACHE[area, ws] = held
        return held
    finally:
        lock.release()


def _graph(host, caller, scope):
    check = lambda: _scope(host, caller, scope)
    refreshed = states.held()
    loaded = states.loaded(refreshed, "jira:jfm")
    for _ in range(2):  # a load may start or end while we read; then read once more
        check()
        loads = _loads(host)
        if not loads:
            raise c.Refused("NOT_LOADED")
        parts, read, old, ours = [], False, [], set()
        for ws in sorted(scope):
            areas = []
            for area in (a for a in c.AREAS if a in loads):
                check()  # a held copy too is used only while the right lasts
                held = _CACHE.get((area, ws))
                if not held or held[0] != loads[area]:
                    held, read = _part(host, area, ws, loads[area], check), True
                areas.append(held)
                if area == c.AREA_V8:
                    ours |= {row.get("source") for rows in held[1:] for row in rows.values()}
            areas, day = _without_old_jfm(areas, loaded)
            parts += areas
            old += [day] * bool(day)
        check()
        if not read or _loads(host) == loads:
            return _Graph(parts, len(loads) < len(c.AREAS), refreshed, max(old, default=None), ours)
    raise c.Refused("SOURCE_UNAVAILABLE")


# ---- the query


def _bad(at, allowed=(), code="BAD_QUERY"):
    raise c.Refused(code, at=at, allowed=list(allowed))


def _object(pairs):
    if len({k for k, _ in pairs}) != len(pairs):
        _bad("a name is given twice")
    return dict(pairs)


def _keys(value, at, needed, optional):
    if not isinstance(value, dict) or set(value) - {*needed, *optional} or set(needed) - set(value):
        _bad(at, (*needed, *optional))


def _one_of(value, allowed, at, code="BAD_QUERY", kind=str):
    if type(value) is not kind or value not in allowed:
        _bad(at, allowed, code)
    return value


def _day(value, today, at):
    shift = _TODAY.fullmatch(value)
    try:
        if shift or _DAY.fullmatch(value):
            days = int(shift.group(1) or 0) if shift else 0
            return (date.fromisoformat(today if shift else value) + timedelta(days=days)).isoformat()
    except (ValueError, OverflowError):
        pass
    return _bad(at, ("YYYY-MM-DD", "today", "today+30", "today-90"))


def _list(value):
    return value if isinstance(value, list) else [value]


def _fold(value):
    return " ".join(str(value).casefold().split())


def _condition(raw, kind, today, at):
    if not isinstance(raw, list) or len(raw) not in (2, 3):
        _bad(at, ("[field, op, value]",))
    field = _one_of(raw[0], (*COMMON, *_fields(kind)), at, "UNKNOWN_FIELD")
    op = _one_of(raw[1], c.OPS, at)
    value = raw[2] if len(raw) == 3 else None
    if op in ("exists", "missing"):
        return (field, op, None) if value in (None, True) else _bad(at, ("[field, op]",))
    values = _list(value) if op in ("is", "not") else [value]
    if not values or not all(isinstance(v, str) and v.strip() for v in values):
        _bad(at, ("a text", "for is and not also a list of texts"))
    fit = {"has": LISTS, "before": DATES, "after": DATES}.get(op)
    if fit and field not in fit:
        _bad(at, [f for f in _fields(kind) if f in fit])
    if field in DATES and op != "contains":
        values = [_day(v, today, at) for v in values]
    return field, op, [_fold(v) for v in values]


def _node(raw, today, at="query", depth=0):
    _keys(raw, at, ("kind",), ("where", "links", *(() if depth else ("sort", "limit", "count", "by", "analyze"))))
    kind = _one_of(raw["kind"], c.KINDS, at + ".kind", "UNKNOWN_KIND")
    where, links = raw.get("where", []), raw.get("links", [])
    if not isinstance(where, list) or not isinstance(links, list):
        _bad(at, ("where and links are lists",))
    if links and depth == c.MAX_DEPTH:
        _bad(at, (c.MAX_DEPTH,), "TOO_DEEP")
    where = [_condition(w, kind, today, f"{at}.where[{i}]") for i, w in enumerate(where)]
    node = {"kind": kind, "where": where, "links": []}
    for i, step in enumerate(links):
        here = f"{at}.links[{i}]"
        if isinstance(step, dict) and "link" in step:
            _one_of(step["link"], c.LINKS, here, "UNKNOWN_LINK")
        _keys(step, here, ("link", "dir", "to"), ("none",))
        _one_of(step["dir"], ("out", "in"), here)
        _one_of(step.get("none", False), (True, False), here, kind=bool)
        to = _node(step["to"], today, here + ".to", depth + 1)
        ends = (kind, to["kind"]) if step["dir"] == "out" else (to["kind"], kind)
        if ends not in JOINS[step["link"]]:  # such a link cannot exist: "none" would be true of every record
            _bad(here, (c.LINKS[step["link"]],))
        node["links"].append({"link": step["link"], "dir": step["dir"], "none": step.get("none", False), "to": to})
    return node


def _parse(text, today):
    try:
        raw = json.loads(text[:MAX_QUERY], object_pairs_hook=_object)  # a longer one is cut, so it is no JSON any more
        analyze = raw.get("analyze") if isinstance(raw, dict) else None
        if isinstance(raw, dict) and "analyze" in raw:
            _one_of(analyze, ANALYZE, "query.analyze")
            if analyze == "path":
                return _ends(raw)
            if {"sort", "count", "by"} & set(raw):
                _bad("query.analyze", ("without sort, count and by",))
        node = _node(raw, today)
    except (json.JSONDecodeError, RecursionError, TypeError):
        _bad("query", ("a JSON text",))
    fields = (*COMMON, *_fields(node["kind"]))
    sort = raw.get("sort", ["name", "asc"])
    if not isinstance(sort, list) or len(sort) != 2:
        _bad("query.sort", ("[field, asc or desc]",))
    linked = any(not step["none"] for step in node["links"])
    _one_of(sort[0], (*fields, *(("links",) if linked else ())), "query.sort", "UNKNOWN_FIELD")
    _one_of(sort[1], ("asc", "desc"), "query.sort")
    if "by" in raw:
        _one_of(raw["by"], fields, "query.by", "UNKNOWN_FIELD")
    limit, count = raw.get("limit", 25), raw.get("count", False)
    if type(limit) is not int or not 1 <= limit <= c.MAX_ROWS:
        _bad("query.limit", (f"1 to {c.MAX_ROWS}",))
    _one_of(count, (True, False), "query.count", kind=bool)
    return {**node, "sort": sort, "limit": limit, "count": count, "by": raw.get("by"), "analyze": analyze}


def _ends(raw):
    _keys(raw, "query", ("analyze", "from", "to"), ())
    if not all(isinstance(raw[end], str) and raw[end].strip() for end in ("from", "to")) or raw["from"].strip() == raw["to"].strip():
        _bad("query", ("from and to: the ids of two records",))
    return {"analyze": "path", "from": raw["from"].strip(), "to": raw["to"].strip()}


# ---- the answer


def _holds(record, condition):
    """True, False, or None: the graph does not know."""
    field, op, wanted = condition
    if op in ("exists", "missing"):
        return (field in record) == (op == "exists")
    if field not in record:
        return None  # also for "not": what is not known is no proof of the opposite
    held = [_fold(v) for v in _list(record[field])]
    if op == "contains":
        return any(wanted[0] in v for v in held)
    if op in ("before", "after"):
        return held[0][:10] == wanted[0] or (held[0] < wanted[0]) == (op == "before")
    return any(v in wanted for v in held) != (op == "not")


def _match(graph, node, notes):
    """-> the ids that meet every condition of the node; kept on it for the rows"""
    steps = [(step, _match(graph, step["to"], notes)) for step in node["links"]]
    found, gaps = set(), Counter()
    for record in graph.kinds[node["kind"]]:
        state, unknown = True, []
        for condition in node["where"]:
            holds = _holds(record, condition)
            state = state and holds is not False
            if holds is None:
                unknown.append(condition[0])
        for step, targets in steps if state else ():
            near = graph.around(step, record["id"])
            hit = any(other in targets for other, _ in near)
            state = state and (hit != step["none"] or not (near or step["none"]))
            if not near and not step["none"]:
                unknown.append(f"{step['link']} link ({step['dir']}, {step['to']['kind']})")
        if state and not unknown:
            found.add(record["id"])
        elif state:
            gaps.update(set(unknown))
    notes += [f"{n} other {node['kind']} records have no {what}, so they could not be judged" for what, n in gaps.items()]
    if any(step["none"] for step in node["links"]):
        notes.append("none: no such link is recorded; that is not proof that there is none")
    node["ids"] = found
    return found


def _gaps(graph, node, ids, today, notes):
    """Say what is not known about the records of the answer, the linked ones included."""
    kind, total = node["kind"], len(ids)
    lacking = Counter(field for i in ids for field in _fields(kind) if field not in graph.records[i])
    notes += [f"{lacking[f]} of {total} {kind} records have no {f}" for f in _fields(kind) if lacking[f]]
    alone = sum(not any((name, "out", i) in graph.near for name in ("WORKS_AT", "CO_FOUNDER_OF")) for i in ids)
    if kind == "Person" and alone:
        notes.append(f"no company for {alone} of {total} people")
    for step in (step for step in node["links"] if not step["none"]):
        used = [(o, link) for i in ids for o, link in graph.around(step, i) if o in step["to"]["ids"]]
        ended = sum(link.get("true_until", today) < today for _, link in used)
        notes += [f"{ended} of {len(used)} {step['link']} links have ended"] * bool(ended)
        _gaps(graph, step["to"], {o for o, _ in used}, today, notes)


def _rank(link, today):
    return link.get("true_until", today) >= today, link.get("basis") == "confirmed"


def _via(name, way, link):
    known = {"basis": "inferred", "source": "unknown", "seen_on": "unknown", **link}
    return {"link": name, "dir": way, **{k: known[k] for k in ("basis", "source", "seen_on")}}


def _row(graph, node, rid, today, room):
    """The record and its links; `room` is [linked records that still fit, links left out]."""
    record = graph.records[rid]
    steps = [step for step in node["links"] if not step["none"]]
    row = {**record, "via": []} if steps else dict(record)
    for step in steps:
        best = {}  # several sources may give one link: show a current, confirmed and recent one
        for other, link in sorted(graph.around(step, rid), key=lambda pair: pair[1].get("seen_on", "")):
            rank = _rank(link, today)
            if other in step["to"]["ids"] and (other not in best or rank >= best[other][0]):
                best[other] = (rank, link)
        for other in sorted(best, key=lambda o: _order(graph.records[o])):
            room[room[0] < 1] += 1 if room[0] < 1 else -1
            if room[1]:
                continue
            via = _via(step["link"], step["dir"], best[other][1])
            row["via"].append({**via, "record": _row(graph, step["to"], other, today, room)})
    return row


def _brief(record):  # of a record that was found and is not shown
    return {k: record[k] for k in ("id", "name", "source_version") if k in record}


def _order(record):  # by date when it has one, then by name
    return next((record[f] for f in DATES[:3] if f in record), "~"), _fold(record.get("name", "~")), record["id"]


# ---- the shape of the graph: hubs, bridges, path, alone


class _Net:
    """Every link of the caller's graph, both ways, once per type and pair: near[id][other id] = {(type, dir): its best link}.
    A company the graph holds under two names is one record here, or it would never join anything alone."""

    def __init__(self, graph, today, tick):
        self.records, self.today, self.tick, self.near, self.same = graph.records, today, tick, {}, {}
        for target, other, sure in sorted(graph.twins, key=lambda twin: not twin[2]):
            (target, _), (other, _) = self.one(target), self.one(other)
            if target != other:
                self.same[other] = (target, sure)
        rank = lambda link: (*_rank(link, today), link.get("seen_on", ""))
        for (name, src, dst, *_), link in graph.links.items():
            tick()
            (src, sure), (dst, certain) = self.one(src), self.one(dst)
            link = link if sure and certain else {**link, "basis": "inferred"}
            for here, there, way in ((src, dst, "out"), (dst, src, "in")) if src != dst else ():
                held = self.near.setdefault(here, {}).setdefault(there, {})
                if (name, way) not in held or rank(link) > rank(held[name, way]):
                    held[name, way] = link

    def one(self, rid):
        """-> (the id that stands for the record, whether that is sure)"""
        sure = True
        while rid in self.same:
            rid, certain = self.same[rid]
            sure = sure and certain
        return rid, sure

    def best(self, here, others):
        """-> (id, type, dir, link) of the surest link from here to one of the others"""
        ways = [(o, *way, link) for o in others for way, link in self.near[here][o].items()]
        return max(ways, key=lambda w: (*_rank(w[3], self.today), w[3].get("seen_on", ""), w[:3]))

    def cuts(self):
        """-> {id: [(first, size)]}: the groups that fall apart without the record. A group is the records numbered from
        `first` on in self.number; first None is all that is left. One walk over the graph (Tarjan's cut points)."""
        self.number, low, size, found = {}, {}, {}, {}
        for root in self.near:
            if root in self.number:
                continue
            begin, inside = len(self.number), {}
            self.number[root], low[root], size[root] = begin, begin, 1
            stack = [(root, None, iter(self.near[root]))]
            while stack:
                self.tick()
                here, above, others = stack[-1]
                for other in others:
                    if other not in self.number:
                        self.number[other] = low[other] = len(self.number)
                        size[other] = 1
                        stack.append((other, here, iter(self.near[other])))
                        break
                    if other != above:
                        low[here] = min(low[here], self.number[other])
                else:
                    stack.pop()
                    if above is not None:
                        low[above], size[above] = min(low[above], low[here]), size[above] + size[here]
                        if low[here] >= self.number[above]:
                            inside.setdefault(above, []).append((self.number[here], size[here]))
            for rid, groups in inside.items():
                rest = len(self.number) - begin - 1 - sum(n for _, n in groups)
                found[rid] = groups + [(None, rest)] * (rest > 0)
        return found

    def chain(self, start, end):
        """-> ([ids of a shortest chain], how many are as short). Of these the one with the fewest inferred or ended links."""
        ways, held, layer = {start: 1}, {start: (0, None)}, [start]
        for _ in range(c.MAX_DEPTH):
            new = {}
            for here in layer:
                for other in self.near.get(here, ()):
                    self.tick()
                    if other not in held:
                        cost = held[here][0] + (not all(_rank(self.best(here, [other])[3], self.today)))
                        new[other] = min(new.get(other, (cost, here)), (cost, here))
                        ways[other] = ways.get(other, 0) + ways[here]
            held.update(new)
            if end in new:
                ids = [end]
                while ids[0] != start:
                    ids.insert(0, held[ids[0]][1])
                return ids, ways[end]
            layer = list(new)
        return [], 0


def _path(net, ask, notes):
    lost = [end for end in ("from", "to") if ask[end] not in net.records]
    if lost:
        notes.append(f"no record has the id given as {' and '.join(lost)}: take ids from another brain_find answer")
        return []
    (start, sure), (end, certain) = net.one(ask["from"]), net.one(ask["to"])
    likely = [name for name, known in (("from", sure), ("to", certain)) if not known]
    notes += [f"the company given as {name} is only likely the same as the one shown" for name in likely]
    ids, ways = net.chain(start, end) if start != end else ([start], 1)
    if start == end:
        notes.append(f"both ids are {'likely ' * bool(likely)}the same company under two names")
    elif not ids:
        notes.append(f"no chain of at most {c.MAX_DEPTH} links is recorded; that is not proof that there is none")
        if net.records[start]["ws"] != net.records[end]["ws"]:
            notes.append("the two records are in different workspaces, and no link joins two workspaces")
        return []
    links = [net.best(here, [there])[1:] for here, there in zip(ids, ids[1:])]
    for name in likely if links else ():
        at = 0 if name == "from" else -1
        links[at] = (*links[at][:2], {**links[at][2], "basis": "inferred"})
    row = dict(net.records[ids[-1]])
    for rid, (name, way, link) in zip(ids[-2::-1], links[::-1]):
        row = {**net.records[rid], "via": [{**_via(name, way, link), "record": row}]}
    for word, at in (("ended", 0), ("only inferred", 1)):
        count = sum(not _rank(link, net.today)[at] for *_, link in links)
        notes += [f"{count} of the {len(links)} links of this chain are {word}"] * bool(count)
    notes += [f"{ways - 1} other chains are as short"] * (ways > 1)
    notes.append("a chain shows what is recorded, not that two people know each other: they may only share a company, meeting or industry")
    return [row]


def _bridges(net, wanted, notes):
    rows, single = [], 0
    for rid, cut in net.cuts().items():
        groups = sorted((g for g in cut if g[1] > 1), key=lambda g: -g[1])
        if rid not in wanted:
            continue
        if len(groups) < 2:
            single += 1
            continue
        part = lambda other: next((f for f, n in cut if f is not None and f <= net.number[other] < f + n), None)
        entry = {}
        for other in net.near[rid]:
            net.tick()
            entry.setdefault(part(other), []).append(other)
        shown = []
        for first, size in groups[:GROUPS]:
            other, name, way, link = net.best(rid, entry[first])
            shown.append({"records": size, **_via(name, way, link), "record": dict(net.records[other])})
        rows.append({**wanted[rid], "cut_off": sum(n for _, n in groups[1:]), "group_count": len(groups), "groups": shown})
    notes += [f"{single} others only hold single records that have no other link; those are not counted as bridges"] * bool(single)
    notes.append("a bridge is one by recorded links only: a link that was never recorded may join its groups in another way")
    return sorted(rows, key=lambda r: (-r["cut_off"], -r["group_count"], _order(r)))


def _analyze(graph, ask, today, notes, tick):
    net = _Net(graph, today, tick)
    if ask["analyze"] == "path":
        return _path(net, ask, notes)
    wanted = {}  # the record that stands for a company of two names, if it meets the conditions too
    for rid in sorted(_match(graph, ask, notes)):
        one = net.one(rid)[0]
        if one not in wanted or rid == one:
            wanted[one] = graph.records[rid]
    if ask["analyze"] == "bridges":
        return _bridges(net, wanted, notes)
    if ask["analyze"] == "alone":
        rows = [r for rid, r in wanted.items() if rid not in net.near]
        notes.append(f"{len(rows)} of {len(wanted)} {ask['kind']} records that were asked for have no link")
        notes.append("no link means that none is recorded, not that there is none or that the record is unimportant")
        return sorted(rows, key=_order)
    rows, ended = [], 0
    for rid in wanted.keys() & net.near.keys():
        tick()
        links = [(name, link) for ways in net.near[rid].values() for (name, _), link in ways.items()]
        ended += sum(not _rank(link, today)[0] for _, link in links)
        guess = Counter(name for name, link in links if link.get("basis") != "confirmed")
        rows.append({**wanted[rid], "links": len(links), "by_link": dict(Counter(n for n, _ in links).most_common()), "inferred": dict(guess)})
    notes += [f"{len(wanted) - len(rows)} of {len(wanted)} {ask['kind']} records have no link and are not listed"] * (len(rows) < len(wanted))
    notes += [f"{ended} of the links counted have ended"] * bool(ended)
    notes.append("a number counts the links that are recorded: few links can mean not recorded, not unimportant")
    return sorted(rows, key=lambda r: (-r["links"], _order(r)))


def _clock():
    ends = time.monotonic() + SECONDS

    def tick():
        if time.monotonic() > ends:
            raise c.Refused("TIMEOUT")

    return tick


def brain_find(host, caller, query):
    scope = _scope(host, caller)
    today = host.today()
    ask = _parse(query, today)
    graph, notes = _graph(host, caller, scope), []
    if ask["analyze"]:
        tick = _clock()  # the seconds are for the analysis, not for the read before it
        rows = _analyze(graph, ask, today, notes, tick)
        answer = {"status": "ok" if rows else "empty", "total": len(rows), "rows": rows[: ask.get("limit")]}
        answer["beyond"] = [_brief(r) for r in rows[len(answer["rows"]) :]]
        answer = _finish(host, caller, scope, graph, today, notes, answer)
        tick()
        return answer
    ids = _match(graph, ask, notes)
    _gaps(graph, ask, ids, today, notes)
    field, way = ask["sort"]
    found = sorted((graph.records[i] for i in ids), key=_order)
    if field == "links":  # by how many different records the first link leads to
        step = next(s for s in ask["links"] if not s["none"])
        found = [{**r, "links": len({o for o, _ in graph.around(step, r["id"])} & step["to"]["ids"])} for r in found]
    ways = {r["id"]: r["links"] for r in found if "links" in r}
    known = sorted((r for r in found if field in r), key=lambda r: r[field] if field == "links" else _fold(r[field]), reverse=way == "desc")
    found = known + [r for r in found if field not in r]  # without the field: last, both ways
    answer = {"status": "ok" if found else "empty", "total": len(found), "rows": []}
    if found and not ask["count"]:
        shown = found[: ask["limit"]]
        answer["beyond"] = [_brief(r) for r in found[len(shown) :]]
        rooms = [[max(5, SHOWN // len(shown)), 0] for _ in shown]
        answer["rows"] = [_row(graph, ask, r["id"], today, room) for r, room in zip(shown, rooms)]
        for row in (r for r in answer["rows"] if r["id"] in ways):
            row["links"] = ways[row["id"]]
        if any(cut for _, cut in rooms):
            notes.append(f"{sum(cut for _, cut in rooms)} links are left out for length: ask for fewer records")
    if ask["by"]:
        label = {}  # one spelling for values that differ in case only
        groups = Counter(label.setdefault(_fold(v), v) for r in found for v in _list(r.get(ask["by"], [])))
        answer["groups"] = dict(groups.most_common(c.MAX_ROWS))
        if len(groups) > c.MAX_ROWS:
            notes.append(f"only the {c.MAX_ROWS} largest of {len(groups)} groups are shown")
    return _finish(host, caller, scope, graph, today, notes, answer, ids)


def _sources(graph, value):
    """The sources of every row that an answer shows."""
    if isinstance(value, dict):
        ident = value.get("id")
        if isinstance(ident, str) and ident in graph.records:
            yield graph.records[ident].get("source")
        if isinstance(value.get("source"), str):
            yield value["source"]
    for inner in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from _sources(graph, inner)


def _finish(host, caller, scope, graph, today, notes, answer, ids=()):
    """`ids`: the records that were found, shown or only counted."""
    notes += graph.say({*_sources(graph, answer), *(graph.records[i].get("source") for i in ids)})
    notes += ["a part of the graph is not loaded yet"] * graph.missing
    answer |= {"not_recorded": list(dict.fromkeys(notes)), "as_of": graph.as_of(today)}
    _scope(host, caller, scope)
    return answer


# Made-up names. The test runs all three.
EXAMPLES = {
    "Who do I know at tier 1 companies in fintech, and how": '{"kind": "Person", "links": [{"link": "WORKS_AT", "dir": '
    '"out", "to": {"kind": "Company", "where": [["search_tier", "is", "Tier 1"]], "links": [{"link": "IN_INDUSTRY", '
    '"dir": "out", "to": {"kind": "Industry", "where": [["name", "contains", "fintech"]]}}]}}]}',
    "Tasks of the goal Learn to Sail due in the next 30 days, first due first": '{"kind": "Task", "where": [["due", '
    '"after", "today"], ["due", "before", "today+30"]], "links": [{"link": "PART_OF", "dir": "out", "to": {"kind": '
    '"Goal", "where": [["name", "is", "Learn to Sail"]]}}], "sort": ["due", "asc"]}',
    "Companies where I know the most people": '{"kind": "Company", "links": [{"link": "WORKS_AT", "dir": "in", "to": '
    '{"kind": "Person"}}], "sort": ["links", "desc"], "limit": 10}',
    "How many skills have no experience that shows them, by claimed": '{"kind": "Skill", "links": [{"link": '
    '"DEMONSTRATES", "dir": "in", "none": true, "to": {"kind": "Experience"}}], "count": true, "by": "claimed"}',
}
FORM = {
    "node": '{"kind", "where": [[field, op, value]], "links": [LINK]}; at the top also "sort": [field, "asc" or "desc"] ("links" as the field: by how many records the first link leads to), '
    f'"limit": 1 to {c.MAX_ROWS} (25), "count": true for numbers only, "by": field to count per value',
    "link": '{"link", "dir": "out" or "in", "to": a node, "none": true when there must be no such link}; '
    f"up to {c.MAX_DEPTH} links deep",
    "analyze": 'The shape of the graph. {"kind", "analyze": "hubs"}: the most linked records, with a count per link type. "bridges": '
    'the records that join groups of two or more which nothing else joins. "alone": the records with no link at all. These three take '
    f'where, links and limit, not sort, count or by. {{"analyze": "path", "from": id, "to": id}}: the shortest chain of at most {c.MAX_DEPTH} '
    "links between two records. A company held under two names counts as one.",
    "ops": "is, not (a text or a list of texts), contains (part of the text), has (a list field holds it), before, after "
    "(that day included; today, today+30), exists, missing",
    "every_kind_has": list(COMMON),
    "good_to_know": "All conditions must hold. The same person or company may be one record in each workspace. An inferred "
    "link is a likely one: say so. A person's job_title and connected_on (the day they connected with Jim on LinkedIn) are from "
    "his LinkedIn export, as of source_version; how they met is not recorded. Read not_recorded before you say that nothing is there.",
}


def _kind(records, kind):
    fields = {}
    for field in _fields(kind):
        held = [r[field] for r in records if field in r]
        fields[field] = {"recorded": len(held)}
        if field in VALUED:
            fields[field]["values"] = [v for v, _ in Counter(v for h in held for v in _list(h)).most_common(12)]
    return {"count": dict(Counter(r["ws"] for r in records)), "fields": fields}


def brain_map(host, caller):
    scope = _scope(host, caller)
    today = host.today()
    graph = _graph(host, caller, scope)
    fresh = {"as_of": graph.as_of(today), "newest_by_source": graph.fresh(today), "part_not_loaded": graph.missing, "stale": graph.say(graph.stale)}
    if graph.never:
        fresh["not_recorded_by_refresh"] = states.named(graph.never)
    answer = {
        "status": "ok",
        "read_first": c.ADVISE + ' Before you rank, choose or advise, open brain_read "saturn" (his judgment rules) and '
        '"goals" (his vision and this quarter). "memory:<what>" holds his corrections, "recent" what changed in the last 7 days. '
        "Before answering, check each part of his question against what was read, answer each with the available evidence, "
        "and name each part the sources do not answer; give the whole list for which, who or what, and include his role, "
        "the rule and its exceptions, the state and date when the source has them. When a link's basis is inferred, say "
        "so and never state it as a fact. INVITED_TO is a calendar invite whose answer is not known: never say the person was "
        "there. A promise can also be an open ticket that someone is waiting on. An open task "
        "is progress on a goal only when it serves the goal's stated focus. For proof, say what he himself did and name "
        "the source that shows it. If the same record has conflicting source values, show both values with source and date. "
        'Each answer has a "check": name in your answer what it lists.',
        "workspaces": sorted(scope),
        "kinds": {kind: _kind(records, kind) for kind, records in graph.kinds.items()},
        "links": {
            name: {"joins": text, "count": sum(key[0] == name for key in graph.links)} for name, text in c.LINKS.items()
        },
        "freshness": fresh,
        "how_to_ask": {**FORM, "examples": EXAMPLES},
        "refs": dict(c.REFS),
    }
    _scope(host, caller, scope)
    return answer
