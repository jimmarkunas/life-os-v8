"""brain_search and brain_read: passages by meaning, shown with the text around them, and their originals; index(host) fills
V8's own text index (text.sqlite in host.state_dir(): every section in pieces of about 2,000 characters) from the source
list. V7's Notion section file (host.sections(), read-only, WAL) has node (id, kind, parent "<kind>:<id>", out, edited),
page (id, edited, final), passage (id, page, vector: a byte per number, 128 is zero) and fts5 words (title, heading, text;
rowid = passage id): a section there is every passage of a page under one heading.

Who owns a page: going up from it, the nearest page V8 holds or the source list names (as notion: or notiondb:) decides,
with its row's workspace, before V7's mark; an out row anywhere above, or below an out page by what V8 stored, hides it.
A meta row gives title and date only. A hidden ref and an unknown one get the same UNKNOWN_REF.
A page split into section subpages (its reconstruction/v1 block) is read as one text, each section checked like a direct
read; the block itself is never given or indexed.
Still cut: images, files, embeds and equations; the rows of a table inside a page (a table is its own source); blocks
nested deeper than NEST; a Jira table or media is flattened to its text."""

import datetime
import functools
import hashlib
import heapq
import itertools
import json
import math
import operator
import os
import re
import sqlite3
import struct
import threading
import time
import types
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager

from brain import graph, load, reading, sources, states
from brain.contract import FIELDS, OWNERS, WORKSPACES, Refused

V7_WS = "Personal"  # V7's section file has no workspace column; what V8 does not own there is what V7 gives Personal
SHOWN, READ, LIMIT, MOST = 2500, 12000, 8, 20  # characters shown of a passage and of a read part; passages given, at most
PIECE, DEPTH, NEST, SHORT, DAYS, PAGES = 2000, 3, 8, 192, 92, 100
SPLIT, NAV, SECTIONS, LEVELS = "reconstruction/v1", "Source navigation:", 64, 3  # a split page: its block, its pointer line
FILE_WHY = {"file_type", "too_large", "empty", "not_found", "google_unavailable", "scan_no_text", "unreadable"}
FAILED = 20  # rows that brain_map names, of those the last pass could not read
RECENT, PROVED = 7, 40  # days that brain_read "recent" covers; entries it reads live, newest first
# seconds after its start at which a search has its question's vector, and those of its memories, or goes on without; seconds of
# one model call; memory vectors held; passages read into one _Pile; passages held of each of the two indexes, about 1 KB each: 120 MB at most for both
TURN, END, CALL, VECTORS, PART, ROWS = 8.0, 11.0, 4.0, 1000, 5000, 60000
TOGETHER = 10  # memories that warm() asks for at once
READ_MEMORIES = 10  # the nearest memories that brain_read of a memory ref gives
QUESTION_BATCH = 0.05  # give simultaneous callers one short turn to join the same embedding request
QUESTIONS = 8  # in one call at most: on the server twelve took 2.7 of the client's 3 seconds, and twenty at once all lost their vectors
SEARCHES, WAIT = QUESTIONS, 60.0  # searches that run at once, as many as one model call holds; seconds one waits for its turn
QUEUE, WORKERS = 100, 2 * SEARCHES  # searches that may wait; threads at most in one source, also those a caller gave up on
LIMITS = {"tickets": 4.0, "pages": 4.0, "memory": 4.0, "graph": 6.0, "notion": 6.0, "index": 6.0}  # seconds one source may take from its own start, inside END; a source not named has END
POOL, RRF, BY_MEANING = 3, 60, 2  # sections each ranking, by meaning and by words, gives the fusion, as multiples of the answer; reciprocal rank fusion's constant; how many times a place by meaning counts against one by words
SETTLED = 120  # seconds after its last edit from which a page's edit time, which Notion gives by the minute, tells every later edit
# the questions that wait for the model; hash of a memory's text -> its vector
_MODEL, _BUSY, _ASKING, _VECTORS = threading.Condition(), [False], [], OrderedDict()
_SEARCHING = threading.BoundedSemaphore(SEARCHES)
_WAITING, _WORKERS, _COUNT = [0], {}, threading.Lock()
REUSE, CHECKS = 30.0, 10.0  # seconds a page's revision read serves other searches; seconds all such reads of one search may take
_REVISIONS = {}  # (state folder, page ref) -> (when its read began, [the revision], set when the read ended)
_MADE_BY = [""]  # the model that made _VECTORS, as the host names it
_KEPT, _KEEP, _PASS = {}, threading.Lock(), threading.Lock()  # name -> (the state of its file, what was made of it)
CHECKED = "A reviewed Career Evidence record exists for this employer. Open it, and take its facts over this passage."
# a list row's What that names a career document, unless it also names what never gets the mark ("CV review")
_CAREER = re.compile(r"\b(?:resume|cv|candidate experience|career (?:highlights|history|evidence))\b|^portfolio(?:,|$)", re.IGNORECASE)
_NEVER = re.compile(r"\b(?:goals?|reviews?|vision|tickets?|decisions?|rules?|plans?)\b", re.IGNORECASE)
_JOINED = re.compile(r"\s*[—–/,]\s*|\s+-\s+|\s+and\s+")
_GENERAL = graph._WIDE | {"the", "and", "inc", "ltd", "llc", "plc", "company", "client", "clients", "agency", "consulting",
            "services", "digital", "media", "marketing", "health", "healthcare", "research", "development", "design",
            "product", "sales", "data", "international", "europe", "usa", "various", "confidential", "freelance"}  # fmt: skip
# A secret, key or account number is replaced by [hidden] before a text is indexed or given.
_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)|\b(?:sk|rk)-[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bAKIA[0-9A-Z]{16}\b"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}|(?i:\b(?:api[ _-]?key|secret|password|passwd|token)\b\s*[:=]\s*\S{6,})"
)
_NUMBER = re.compile(
    r"(?i:\b(?:account|acct|routing|iban)\s*(?:number|no\.?|#)?\s*[:#]?\s*\d[\d -]{5,})"
    r"|\b\d{4}(?:[ -]\d{4}){2,4}\b|\b\d{9,19}\b"
)
_LINK = re.compile(r"(https?://\S+)")  # the digits of a web address are no account number
_DAY = re.compile(r"^(?:\d{4}-\d{2}-\d{2}|today(?:[+-]\d{1,3})?)$")
_TICKET, _PROJECT = re.compile(r"^[A-Z][A-Z0-9]+-\d+$"), re.compile(r"^[A-Z][A-Z0-9]+$")
_JFM_SOURCE = "jira:project JFM"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS listed (ref TEXT PRIMARY KEY, ws TEXT, use TEXT, what TEXT);
CREATE TABLE IF NOT EXISTS doc (ref TEXT PRIMARY KEY, src TEXT, ws TEXT, title TEXT, edited TEXT, kids TEXT, given TEXT);
CREATE TABLE IF NOT EXISTS passage (id INTEGER PRIMARY KEY, ref TEXT, ws TEXT, title TEXT, heading TEXT, text TEXT,
  edited TEXT, vector BLOB, section INTEGER, part INTEGER);
CREATE INDEX IF NOT EXISTS passage_ref ON passage (ref);
CREATE TABLE IF NOT EXISTS above (ref TEXT PRIMARY KEY, chain TEXT);
CREATE TABLE IF NOT EXISTS row (n INTEGER PRIMARY KEY, ref TEXT, ws TEXT, use TEXT, state TEXT, reason TEXT, at TEXT, good TEXT);
CREATE TABLE IF NOT EXISTS meant (key BLOB PRIMARY KEY, model TEXT, vector BLOB);
CREATE TABLE IF NOT EXISTS judged (ref TEXT PRIMARY KEY, edited TEXT, given TEXT, ws TEXT);
DROP TABLE IF EXISTS clear;
"""


def _hide(text):
    parts = _LINK.split(_KEY.sub("[hidden]", text))
    return "".join(x if n % 2 else _NUMBER.sub("[hidden]", x) for n, x in enumerate(parts))


def _clean(title, heading, text):
    """A section as it may be held. A label in the heading ("API key:") with its value below hides the whole text."""
    heading, text = _hide(heading), _hide(text)
    whole = f"{_hide(title)}\n{heading}\n{text}"
    return heading, text if _hide(whole) == whole else "[hidden]"


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _small(vector):
    most = max(map(abs, vector)) or 1.0
    return bytes(round(x * 127 / most) + 128 for x in vector)


def _ranker(query):
    """-> score(stored bytes): the cosine with the question, 0 to 1. The sums run in C (map), so 10,000 vectors are fast."""
    parts = {}

    def score(stored):
        n = min(len(query), len(stored))
        if n not in parts:
            q = query[:n]
            parts[n] = (q, sum(q), math.sqrt(sum(map(operator.mul, q, q))))
        q, total, size = parts[n]
        b = stored[:n]
        size *= math.sqrt(max(sum(map(operator.mul, b, b)) - 256 * sum(b) + 16384 * n, 0))
        return max(0.0, (sum(map(operator.mul, q, b)) - 128 * total) / size) if size else 0.0

    return score


class _Pile:
    """Rows (passage id, ...) whose vectors are compared with a question in one step. Of each vector only the first SHORT
    numbers are held. They lie by column, each column one long integer with 32 bits a row, so that 192 multiplications in C
    give the sum of every row at once."""

    def __init__(self, rows):  # each row with its vector last
        self.rows = [r[:-1] for r in rows]
        short = [r[-1][:SHORT].ljust(SHORT, b"\x80") for r in rows]  # 128 is zero
        flat, self.columns = b"".join(short), []
        for j in range(SHORT):
            slots = bytearray(4 * len(rows))
            slots[::4] = flat[j::SHORT]
            self.columns.append(int.from_bytes(slots, "little"))
        self.sums = [sum(b) for b in short]
        self.sizes = [math.sqrt(sum(map(operator.mul, b, b)) - 256 * t + 16384 * SHORT) or math.inf for b, t in zip(short, self.sums)]

    def nearest(self, query, keep):
        """-> (score, row) of the rows that `keep` lets through, nearest first by the first SHORT numbers."""
        short = [*query[:SHORT], *[0.0] * (SHORT - len(query))]
        most = max(map(abs, short)) or 1.0
        weights = [round(x * 32767 / most) + 32768 for x in short]  # a sum stays under 2 ** 32
        raw = sum(map(operator.mul, weights, self.columns)).to_bytes(4 * len(self.rows), "little")
        base = 128 * sum(weights) - 32768 * 128 * SHORT
        near = [(t[0] - 32768 * b - base) / size for t, b, size in zip(struct.iter_unpack("<I", raw), self.sums, self.sizes)]
        return ((near[i], self.rows[i]) for i in sorted(range(len(near)), key=near.__getitem__, reverse=True) if keep(self.rows[i]))


def _best(db, piles, query, n, keep):
    """The rows nearest the question that `keep` lets through, best first. The first numbers say most (the model is made
    so): they pick 4n, which are then compared whole."""
    score, near = _ranker(query), (x for pile in piles for x in itertools.islice(pile.nearest(query, keep), n * 4))
    near = heapq.nlargest(n * 4, near, key=lambda x: x[0])
    whole = ((r, db.execute("SELECT vector FROM passage WHERE id = ?", r[:1]).fetchone()) for _, r in near)
    return sorted(((score(v[0]), r) for r, v in whole if v and v[0]), key=lambda x: -x[0])


def _kept(name, stamp, make, keep=True):
    """What make() gave for this state of a file; the one before it goes first. Many callers at once: one makes it."""
    with _KEEP:
        if _KEPT.get(name, ("",))[0] != stamp:
            _KEPT.pop(name, None)
            made = make()
            if not keep:
                return made
            _KEPT[name] = (stamp, made)
        return _KEPT[name][1]


def _read(db, sql):
    rows = db.execute(sql)
    while part := rows.fetchmany(PART):
        yield _Pile(part)


def _piles(name, stamp, db, sql, keep=True):
    """The passages of one index as _Piles: held, or when they are more than ROWS read again part by part for each search,
    one search at a time. So what is in memory has a limit however large an index grows."""

    def make():
        held, left, rows = [], ROWS, db.execute(sql)
        while part := rows.fetchmany(min(PART, left + 1)):  # one row over the limit tells, before it is made into a _Pile
            left -= len(part)
            if left < 0:
                return None
            held.append(_Pile(part))
        return held

    def again():
        with _PASS:
            yield from _read(db, sql)

    held = _kept(name, stamp, make, keep)
    return again() if held is None else held


def _norm(ref):
    kind, _, ident = ref.strip().partition(":")
    return f"{kind}:{ident.replace('-', '')}" if kind in ("notion", "notiondb") else f"{kind}:{ident.strip()}"


def _rich(body):
    return reading.plain_text((body or {}).get("rich_text", []))


def _title(page):
    titles = [v["title"] for v in page.get("properties", {}).values() if v.get("type") == "title"]
    return _rich({"rich_text": titles[0]}) if titles else ""


def _props(page):
    """A table row's text, select, date and title values as 'Name: value' lines."""
    lines = []
    for name, p in page.get("properties", {}).items():
        kind, v = p.get("type"), p.get(p.get("type"))
        if kind in ("title", "rich_text"):
            value = _rich({"rich_text": v})
        elif kind in ("select", "status", "multi_select"):
            value = ", ".join(o.get("name", "") for o in (v if isinstance(v, list) else [v or {}]))
        elif kind == "date":
            value = " to ".join(x for x in ((v or {}).get("start"), (v or {}).get("end")) if x)
        else:
            continue
        lines += [f"{name}: {value}"] if value.strip() else []
    return lines


def _adf(node):
    """Jira's document format as plain text, line breaks, mentions, emoji and links included."""
    if not isinstance(node, dict):
        return node if isinstance(node, str) else ""
    kind, attrs = node.get("type"), node.get("attrs") or {}
    if kind == "text":
        return node.get("text", "")
    if kind == "hardBreak":
        return "\n"
    if kind == "date":
        ms = str(attrs.get("timestamp") or "")
        return datetime.datetime.fromtimestamp(int(ms) / 1000, datetime.timezone.utc).date().isoformat() if ms.isdigit() else ms
    if kind in ("mention", "emoji", "inlineCard"):
        return str(attrs.get("text") or attrs.get("shortName") or attrs.get("url") or "")
    inline = kind in ("paragraph", "heading")
    return ("" if inline else "\n").join(_adf(c) for c in node.get("content", []))


def _pieces(text):
    """A section in pieces of at most PIECE characters, cut at line ends where it can be; nothing is dropped."""
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > PIECE:
            out += [cur] if cur else []
            out, cur, line = [*out, line[:PIECE]], "", line[PIECE:]
        if cur and len(cur) + len(line) + 1 > PIECE:
            out, cur = [*out, cur], line
        else:
            cur = f"{cur}\n{line}" if cur else line
    return out + ([cur] if cur.strip() else [])


def _window(pieces, at):
    """-> (the text around the hit piece of a section, at most SHOWN characters; True when some of it is not shown)."""
    lo = hi = at
    size = len(pieces[at])
    grew = True
    while grew:
        grew = False
        for j in (hi + 1, lo - 1):
            if 0 <= j < len(pieces) and not lo <= j <= hi and size + len(pieces[j]) + 1 <= SHOWN:
                size, lo, hi, grew = size + len(pieces[j]) + 1, min(lo, j), max(hi, j), True
    text = "\n".join(pieces[lo : hi + 1])
    return text[:SHOWN], lo > 0 or hi < len(pieces) - 1 or len(text) > SHOWN


def _passage(ref, source, ws, title, heading, shown, edited, score):
    return {"ref": ref, "source": source, "ws": ws, "title": title, "heading": heading, "text": shown[0],
            "more": shown[1], "edited": edited, "score": round(score, 3)}  # fmt: skip


def _own(host):
    db = sqlite3.connect(os.path.join(host.state_dir(), "text.sqlite"), timeout=5)
    db.executescript(_SCHEMA)
    return closing(db)


@contextmanager
def _state(host):
    """-> (the text index, its state, whether what is made of it may be kept). No writer can commit until this ends, so all
    that is read here is of one state. A file written this very moment could change again under the same time: not kept."""
    with _own(host) as db:
        db.execute("BEGIN")
        db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        path = os.path.join(host.state_dir(), "text.sqlite")
        held = os.stat(path)
        yield db, (path, held.st_ino, held.st_mtime_ns, held.st_size), time.time() - held.st_mtime > 0.05


def _v7db(host):
    return closing(sqlite3.connect(f"file:{host.sections()}?mode=ro", uri=True, timeout=5))


def _allowed(host, caller, workspace=None):
    held = host.scope(caller)  # Refused when the caller holds none
    if workspace and workspace not in held:
        raise Refused("NOT_ALLOWED")
    return frozenset({workspace}) if workspace else held


class Timed:
    """The host for one search or read, keeping seconds by stage and V8's Notion request count. V7's client repeats and waits
    inside a call and does not say so here."""

    def __init__(self, host):
        self._host, self.requests, self.spent, self._at, self._since = host, 0, {}, None, 0.0
        self.parallel_stages = set()
        self.pace = getattr(host, "notion_pace", lambda: None)()

    def __getattr__(self, name):
        return getattr(self._host, name)

    def notion(self, *given):
        self.requests += 1
        return self._host.notion(*given)

    def stage(self, name):
        now, was = time.monotonic(), self._at
        if was:
            self.spent[was] = self.spent.get(was, 0.0) + now - self._since
        self._at, self._since = name, now
        return was


def _stage(host, name):
    """From here the time counts for this stage (None: for none). -> the stage before."""
    return host.stage(name) if isinstance(host, Timed) else None


class _Ask:
    """A text that waits for its vector: a question, or a memory (`key`: the hash of its text). `began`: when its call began."""

    def __init__(self, text, query):
        self.text, self.key = text, None if query else hashlib.sha256(text.encode()).digest()
        self.began, self.done, self.vector, self.error, self.batch_ready = None, False, None, None, False


def _call(host, batch):
    """One call of the model, for questions or for memories; whoever waits for one of them gets it."""
    query, texts, vectors, error = batch[0].key is None, [a.text for a in batch], [None] * len(batch), None
    try:
        many = getattr(host, "embed_questions" if query else "embed_memories", None)
        vectors = many(texts) if many else [host.embed(t, query) for t in texts]
        if len(vectors) != len(batch):
            raise ValueError("vectors")
        vectors = vectors if query else [_small(v) for v in vectors]
    except BaseException as problem:  # noqa: BLE001 - raised again in each caller's thread
        vectors, error = [None] * len(batch), problem
    with _MODEL:
        for ask, vector in zip(batch, vectors):
            ask.vector, ask.error, ask.done = vector, error, True
            if ask.key and vector:
                _VECTORS[ask.key] = vector
        while len(_VECTORS) > VECTORS:
            _VECTORS.popitem(last=False)
        _BUSY[0] = False
        _MODEL.notify_all()


def _meanings(host, texts, query, until):
    """-> an _Ask for each question, or for each memory, with its vector (small for a memory), from the one local model, which
    answers in turn, questions first. What waits when it is free goes in one call, up to PIECE characters and QUESTIONS questions; memories only where
    the host can do that. Waits until `until`, and for a call CALL seconds at most; what has no vector then is not `done`. A call
    that was given up keeps its turn until it ends (the client has its own limit), so two never run at once, and a memory's
    vector that comes late is still held. A memory whose text was seen before needs no call; only a hash of the text is held."""
    asks = [_Ask(t, query) for t in texts]
    with _MODEL:
        _ASKING.extend(asks)
        try:
            while True:
                for ask in [*asks, *_ASKING]:  # also those of a caller that has not woken yet, or this one sends them again
                    if not ask.done and ask.key in _VECTORS:
                        _VECTORS.move_to_end(ask.key)
                        ask.vector, ask.done = _VECTORS[ask.key], True
                _ASKING[:] = [a for a in _ASKING if not a.done]
                left = [a for a in asks if not a.done]
                rest = min([until, *(a.began + CALL for a in left if a.began)]) - time.monotonic()
                if not left or rest <= 0:
                    return asks
                mine = [a for a in left if not a.began]
                if query and len(mine) == 1 and not mine[0].batch_ready:
                    mine[0].batch_ready = True
                    _MODEL.wait(min(QUESTION_BATCH, rest))
                    continue
                if not mine or _BUSY[0] or not query and any(a.key is None for a in _ASKING):
                    _MODEL.wait(rest)
                    continue
                batch, size = mine[:1], len(mine[0].text)
                for ask in [*mine[1:], *(a for a in _ASKING if a not in mine)] if query or hasattr(host, "embed_memories") else ():
                    same = (ask.key is None) == query and (query or all(ask.key != a.key for a in batch))
                    if same and size + len(ask.text) <= PIECE and not (query and len(batch) >= QUESTIONS):
                        batch.append(ask)
                        size += len(ask.text)
                threading.Thread(target=_call, args=(host, batch), daemon=True).start()  # it ends only after this lets the lock go
                _BUSY[0] = True
                for ask in batch:
                    ask.began = time.monotonic()
                _ASKING[:] = [a for a in _ASKING if a not in batch]
                _MODEL.notify_all()
        finally:
            _ASKING[:] = [a for a in _ASKING if a not in asks]
            _MODEL.notify_all()


def _meaning(host, text, query, until):
    """-> the one vector, or the error that kept it away."""
    ask = _meanings(host, [text], query, until)[0]
    if ask.error or not ask.done:
        raise ask.error or TimeoutError("model")
    return ask.vector


def _blocks(host, ident):
    return reading.children(host, ident, max_pages=PAGES, require_cursor=False, limit_error=None)


def _manifest(block):
    """-> the manifest a code block holds for a split page, else None."""
    if block.get("type") != "code":
        return None
    try:
        body = json.loads(_rich(block.get("code")))
    except ValueError:
        return None
    return body if isinstance(body, dict) and body.get("schema") == SPLIT else None


def _lines(host, ident, depth=0, blocks=None):
    """("head" | "line", text) or ("kid", (page id, title)) for each block of a page: toggles, columns, nested blocks and
    simple tables included, down to NEST levels."""
    for b in _blocks(host, ident) if blocks is None else blocks:
        kind = b.get("type", "")
        if _manifest(b):
            continue
        if kind == "child_page":
            yield "kid", (b["id"].replace("-", ""), b["child_page"].get("title", ""))
        elif kind == "table":
            for row in _blocks(host, b["id"]):
                yield "line", " | ".join(_rich({"rich_text": c}) for c in row.get("table_row", {}).get("cells", []))
        else:
            if _rich(b.get(kind)):
                yield ("head" if kind.startswith("heading_") else "line"), _rich(b.get(kind))
            if b.get("has_children") and depth < NEST and kind != "child_database":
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


def _page(host, ident, meta, row_of_table):
    """-> (sections, kids) of a page; a table row's properties come first."""
    props = [("line", x) for x in _props(meta)] if row_of_table else []
    return _cut([*props, *_lines(host, ident)])


# ---------------------------------------------------------------------------------------------- what is held
def _under(listed, parents, ref):
    """Is a page above this one out, by the parents V7's section file holds? A page with a row of its own included."""
    seen, ident = set(), parents.get(ref.partition(":")[2], "")
    while ident and ident not in seen:
        seen.add(ident)
        if any(listed.get(f"{kind}:{ident}", ("", ""))[1] == "out" for kind in ("notion", "notiondb")):
            return True
        ident = parents.get(ident, "")
    return False


_ABOVE = {"page_id": "pages", "block_id": "blocks", "database_id": "databases", "data_source_id": "data_sources"}


def _above(host, ident, memo, chain):
    """Adds to `chain` the ids above a page by Notion now, up to the top of the workspace; raises at a step it cannot read."""
    kind = "page_id"
    for _ in range(30):
        if ident not in memo:
            memo[ident] = host.notion(f"{_ABOVE[kind]}/{ident}")["parent"]
        parent = memo[ident]
        kind = parent["type"]
        if kind == "workspace":
            return
        ident = parent[kind].replace("-", "")
        chain.append(ident)
    raise ValueError("chain")


def _pages_listed(listed):
    return [r for r, (_, use) in listed.items() if r.startswith("notion:") and use not in ("out", "people")]


def _out_ids(listed):
    return {r.partition(":")[2] for r, (_, use) in listed.items() if use == "out"}


def _live(host, listed, parents):
    """Reads Notion's parents of the listed pages -> ({ref: the ids above it}, {ref: why it could not be read}). A chain
    that breaks off is kept only where what was read already shows an out page."""
    chains, unread, memo, out = {}, {}, {}, _out_ids(listed)
    for ref in _pages_listed(listed):
        if _under(listed, parents, ref):
            continue
        chain = []
        try:
            _above(host, ref.partition(":")[2], memo, chain)
            chains[ref] = chain
        except Exception as error:  # noqa: BLE001
            unread[ref] = failure(error)
            if out & set(chain):
                chains[ref] = chain
    return chains, unread


def _blocked(listed, chains, unreadable):
    """The listed pages that the last chain read shows below an out page, or whose stored chain cannot be read. One
    without a stored chain is not hidden for that."""
    out = _out_ids(listed)
    return {r for r in _pages_listed(listed) if r in unreadable or out & set(chains.get(r, ()))}


def _chains(db):
    """-> ({ref: its stored chain}, {refs whose stored chain cannot be read})."""
    out, unreadable = {}, set()
    for ref, stored in db.execute("SELECT ref, chain FROM above"):
        try:
            chain = json.loads(stored)
        except (TypeError, ValueError):
            chain = None
        if isinstance(chain, list) and all(isinstance(ident, str) for ident in chain):
            out[ref] = chain
        else:
            unreadable.add(ref)
    return out, unreadable


def _no_file(error):
    """Why a Drive file gave no text, when the gateway said it in one of the known words; else only "drive"."""
    why = (getattr(error, "detail", None) or {}).get("file")
    return why if why in FILE_WHY else "drive"


def failure(error):
    """A fixed word for why a refresh failed; never anything of the error's own text."""
    refused = error.detail.get("step", "source_list") if isinstance(error, Refused) else None
    while error:
        if re.search(r"NOTION_HTTP_429|NOTION_RATE_LIMITED|HTTP Error 429", str(error)):
            return "rate_limited"
        if isinstance(error, sqlite3.Error):
            return "database"
        error = error.__context__
    return refused or "notion"


def _parents(db):
    return {i: (p or "").partition(":")[2].replace("-", "") for i, p in db.execute("SELECT id, parent FROM node")}


def _is_list(page):
    """The source list page names what is out, so search never gives it."""
    return hashlib.sha256(page.replace("-", "").encode()).hexdigest()[:16] == sources.SOURCES_MARK


def _shut(listed, kids, parents=None, blocked=()):
    """The refs that are out, and every page below one: by V7's parents and by the stored list of what is below each page."""
    shut = {r for r, (_, use) in listed.items() if use in ("out", "people")}
    shut |= {r for r in kids if r.startswith("notion:") and _under(listed, parents or {}, r)} | set(blocked)
    todo = list(shut)
    while todo:
        for kid, _ in kids.get(todo.pop(), ()):
            if f"notion:{kid}" not in shut:
                shut.add(f"notion:{kid}")
                todo.append(f"notion:{kid}")
    return shut


def _held(host):
    with _state(host) as state:
        return _held_in(*state)


def _held_in(db, stamp, keep):
    def make():
        listed = {r: (ws, use) for r, ws, use in db.execute("SELECT ref, ws, use FROM listed")}
        rows = db.execute("SELECT ref, ws, kids FROM doc").fetchall()
        kids = {r: json.loads(k or "[]") for r, _, k in rows}
        return types.SimpleNamespace(listed=listed, docs={r: ws for r, ws, _ in rows}, shut=_shut(listed, kids, blocked=_blocked(listed, *_chains(db))))

    return _kept("held", stamp, make, keep)


def _v7_rows(host, db):
    """-> ({id: parent id}, the _Piles of (passage id, page), {ids V7 marks out}); the out marks are read live."""
    path = host.sections()
    stamp = (path, *(x for p in (path, path + "-wal") for x in ((os.stat(p).st_mtime_ns, os.stat(p).st_size) if os.path.exists(p) else (0, 0))))
    served = "SELECT id, page, vector FROM passage WHERE vector IS NOT NULL AND page IN (SELECT id FROM page)"
    parents, piles = _kept("v7 parents", stamp, lambda: _parents(db)), _piles("v7", stamp, db, served)
    return parents, piles, {i for (i,) in db.execute("SELECT id FROM node WHERE out")}


def _owner(parents, marked, page, held):
    """-> ("v7" | "v8" | "out", workspace, use) of a page, as the module text says."""
    chain, ident = [], page
    while ident and ident not in chain and len(chain) < 30:
        chain.append(ident)
        ident = parents.get(ident, "")
    forms = [(f"notion:{i}", f"notiondb:{i}") for i in chain]
    if any(held.listed.get(f, ("", ""))[1] == "out" or f in held.shut for pair in forms for f in pair):
        return "out", "", ""
    for f in (f for pair in forms for f in pair):
        if f in held.docs:
            return "v8", held.docs[f], "text"
        if f in held.listed:
            return "v8", *held.listed[f]
    return ("out", "", "") if marked & set(chain) else ("v7", V7_WS, "text")


# ---------------------------------------------------------------------------------------------- the index
def _fresh(db, ref, edited, src, ws):
    """What is held of a document that did not change: not its text, its row, nor the workspace it was given."""
    old = db.execute("SELECT edited, given, src, kids FROM doc WHERE ref = ?", (ref,)).fetchone()
    return old if old and old[:3] == (edited, ws, src) else None


def _put(host, db, src, ws, ref, title, edited, sections, kids=()):
    """Embeds a document in pieces, then replaces what was held of it in one step."""
    given, ws = ws, sources.workspace(None, title, *(f"{h}\n{t}" for h, t in sections), default=ws)
    title, sections = _hide(title), [_clean(title, h, t) for h, t in sections]
    rows = [
        (ref, ws, title, heading, piece, edited, _small(host.embed(f"{title}\n{heading}\n{piece}", False)), s, p)
        for s, (heading, text) in enumerate(sections)
        if text.strip()
        for p, piece in enumerate(_pieces(text))
    ]
    with db:
        db.execute("DELETE FROM passage WHERE ref = ?", (ref,))
        db.executemany(
            "INSERT INTO passage (ref, ws, title, heading, text, edited, vector, section, part) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
        )
        db.execute("INSERT OR REPLACE INTO doc VALUES (?, ?, ?, ?, ?, ?, ?)", (ref, src, ws, title, edited, json.dumps(kids), given))


def _tree(host, db, row, ident, listed, parents, depth, meta=None, ws=None, top=True):
    """A Notion page and the pages below it; a page with a row of its own in the list is left to that row. Only what
    changed is read again. -> the refs held."""
    ident = ident.replace("-", "")
    ref, ws = f"notion:{ident}", ws or row["ws"]
    if not top and (ref in listed or f"notiondb:{ident}" in listed):
        return set()
    if _under(listed, parents, ref):  # below an out page: never read
        return set()
    meta = meta or host.notion(f"pages/{ident}")
    if meta.get("in_trash") or meta.get("archived"):
        return set()
    old = _fresh(db, ref, meta.get("last_edited_time", ""), row["ref"], ws)
    if old:
        kids = json.loads(old[3])
    else:
        sections, kids = _page(host, ident, meta, depth == DEPTH)
        _put(host, db, row["ref"], ws, ref, _title(meta), meta.get("last_edited_time", ""), sections, kids)
    below = (_tree(host, db, row, kid, listed, parents, depth + 1, None, ws, False) for kid, _ in (kids if depth < DEPTH else ()))
    return {ref}.union(*below)


def _spaces(host, row, rules):
    """-> {item: workspace} from load.py for a source whose items can each be another workspace (a Jira project, a table
    load.py knows by its columns); None when the row's workspace holds for every item."""
    ref = row["ref"]
    if ref.startswith("jira:") and row["ws"] == "Personal":
        return None  # his own project: every ticket
    if not ref.startswith("jira:") and not (ref.startswith("notiondb:") and load._kind(host, ref)):
        return None
    return load.workspaces(host, ref, rules)


def _tickets(host, project, every=False):
    """Every open ticket of a project and every one changed in 90 days, or simply `every` one, a page at a time."""
    recent = "" if every else " AND (statusCategory != Done OR updated >= -90d)"
    jql = f"project = {project}{recent} ORDER BY updated DESC"
    params = {"jql": jql, "maxResults": 100, "fields": "summary,description,comment,status,duedate,updated"}
    return reading.jira_search(host, params, max_pages=PAGES, require_cursor=False, limit_error="too many tickets")


def _source(host, db, row, listed, parents, rules):
    kind, _, ident = row["ref"].partition(":")
    if kind == "notion":
        return _tree(host, db, row, ident, listed, parents, 0)
    if kind == "drive":
        got, ref = reading.drive_read(host, ident), row["ref"]
        if not _fresh(db, ref, got.get("edited", ""), ref, row["ws"]):
            _put(host, db, ref, row["ws"], ref, got.get("title", ""), got.get("edited", ""), _file_text(got.get("text", "")))
        return {ref}
    project = ident.removeprefix("project").strip()
    if kind not in ("notiondb", "jira") or (kind == "jira" and not _PROJECT.match(project)):
        raise Refused("UNKNOWN_REF")
    spaces, held = _spaces(host, row, rules), set()
    if kind == "notiondb":  # a row whose workspace load.py does not give is left out
        for p in reading.database_rows(host, ident, max_pages=PAGES, require_cursor=False, limit_error=None):
            ws = row["ws"] if spaces is None else spaces.get(p["id"].replace("-", ""))
            held |= _tree(host, db, row, p["id"], listed, parents, DEPTH, p, ws, False) if ws else set()
        return held
    for issue in _tickets(host, project, spaces is None):
        key, f = issue["key"], issue.get("fields", {})
        ref, ws = f"jira:{key}", row["ws"] if spaces is None else spaces.get(key)
        # every passage carries the title: a finished ticket must never read as open
        status = f.get("status") or {}
        done = ", done" if (status.get("statusCategory") or {}).get("key") == "done" else ""
        due = f", due: {f['duedate']}" if f.get("duedate") else ""  # every passage of a ticket says when it is due
        title = f"{key} {f.get('summary', '')} [status: {status.get('name') or 'unknown'}{due}{done}]"
        held_title = db.execute("SELECT title FROM doc WHERE ref = ?", (ref,)).fetchone()
        if ws and (held_title != (_hide(title),) or not _fresh(db, ref, f.get("updated", ""), row["ref"], ws)):
            notes = [f"{c.get('created', '')[:10]}: {_adf(c.get('body'))}" for c in (f.get("comment") or {}).get("comments", [])]
            body = [("", _adf(f.get("description")) or f.get("summary", ""))] + ([("Comments", "\n".join(notes))] if notes else [])
            _put(host, db, row["ref"], ws, ref, title, f.get("updated", ""), body)
        held |= {ref} if ws else set()
    return held


def index(host):
    """Indexes every source list row whose Use is load or text. An out row is never read; what was held of a row that
    turned out, of a page below an out page, or of a row that left the list, is deleted, also when its source fails.
    -> {"status", "documents", "removed", "could_not_read", "as_of", "failure"?}; could_not_read holds (row number, fixed
    reason, workspace, or "" when it is not known) and is for failed_rows() only"""
    table, rules = sources.read(host)
    spaces = {w.casefold(): w for w in WORKSPACES}
    rows = [{"ref": _norm(r["ref"]), "what": r["what"], "use": r["use"], "ws": spaces.get(r["workspace"].strip().casefold(), "")}
            for r in table]  # fmt: skip
    # JFM keeps its existing text row and adds a load row. `load` also feeds this index, so coalesce one Personal
    # project read instead of indexing the same Jira project twice.
    jfm_rows = [r for r in rows if r["ref"] == _JFM_SOURCE]
    if len(jfm_rows) > 1 and len({r["ws"] for r in jfm_rows}) == 1 and jfm_rows[0]["ws"] == "Personal":
        use = "load" if any(r["use"] == "load" for r in jfm_rows) else "text"
        chosen = next((r for r in jfm_rows if r["use"] == use), jfm_rows[-1])
        rows = [r for r in rows if r["ref"] != _JFM_SOURCE] + [{**chosen, "use": use}]
    listed, failed, held, broke = {r["ref"]: (r["ws"], r["use"]) for r in rows}, {}, set(), set()
    try:
        with _v7db(host) as v7:
            parents = _parents(v7)
    except sqlite3.Error:  # no section file: only what is below by V8's own reading is known
        parents = {}
    fresh, unread = _live(host, listed, parents)  # once per listed page per refresh; brain_read uses what is stored
    why = set()
    with _own(host) as db:
        with db:
            db.execute("DELETE FROM listed")
            db.executemany("INSERT OR REPLACE INTO listed VALUES (?, ?, ?, ?)", [(r["ref"], r["ws"], r["use"], r["what"]) for r in rows])
            db.executemany("INSERT OR REPLACE INTO above VALUES (?, ?)", [(r, json.dumps(c)) for r, c in fresh.items()])
            db.execute("DELETE FROM above WHERE ref NOT IN (SELECT ref FROM listed)")
        chains, lost = _chains(db)
        blocked = _blocked(listed, chains, lost)  # by the last chain read of each, this time's or an older one
        for n, row in enumerate(rows, 1):
            space = row["ws"] and sources.workspace(None, row["what"], default=row["ws"])
            if row["ref"] in unread:
                failed[n] = (n, unread[row["ref"]], space)
                why.add(unread[row["ref"]])
            if row["use"] not in ("load", "text") or not row["ws"] or row["ref"] in blocked:
                continue
            try:
                held |= _source(host, db, row, listed, parents, rules)
            except Exception as error:  # noqa: BLE001 - a source that fails keeps what it held and is named, with no value of it
                kind = failure(error)  # "notion" says nothing true of a file or a ticket that failed
                other = {"drive": _no_file(error), "jira": "jira"}.get(row["ref"].partition(":")[0]) if kind == "notion" else None
                failed.setdefault(n, (n, other or kind, space))
                broke.add(n)
                why |= set() if other else {kind}
                held |= {r for (r,) in db.execute("SELECT ref FROM doc WHERE src = ?", (row["ref"],))}
        kids = {r: json.loads(k or "[]") for r, k in db.execute("SELECT ref, kids FROM doc")}
        shut = _shut(listed, kids, parents, blocked)
        gone = [r for r in kids if r not in held or r in shut]
        with db:
            db.executemany("DELETE FROM passage WHERE ref = ?", [(r,) for r in gone])
            db.executemany("DELETE FROM doc WHERE ref = ?", [(r,) for r in gone])
            _keep_states(db, rows, blocked, lost, failed, broke)
    named = next((k for k in ("rate_limited", "database", "notion", "source_list") if k in why), None)
    return {"status": "partial" if failed else "ok", "documents": len(held - set(gone)), "removed": len(gone),
            "could_not_read": list(failed.values()), "as_of": _now(), **({"failure": named} if named else {})}  # fmt: skip


def _keep_states(db, rows, blocked, lost, failed, broke):
    """How the read of each row of the list ended, for states.py: `failed` by row number, `broke` those whose read stopped,
    `lost` the pages whose place in Notion is not known. What brain_map shows of a row that the refresh loads is the refresh's
    state; the one kept here says how this pass read its text, for _kept_from_before."""
    now, good = _now(), dict(db.execute("SELECT ref, good FROM row"))
    holds = {src for (src,) in db.execute("SELECT DISTINCT doc.src FROM doc JOIN passage ON passage.ref = doc.ref")}
    out = []
    for n, row in enumerate(rows, 1):
        ref = row["ref"]
        if row["use"] == "out":
            state = "excluded", "marked_out"
        elif row["use"] not in ("text", "load"):
            state = None, None
        elif ref in lost:
            state = "unavailable", "place_unknown"
        elif ref in blocked:
            state = "excluded", "below_an_excluded_page"
        elif not row["ws"]:
            state = "unavailable", "workspace_unknown"
        elif n in failed:
            state = "unavailable" if n in broke else "partial", failed[n][1]
        else:
            state = ("readable", None) if ref in holds else ("empty", "no_text")
        entry = states.kept(*state, now, {"good": good.get(ref)})
        space = row["ws"] and sources.workspace(None, row["what"], default=row["ws"])
        out.append((n, ref, space, row["use"], *(entry[k] for k in ("state", "reason", "at", "good"))))
    db.execute("DELETE FROM row")
    db.executemany("INSERT INTO row VALUES (?, ?, ?, ?, ?, ?, ?, ?)", out)


def source_rows(host, caller):
    """-> (the state of each row the caller may know of, {row number: number shown}); see states.rows."""
    held = host.scope(caller)
    with _own(host) as db:
        return states.rows(db, held)


def failed_rows(host, caller, index):
    """What the caller may know of the source list rows that the last pass could not read: number and fixed reason, and how
    many. A row of a workspace it does not hold is left out and not counted; one of no known workspace is for who holds all."""
    held = host.scope(caller)
    rows = [{"row": n, "reason": why} for n, why, ws in index.get("could_not_read", ()) if (ws in held if ws else held >= set(WORKSPACES))]
    return {"failed_rows": rows[:FAILED], "failed_total": len(rows)} if rows else {}


# ---------------------------------------------------------------------------------------------- brain_search
def _kept_from_before(host, found):
    """What to say of the sources of the shown passages, as graph.py says it of rows: one dated line for each whose text is
    kept from an earlier read, and one line for all whose state is unknown. The index pass says how it read a source; of one
    the refresh loads, the refresh's state counts too."""
    refs = [p["ref"] for p in found if p["source"] != "memory"]
    with _own(host) as db:
        rows = db.execute(f"SELECT DISTINCT r.ref, r.use, r.state, r.at, r.good FROM doc d JOIN row r ON r.ref = d.src "
                          f"WHERE d.ref IN ({','.join('?' * len(refs))})", refs).fetchall()  # fmt: skip
    now, refreshed, stale = datetime.datetime.now(datetime.timezone.utc), states.held(), {}
    for ref, use, state, at, good in rows:
        name = load._label(ref)
        if use == "load":
            stale |= states.stale(refreshed, [name], now)
        said = states._shown({"state": state, "at": at, "good": good}, now) if state else {"state": "readable"}
        if said["state"] == "unknown":
            stale[name] = None
        elif said["state"] == "unavailable":
            stale[name] = said["last_good_read"][:10] if good else None
    unknown = [name for name, day in stale.items() if not day]
    return [f"{name} rows are stale: the last good load was {day}" for name, day in sorted(stale.items()) if day] + (
        [f"refresh state unknown for {states.named(unknown)}"] if unknown else [])


def _v7(host, query, allowed, n):
    held = _held(host)
    with _v7db(host) as db:
        parents, piles, marked = _v7_rows(host, db)
        # who may see a row is asked before the best are picked
        keep = lambda r: V7_WS in allowed and not _is_list(r[1]) and _owner(parents, marked, r[1], held)[0] == "v7"
        found, seen = [], set()
        for score, (ident, page) in _best(db, piles, query, n, keep):
            words = db.execute("SELECT title, heading FROM words WHERE rowid = ?", (ident,)).fetchone()
            if not words or (page, words[1]) in seen or len(found) >= n:
                continue  # a row V7 is writing now is skipped
            seen.add((page, words[1]))
            pieces = db.execute(
                "SELECT p.id, w.text FROM passage p JOIN words w ON w.rowid = p.id WHERE p.page = ? AND w.heading = ? ORDER BY p.id",
                (page, words[1]),
            ).fetchall()
            at = next(k for k, (i, _) in enumerate(pieces) if i == ident)
            edited = (db.execute("SELECT edited FROM page WHERE id = ?", (page,)).fetchone() or ("",))[0]
            shown_text = _window([t for _, t in pieces], at)
            found.append(_passage(f"notion:{page}", "notion", V7_WS, words[0], words[1], shown_text, edited, score) | {"_id": (page, words[1])})
    return found


def _v8(host, query, allowed, n, records):
    with _state(host) as (db, stamp, fresh):
        shut = _held_in(db, stamp, fresh).shut
        # records are tickets and table rows; the rest are whole documents
        picked = """SELECT id, ref, ws, ref IN (SELECT ref FROM doc WHERE src LIKE 'jira:%' OR src LIKE 'notiondb:%'), vector
                    FROM passage"""
        piles = _piles("v8", stamp, db, picked, fresh)
        keep = lambda r: r[2] in allowed and r[3] == records and r[1] not in shut and not _is_list(r[1].partition(":")[2])
        found, seen = [], set()
        for score, (ident, *_) in _best(db, piles, query, n, keep):
            ref, ws, title, heading, edited, section, part = db.execute(
                "SELECT ref, ws, title, heading, edited, section, part FROM passage WHERE id = ?", (ident,)
            ).fetchone()
            if (ref, section) in seen or len(found) >= n:
                continue
            seen.add((ref, section))
            pieces = db.execute("SELECT part, text FROM passage WHERE ref = ? AND section = ? ORDER BY part", (ref, section)).fetchall()
            at = next(k for k, (p, _) in enumerate(pieces) if p == part)
            found.append(_passage(ref, ref.partition(":")[0], ws, title, heading, _window([t for _, t in pieces], at), edited, score) | {"_id": (ref, section)})
    return found


def _v7_words(host, question, allowed, n, until):
    """The held V7 sections whose indexed words match the question, each by its best passage (the most of the question's words; of equal ones the
    nearer by FTS5's own rank), who may see a page and who owns it asked before the best are picked."""
    terms = _word_terms(question)
    if not terms:
        return []
    match = " OR ".join('"' + word.replace('"', '""') + '"' for word in terms)
    held = _held(host)
    with _v7db(host) as db:
        db.set_progress_handler(lambda: 1 if time.monotonic() >= until else 0, 1000)
        parents, _, marked = _v7_rows(host, db)
        allowed_page = {}

        def keep(page):
            if page not in allowed_page:
                allowed_page[page] = V7_WS in allowed and not _is_list(page) and _owner(parents, marked, page, held)[0] == "v7"
            return allowed_page[page]

        # Apply workspace/ownership before the candidate cap. Otherwise a large
        # run of stronger matches on V8-owned or held pages can consume ROWS and
        # hide eligible V7 pages before `keep` sees them.
        db.create_function("keep_v7_page", 1, keep)
        rows = db.execute("SELECT p.id, p.page, w.title, w.heading, w.text FROM words w JOIN passage p ON p.id = w.rowid "
                          "WHERE words MATCH ? AND p.page IN (SELECT id FROM page) AND keep_v7_page(p.page) "
                          "ORDER BY rank LIMIT ?", (match, ROWS)).fetchall()
        best = {}
        for ident, page, title, heading, body in rows:
            key, score = (page, heading), _word_score(body, terms)
            if score and (key not in best or score > best[key][0]):
                best[key] = (score, ident, page, title, heading)
        found = []
        for score, ident, page, title, heading in sorted(best.values(), key=lambda b: -b[0])[:n]:
            pieces = db.execute("SELECT p.id, w.text FROM passage p JOIN words w ON w.rowid = p.id WHERE p.page = ? AND w.heading = ? ORDER BY p.id", (page, heading)).fetchall()
            at = next(k for k, (i, _) in enumerate(pieces) if i == ident)
            edited = (db.execute("SELECT edited FROM page WHERE id = ?", (page,)).fetchone() or ("",))[0]
            found.append(_passage(f"notion:{page}", "notion", V7_WS, title, heading,
                                  _window([text for _, text in pieces], at), edited, score / len(terms)) | {"_id": (page, heading)})
        db.set_progress_handler(None, 0)
        return found


def _v8_words(host, question, allowed, n, records, until):
    """The held V8 sections whose words match, each by its best passage, under the same deadline as the normal search."""
    terms = _word_terms(question)
    if not terms:
        return []
    clauses = " OR ".join("instr(lower(text), ?) > 0" for _ in terms)
    with _state(host) as (db, stamp, fresh):
        db.set_progress_handler(lambda: 1 if time.monotonic() >= until else 0, 1000)
        try:
            shut = _held_in(db, stamp, fresh).shut
            rows = db.execute(f"SELECT id, ref, ws, title, heading, edited, section, part, text, "
                              f"ref IN (SELECT ref FROM doc WHERE src LIKE 'jira:%' OR src LIKE 'notiondb:%') "
                              f"FROM passage WHERE {clauses} LIMIT ?", (*terms, ROWS)).fetchall()
            best = {}
            for ident, ref, ws, title, heading, edited, section, part, body, is_record in rows:
                key, score = (ref, section), _word_score(body, terms)
                if score and (key not in best or score > best[key][0]) and ws in allowed and bool(is_record) == records and ref not in shut and not _is_list(ref.partition(":")[2]):
                    best[key] = (score, ref, ws, title, heading, edited, section, part)
            found = []
            for score, ref, ws, title, heading, edited, section, part in sorted(best.values(), key=lambda b: -b[0])[:n]:
                pieces = db.execute("SELECT part, text FROM passage WHERE ref = ? AND section = ? ORDER BY part", (ref, section)).fetchall()
                at = next(k for k, (p, _) in enumerate(pieces) if p == part)
                found.append(_passage(ref, ref.partition(":")[0], ws, title, heading, _window([t for _, t in pieces], at), edited, score / len(terms)) | {"_id": (ref, section)})
            return found
        finally:
            db.set_progress_handler(None, 0)


def _fuse(meaning, words, n):
    """Blend meaning and word ranks, joining dual hits' passages and reserving a word seat.

    Keep each meaning hit's original score in _meant for _turns; the displayed score follows its seat.
    """
    joined = {}
    for weight, ranking in ((BY_MEANING, meaning), (1, words)):
        for place, p in enumerate(ranking, 1):
            held = joined.setdefault(p["_id"], [0.0, None, None])
            held[0] += weight / (RRF + place)
            held[1 if weight == BY_MEANING else 2] = p
    ranked = []
    for key, (_, near, said) in sorted(joined.items(), key=lambda item: -item[1][0]):
        p = near or said
        if near and said and said["text"] not in near["text"]:
            p["text"] = said["text"] if near["text"] in said["text"] else f"{near['text']}\n…\n{said['text']}"
            p["more"] = near["more"] or said["more"]
        ranked.append((key, p))
    protected_count = min(len(meaning), max(1, n - 1)) if n else 0
    protected = {p["_id"] for p in meaning[:protected_count]}
    ranked_by_id = dict(ranked)
    # Keep the meaning lane's order intact. A promoted dual hit used to shift
    # every later meaning result, including the user's last visible seat.
    fused = [ranked_by_id[p["_id"]] for p in meaning if p["_id"] in protected and p["_id"] in ranked_by_id][:n]
    selected = {key for key, _ in ranked if key in protected}
    meaning_ids = {p["_id"] for p in meaning}
    word_addition = next((p["_id"] for p in words if p["_id"] not in protected and p["_id"] in meaning_ids), None)
    if word_addition is None:
        word_addition = next((p["_id"] for p in words if p["_id"] not in protected), None)
    if word_addition is not None and word_addition not in selected and len(fused) < n:
        addition = ranked_by_id[word_addition]
        if word_addition in meaning_ids and word_addition == words[0]["_id"]:
            # The words' first answer must be seen, also with half the seats taken by his documents, so it stands half way down.
            fused.insert(max(1, (n + 1) // 2 - 1), addition)
        else:
            fused.append(addition)
        selected.add(word_addition)
    for key, p in ranked:
        if len(fused) >= n:
            break
        if key not in selected:
            fused.append(p)
            selected.add(key)
    seats = sorted((p["score"] for p in meaning), reverse=True)
    own_score = {id(p) for p in meaning}
    for place, p in enumerate(fused):
        p.pop("_id", None)
        if seats:
            if id(p) in own_score:
                p["_meant"] = p["score"]  # its own closeness, for the far cut of _turns
            p["score"] = seats[min(place, len(seats) - 1)]
    return fused


def _by(until, read, source):
    """read(), or TimeoutError at `until` or at the limit of its `source` (LIMITS), whichever comes first; a read that was given up ends by its client's own limit and holds its worker
    until then, so no source ever has more than WORKERS threads."""
    box = []
    until = min(until, time.monotonic() + LIMITS.get(source, END))  # each provider has a limit of its own
    with _COUNT:
        slot = _WORKERS.setdefault(source, threading.BoundedSemaphore(WORKERS))
    if not slot.acquire(timeout=max(0, until - time.monotonic())):
        raise TimeoutError(f"{source}: every worker is busy")

    def run():
        try:
            box.append((read(), None))
        except BaseException as problem:  # noqa: BLE001 - raised again below, in the caller's thread
            box.append((None, problem))
        finally:
            slot.release()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(max(0, until - time.monotonic()))
    if not box:
        raise TimeoutError("read")
    if box[0][1]:
        raise box[0][1]
    return box[0][0]


_WORD_SKIP = frozenset(("a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from", "how",
                       "i", "in", "is", "it", "me", "my", "of", "on", "or", "our", "the", "this", "to", "was", "what",
                       "when", "where", "which", "who", "why", "with", "you", "your"))


def _word_terms(question):
    words = list(dict.fromkeys(re.findall(r"[a-z0-9]+", str(question).casefold())))
    useful = [word for word in words if len(word) > 2 and word not in _WORD_SKIP]
    return (useful or words)[:12]


def _word_score(text, terms):
    words = set(re.findall(r"[a-z0-9]+", str(text).casefold()))
    return sum(term in words for term in terms)


def _nearest(host, caller, question, query, allowed, until):
    """-> ((score, memory) of every current memory, best first; True when one is missing because the model did not answer).
    All are compared, by meaning, or by the question's words when the model gave it no vector (`query` is None). The
    memories are read live each time."""
    _stage(host, "memory list")
    held = [m for m in _by(until, lambda: host.memory(caller, question), "memory") if sources.workspace(None, m["text"], default=V7_WS) in allowed]
    if query is None:
        terms = _word_terms(question)
        _stage(host, "memory words")
        found = [(_word_score(m["text"], terms) / len(terms), m) for m in held if _word_score(m["text"], terms)]
        missing = False
    else:
        score = _ranker(query)
        _stage(host, "memory vectors")
        asks = _meanings(host, [m["text"] for m in held], False, until)
        found = [(score(ask.vector), m) for m, ask in zip(held, asks) if ask.vector]
        missing = len(found) < len(held)
    _stage(host, None)
    return sorted(found, key=lambda x: -x[0]), missing


def _memory(host, caller, question, query, allowed, n, until):
    """-> (the nearest memories as passages, True when one is missing)."""
    found, missing = _nearest(host, caller, question, query, allowed, until)
    return [_passage(f"memory:{question}", "memory", sources.workspace(None, m["text"], default=V7_WS), m.get("source", ""), "",
                     _window(_pieces(m["text"]) or [""], 0), m.get("day", ""), score) for score, m in found[: min(n, 5)]], missing


def warm(host):
    """Before each index pass: the vectors of the current memories, so that searches at once do not queue for them. They are
    kept beside the index, by the hash of the text and without it, so that a restart needs no model call; that of a memory that
    is gone is deleted here. Which memories there are is never kept: each search reads that live. A vector is used only with the
    model that made it; where the host cannot name the model, nothing is taken from the file or put there."""
    try:
        model = getattr(host, "embed_model", str)()
    except Exception:  # noqa: BLE001
        model = ""
    with _own(host) as db:  # the newest first
        kept = dict(db.execute("SELECT key, vector FROM meant WHERE model = ? ORDER BY rowid DESC LIMIT ?", (model, VECTORS))) if model else {}
        rows = db.execute("SELECT count(*) FROM meant").fetchone()[0]
    with _MODEL:
        if model and _MADE_BY[0] not in ("", model):
            _VECTORS.clear()
        _MADE_BY[0] = model or _MADE_BY[0]
        for key, vector in kept.items():
            if key not in _VECTORS and len(_VECTORS) < VECTORS:
                _VECTORS[key] = vector
                _VECTORS.move_to_end(key, last=False)
    texts = {hashlib.sha256(t.encode()).digest(): t for t in getattr(host, "memories", list)()}  # it fails: nothing is deleted
    failed, held = 0, {k: v for k, v in kept.items() if k in texts}
    try:
        wanted = list(itertools.islice(texts.items(), VECTORS))
        for n, (key, words) in enumerate(wanted):
            if n % TOGETHER == 0:  # what fails here is asked for alone below
                _meanings(host, [t for _, t in wanted[n : n + TOGETHER]], False, time.monotonic() + 60)
            try:
                vector = _meaning(host, words, False, time.monotonic() + 60)
                held.pop(key, None)
                held = {key: vector, **held}
            except Exception:  # noqa: BLE001  the first call may wait while the model loads
                failed += 1
                if failed > 3:
                    raise
    finally:  # also after a pass that stopped: what is listed stays, the oldest beyond VECTORS goes
        held = dict(itertools.islice(held.items(), VECTORS))
        if model and (held != kept or rows != len(kept)):
            with _own(host) as db, db:
                db.execute("DELETE FROM meant")
                db.executemany("INSERT INTO meant VALUES (?, ?, ?)", [(k, model, v) for k, v in reversed(held.items())])
        with _MODEL:
            for key in kept.keys() - held.keys():
                _VECTORS.pop(key, None)


# a word of its own: not part of a compound, a path or a file name
_WHEN = re.compile(r"(?<![\w./\\-])([Tt]oday|(?:[Tt]his|[Cc]urrent) (?:week|month|quarter|year))(?![\w-]|[./\\]\w)")
_MONTH = r"(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)"
# a date or year the question names itself; a month name alone is often a plain word, so it counts only with a day or a
# year beside it, or after a word that leads to a time
_NAMED = re.compile(
    r"(?<!\d)(?:19|20)\d\d(?!\d)|\b\d{1,2}/\d{1,2}\b"
    rf"|(?i:\b{_MONTH}\b\.? (?:the )?\d{{1,2}}(?:st|nd|rd|th)?\b|\b\d{{1,2}}(?:st|nd|rd|th)? {_MONTH}\b"
    rf"|\b(?:in|by|since|until|before|after|from|during|of) {_MONTH}\b)")


def _dated(host, question):
    """The line for the search: the question, and the dates its time words mean today by the gateway's own date. A time word
    counts in lower case or at the start, not before a capitalised word (a name), and not when the question names a date."""
    said = {}
    for found in () if _NAMED.search(question) else _WHEN.finditer(question):
        words = found[1]
        if words[0].isupper() and question[: found.start()].strip() or re.match(r"\s+[A-Z]", question[found.end() :]):
            continue
        said[words.casefold().split()[-1]] = None
    if not said:
        return question
    day = datetime.date.fromisoformat(host.today())
    year, week, _ = day.isocalendar()
    means = {"today": day.isoformat(), "week": f"{year}-W{week:02d}, from {day - datetime.timedelta(day.weekday())}",
             "month": f"{day:%B %Y}, {day:%Y-%m}", "quarter": f"Q{(day.month + 2) // 3} {day.year}", "year": str(day.year)}
    return f"{question} ({'; '.join(means[w] for w in said)})"


_SMALL = frozenset("the and for with about from that this what which who when where why how are was were has have had not but "
                   "does did do is it its his her our your you jim say says said".split())  # fmt: skip
NEAR = 0.03  # two passages this close in meaning answer about equally well


def _said(text):
    """The words that say what a text is about, without a plural's ending."""
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"\w+", text.casefold())
            if (len(w) > 2 or any(map(str.isdigit, w))) and w not in _SMALL}


def _asked(question, record):
    """Whether the question itself names the record: by its ticket, or by every word of a name of two words at least."""
    name = _said(str(record.get("title") or ""))
    keys = set(_TICKET_MENTION.findall(f"{record['ref']}\n{record.get('text') or ''}"))
    return bool(keys & set(_TICKET_MENTION.findall(question.upper())) or len(name) >= 2 and name <= _said(question))


_HELD_DUE = re.compile(r"(?m)(?:^|, )due: (\d{4}-\d{2}-\d{2})")  # in a ticket's title, or a record's own line
_HELD_STATUS = re.compile(r"(?m)(?:^|\[)status: ([^,\]\n]+)")
_CARD = re.compile(r"\S+ (?P<name>.*) \[status: (?P<status>[^,\]]*)(?:, due: (?P<due>[\d-]+))?, done\]", re.DOTALL)
_NAME_ENDS = re.compile(r"\s+[—–-]\s+|:\s|\s\(|;\s")  # what follows in a title says what to do, not what it is called
_OF_A_TASK = re.compile(r"(?i)\b(?:status|due|deadline|done|finished|completed?|open|closed|progress|owner|owns?|yet|stands?|how far|where (?:are|is|am)|"
                        r"when (?:is|are|do|does|did|will)|(?:did|have|has) (?:i|we))\b")  # fmt: skip
_STATE_WORDS = _said("status due deadline done finish finished complete completed open closed stand progress own owner task ticket project yet now still thing get got")
FEW = 50  # a word tells tickets apart when no more than one title in so many holds it


def _meant(question, records, guessed=None):
    """-> the ids of the tickets a question means: by number, or by name, when it holds every word of a title's name part, and
    not only two common ones. When it asks for a status, date or owner, the name part may also lack its first word ("Draft
    the …"), and with no such title the nearest is meant: the one that shares most of what the question is about, a word
    that tells tickets apart among it. Titles alone decide, so the ticket need not be among the passages found. `guessed`
    takes those of them that the question does not name in full: they are never given as confirmed."""
    numbers = set(_TICKET_MENTION.findall(question.upper()))
    if numbered := {r["id"] for r in records if r.get("ticket") in numbers}:
        return numbered
    guessed = set() if guessed is None else guessed
    titles = {r["id"]: str(r.get("name") or "") for r in records if r.get("ticket")}
    asked, whole = _said(question), {i: _said(t) for i, t in titles.items()}
    held = Counter(w for words in whole.values() for w in words)
    few = max(1, len(titles) // FEW)
    tells = lambda words: any(held[w] <= few for w in words)
    parts = {i: _NAME_ENDS.split(t, maxsplit=1)[0] for i, t in titles.items()}
    names = {i: _said(t) for i, t in parts.items()}
    named = {i for i, name in names.items() if 2 <= len(name) and name <= asked and (len(name) > 2 or tells(name) or name == whole[i])}
    if named or not _OF_A_TASK.search(question):
        return named
    projects = {str(r["ticket"]).rpartition("-")[0] for r in records if r.get("ticket")}
    if any(n.rpartition("-")[0] in projects for n in numbers):  # a ticket not held gets no stand-in; "Q1-2027" is no ticket
        return set()
    if named := {i for i, t in parts.items() if len(name := _said(re.sub(r"^\W*\w+", "", t))) >= 2 and name <= asked}:
        guessed |= named
        return named
    weight = lambda words: sum(math.log((len(titles) + 1) / max(1, held[w])) for w in words)
    about, near = asked - _STATE_WORDS, {}
    for i, words in whole.items():
        shared = about & words
        if tells(shared) and weight(shared) >= weight(about) / 2:
            own = weight(shared & names[i]) / (weight(names[i]) or 1)
            if len(shared) > 1 or own >= 0.5:
                near[i] = (round(weight(shared), 6), round(own, 6))
    nearest = {i for i, much in near.items() if much == max(near.values())}
    guessed |= nearest
    return nearest


def _done_cards(host, allowed, held):
    """The finished tickets of the text index that the graph does not hold (it loads open ones, and epics), as records: a
    question that names one gets it, and not an open ticket that merely sounds like it."""
    try:
        with _own(host) as db:
            rows = db.execute("SELECT ref, ws, title, edited FROM doc WHERE ref LIKE 'jira:%' AND title LIKE '%, done]'").fetchall()
    except (sqlite3.Error, OSError):
        return []
    known, out = {r.get("ticket") for r in held}, []
    for ref, ws, title, edited in rows:
        key, said = ref.removeprefix("jira:"), _CARD.fullmatch(title)
        if ws in allowed and said and key not in known:
            out.append({"id": f"{ws}/Task:{key}", "ws": ws, "kind": "Task", "key": key, "ticket": key, "name": said["name"],
                        "status": said["status"], "due": said["due"], "source": "jira:index", "source_version": str(edited or "")[:10]})
    return out


def _asked_cards(host, allowed, keys):
    """-> records of the tickets `keys`, read from Jira now: the graph holds open ones and the index those changed in 90
    days, and a ticket named by its number is found whatever its age. The workspace is that of the source list row; in a
    project of a company it is its epic's, as in the graph. What cannot be placed is not given."""
    listed, out, rules = _held(host), [], None
    for key in sorted(keys)[:LIMIT]:
        row = listed.listed.get(f"jira:project {key.rpartition('-')[0]}")
        if not row or not row[0] or row[1] == "out" or f"jira:{key}" in listed.shut:
            continue
        try:
            f = host.jira(f"/rest/api/3/issue/{key}", {"fields": "summary,status,duedate,updated,description,parent,issuetype"})["fields"]
            ws = sources.workspace(None, f.get("summary"), _adf(f.get("description")), default=row[0])
            if row[0] != "Personal" and ws != "TGP":
                rules = sources.read(host)[1] if rules is None else rules
                epic, up = f, f.get("parent")
                for _ in range(5):
                    if (epic.get("issuetype") or {}).get("name") == "Epic" or not up:
                        break
                    epic = host.jira(f"/rest/api/3/issue/{up['key']}", {"fields": "summary,parent,issuetype"})["fields"]
                    up = epic.get("parent")
                if (epic.get("issuetype") or {}).get("name") != "Epic":
                    continue
                own = any(name in str(epic.get("summary")).lower() for name in load._own_products(rules))
                ws = sources.workspace(None, f.get("summary"), default="Bytalos" if own else "TGP")
        except Exception:  # noqa: BLE001 - no such ticket, or it cannot be read now: it is not given
            continue
        if ws in allowed:
            out.append({"id": f"{ws}/Task:{key}", "ws": ws, "kind": "Task", "key": key, "ticket": key,
                        "name": _hide(str(f.get("summary") or "")), "status": (f.get("status") or {}).get("name") or "unknown",
                        "due": f.get("duedate") or "", "source": "jira:direct", "source_version": str(f.get("updated") or "")[:10]})
    return out


def _ticket_facts(host, keys, until):
    """{key: its status and due date} as the owning tickets give them now; one that cannot be read is not in it. All three
    tools take a ticket's facts from here, so they cannot tell different things of one ticket."""
    if not keys:
        return {}
    params = {"jql": f"key in ({','.join(sorted(keys)[:MOST * 5])})", "maxResults": 100, "fields": "summary,status,duedate"}
    try:
        got = _by(min(until, time.monotonic() + LIMITS["tickets"]), lambda: host.jira("/rest/api/3/search/jql", params), "tickets")
        return {i["key"]: {"status": (i.get("fields", {}).get("status") or {}).get("name"), "due": i.get("fields", {}).get("duedate")}
                for i in got.get("issues", [])}
    except Exception:  # noqa: BLE001
        return {}


def find_rows(host, rows):
    """The rows of brain_find and the records linked in them: a ticket's status and due date as it has them now, not as at
    the last load. `live` is false where that could not be read."""
    todo, tickets = list(rows), []
    while todo:
        row = todo.pop()
        todo += [via["record"] for via in row.get("via", ())]
        if str(row.get("source", "")).startswith("jira:") and _TICKET.match(str(row.get("ticket") or "")):
            tickets.append(row)
    live = _ticket_facts(host, {r["ticket"] for r in tickets}, time.monotonic() + END)
    for row in tickets:
        now = live.get(row["ticket"])
        row["live"] = now is not None
        if now is not None:  # a Commitment's status is its own word, not the ticket's
            if now["status"] and row.get("kind") != "Commitment":
                row["status"] = now["status"]
            if now["due"]:
                row["due"] = now["due"]
            else:
                row.pop("due", None)


def _revisions(host, refs, until):
    """{ref: when Notion says the page was last edited, "" where that cannot be read}. Searches that ask within REUSE
    seconds of a read's start share it, so one page is not asked once per search; a read that failed is not kept. The pages
    are read together. A read that finds no free worker before its search gives up is not sent at all."""
    until = min(until, time.monotonic() + CHECKS)
    folder, asked, new = host.state_dir(), {}, []
    with _COUNT:
        slot, now = _WORKERS.setdefault("pages", threading.BoundedSemaphore(WORKERS)), time.monotonic()
        for key in [k for k, (began, _, _) in _REVISIONS.items() if now - began >= REUSE]:
            del _REVISIONS[key]
        for ref in refs:
            if (folder, ref) not in _REVISIONS:
                _REVISIONS[folder, ref] = (now, [], threading.Event())
                new.append((ref, _REVISIONS[folder, ref]))
            asked[ref] = _REVISIONS[folder, ref]

    def run(ref, entry):
        _, box, done = entry
        try:
            if slot.acquire(timeout=max(0, until - time.monotonic())):
                try:
                    box.append(str(host.notion(f"pages/{ref[7:]}").get("last_edited_time") or ""))
                finally:
                    slot.release()
        except Exception:  # noqa: BLE001 - not read: the item is not confirmed
            pass
        finally:
            if not box:
                with _COUNT:
                    if _REVISIONS.get((folder, ref)) is entry:
                        del _REVISIONS[folder, ref]
            done.set()

    for ref, entry in new:
        threading.Thread(target=run, args=(ref, entry), daemon=True).start()
    for _, _, done in asked.values():
        done.wait(max(0, until - time.monotonic()))
    return {ref: box[0] if box else "" for ref, (_, box, _) in asked.items()}


def _current(host, found, until):
    """Before an answer leaves: every ticket in it gets its status and due date as fields, a record of it as the ticket has
    them now; a held text is confirmed only when it says the same. A Notion page is confirmed only at its current revision.
    What cannot be read now is inferred."""
    tickets = [p for p in found if str(p.get("ref")).startswith("jira:") and _TICKET.match(p["ref"][5:])]
    live = _ticket_facts(host, {p["ref"][5:] for p in tickets}, until)
    for p in tickets:
        now, record = live.get(p["ref"][5:]), p.get("owner_current")
        if now and record:  # the record's own lines say what the ticket says now
            lines = [x for x in str(p["text"]).split("\n") if not (x.startswith("due: ") or now["status"] and x.startswith("status: "))]
            p["text"] = "\n".join(lines + [f"{k}: {v}" for k, v in (("status", now["status"]), ("due", now["due"])) if v])
        said = f"{p.get('title')}\n{p.get('text')}"
        due, status = _HELD_DUE.search(said), _HELD_STATUS.search(said)
        p["due"], p["due_basis"] = (now["due"], "confirmed") if now else (due and due[1], "inferred")
        p["status"] = (now and now["status"]) or (status and status[1]) or "unknown"
        if p.get("basis") != "confirmed":
            continue
        if not now and (due or status):
            p.update(basis="inferred", why_it_matters="its due date and status could not be checked against the ticket now")
        elif now and (due and now["due"] != due[1] or status and now["status"] and status[1] != now["status"]):
            p.update(basis="unverified", why_it_matters="the held text has another due date or status than the ticket has now")
    pages = [p for p in found if p.get("basis") == "confirmed" and str(p.get("ref")).startswith("notion:")]
    edited = _revisions(host, dict.fromkeys(str(p["ref"]) for p in pages), until) if pages else {}
    for p in pages:
        ref = str(p["ref"])
        mine = str(p.get("edited") or "")[:16]  # a day, or up to the minute
        if not mine or not edited[ref] or mine < edited[ref][:len(mine)]:
            p.update(basis="inferred", why_it_matters="the page's current revision is not the one this states")


def _newer_first(every):
    """Of two pages of one workspace that answer about equally well, the one edited later goes first. It says nothing of what
    either holds: each passage carries its own date."""
    day = lambda p: str(p.get("edited") or "")[:10]
    page = lambda p: p["source"] != "memory" and not p.get("owner_current")
    for i in range(len(every)):
        for j in range(len(every) - 1, i, -1):
            late = every[j]
            if page(late) and all(page(p) and p.get("ws") == late.get("ws") and day(p) and day(p) < day(late)
                                  and p["score"] - late["score"] <= NEAR for p in every[i:j]):
                every.insert(i, every.pop(j))
                break
    return every


def _places(every, history, records, asked, n):
    """A record's current values, placed by what earned them a place: the question names the record, or a passage among the
    first `n` is the record's own or is corrected by it. Any other record follows every passage, so it takes no one's place."""
    later = []
    for record in sorted(records, key=lambda p: p["score"]):  # the nearest is placed last, so it stands first
        ref = record["ref"]
        refs = {ref, *(f"jira:{key}" for key in _TICKET_MENTION.findall(record.get("text") or ""))}
        differ = {c.get("source") for c in record.get("conflicts", ())}
        corrects = lambda p: (p["ref"] in differ or (p.get("superseded_by") or {}).get("ref") == ref
                              or any(c.get("record_ref") == ref for c in p.get("record_claims", ())))
        at = next((i for i, p in enumerate(every[:n]) if p["ref"] in refs or corrects(p)), None)
        floor = every[n - 1]["score"] if len(every) >= n else 0
        gone = max((p["score"] for p in history if corrects(p) and p["score"] >= floor), default=None)
        if ref in asked:
            at = 0
        elif at is None and gone is not None:  # the corrected passage left for history: the record takes the place it earned
            at = next((i for i, p in enumerate(every) if p["score"] <= gone), len(every))
        if at is None:
            later.insert(0, record)
            continue
        older = next((i for i, p in enumerate(every) if p.get("older_than", {}).get("ref") == ref), at)
        every.insert(min(at, older), record)
    return every + later


def _turns(own, rest, n, asked=()):
    """His listed documents and everything else in turn, the closer of each two first. By score alone, the far larger body
    of other pages (job postings, plans) reads like a question and pushes his documents out of the answer. A listed document
    that is clearly further than the first `n` has no turn, the nearest one excepted: it would only push out a page that
    answers. Each document has one place before any has a second, and the best memory is among the first `n` when it is about
    as near as one of them."""
    near = lambda p: (p.get("basis") == "superseded", -p["score"], not p.get("owner_current", False))
    records = [p for p in [*own, *rest] if p.get("owner_current")]
    own, rest = (sorted((p for p in lane if not p.get("owner_current")), key=near) for lane in (own, rest))
    document = lambda p: id(p) if p["source"] == "memory" else p["ref"]
    nearest = {}
    for p in (p for p in [*own, *rest] if p.get("basis") != "superseded"):
        nearest[document(p)] = max(p["score"], nearest.get(document(p), p["score"]))
    least = min(heapq.nlargest(n, nearest.values())) - NEAR if len(nearest) >= n else 0
    # far only when both its place and its own meaning say so: a place the words gave another passage is no sign of distance
    far = [p for p in own[1:] if p.get("basis") != "superseded" and max(p["score"], p.get("_meant", 0)) < least]
    for p in (*records, *own, *rest):
        p.pop("_meant", None)
    own = [p for p in own if not any(p is x for x in far)]
    every = [p for pair in itertools.zip_longest(own, rest) for p in sorted((x for x in pair if x), key=near)] + far
    history = [p for p in every if p.get("basis") == "superseded"]  # takes no document's place and no memory's
    seen, first, further = set(), [], []
    for p in (p for p in every if p.get("basis") != "superseded"):
        (further if document(p) in seen else first).append(p)
        seen.add(document(p))
    every = _places(_newer_first(first + further), history, records, set(asked), n)
    shown = every[:n]
    best = max((p for p in every if p["source"] == "memory"), key=lambda p: p["score"], default=None)
    if best and len(shown) > 1 and best not in shown and best["score"] >= min(p["score"] for p in shown) - NEAR:
        every.remove(best)
        if every[n - 1].get("owner_current") and best.get("older_than", {}).get("ref") == every[n - 1]["ref"]:
            every.insert(n - 2, every.pop(n - 1))
        every.insert(n - 1, best)
    return every + history


def _employers(name):
    """Each company one employer line names ("Made Up — Kite / Sail Yard and Loft"), and the whole line. A name under three
    letters and digits, or a part made only of general words names no company. A hyphen with no spaces belongs to its name."""
    whole = graph._brands(name)
    parts = [one for brand in whole for part in _JOINED.split(brand) for one in graph._brands(part)]
    named = (p for p in parts if not set(re.findall(r"\w+", p)) <= _GENERAL)
    return {b for b in [*whole, *named] if len(re.findall(r"\w", b)) >= 3}


def _mark(host, found, allowed):
    """Marks a passage that names an employer of a reviewed Career Evidence row, with the ref of that row. A row is known by
    its properties as indexed; the loader holds only rows that may be used. Only career history is marked: a document read
    under a source list row whose What names it so. Goals, reviews, tickets, decisions and rules are not."""
    shut = _held(host).shut
    marks = ",".join("?" * len(allowed))
    picked = (f"SELECT p.ref, p.title, p.text FROM passage p JOIN doc d ON d.ref = p.ref WHERE d.src LIKE 'notiondb:%' "
              f"AND p.ws IN ({marks}) ORDER BY p.id")  # fmt: skip
    rows = {}
    with _own(host) as db:
        under = db.execute("SELECT d.ref, l.what FROM doc d JOIN listed l ON l.ref = d.src WHERE d.src LIKE 'notion:%' OR d.src LIKE 'drive:%'")
        career = {ref for ref, what in under if _CAREER.search(what or "") and not _NEVER.search(what)}
        for ref, title, body in db.execute(picked, sorted(allowed)):
            if ref not in shut:
                rows.setdefault(ref, [title, ""])[1] += f"\n{body}"
    known = {}
    for ref, (title, body) in rows.items():
        name = re.search(r"(?m)^Employer or client: (.+)$", body)
        if name and re.search(r"(?mi)^Status: reviewed$", body):
            for brand in _employers(name[1].strip()):
                known.setdefault(brand, {})[ref] = title
    for p in found:
        if p["ref"] not in career or p["ref"] in rows:
            continue
        words = " ".join(f"{p['title']} {p['heading']} {p['text']}".casefold().split())
        refs = {r: t for brand, held in known.items() if re.search(rf"(?<!\w){re.escape(brand)}(?!\w)", words) for r, t in held.items()}
        if refs:
            p["checked"] = {"note": CHECKED, "refs": [{"ref": r, "title": t} for r, t in list(refs.items())[:3]]}


def brain_search(host, caller, question, workspace=None, limit=None):
    """At most SEARCHES run at once and the others wait their turn: each has its time limits from its own start, so many
    callers at once cannot use up each other's and leave every answer empty."""
    _allowed(host, caller, workspace)  # a caller with no grant takes no turn
    with _COUNT:
        if _WAITING[0] >= QUEUE:
            raise Refused("SOURCE_UNAVAILABLE")
        _WAITING[0] += 1
    _stage(host, "queue")  # its seconds go to the lookup log with those of the other stages
    try:
        turn = _SEARCHING.acquire(timeout=WAIT)
    finally:
        _stage(host, None)
        with _COUNT:
            _WAITING[0] -= 1
    if not turn:
        raise Refused("SOURCE_UNAVAILABLE")
    try:
        return _search(host, caller, question, workspace, limit)
    finally:
        _SEARCHING.release()


def _search(host, caller, question, workspace, limit):
    began = time.monotonic()
    allowed, n = _allowed(host, caller, workspace), max(1, min(int(limit or LIMIT), MOST))
    own, rest, failed = [], [], []
    _stage(host, "question embedding")
    try:
        query = _meaning(host, _dated(host, question), True, began + TURN)
    except Exception:  # noqa: BLE001
        query = None
        failed.append("embedding")
    finally:
        _stage(host, None)

    def memory(host):
        if V7_WS not in allowed:
            return []
        found, partial = _memory(host, caller, question, query, allowed, n, began + END)
        if partial:
            failed.append("memory")
        return found

    def both(host, name, meaning, words, source):
        """Every eligible search is asked by meaning and by words, and the two rankings are fused. The words have their own limit
        (LIMITS, inside END); a ranking that cannot be read is named, and the other stands alone."""
        if query is None:
            return _fuse([], _by(began + END, words, source), n)
        ranked = []
        for read in (meaning, lambda: _by(began + END, words, source)):
            try:
                ranked.append(read())
            except Exception as error:  # noqa: BLE001
                ranked.append(None)
                problem = error
        if ranked == [None, None]:
            raise problem
        if None in ranked:
            failed.append(name)
        return _fuse(ranked[0] or [], ranked[1] or [], n)

    def v8(host, records):
        return both(host, "v8 records" if records else "v8 index", lambda: _v8(host, query, allowed, n * POOL, records),
                    lambda: _v8_words(host, question, allowed, n * POOL, records, began + END), "index")

    def notion(host):
        if V7_WS not in allowed:
            return []
        return both(host, "notion sections", lambda: _v7(host, query, allowed, n * POOL),
                    lambda: _v7_words(host, question, allowed, n * POOL, began + END), "notion")

    reads = (
        ("v8 index", own, lambda host: v8(host, False)),
        ("notion sections", rest, notion),
        ("v8 records", rest, lambda host: v8(host, True)),
        ("memory", rest, memory),
    )

    def run_lane(name, read):
        timed = Timed(host._host if isinstance(host, Timed) else host)
        timed.stage(name)
        try:
            return read(timed), timed
        except Exception:  # noqa: BLE001
            return None, timed
        finally:
            timed.stage(None)

    with ThreadPoolExecutor(max_workers=len(reads)) as workers:
        pending = [(name, lane, workers.submit(run_lane, name, read)) for name, lane, read in reads]
        for name, lane, future in pending:
            result, timed = future.result()
            if result is None:
                failed.append(name)
            else:
                lane.extend(result)
            if isinstance(host, Timed):
                for stage, elapsed in timed.spent.items():
                    host.spent[stage] = host.spent.get(stage, 0.0) + elapsed
                    host.parallel_stages.add(stage)
    held = _allowed(host, caller, workspace)  # again before the answer leaves
    current, owner_failed, truth_differ = _truth(host, caller, own + rest, held, began + END, question=question)
    every = _turns([p for p in own if p["ws"] in held], [p for p in [*rest, *current] if p["ws"] in held], n,
                   {p["ref"] for p in current if p.pop("asked", False) or _asked(question, p)})
    current_rows = [p for p in every if p.get("basis") != "superseded"]
    history = [p for p in every if p.get("basis") == "superseded"]
    found = [*current_rows[:n], *history[:max(0, n - min(n, len(current_rows)))]]
    superseded_history, seen_history = [], set()
    for p in every:
        candidates = []
        if p.get("basis") == "superseded":
            candidates.append({"ref": p.get("ref"), "date": p.get("edited"), "superseded_by": p.get("superseded_by")})
        candidates.extend({"ref": claim.get("source") or p.get("ref"), "date": claim.get("date"),
                           "superseded_by": claim.get("superseded_by")}
                          for claim in p.get("record_claims", ()) if claim.get("basis") == "superseded")
        for item in candidates:
            marker = (item.get("ref"), item.get("date"), json.dumps(item.get("superseded_by"), sort_keys=True))
            if marker not in seen_history:
                seen_history.add(marker)
                superseded_history.append(item)
    selected = {id(p) for p in found}
    least = min((p["score"] for p in current_rows[:n]), default=0)
    beyond = [{k: p[k] for k in ("ref", "title", "edited")} for p in current_rows if id(p) not in selected and not p.get("owner_current") and p["score"] >= least]
    _stage(host, "checked records")
    try:
        _mark(host, found, held)
    except Exception:  # noqa: BLE001
        failed.append("checked records")
    finally:
        _stage(host, None)
    try:
        failed.extend(_kept_from_before(host, found))
    except Exception:  # noqa: BLE001
        failed.append("source states")
    failed.extend(owner_failed)
    _stage(host, "live check")
    try:
        _current(host, found, began + END)
    finally:
        _stage(host, None)
    status = "partial" if failed else ("ok" if found else "empty")
    return {"status": status, "passages": found, "could_not_read": list(dict.fromkeys(failed)), "as_of": _now(), "beyond": beyond,
            "differ": truth_differ, "superseded_history": superseded_history}


_PAGE_ID = re.compile(r"(?i)(?<![0-9a-f])[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}(?![0-9a-f])")
_TICKET_MENTION = re.compile(r"(?<![A-Z0-9-])[A-Z][A-Z0-9]{0,9}-\d{1,7}(?![A-Z0-9-])")
_REPLACES = re.compile(r"\b(?:replaces|changed\s+from)\b", re.IGNORECASE)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH_WORD = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
# a date complete with day, month and year, or an explicit range of days
_DATE = re.compile(
    rf"(?i)\b(?:(?P<iso>\d{{4}}-\d{{2}}-\d{{2}})|(?P<nm>\d{{1,2}})/(?P<nd>\d{{1,2}})/(?P<ny>\d{{4}})"
    rf"|(?P<month>{_MONTH_WORD})\s+(?P<day>\d{{1,2}})(?:\s*[-–—]\s*(?P<end>\d{{1,2}}))?,?\s+(?P<year>\d{{4}})"
    rf"|(?P<day2>\d{{1,2}})\s+(?P<month2>{_MONTH_WORD}),?\s+(?P<year2>\d{{4}}))\b")
_WEEKDAY = re.compile(r"(?i)\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b")
_DATE_FIELDS = frozenset(("due", "day", "decided", "connected_on"))
_STATUS_VALUES = {
    "Task": ("To Do", "In Progress", "Done", "Open", "Closed", "Reopened", "Blocked", "Cancelled", "Canceled", "Resolved", "In Review", "Waiting", "Backlog", "Planned", "Active", "On Hold"),
    "Project": ("To Do", "In Progress", "Done", "Open", "Closed", "Active", "Paused", "On Hold", "Cancelled", "Canceled", "Complete", "Completed"),
    "Goal": ("To Do", "In Progress", "Done", "Open", "Closed", "Active", "Paused", "On Hold", "Cancelled", "Canceled", "Achieved", "Complete", "Completed"),
    "Decision": ("Proposed", "Approved", "Rejected", "Accepted", "Superseded", "Replaced", "Active", "Inactive", "Open", "Closed"),
    "Commitment": ("Open", "Closed", "Done", "Pending", "In Progress", "Cancelled", "Canceled"),
}


def _dates(line):
    """-> (start of the span, its end, first day, last day) of each complete date, the days as ISO text."""
    for m in _DATE.finditer(line):
        try:
            if m["iso"]:
                first = last = datetime.date.fromisoformat(m["iso"])
            elif m["nm"]:
                first = last = datetime.date(int(m["ny"]), int(m["nm"]), int(m["nd"]))
            else:
                year, month = int(m["year"] or m["year2"]), _MONTHS.index((m["month"] or m["month2"])[:3].casefold()) + 1
                first = datetime.date(year, month, int(m["day"] or m["day2"]))
                last = datetime.date(year, month, int(m["end"])) if m["end"] else first
        except ValueError:
            continue
        yield m.start(), m.end(), first.isoformat(), last.isoformat()


def _span(first, last):
    return first if first == last else f"{first}..{last}"


def _same_value(field, old, current):
    """Whether `old`, as read from a line, says what the record says. A record date that is no date says nothing."""
    if field in _DATE_FIELDS:
        day = str(current)[:10]
        first, _, last = old.partition("..")
        return not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or first <= day <= (last or first)
    return old.casefold() == str(current).casefold()


def _identity_tokens(passage):
    """Only explicit record keys, page ids, or a direct source ref count as identity."""
    body = " ".join(str(passage.get(k) or "") for k in ("title", "heading", "text"))
    keys = set(_TICKET_MENTION.findall(body))
    ref = str(passage.get("ref") or "")
    if ref.startswith("jira:") and _TICKET.fullmatch(ref.partition(":")[2]):
        keys.add(ref.partition(":")[2])
    pages = {value.replace("-", "").casefold() for value in _PAGE_ID.findall(body)}
    if ref.startswith("notion:"):
        pages.add(ref.partition(":")[2].replace("-", "").casefold())
    return keys, pages


def _explicit_identity(passage):
    keys, pages = _identity_tokens(passage)
    body = " ".join(str(passage.get(k) or "") for k in ("title", "heading", "text"))
    return bool(keys or _PAGE_ID.search(body))


def _number(record):
    """A record's ticket number; its key, which for a record of the graph is a hash, only when it has none."""
    return str(record.get("ticket") or record.get("key") or "")


def _record_ref(record):
    source, key = str(record.get("source") or ""), str(record.get("key") or "")
    if source.startswith("jira:") and key:
        return f"jira:{_number(record)}"
    if source.startswith("notion:") and key:
        return f"notion:{key.replace('-', '')}"
    if source and key:
        return f"{source}:{key}"
    return source


def _tokens(record):
    """The record's key and id, as they may stand in a text."""
    ident = str(record.get("id") or "")
    return [t for t in dict.fromkeys((ident, ident.rsplit(":", 1)[-1], str(record.get("key") or ""), str(record.get("ticket") or ""))) if t]


def _word(token):
    return rf"(?<![\w-]){re.escape(token)}(?![\w-])"


@functools.lru_cache(maxsize=8192)  # more patterns than re's own cache holds: one of each record's tokens and title
def _compiled(pattern):
    return re.compile(pattern)


def _on(record, text):
    return any(token in text and _compiled(_word(token)).search(text) for token in _tokens(record))


def _name_pattern(record):
    words = str(record.get("name") or "").split()
    return r"(?i)(?<!\w)" + r"\s+".join(map(re.escape, words)) + r"(?!\w)" if words else None


def _titled(record, text):
    """The full title, of three words at least: enough to say a text is older, never that it is wrong."""
    words = str(record.get("name") or "").split()
    return bool(len(words) >= 3 and words[0].casefold() in text.casefold() and re.search(_name_pattern(record), text))


def _body(passage):
    return "\n".join(str(passage.get(k) or "") for k in ("title", "heading", "text"))


def _face(passage):
    """-> what is matched against every record, made once: (the passage's ref, its text, that text folded, the page ids in it)."""
    body = _body(passage)
    return passage.get("ref"), body, body.casefold(), {x.replace("-", "").casefold() for x in _PAGE_ID.findall(body)}


def _sought(record):
    """-> what a passage is searched for, made once: (ref, page id, key and id tokens, first word and pattern of a long title)."""
    words = str(record.get("name") or "").split()
    return (_record_ref(record), str(record.get("id") or "").rsplit(":", 1)[-1].replace("-", "").casefold(), _tokens(record),
            words[0].casefold() if len(words) >= 3 else None, _name_pattern(record))


def _tied(seen, sought):
    """Tied by key, id or ref: it stands in the passage, or the passage is the record's own source. Or by the full title."""
    (ref, body, folded, pages), (own, ident, tokens, first, name) = seen, sought
    return (ref == own or ident in pages or any(x in body and _compiled(_word(x)).search(body) for x in tokens),
            bool(first is not None and first in folded and _compiled(name).search(body)))


def _line_values(line, record, others=()):
    """-> {field: value} that one line states of this record and of no other, when it says nothing else: beside the record's
    key and name, one date and one status, only the words listed here may stand. A date is a field's only when the line
    names it: "due:", "deadline is", or "due" right before it. Any other word may change the meaning, and the line is then
    not read."""
    if "?" in line or not _on(record, line):
        return {}
    tokens, ref = _tokens(record), _record_ref(record)
    if any(_record_ref(o) != ref and (_on(o, line) or _titled(o, line)) for o in others) or set(_TICKET_MENTION.findall(line)) - set(tokens):
        return {}
    rest = re.sub(_name_pattern(record), " ", line) if _name_pattern(record) else line
    for token in sorted(tokens, key=len, reverse=True):
        rest = re.sub(_word(token), " ", rest)
    rest = _WEEKDAY.sub(" ", rest)
    kind, fields, values = record.get("kind"), [f.removesuffix("[]") for f in FIELDS.get(record.get("kind"), ())], {}
    date_field, dates = next((f for f in fields if f in _DATE_FIELDS), None), list(_dates(rest))
    if date_field and len(dates) == 1:
        start, end, first, last = dates[0]
        label = r"due(?:\s+date)?|deadline" if date_field == "due" else date_field.replace("_", r"\s+")
        bare = "due" if date_field == "due" else label
        if named := re.search(rf"(?i)(?<![\w-])(?:(?:{label})\s*(?::|\bis\b)|{bare})\s*$", rest[:start]):
            values[date_field], rest = _span(first, last), f"{rest[:named.start()]} {rest[end:]}"
    vocabulary = sorted({*_STATUS_VALUES.get(kind, ()), str(record.get("status") or "")} - {""}, key=len, reverse=True)
    if "status" in fields and vocabulary:
        found = list(re.finditer(rf"(?i)(?<![\w-])(?:{'|'.join(map(re.escape, vocabulary))})(?![\w-])", rest))
        if len(found) == 1 and (re.search(r"(?i)\bstatus\b", rest) or any(  # or: key, "is" or a colon, value, end of clause
                re.search(rf"{_word(token)}\s*(?::|\bis\b)\s*(?i:{re.escape(found[0][0])})\s*(?=$|[.;,|)!])", line) for token in tokens)):
            values["status"], rest = found[0][0], f"{rest[:found[0].start()]} {rest[found[0].end():]}"
    allowed = {"is", "has", "status", "of", str(kind).casefold()}
    if any(word.casefold() not in allowed for word in re.findall(r"\w+", rest)):
        return {}
    return values


def _lines_of(passage):
    return [x for x in _body(passage).splitlines() if x.strip()]


def _record_owner(record):
    prefixes = OWNERS.get(record.get("kind"), ())
    source = str(record.get("source") or "")
    return source if any(source.startswith(prefix) for prefix in prefixes) else ""


def _owner_passage(record, related):
    owner = _record_owner(record)
    ref, version = _record_ref(record), record.get("source_version")
    if not owner or not ref:
        return None
    fields = [f.removesuffix("[]") for f in FIELDS.get(record.get("kind"), ())]
    details = [f"{field}: {record[field]}" for field in fields if record.get(field) not in (None, "", "unknown", [])]
    text = "\n".join([str(record.get("name") or _number(record) or record.get("kind") or "record"), *details])
    return {"ref": ref, "source": ref.partition(":")[0], "ws": record.get("ws"), "title": record.get("name") or _number(record) or "record",
            "heading": "Current owner record", "text": text, "more": False, "edited": version or "", "score": max((p.get("score", 0) for p in related), default=0),
            "basis": "confirmed" if version else "unknown", "owner": ref, "owner_current": True,
            "conflicts": list(record.get("conflicts", ())), "missing": [] if version else ["owner revision"],
            "why_it_matters": "the owning source decides the current record value"}


def _replacement_rows(host, ws, owner):
    """What the owner's own held text says it replaces; never fetches another source or indexes a new one."""
    try:
        with _own(host) as db:
            return db.execute("SELECT text, edited FROM passage WHERE ws = ? AND ref = ?", (ws, owner)).fetchall()
    except sqlite3.Error:
        return []


def _truth(host, caller, passages, allowed, until, records=None, question=""):
    """Resolve exact same-workspace record references against one held, merged graph read before final ranking."""
    candidates = list(passages)
    if not candidates and not _TICKET_MENTION.search(question.upper()):
        return [], [], []
    if records is None:
        _stage(host, "owner records")
        try:
            if time.monotonic() >= until:
                raise TimeoutError("owner")
            held = _by(until, lambda: graph._graph(host, caller, frozenset(allowed)), "graph")
            records = list(held.records.values())
        except Exception:  # noqa: BLE001
            failed = sorted({f"jira:{key}" for p in passages for key in _identity_tokens(p)[0]})
            for p in passages:
                if _explicit_identity(p):
                    p.update(basis="unknown", owner="unknown", missing=["owner could not be read"],
                             why_it_matters="the owner was unavailable within the search time limit")
                else:
                    p.update(basis="unverified", owner="unknown", why_it_matters="no held record identity was established")
            return [], failed, []
        finally:
            _stage(host, None)
    else:
        records = list(records)
    sought, matched, keyed = {}, {}, set()  # sought: by workspace; keyed: (passage, record) tied by more than a title
    for record in records:
        if record.get("kind") in OWNERS:  # a Page, Company, Evidence or other kind that no source owns has no owner that could be unread
            sought.setdefault(record.get("ws"), []).append((record, _sought(record)))
    for p in candidates:
        seen, matched[id(p)] = _face(p), []
        for record, what in sought.get(p.get("ws"), ()):
            by_key, by_title = _tied(seen, what)
            if by_key or by_title:
                matched[id(p)].append(record)
                if by_key:
                    keyed.add((id(p), record["id"]))
    by_record = {}
    for p in candidates:
        for record in matched[id(p)]:
            by_record.setdefault(record["id"], (record, []))[1].append(p)
    guessed = set()
    if question:
        records = records + _done_cards(host, allowed, records)
        unheld = set(_TICKET_MENTION.findall(question.upper())) - {r.get("ticket") for r in records}
        if unheld:
            try:
                records += _by(until, lambda: _asked_cards(host, allowed, unheld), "tickets")
            except Exception:  # noqa: BLE001
                pass
    meant, last = _meant(question, records, guessed), sorted(candidates, key=lambda p: -p["score"])[:LIMIT][-1:]  # a ticket no passage led to stands after one that was found
    by_record.update({r["id"]: (r, []) for r in records if r["id"] in meant and r["id"] not in by_record})

    current, differ, failed, older, newer = [], [], [], {}, set()  # newer: the owner's text against its record
    resolved = {id(p): [] for p in passages}
    for record, related in by_record.values():
        record_owner = _record_owner(record)
        owner_ref, owner_day = _record_ref(record), str(record.get("source_version") or "")[:10]
        owner_day = owner_day if re.fullmatch(r"\d{4}-\d{2}-\d{2}", owner_day) else ""
        owner_item = _owner_passage(record, related or last) if record_owner else None
        if owner_item:
            owner_item["asked"] = record["id"] in meant
            current.append(owner_item)
        unknown_owner = not owner_item or not owner_day
        if unknown_owner:
            failed.append(owner_ref or "owner")

        title = str(record.get("name") or _number(record) or record.get("id"))
        stated = []  # (what the owner's text says it replaces, the day it says so)
        if not unknown_owner:
            _stage(host, "replacement statements")
            try:
                for body, edited in _replacement_rows(host, record.get("ws"), owner_ref):
                    for line in str(body or "").splitlines():
                        for said in _REPLACES.finditer(line):
                            after = line[said.end():].lstrip(" :")
                            date = next((_span(a, b) for start, _, a, b in _dates(after) if start == 0), None)
                            word = next((v for v in _STATUS_VALUES.get(record.get("kind"), ())
                                         if re.match(rf"(?i){re.escape(v)}(?![\w-])", after)), None)
                            stated += [(value.casefold(), str(edited or "")[:10]) for value in (date, word) if value]
            finally:
                _stage(host, None)
        field_sources = {}
        for p in related:
            passage_day = str(p.get("edited") or "")[:10]
            passage_day = passage_day if re.fullmatch(r"\d{4}-\d{2}-\d{2}", passage_day) else ""
            if not unknown_owner and passage_day and passage_day < owner_day:
                if owner_day > older.get(id(p), {}).get("date", ""):
                    older[id(p)] = {"ref": owner_ref, "date": owner_day}
            if (id(p), record["id"]) not in keyed:
                continue
            for line in _lines_of(p):
                vals = _line_values(line, record, matched[id(p)])
                if unknown_owner:
                    for field, value in vals.items():
                        field_sources.setdefault(field, {}).setdefault(p.get("ref"), value)
                    continue
                if not passage_day or not _on(record, line):
                    continue
                marks = {field: (value, {"ref": owner_ref, "date": owner_day}) for field, value in vals.items()
                         if passage_day < owner_day and record.get(field) not in (None, "") and not _same_value(field, value, record[field])}
                alone = not any(_record_ref(o) != owner_ref and _on(o, line) for o in matched[id(p)])
                dates = [_span(a, b) for _, _, a, b in _dates(line)]
                # The ticket's own text, edited since the record was read, says otherwise: neither stands alone.
                if p.get("ref") == owner_ref and passage_day >= owner_day:
                    for field, value in vals.items():
                        if record.get(field) in (None, "") or _same_value(field, value, record[field]):
                            continue
                        newer.add(id(p))
                        conflict = {"field": field, "value": value, "source": owner_ref, "date": passage_day}
                        if conflict not in owner_item["conflicts"]:
                            owner_item["conflicts"].append(conflict)
                            differ.append({"about": title, "field": field, "values": [
                                {"value": record[field], "source": owner_ref, "date": owner_day},
                                {"value": value, "source": owner_ref, "date": passage_day}]})
                for field, value in vals.items():
                    when = next((day for old, day in stated if old == value.casefold() and day > passage_day), None)
                    if when:
                        marks.setdefault(field, (value, {"ref": owner_ref, "date": when}))
                for field, (value, replacement) in marks.items():
                    resolved[id(p)].append({"record": title, "record_ref": owner_ref, "kind": record.get("kind"), "field": field,
                                            "value": value, "line": line, "basis": "superseded", "owner": owner_ref,
                                            "source": p.get("ref", "unknown"), "date": passage_day, "superseded_by": replacement})
                # A newer memory that says it replaces a value is evidence against the owner, not authority over it.
                if p.get("source") == "memory" and passage_day > owner_day and alone and _REPLACES.search(line):
                    words = [w for w in _STATUS_VALUES.get(record.get("kind"), ()) if re.search(rf"(?i)(?<![\w-]){w}(?![\w-])", line)]
                    for field, found in (("due", dates), ("status", words)):
                        differing = [x for x in found if record.get(field) and not _same_value(field, x, record[field])]
                        if len(differing) != 1:
                            continue
                        conflict = {"field": field, "value": differing[0], "source": p.get("ref", "memory"), "date": passage_day}
                        if conflict not in owner_item["conflicts"]:
                            owner_item["conflicts"].append(conflict)
                        differ.append({"about": title, "field": field, "values": [
                            {"value": record[field], "source": owner_ref, "date": owner_day},
                            {"value": differing[0], "source": p.get("ref", "memory"), "date": passage_day}]})

        if unknown_owner:
            for p in related:
                p.update(basis="unknown", owner=owner_ref or "unknown", missing=["current owner"],
                         why_it_matters="the current owner could not be established")
            for field, values in field_sources.items():
                if len(set(values.values())) > 1:
                    differ.append({"about": str(record.get("name") or _number(record) or record.get("id")), "field": field,
                                   "values": [{"value": value, "source": src,
                                               "date": next((p.get("edited", "")[:10] or "unknown" for p in related if p.get("ref") == src), "unknown")}
                                              for src, value in values.items()]})
        elif record.get("conflicts"):
            for conflict in record["conflicts"]:
                differ.append({"about": str(record.get("name") or _number(record) or record.get("id")), "field": conflict["field"],
                               "values": [{"value": record.get(conflict["field"], "unknown"), "source": owner_ref, "date": owner_day or "unknown"},
                                          {"value": conflict["value"], "source": conflict["source"], "date": conflict["date"]}]})
    for p in passages:
        related_records = matched.get(id(p), [])
        claims = p["record_claims"] = resolved[id(p)]
        if id(p) in older:
            p["older_than"] = older[id(p)]
        text_lines, marked = [x for x in str(p.get("text") or "").splitlines() if x.strip()], {c["line"] for c in claims}
        # the value is marked, not the passage: only a passage that is nothing but such lines goes to history
        if claims and text_lines and not p.get("more") and all(x in marked for x in text_lines):
            p.update(basis="superseded", owner=claims[0]["owner"], superseded_by=claims[0]["superseded_by"],
                     why_it_matters="this older value remains as record history")
            continue
        if not related_records:
            p.update(basis="unverified", owner="unknown", why_it_matters="no same-workspace record identity was established")
            continue
        own = [r for r in related_records if _record_ref(r) == p.get("ref")]
        judged = own or related_records
        first = judged[0]
        if any(not _record_owner(r) or not r.get("source_version") for r in judged):
            p.update(basis="unknown", owner=_record_ref(first) or "unknown", missing=["current owner"],
                     why_it_matters="the current owner could not be established")
        elif (not claims and id(p) not in newer and own
              and str(p.get("edited") or "")[:10] >= str(first.get("source_version"))[:10]):
            p.update(basis="confirmed", owner=_record_ref(first), why_it_matters="the owning source states this record value")
        else:
            why = (f"edited before the date of {older[id(p)]['ref']}, {older[id(p)]['date']}" if id(p) in older
                   else "states a value the owner record does not have" if id(p) in newer
                   else "the passage is tied to the record but is not its current owner")
            other_page = str(p.get("ref")).startswith("notion:") and _record_ref(first).startswith("notion:") and p["ref"] != _record_ref(first)
            p.update(basis="inferred" if other_page and id(p) not in newer and id(p) not in older else "unverified",
                     owner=_record_ref(first) or "unknown", why_it_matters=why)
    # Which ticket is meant is settled before any ticket is confirmed: by number, or by one whole name.
    named = meant - guessed
    numbered = {r["id"] for r in records if r.get("ticket") in set(_TICKET_MENTION.findall(question.upper()))}
    settled = named if named and (len(named) == 1 or named <= numbered) else set()
    if question and (meant or _OF_A_TASK.search(question)):
        sure = {_record_ref(r) for r in records if r["id"] in settled}
        why = (f"more than one ticket fits the question ({', '.join(sorted(_record_ref(r) for r in records if r['id'] in named))}): none is confirmed"
               if len(named) > 1 and not settled else "the question does not settle that this ticket is the one meant")
        for p in [*passages, *current]:
            if p.get("basis") == "confirmed" and str(p.get("ref")).startswith("jira:") and p["ref"] not in sure:
                p.update(basis="inferred", why_it_matters=why)
    return current, list(dict.fromkeys(failed)), differ


# ---------------------------------------------------------------------------------------------- brain_read
def _day(text, today):
    if not _DAY.match(text):
        raise Refused("UNKNOWN_REF")
    base = datetime.date.fromisoformat(today if text.startswith("today") else text)
    return base + datetime.timedelta(days=int(text[5:] or 0) if text.startswith("today") else 0)


def _where(host, ref, held=None):
    """-> (workspace, meta) of a ref, from what is held, before anything of it is read. Hidden or unknown: UNKNOWN_REF."""
    kind, _, ident = ref.partition(":")
    held = held or _held(host)
    project = held.listed.get(f"jira:project {ident.rpartition('-')[0]}", ("", "")) if kind == "jira" else ("", "")
    if ref in held.shut or project[1] == "out":
        raise Refused("UNKNOWN_REF")
    if kind == "jira" and _TICKET.match(ident) and ref in held.docs:  # held: its workspace is the one load.py gave it
        return held.docs[ref], False
    if kind == "notion":
        with _v7db(host) as db:
            parents, _, marked = _v7_rows(host, db)
            served = db.execute("SELECT 1 FROM page WHERE id = ? AND EXISTS (SELECT 1 FROM passage WHERE page = ?)", (ident, ident))
            served = served.fetchone() is not None  # V7's node table lists every page its login sees; it serves fewer
        owner, ws, use = _owner(parents, marked, ident, held)
        if owner == "v8" and ws:
            return ws, use == "meta"
        if owner == "v7" and served:
            return V7_WS, False
    elif kind == "drive" and (ref in held.docs or held.listed.get(ref, ("",))[0]):
        return held.docs.get(ref) or held.listed[ref][0], held.listed.get(ref, ("", ""))[1] == "meta"
    raise Refused("UNKNOWN_REF")


def _seen(host, ws, ref, children, allowed):
    """Only the parents and children whose workspace the caller holds. A ticket that is not held, as a finished one, has the
    workspace of the ticket that names it when both are of one project."""
    held, out = _held(host), []
    for c in children:
        try:
            space = _where(host, c["ref"], held)[0]
        except Refused:
            sister = c["ref"].startswith("jira:") and c["ref"].rpartition("-")[0] == ref.rpartition("-")[0]
            space = ws if sister and c["ref"] not in held.shut else None
        if space and sources.workspace(None, c["title"], default=space) in allowed:
            out.append({**c, "title": _hide(c["title"])})
    return out


def _jira(host, key):
    fields = "summary,status,description,comment,parent,subtasks,duedate,updated"
    f = host.jira(f"/rest/api/3/issue/{key}", {"fields": fields}).get("fields", {})
    kids, dated, children = [s["key"] for s in f.get("subtasks", [])], {}, []
    if kids:
        params = {"jql": f"key in ({','.join(kids)})", "maxResults": 100, "fields": "summary,status,duedate"}
        dated = {i["key"]: i.get("fields", {}) for i in reading.jira_search(host, params, max_pages=1, limit_error=None)}
    if p := f.get("parent"):
        children.append({"ref": f"jira:{p['key']}", "title": p.get("fields", {}).get("summary", ""), "status": "parent"})
    for k in sorted(kids, key=lambda k: (not dated.get(k, {}).get("duedate"), dated.get(k, {}).get("duedate") or "", k)):
        d = dated.get(k, {})
        status = (d.get("status") or {}).get("name", "")
        children.append({"ref": f"jira:{k}", "title": d.get("summary", ""), "status": status, "due": d.get("duedate") or ""})
    notes = [f"{c.get('created', '')[:10]}: {_adf(c.get('body'))}" for c in (f.get("comment") or {}).get("comments", [])]
    text = f"{key} {f.get('summary', '')}\nStatus: {(f.get('status') or {}).get('name', '')}\nDue: {f.get('duedate') or 'none'}\n\n"
    text += _adf(f.get("description")) + ("\n\nComments:\n" + "\n".join(notes) if notes else "")
    return {"source": "jira", "title": f.get("summary", ""), "edited": f.get("updated", ""), "text": text, "children": children,
            "status": (f.get("status") or {}).get("name") or "unknown", "due": f.get("duedate"), "due_basis": "confirmed"}  # read just now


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


def _flat(sections):
    return "\n\n".join(f"## {h}\n{t}" if h else t for h, t in sections)


def _notion_text(host, ident, page, top, allowed, path=()):
    """-> (text, [(child id, title)], workspaces of the sections) of a page from its top blocks. A split page gives its kept
    text, then its sections, in the manifest's order; a section that cannot be read is said to be missing."""
    row = page.get("parent", {}).get("type") in ("data_source_id", "database_id")
    props = [("line", x) for x in _props(page)] if row else []
    manifest = next((m for m in map(_manifest, top) if m), None)
    if not manifest:
        sections, kids = _cut([*props, *_lines(host, ident, 0, top)])
        return _flat(sections), kids, set()
    segments = manifest.get("segments")
    segments = [s for s in segments if isinstance(s, dict)][:SECTIONS] if isinstance(segments, list) else []
    plain = lambda value: str(value).replace("-", "")
    own = {plain(b["id"]): b for b in top}
    named = [plain(s.get("page_id")) for s in segments if s.get("type") == "child"]
    fragments = [[plain(i) for i in s.get("block_ids") or ()] for s in segments if s.get("type") == "master"]
    skip = {plain(e.get("id")) for e in manifest.get("excluded_blocks") or () if isinstance(e, dict)}
    skip |= set(named) | {i for f in fragments for i in f}
    kept = lambda blocks: _flat(_cut([x for x in _lines(host, ident, 0, blocks) if not (x[0] == "line" and x[1].startswith(NAV))])[0])
    rest = [b for i, b in own.items() if i not in skip]
    out, spaces, number = [_flat(_cut(props)[0]), kept(rest)], set(), 0
    kids = [(i, b["child_page"].get("title", "")) for i, b in own.items() if b.get("type") == "child_page" and i not in named]
    before = _stage(host, "sections")
    for s in segments:
        if s.get("type") == "master":
            out.append(kept([own[i] for i in (plain(x) for x in s.get("block_ids") or ()) if i in own]))
        if s.get("type") != "child":
            continue
        number, key, name = number + 1, plain(s.get("page_id")), ""
        try:
            if key not in own or own[key].get("type") != "child_page" or key in (*path, ident) or len(path) >= LEVELS:
                raise ValueError("section")
            space, meta = _where(host, f"notion:{key}")  # as a direct read: out, stored chain, workspace
            if space not in allowed:
                raise Refused("UNKNOWN_REF")
            sub = host.notion(f"pages/{key}")
            title = _title(sub)
            if sources.workspace(None, title, default=space) not in allowed or sub.get("in_trash") or sub.get("archived"):
                raise Refused("UNKNOWN_REF")
            name = title  # only now may it be named
            body, below, more = ("", [], set()) if meta else _notion_text(host, key, sub, list(_blocks(host, key)), allowed, (*path, ident))
            space = sources.workspace(None, title, body, default=space)
            if space not in allowed:
                name = ""  # its text puts it in a workspace the caller does not hold
                raise Refused("UNKNOWN_REF")
            out.append(f"# {title}\n\n{body}".rstrip())
            kids, spaces = kids + below, spaces | more | {space}
        except Exception:  # noqa: BLE001  said, never skipped; a hidden page is not named
            out.append(f"[Section {number} of {len(named)}{f', {name},' if name else ''} is missing: it cannot be read]")
    _stage(host, before)
    return "\n\n".join(x for x in out if x), kids, spaces


def _shown(host, held, ref, title, allowed):
    """-> the workspace of a ref for this caller, by the checks of a direct read; None when it is not to be given."""
    try:
        ws = _where(host, ref, held)[0]
    except Refused:
        return None
    ws = sources.workspace(None, title, default=ws)
    return ws if ws in allowed else None


def _recent(host, allowed):
    """What changed in the last RECENT days, newest first: decisions and listed pages from the text index, tickets that
    became Done or changed their due date from Jira. An entry is given only after it was read live, as a direct read; of a page
    not edited since its text was last read here only the page itself is read, and the workspace its text gave it is used."""
    today = datetime.date.fromisoformat(host.today())
    since, held = (today - datetime.timedelta(days=RECENT)).isoformat(), _held(host)
    found, notes = [], []  # found: (day, ref, stored title, what to say of the live title)

    with _own(host) as db:
        judged = {r: (edited, given, ws) for r, edited, given, ws in db.execute("SELECT ref, edited, given, ws FROM judged")}
        docs = db.execute("SELECT ref, title, edited, src FROM doc WHERE ref LIKE 'notion:%' AND edited >= ?", (since,)).fetchall()
        for ref, title, edited, src in docs:
            if src.startswith("notiondb:"):  # of the tables' rows, only decisions
                body = "\n".join(t for (t,) in db.execute("SELECT text FROM passage WHERE ref = ? ORDER BY id", (ref,)))
                decided = re.search(r"(?m)^Decision Date: (\S+)", body)
                status = re.search(r"(?m)^Status: (.+)$", body)
                status = status[1].strip() if status else "no status"
                if not decided or status.casefold() == "deleted":
                    continue
                said = f"decision, {status}, decided {decided[1][:10]}: {{}}"
            else:
                said = "page changed: {}"
            if not _is_list(ref.partition(":")[2]):
                found.append((edited[:10], ref, title, said))
    projects = sorted(r.split()[-1] for r, (_, use) in held.listed.items() if r.startswith("jira:project ") and use in ("load", "text"))
    projects = [p for p in projects if _PROJECT.match(p)]
    try:
        params = {"jql": f"project in ({','.join(projects)}) AND updated >= -{RECENT}d ORDER BY updated DESC",
                  "maxResults": 100, "fields": "summary,status,duedate,statuscategorychangedate", "expand": "changelog"}  # fmt: skip
        for issues in reading.jira_pages(host, params, max_pages=PAGES if projects else 0, limit_error=None):
            for issue in issues:
                f, key = issue.get("fields", {}), issue["key"]
                title, ref = f.get("summary", ""), f"jira:{key}"
                done = str(f.get("statuscategorychangedate") or "")[:10]
                if ((f.get("status") or {}).get("statusCategory") or {}).get("key") == "done" and done >= since:
                    found.append((done, ref, title, f"ticket done: {key} {{}}"))
                moves = [(h["created"], x) for h in (issue.get("changelog") or {}).get("histories", [])
                         for x in h.get("items", []) if x.get("field") == "duedate" and h["created"][:10] >= since]  # fmt: skip
                if moves:
                    when, x = max(moves, key=lambda m: m[0])
                    said = f"due date changed, {x.get('from') or 'none'} to {x.get('to') or 'none'}: {key} {{}}"
                    found.append((when[:10], ref, title, said))
    except Exception:  # noqa: BLE001
        notes.append("Tickets could not be read.")
    lines, spaces, live, new = [], set(), {}, []  # new: rows for `judged`
    # live: ref -> (title, workspace), or None when it is not to be given
    ordered = sorted(found, key=lambda i: i[0], reverse=True)
    checks, shown = [], []
    for _, ref, title, _ in ordered:
        ws = _shown(host, held, ref, title, allowed)
        shown.append(bool(ws))
        if not ws or ref in live:
            continue
        if len(live) == PROVED:
            notes.append("Older changes are not shown.")
            break
        live[ref] = None
        checks.append((ref, title, ws))

    def check(ref, title, ws):
        timed = Timed(host._host if isinstance(host, Timed) else host)
        try:  # what it says now decides, as in a direct read
            kind, _, ident = ref.partition(":")
            began, (edited, given, was) = time.time(), judged.get(ref, ("", "", ""))
            got = _original(timed, None, kind, ident, allowed, kind == "notion" and _where(host, ref, held)[1], edited if given == ws else "")
            now = sources.workspace(None, got["title"], got["text"], default=was if got.get("same") else ws)
            if got.get("whole") and got["edited"] and began - datetime.datetime.fromisoformat(
                got["edited"].replace("Z", "+00:00")
            ).timestamp() > SETTLED:
                new.append((ref, got["edited"], ws, now))
            result = (got["title"], now) if {now} | got.get("spaces", set()) <= allowed else None
        except Exception:  # noqa: BLE001
            result = None
            failed = True
        else:
            failed = False
        timed.stage("recent")
        return ref, result, failed, timed

    if checks:
        _stage(host, None)  # The parallel page and block sums are children of this recent span, not its elapsed time.
        with ThreadPoolExecutor(max_workers=min(3, len(checks))) as workers:
            pending = [workers.submit(check, ref, title, ws) for ref, title, ws in checks]
            for future in pending:
                ref, result, failed, timed = future.result()
                live[ref] = result
                if failed:
                    notes += [] if "Some changes could not be checked." in notes else ["Some changes could not be checked."]
                if isinstance(host, Timed):
                    host.requests += timed.requests
                    for stage, elapsed in timed.spent.items():
                        if stage != "recent":
                            host.spent[stage] = host.spent.get(stage, 0.0) + elapsed
                            host.parallel_stages.add(stage)
        _stage(host, "recent")
    if new:
        try:
            with _own(host) as db, db:
                db.executemany("INSERT OR REPLACE INTO judged VALUES (?, ?, ?, ?)", new)
                db.execute("DELETE FROM judged WHERE ref NOT IN (SELECT ref FROM doc)")
        except sqlite3.Error:  # the next one reads their text again
            pass
    for (day, ref, _, said), may_show in zip(ordered, shown):
        if may_show and live.get(ref):
            title, ws = live[ref]
            lines.append(f"{day} [{ws}] {said.format(title)} ({ref})")
            spaces.add(ws)
    head = f"Changes since {since}. Pages and decisions as of the last index pass; only what the brain holds is listed."
    text = "\n".join([head, *notes, *(lines or ["Nothing found."])])
    return {"source": "changes", "title": f"Changes since {since}", "edited": today.isoformat(), "text": text, "spaces": spaces}


def _original(host, caller, kind, ident, allowed, meta, known=""):
    """`known`: the edit time of a page whose text need not be read again when it still has that time."""
    _stage(host, "recent" if kind == "recent" else "page")  # "page" is also a file, a ticket, a calendar or a memory
    if kind == "notion":
        page = host.notion(f"pages/{ident}")
        if meta:  # a meta row: title and date only
            return {"source": "notion", "title": _title(page), "edited": page.get("last_edited_time", ""), "text": ""}
        if known and page.get("last_edited_time") == known:
            return {"title": _title(page), "text": "", "same": True}
        _stage(host, "blocks")
        top = list(_blocks(host, ident))
        text, kids, spaces = _notion_text(host, ident, page, top, allowed)
        children = [{"ref": f"notion:{k}", "title": t} for k, t in kids]
        return {"source": "notion", "title": _title(page), "edited": page.get("last_edited_time", ""), "text": text,
                "children": children, "spaces": spaces, "whole": not any(map(_manifest, top))}  # fmt: skip
    if kind == "drive":
        got = reading.drive_read(host, ident)
        return {"source": "drive", "title": got.get("title", ""), "edited": got.get("edited", ""), "text": "" if meta else got.get("text", "")}
    if kind == "jira":
        return _jira(host, ident)
    if kind == "calendar":
        return _calendar(host, ident, allowed)
    if kind == "recent":
        return _recent(host, allowed)
    if kind == "history":
        lines, missing = [], False
        for version in host.memory_history(caller, ident):
            if version.get("missing"):
                missing = True
            elif version.get("status") in ("in force", "replaced"):
                value = version.get("text") or ""
                if sources.workspace(None, value, default=V7_WS) not in allowed:
                    missing = True
                    continue
                lines.append(
                    f"{version['status']} — {version.get('day') or 'unknown date'} "
                    f"({version.get('source') or 'unknown source'}): {value}"
                )
            else:
                missing = True  # unknown status (including revoked) never carries text out
        if missing:
            lines.append("A prior version is missing.")
        return {"source": "memory", "title": ident, "edited": host.today(),
                "text": "\n\n".join(lines) or "Nothing stored answers this."}
    until = time.monotonic() + END
    try:
        query = _meaning(host, _dated(host, ident), True, time.monotonic() + TURN)
    except Exception:  # noqa: BLE001  the words of the question then choose
        query = None
    found, missing = _nearest(host, caller, ident, query, allowed, until)
    lines = [f"{m.get('day', '')} ({m.get('source', '')}): {m['text']}" for _, m in found[:READ_MEMORIES]]
    if missing or query is None:
        lines.append("Not every memory could be compared with the question by meaning.")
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
    if ref == "recent:":
        ref = "recent"
    if kind not in ("notion", "drive", "jira", "calendar", "memory", "history", "recent"):
        raise Refused("UNKNOWN_REF")
    try:
        ws, meta = (None, False) if kind in ("calendar", "recent") else (V7_WS, False) if kind in ("memory", "history") else _where(host, ref)
    except Refused:
        card = _asked_cards(host, allowed, {ident}) if kind == "jira" and _TICKET.match(ident) else []
        if not card:
            raise
        ws, meta = card[0]["ws"], False
    if ws is not None and ws not in allowed:
        raise Refused("UNKNOWN_REF")  # another workspace's ref is as unknown as a hidden one
    try:
        got = _original(host, caller, kind, ident, allowed, meta)
    except Exception as e:  # noqa: BLE001
        raise e if isinstance(e, Refused) else Refused("SOURCE_UNAVAILABLE") from None
    _stage(host, None)
    if kind in ("notion", "drive", "jira"):  # what it says now decides too, for one that nothing else files
        ws = sources.workspace(None, got["title"], got["text"], default=ws)
    got.pop("whole", None)  # for `recent`: a split page's sections have edit times of their own
    spaces = got.pop("spaces", set()) | ({ws} if ws else set())
    if not spaces <= _allowed(host, caller):  # again before the answer leaves
        raise Refused("UNKNOWN_REF")
    if "children" in got:
        got["children"] = _seen(host, ws, ref, got["children"], allowed)
    if kind not in ("history", "calendar", "recent"):
        original = got.get("text", "")
        evidence = _passage(ref, kind, ws or V7_WS, got.get("title", ""), "", (original, len(original) > SHOWN),
                            got.get("edited", ""), 0)
        _, owner_failed, differ = _truth(host, caller, [evidence], set(spaces or allowed), time.monotonic() + END)
        got.update(basis=evidence.get("basis", "unverified"), owner=evidence.get("owner", "unknown"),
                   record_claims=evidence.get("record_claims", []))
        if kind == "jira" and got["basis"] != "superseded":  # by identity: this is the owning ticket itself, whatever the last load or other tickets say
            got.update(basis="confirmed", owner=ref, why_it_matters="the owning ticket, read just now")
        for field in ("superseded_by", "older_than"):
            if evidence.get(field):
                got[field] = evidence[field]
        history = [{"ref": claim.get("source") or ref, "date": claim.get("date"), "superseded_by": claim.get("superseded_by")}
                   for claim in evidence.get("record_claims", ()) if claim.get("basis") == "superseded"]
        if evidence.get("basis") == "superseded" and not history:
            history.append({"ref": ref, "date": got.get("edited"), "superseded_by": evidence.get("superseded_by")})
        if history:
            got["superseded_history"] = history
        if differ:
            got["differ"] = differ
        if owner_failed:
            got.update(status="partial", could_not_read=owner_failed)
    got["title"], text = _hide(got["title"]), _hide(got.pop("text"))
    parts = max(1, math.ceil(len(text) / READ))
    if part > parts:
        raise Refused("BAD_QUERY")
    return {"status": "ok", "ref": ref, "ws": "+".join(sorted(spaces)), **got,
            "text": text[(part - 1) * READ : part * READ], "part": part, "parts": parts}  # fmt: skip
