"""brain_search and brain_read: passages by meaning, given as whole sections, and their originals; index(host) fills V8's
own text index (text.sqlite in host.state_dir(), one passage per section) from the source list. V7's Notion section file
(host.sections(), read-only) has node (id, kind, parent "<kind>:<id>", out, edited), page (id, edited, final), passage (id,
page, vector: a byte per number, 128 is zero) and fts5 words (title, heading, text; rowid = passage id): a section is every
passage of a page under one heading."""

import datetime
import hashlib
import json
import math
import os
import re
import sqlite3
from contextlib import closing

from brain.contract import SOURCES_MARK, SOURCES_TITLE, WORKSPACES, Refused

V7_WS = "Personal"  # V7's section file has no workspace column; it holds only pages V7 already gives Personal callers
SHOWN, READ, LIMIT, MOST = 2500, 12000, 8, 20  # characters of a passage and of a read part; passages given, at most
KEEP, EMBED, DEPTH, SHORT, DAYS = 30000, 2000, 3, 192, 92
# A passage that holds a secret, key or account number is never indexed, and is hidden when an original is read.
SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY|\b(?:sk|rk)-[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bAKIA[0-9A-Z]{16}\b"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}|(?i:\b(?:api[ _-]?key|secret|password|passwd|token)\b\s*[:=]\s*\S{6,})"
    r"|(?i:\b(?:account|acct|routing|iban)\s*(?:number|no\.?|#)?\s*[:#]?\s*\d[\d -]{5,})"
    r"|\b\d{4}(?:[ -]\d{4}){2,4}\b|\b\d{9,19}\b"
)
_DAY = re.compile(r"^(?:\d{4}-\d{2}-\d{2}|today(?:[+-]\d{1,3})?)$")
_TICKET, _PROJECT = re.compile(r"^[A-Z][A-Z0-9]+-\d+$"), re.compile(r"^[A-Z][A-Z0-9]+$")
_V7 = {}  # (workspace, path, mtime) -> [(passage id, page, vector)] of the pages that are not out
_SCHEMA = """
CREATE TABLE IF NOT EXISTS listed (ref TEXT PRIMARY KEY, ws TEXT, use TEXT, what TEXT);
CREATE TABLE IF NOT EXISTS doc (ref TEXT PRIMARY KEY, src TEXT, ws TEXT, title TEXT, edited TEXT, kids TEXT);
CREATE TABLE IF NOT EXISTS passage (id INTEGER PRIMARY KEY, ref TEXT, ws TEXT, title TEXT, heading TEXT, text TEXT,
  edited TEXT, vector BLOB);
CREATE INDEX IF NOT EXISTS passage_ref ON passage (ref);
"""


def _now():
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


def _small(vector):
    most = max(map(abs, vector)) or 1.0
    return bytes(round(x * 127 / most) + 128 for x in vector)


def _cos(query, stored):
    v = [b - 128 for b in stored[: len(query)]]
    size = math.sqrt(sum(x * x for x in v)) * math.sqrt(sum(q * q for q in query[: len(v)]))
    return max(0.0, sum(q * x for q, x in zip(query, v)) / size) if size else 0.0


def _norm(ref):
    kind, _, ident = ref.strip().partition(":")
    return f"{kind}:{ident.replace('-', '')}" if kind in ("notion", "notiondb", "drive") else f"{kind}:{ident.strip()}"


def _rich(body):
    return "".join(x.get("plain_text", "") for x in (body or {}).get("rich_text", []))


def _title(page):
    titles = [v["title"] for v in page.get("properties", {}).values() if v.get("type") == "title"]
    return _rich({"rich_text": titles[0]}) if titles else ""


def _adf(node):
    """Jira's document format as plain text."""
    if not isinstance(node, dict):
        return node if isinstance(node, str) else ""
    if node.get("type") == "text":
        return node.get("text", "")
    inline = node.get("type") in ("paragraph", "heading", "listItem")
    return ("" if inline else "\n").join(_adf(c) for c in node.get("content", []))


def _passage(ref, source, ws, title, heading, text, edited, score):
    return {"ref": ref, "source": source, "ws": ws, "title": title, "heading": heading, "text": text[:SHOWN],
            "more": len(text) > SHOWN, "edited": edited, "score": round(score, 3)}  # fmt: skip


def _own(host):
    db = sqlite3.connect(os.path.join(host.state_dir(), "text.sqlite"), timeout=5)
    db.executescript(_SCHEMA)
    return closing(db)


def _allowed(host, caller, workspace=None):
    held = host.scope(caller)  # Refused when the caller holds none
    if workspace and workspace not in held:
        raise Refused("NOT_ALLOWED")
    return frozenset({workspace}) if workspace else held


# ---------------------------------------------------------------------------------------------- Notion reading
def _pages(host, path, body=None):
    """Every result of a Notion listing (GET with a cursor) or query (POST)."""
    cursor = None
    while True:
        more = f"&start_cursor={cursor}" if cursor and body is None else ""
        got = host.notion(path + more, None if body is None else {**body, **({"start_cursor": cursor} if cursor else {})})
        yield from got.get("results", [])
        if not got.get("has_more"):
            return
        cursor = got.get("next_cursor")


def _blocks(host, ident):
    return _pages(host, f"/v1/blocks/{ident}/children?page_size=100")


def _lines(host, ident, depth=0):
    """("head" | "line", text) or ("kid", (page id, title)) for each block of a page, nested ones and tables included."""
    for b in _blocks(host, ident):
        kind = b.get("type", "")
        if kind == "child_page":
            yield "kid", (b["id"].replace("-", ""), b["child_page"].get("title", ""))
        elif kind == "table":
            for row in _blocks(host, b["id"]):
                yield "line", " | ".join(_rich({"rich_text": c}) for c in row.get("table_row", {}).get("cells", []))
        else:
            if _rich(b.get(kind)):
                yield ("head" if kind.startswith("heading_") else "line"), _rich(b.get(kind))
            if b.get("has_children") and depth < 2 and kind != "child_database":
                yield from _lines(host, b["id"], depth + 1)


def _cut(items):
    """Lines in order -> ([(heading, the whole section)], [(child page id, title)])."""
    sections, kids, heading, body = [], [], "", []
    for kind, text in items:
        if kind == "kid":
            kids.append(text)
        elif kind == "head":
            sections.append((heading, "\n".join(body)))
            heading, body = text, []
        else:
            body.append(text)
    sections.append((heading, "\n".join(body)))
    return [(h, t) for h, t in sections if t.strip()], kids


def _file_text(text):  # a file is cut by its markdown headings
    return _cut(("head", x.lstrip("#").strip()) if x.startswith("#") else ("line", x) for x in (text or "").splitlines())[0]


# ---------------------------------------------------------------------------------------------- the index
def _source_list(host):
    """The rows of the one source list, found by its title and proven by its mark."""
    hits = host.notion("/v1/search", {"query": SOURCES_TITLE, "filter": {"property": "object", "value": "page"}})
    mark = lambda p: hashlib.sha256(p["id"].replace("-", "").encode()).hexdigest()[:16]
    page = next((p for p in hits.get("results", []) if _title(p) == SOURCES_TITLE and mark(p) == SOURCES_MARK), None)
    for b in _blocks(host, page["id"]) if page else ():
        if b.get("type") == "table":
            rows = [[_rich({"rich_text": c}).strip() for c in r["table_row"]["cells"]] for r in _blocks(host, b["id"])]
            cells = [dict(zip([h.casefold() for h in rows[0]], r)) for r in rows[1:]] if rows else []
            break
        if b.get("type") == "child_database":
            value = lambda v: _rich({"rich_text": v[v["type"]]}) if v["type"] in ("title", "rich_text") else (v.get("select") or {}).get("name", "")
            sources = host.notion(f"/v1/databases/{b['id']}").get("data_sources", [])
            query = (p for s in sources for p in _pages(host, f"/v1/data_sources/{s['id']}/query", {"page_size": 100}))
            cells = [{k.casefold(): value(v) for k, v in p["properties"].items()} for p in query]
            break
    else:
        raise Refused("SOURCE_UNAVAILABLE")
    spaces = {w.casefold(): w for w in WORKSPACES}
    return [
        {"ref": _norm(c.get("ref", "")), "what": c.get("what", ""), "use": c.get("use", "").strip().casefold(),
         "ws": spaces.get(c.get("workspace", "").strip().casefold(), "")}
        for c in cells if c.get("ref", "").strip()
    ]  # fmt: skip


def _fresh(db, ref, edited, row):
    old = db.execute("SELECT edited, ws, src, kids FROM doc WHERE ref = ?", (ref,)).fetchone()
    return old if old and old[:3] == (edited, row["ws"], row["ref"]) else None


def _put(host, db, row, ref, title, edited, sections, kids=()):
    """Embeds a document's sections, then replaces what was held of it in one step."""
    rows = [
        (ref, row["ws"], title, heading, text[:KEEP], edited, _small(host.embed(f"{title}\n{heading}\n{text[:EMBED]}", False)))
        for heading, text in sections
        if text.strip() and not SECRET.search(f"{title}\n{heading}\n{text}")
    ]
    with db:
        db.execute("DELETE FROM passage WHERE ref = ?", (ref,))
        db.executemany("INSERT INTO passage (ref, ws, title, heading, text, edited, vector) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        db.execute("INSERT OR REPLACE INTO doc VALUES (?, ?, ?, ?, ?, ?)", (ref, row["ref"], row["ws"], title, edited, json.dumps(kids)))


def _tree(host, db, row, ident, out, depth, meta=None):
    """A Notion page and the pages below it; only what changed is read again. -> the refs held."""
    ref = f"notion:{ident.replace('-', '')}"
    if ref in out:
        return set()
    meta = meta or host.notion(f"/v1/pages/{ident}")
    if meta.get("in_trash") or meta.get("archived"):
        return set()
    old = _fresh(db, ref, meta.get("last_edited_time", ""), row)
    if old:
        kids = json.loads(old[3])
    else:
        sections, kids = _cut(_lines(host, ident))
        _put(host, db, row, ref, _title(meta), meta.get("last_edited_time", ""), sections, kids)
    return {ref}.union(*(_tree(host, db, row, kid, out, depth + 1) for kid, _ in (kids if depth < DEPTH else ())))


def _source(host, db, row, out):
    kind, _, ident = row["ref"].partition(":")
    if kind == "notion":
        return _tree(host, db, row, ident, out, 0)
    if kind == "notiondb":
        rows = _pages(host, f"/v1/data_sources/{ident}/query", {"page_size": 100})
        return set().union(*(_tree(host, db, row, p["id"], out, DEPTH, p) for p in rows))
    if kind == "drive":
        got, ref = host.drive(ident), row["ref"]
        if not _fresh(db, ref, got.get("edited", ""), row):
            _put(host, db, row, ref, got.get("title", ""), got.get("edited", ""), _file_text(got.get("text", "")))
        return {ref}
    project = ident.removeprefix("project").strip()
    if kind != "jira" or not _PROJECT.match(project):
        raise Refused("UNKNOWN_REF")
    params = {"jql": f"project = {project} ORDER BY updated DESC", "maxResults": 100, "fields": "summary,description,updated"}
    held = set()
    for issue in host.jira("/rest/api/3/search/jql", params).get("issues", []):
        ref, f = f"jira:{issue['key']}", issue.get("fields", {})
        if not _fresh(db, ref, f.get("updated", ""), row):
            title = f"{issue['key']} {f.get('summary', '')}"
            _put(host, db, row, ref, title, f.get("updated", ""), [("", _adf(f.get("description")) or title)])
        held.add(ref)
    return held


def index(host):
    """Indexes every source list row whose Use is load or text. An out row is never read; what was held of a row that
    turned out, or left the list, is deleted. -> {"status", "documents", "removed", "could_not_read", "as_of"}"""
    rows, failed, held = _source_list(host), [], set()
    with _own(host) as db:
        with db:
            db.execute("DELETE FROM listed")
            db.executemany("INSERT OR REPLACE INTO listed VALUES (?, ?, ?, ?)", [(r["ref"], r["ws"], r["use"], r["what"]) for r in rows])
        out = {r["ref"] for r in rows if r["use"] == "out"}
        for n, row in enumerate(rows, 1):
            if row["use"] not in ("load", "text") or not row["ws"] or row["ref"] in out:
                continue
            try:
                held |= _source(host, db, row, out)
            except Exception:  # noqa: BLE001 - a source that fails keeps what it held and is named, without any value of it
                failed.append(f"source list row {n}")
                held |= {r for (r,) in db.execute("SELECT ref FROM doc WHERE src = ?", (row["ref"],))}
        gone = [r for (r,) in db.execute("SELECT ref FROM doc") if r not in held or r in out]
        with db:
            db.executemany("DELETE FROM passage WHERE ref = ?", [(r,) for r in gone])
            db.executemany("DELETE FROM doc WHERE ref = ?", [(r,) for r in gone])
    return {"status": "partial" if failed else "ok", "documents": len(held - set(gone)), "removed": len(gone),
            "could_not_read": failed, "as_of": _now()}  # fmt: skip


# ---------------------------------------------------------------------------------------------- brain_search
def _v7(host, query, n):
    path = host.sections()
    with closing(sqlite3.connect(f"file:{host.sections()}?mode=ro", uri=True, timeout=5)) as db:
        key = (V7_WS, path, os.path.getmtime(path))
        if key not in _V7:
            nodes = {i: (p or "", o) for i, p, o in db.execute("SELECT id, parent, out FROM node")}

            def out(ident, depth=0):
                parent, flag = nodes.get(ident, ("", 0))
                return bool(flag) or (depth < 30 and bool(parent) and out(parent.partition(":")[2].replace("-", ""), depth + 1))

            _V7.clear()
            _V7[key] = [r for r in db.execute("SELECT id, page, vector FROM passage WHERE vector IS NOT NULL") if not out(r[1])]
        near = sorted(_V7[key], key=lambda r: -_cos(query[:SHORT], r[2][:SHORT]))[: n * 4]
        found, seen = [], set()
        for score, ident, page in sorted(((_cos(query, v), i, p) for i, p, v in near), reverse=True):
            title, heading = db.execute("SELECT title, heading FROM words WHERE rowid = ?", (ident,)).fetchone()
            if (page, heading) in seen or len(found) >= n:
                continue
            seen.add((page, heading))
            parts = db.execute(
                "SELECT w.text FROM passage p JOIN words w ON w.rowid = p.id WHERE p.page = ? AND w.heading = ? ORDER BY p.id",
                (page, heading),
            )
            edited = (db.execute("SELECT edited FROM page WHERE id = ?", (page,)).fetchone() or ("",))[0]
            text = "\n".join(t for (t,) in parts)
            found.append(_passage(f"notion:{page}", "notion", V7_WS, title, heading, text, edited, score))
    return found


def _v8(host, query, allowed, n):
    with _own(host) as db:
        rows = db.execute(
            f"SELECT ref, ws, title, heading, text, edited, vector FROM passage WHERE ws IN ({','.join('?' * len(allowed))}) "
            "AND ref NOT IN (SELECT ref FROM listed WHERE use = 'out')",
            sorted(allowed),
        ).fetchall()
    scored = sorted(((_cos(query, r[6]), r) for r in rows), key=lambda x: -x[0])[:n]
    return [_passage(r[0], r[0].partition(":")[0], r[1], r[2], r[3], r[4], r[5], s) for s, r in scored]


def _memory(host, caller, question, query, n):
    return [
        _passage(f"memory:{question}", "memory", V7_WS, m.get("source", ""), "", m["text"], m.get("day", ""),
                 _cos(query, _small(host.embed(m["text"], False))))
        for m in host.memory(caller, question)[: min(n, 5)]
    ]  # fmt: skip


def brain_search(host, caller, question, workspace=None, limit=None):
    allowed, n = _allowed(host, caller, workspace), max(1, min(int(limit or LIMIT), MOST))
    found, failed = [], []
    try:
        query = host.embed(question, True)
    except Exception:  # noqa: BLE001
        return {"status": "partial", "passages": [], "could_not_read": ["embedding"], "as_of": _now()}
    reads = (
        ("notion sections", lambda: _v7(host, query, n) if V7_WS in allowed else []),
        ("v8 index", lambda: _v8(host, query, allowed, n)),
        ("memory", lambda: _memory(host, caller, question, query, n) if V7_WS in allowed else []),
    )
    for name, read in reads:
        try:
            found += read()
        except Exception:  # noqa: BLE001
            failed.append(name)
    held = _allowed(host, caller, workspace)  # again before the answer leaves
    found = sorted((p for p in found if p["ws"] in held), key=lambda p: -p["score"])[:n]
    status = "partial" if failed else ("ok" if found else "empty")
    return {"status": status, "passages": found, "could_not_read": failed, "as_of": _now()}


# ---------------------------------------------------------------------------------------------- brain_read
def _day(text, today):
    if not _DAY.match(text):
        raise Refused("UNKNOWN_REF")
    base = datetime.date.fromisoformat(today if text.startswith("today") else text)
    return base + datetime.timedelta(days=int(text[5:] or 0) if text.startswith("today") else 0)


def _where(host, ref):
    """The workspace of a ref, from what is held, before anything of it is read."""
    kind, _, ident = ref.partition(":")
    with _own(host) as db:
        listed = {r: (ws, use) for r, ws, use in db.execute("SELECT ref, ws, use FROM listed")}
        doc = db.execute("SELECT ws FROM doc WHERE ref = ?", (ref,)).fetchone()
    project = listed.get(f"jira:project {ident.rpartition('-')[0]}", ("", "")) if kind == "jira" else ("", "")
    if "out" in (listed.get(ref, ("", ""))[1], project[1]):
        raise Refused("NOT_ALLOWED")
    if kind == "jira":
        if _TICKET.match(ident) and (project[0] or doc):
            return project[0] or doc[0]
        raise Refused("UNKNOWN_REF")
    if doc or listed.get(ref, ("",))[0]:  # held in the index, or named in the source list
        return doc[0] if doc else listed[ref][0]
    if kind == "notion":
        with closing(sqlite3.connect(f"file:{host.sections()}?mode=ro", uri=True, timeout=5)) as v7:
            node = v7.execute("SELECT out FROM node WHERE id = ?", (ident,)).fetchone()
        if node and node[0]:
            raise Refused("NOT_ALLOWED")
        if node:
            return V7_WS
    raise Refused("UNKNOWN_REF")


def _jira(host, key):
    fields = "summary,status,description,comment,parent,subtasks,duedate,updated"
    f = host.jira(f"/rest/api/3/issue/{key}", {"fields": fields}).get("fields", {})
    kids, dated, children = [s["key"] for s in f.get("subtasks", [])], {}, []
    if kids:
        params = {"jql": f"key in ({','.join(kids)})", "maxResults": 100, "fields": "summary,status,duedate"}
        dated = {i["key"]: i.get("fields", {}) for i in host.jira("/rest/api/3/search/jql", params).get("issues", [])}
    if p := f.get("parent"):
        children.append({"ref": f"jira:{p['key']}", "title": p.get("fields", {}).get("summary", ""), "status": "parent"})
    for k in sorted(kids, key=lambda k: (not dated.get(k, {}).get("duedate"), dated.get(k, {}).get("duedate") or "", k)):
        d = dated.get(k, {})
        status = (d.get("status") or {}).get("name", "")
        children.append({"ref": f"jira:{k}", "title": d.get("summary", ""), "status": status, "due": d.get("duedate") or ""})
    notes = [f"{c.get('created', '')[:10]}: {_adf(c.get('body'))}" for c in (f.get("comment") or {}).get("comments", [])]
    text = f"{key} {f.get('summary', '')}\nStatus: {(f.get('status') or {}).get('name', '')}\nDue: {f.get('duedate') or 'none'}\n\n"
    text += _adf(f.get("description")) + ("\n\nComments:\n" + "\n".join(notes) if notes else "")
    return {"source": "jira", "title": f.get("summary", ""), "edited": f.get("updated", ""), "text": text, "children": children}


def _calendar(host, ident, allowed):
    start, _, end = ident.partition("..")
    today = host.today()
    first, last = _day(start, today), _day(end or start, today)
    if last < first or (last - first).days > DAYS:
        raise Refused("BAD_QUERY")
    lines, spaces = [], set()
    for e in (e for e in host.calendar(first.isoformat(), last.isoformat()) if e.get("ws") in allowed):
        spaces.add(e["ws"])
        gap = (datetime.date.fromisoformat(e["start"][:10]) - datetime.date.fromisoformat(today)).days
        line = f"{e['start']} to {e.get('end', '')} ({'today' if gap == 0 else f'today{gap:+d}'}): {e.get('title', '')}"
        line += (f" at {e['where']}" if e.get("where") else "") + (f"; with {', '.join(e['people'])}" if e.get("people") else "")
        lines.append(line)
    text = "\n".join(lines) or f"No events from {first} to {last}."
    return {"source": "calendar", "title": f"{first} to {last}", "edited": today, "text": text, "spaces": spaces}


def _original(host, caller, kind, ident, allowed):
    if kind == "notion":
        meta = host.notion(f"/v1/pages/{ident}")
        sections, kids = _cut(_lines(host, ident))
        text = "\n\n".join(f"## {h}\n{t}" if h else t for h, t in sections)
        children = [{"ref": f"notion:{k}", "title": t} for k, t in kids]
        return {"source": "notion", "title": _title(meta), "edited": meta.get("last_edited_time", ""), "text": text, "children": children}
    if kind == "drive":
        got = host.drive(ident)
        return {"source": "drive", "title": got.get("title", ""), "edited": got.get("edited", ""), "text": got.get("text", "")}
    if kind == "jira":
        return _jira(host, ident)
    if kind == "calendar":
        return _calendar(host, ident, allowed)
    lines = [f"{m.get('day', '')} ({m.get('source', '')}): {m['text']}" for m in host.memory(caller, ident)]
    return {"source": "memory", "title": ident, "edited": host.today(), "text": "\n".join(lines) or "Nothing stored answers this."}


def brain_read(host, caller, ref, part=None):
    allowed, part, ref = _allowed(host, caller), max(1, int(part or 1)), _norm(ref)
    kind, _, ident = ref.partition(":")
    if kind in ("saturn", "goals"):  # the source list row whose What is that word names the page
        with _own(host) as db:
            row = db.execute("SELECT ref FROM listed WHERE lower(what) = ? AND use != 'out'", (kind,)).fetchone()
        if not row:
            raise Refused("UNKNOWN_REF")
        ref = row[0]
        kind, _, ident = ref.partition(":")
    if kind not in ("notion", "drive", "jira", "calendar", "memory"):
        raise Refused("UNKNOWN_REF")
    ws = None if kind == "calendar" else V7_WS if kind == "memory" else _where(host, ref)
    if ws is not None and ws not in allowed:
        raise Refused("NOT_ALLOWED")
    try:
        got = _original(host, caller, kind, ident, allowed)
    except Exception as e:  # noqa: BLE001
        raise e if isinstance(e, Refused) else Refused("SOURCE_UNAVAILABLE") from None
    spaces = got.pop("spaces", {ws} if ws else set())
    if not spaces <= _allowed(host, caller):  # again before the answer leaves
        raise Refused("NOT_ALLOWED")
    text = SECRET.sub("[hidden]", got.pop("text"))
    parts = max(1, math.ceil(len(text) / READ))
    if part > parts:
        raise Refused("BAD_QUERY")
    return {"status": "ok", "ref": ref, "ws": ws or "+".join(sorted(spaces)), **got,
            "text": text[(part - 1) * READ : part * READ], "part": part, "parts": parts}  # fmt: skip
