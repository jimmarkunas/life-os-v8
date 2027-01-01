"""Notion cleanup (HOUSE-1): four of the nightly grooming scan's flags become changes or a list for Jim.

It reads the scan's saved manifest and changes nothing by default. It never trashes a page: copies and empty pages only
go on a list for Jim. (The one exception: putting a split back trashes the subpages that split's own run created.)

    broken_link      repoints a mention or text link to a page that is in the trash or cannot be opened, to its one proven
                     live replacement: same title, same parent, never a numbered section page. Every other such link, and
                     every bookmark, embed, link preview, caption link or link block, stays and goes on Jim's list
    untitled         gives a page with content its first heading as title; an empty, unlinked page is listed for Jim
    duplicate_title  lists the unlinked copy of two pages under one parent that are equal in every block, property, icon
                     and cover and have no comments
    size             splits a page over 30,000 characters into 2 to 9 subpages, by the first rule that fits: "headings",
                     the highest level with at least two; "marks", two or more of one kind of the page's own section marks;
                     "size", parts of about 15,000 characters, never cut inside a list. The last two apply only under a
                     policy "work_areas" page; elsewhere Jim is asked whether the page is creative. Text before the first
                     cut stays as the introduction. A heading above each subpage uses only the page's own words. A
                     backslash-n typed into the text counts as a line end and is never changed. A block too long to write,
                     or longer than a part, becomes several of its kind. A split that would leave a part over 30,000
                     characters is not made and goes on Jim's list. Every copy is proved equal before the old blocks go;
                     a failed proof puts the page back

Safety: a page changes only when its whole parent chain was read live up to the workspace and nothing in it is protected
or creative. System pages, database rows, unsupported blocks, credential flags and any gap are a skip. Preview is the
default: a change needs NOTION_FIXER_SWITCH=on and --apply or --nightly. Reads use the scan's login, changes the login
that can already edit. Each page is saved first (mode 0600, outside the repository). At most 10 pages change a day; a
split counts as the pages it makes. One run at a time holds a lock; a damaged state file stops the run. Output is counts
only; page ids go only to --report FILE (mode 0600).

Policy file: "protected" and "creative" hold a page and everything under it; "system" ({page id: name}) holds the page and
a listed database's rows, not the pages below; "work_areas" see size; "report_page" is told, by name, what changed and
what newly waits for Jim.

--restore SAVED_COPY puts one changed page back and keeps the fixer off it from then on; a split's subpages and added
headings go to the trash, with anything written in them since. --checked closes a split that a person has looked at.

The scan does not record links by web address, so each run reads up to --fill-seconds of pages and keeps what each links
to in the state file. Splits wait until every live page is read at its current edit.

    python3 -I notion/fixer.py --manifest FILE --policy FILE --state FILE [--report FILE] [--vault ENVFILE]
    python3 -I notion/fixer.py --restore SAVED_COPY --state FILE [--vault ENVFILE]
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
API, VERSION = "https://api.notion.com/v1", "2025-09-03"
MAX_PER_DAY = 10
INSPECT_MAX = 100  # candidates read live per run; the rest wait
COMMENT_CHECK_MAX = 400  # blocks whose comments are read before a page is listed or split; more is a skip
TEXT_PIECE_MAX = 1900  # a longer text piece would be cut in two on write: skip
TITLE_MAX = 120
RULES = "5"  # raised when a page skipped under the old rules has to be looked at again
CHAIN_MAX = 40
MAX_PARTS = MAX_PER_DAY - 1  # the source page counts too
PART_CHARS = 15_000  # a "size" cut aims at parts of about this
HEADING_MAX = 60  # a heading made from a part's first words
NEAR = 3_000  # how far from that aim an empty line or the end of a list is still preferred
MARK_MAX = 80  # a section mark is a short line
MARKS = ("bold", "numbered", "divider", "date", "toggle", "callout")
LISTS = ("bulleted_list_item", "numbered_list_item", "to_do")
DEPTH_MAX = 12
SWITCH = "NOTION_FIXER_SWITCH"
SIZE = {"size_critical": 100_000, "size_remediation": 30_000}
STANDALONE = ("page_id", "workspace", "block_id")  # database rows are never changed
ROW = ("data_source_id", "database_id")
HEADINGS = ("heading_1", "heading_2", "heading_3")
EDITABLE = ("paragraph", *HEADINGS, "callout", *LISTS, "toggle", "quote", "table_row")
CUTTABLE = ("paragraph", "bulleted_list_item", "quote", "callout", "code")  # a long one can become several of its kind
CARDS = ("bookmark", "embed", "link_preview")  # never removed: a dead one goes on Jim's list
LEAF = ("child_page", "child_database")
MOVABLE = {
    **dict.fromkeys(("paragraph", "bulleted_list_item", "numbered_list_item", "quote", "toggle"), ("rich_text", "color")),
    **dict.fromkeys(HEADINGS, ("rich_text", "color", "is_toggleable")),
    "to_do": ("rich_text", "checked", "color"),
    "callout": ("rich_text", "icon", "color"),
    "code": ("rich_text", "language", "caption"),
    "divider": (),
    "table": ("table_width", "has_column_header", "has_row_header"),
    "table_row": ("cells",),
}
WORDS = ("rich_text", "cells", "caption")  # the settings above that hold words
WRITER_MARKS = ("v7-", "Source: Granola transcript")  # blocks an automated writer finds again: never moved
PARENT_PATHS = {"page_id": "pages", "database_id": "databases", "data_source_id": "data_sources", "block_id": "blocks"}
FOR_JIM = {  # what goes on Jim's list, and what it asks
    "for_jim_trash_copy": "", "for_jim_trash_empty": "", "for_jim_dead_link": "",
    "for_jim_ask_creative": " (long, without headings: is it creative writing?)",
    "for_jim_part_too_long": " (long: a split would still leave a part over 30,000 characters)",
}
VOLATILE = frozenset(
    {"id", "created_time", "last_edited_time", "created_by", "last_edited_by", "parent", "request_id", "expiry_time"}
)
SAVED_COPY = "the page and its blocks; comments are not in it"
STATE = {"day": str, "changed": int, "skipped": dict, "links": dict, "restored": list, "told": str}
JOURNAL = {"page": str, "saved": str}
_SECRET = (
    re.compile(r"(?i)\b(password|passwd|passphrase|api[_-]?key|client[_-]?secret|access[_-]?token|secret|token)\b\s*[:=]"),
    re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@"),
    re.compile(r"\b(?:ghp_|github_pat_|xox[baprs]-|AKIA|sk-)[A-Za-z0-9_-]{16,}"),
)
_ADDRESS = re.compile(r"^https?://([a-z0-9-]+\.)?(notion\.so|notion\.site|notion\.com)/", re.I)
_ADDRESS_ID = re.compile(r"(?:^|[^0-9a-f])([0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", re.I)
_MONTH = r"(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\.?"
_DATE = re.compile(
    rf"(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day,? )?"
    rf"(?:{_MONTH} \d{{1,2}}(?:st|nd|rd|th)?(?:,? \d{{4}})?|\d{{1,2}} {_MONTH} \d{{4}}|\d{{4}}-\d\d-\d\d|\d{{1,2}}/\d{{1,2}}/\d{{2,4}})"
    rf"(?:\s*[—–·|:,-].*)?", re.I)
_NUMBERED = re.compile(r"(?:\d{1,3}[.):]|(?:part|section|chapter) \d{1,3}[.):]?)\s+\S.*(?<![.!?;,])", re.I)
_TYPED = re.compile(r"\\[ntr]")  # a backslash and a letter typed into the text: read as a line end, never changed
_WORD = re.compile(r"[^\W_]+(?:['’.\-][^\W_]+)*")
SCRIPT = Path(__file__).resolve() if not __file__.startswith("<") else None
REPO = SCRIPT.parents[1] if SCRIPT else None


class NotionError(Exception):
    """A fixed code such as http_403."""


class Skip(Exception):
    """A fixed reason to leave a page as it is."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Damaged(Exception):
    """The state file cannot be trusted: the day's count would be lost."""


class Holds(set):
    """Ids held with everything under them. .single are the system pages: held themselves, and a database's rows."""

    def __init__(self, tree=(), single=()) -> None:
        super().__init__(tree)
        self.single = set(single)


def _skip_if(wrong, reason: str) -> None:
    if wrong:
        raise Skip(reason)


class Client:
    """Notion over HTTPS, under 3 calls a second. 429 waits and repeats; a failed write is never repeated."""

    def __init__(self, token: str) -> None:
        self.token, self.calls, self._last = token, 0, 0.0

    def call(self, method: str, path: str, body=None, tries: int = 4):
        headers = {"Authorization": f"Bearer {self.token}", "Notion-Version": VERSION, "Content-Type": "application/json"}
        data = None if body is None else json.dumps(body).encode()
        for attempt in range(tries):
            last = attempt == tries - 1
            time.sleep(max(0.0, self._last + 0.34 - time.monotonic()))
            self._last = time.monotonic()
            self.calls += 1
            try:
                request = urllib.request.Request(API + path, data=data, method=method, headers=headers)
                with urllib.request.urlopen(request, timeout=60) as reply:
                    return json.loads(reply.read() or b"{}")
            except urllib.error.HTTPError as error:
                if last or not (error.code == 429 or (error.code >= 500 and method == "GET")):
                    raise NotionError(f"http_{error.code}") from None
                time.sleep(min(30.0, float(error.headers.get("Retry-After") or 2 ** attempt)))
            except (http.client.HTTPException, OSError, ValueError):  # dropped, reset, cut short, timed out
                if last or method != "GET":
                    raise NotionError("network") from None


class Routed:
    """Reads go through one login, changes through another."""

    def __init__(self, reader, writer) -> None:
        self.reader, self.writer = reader, writer

    def call(self, method: str, path: str, body=None, tries: int = 4):
        return (self.reader if method == "GET" else self.writer).call(method, path, body, tries=tries)

    @property
    def calls(self) -> int:
        return self.reader.calls + self.writer.calls


def _id(value) -> str:
    return str(value or "").replace("-", "").lower()


def _named(policy: dict, name: str) -> set:
    return {_id(k) for k in policy.get(name) or {}}


def _off(rec: dict) -> bool:
    """In the trash, whether the scan ("trashed") or Notion ("in_trash") says so."""
    return bool(rec.get("trashed") or rec.get("in_trash") or rec.get("archived"))


def _parent_of(rec: dict) -> str:
    return _id(rec.get("parent_page") or (rec.get("parent") or ["", ""])[1])


def _ancestors(pid: str, parents: dict) -> list:
    out, seen = [], set()
    while pid in parents and pid not in seen:
        seen.add(pid)
        pid = parents[pid]
        if pid:
            out.append(pid)
    return out


def _digest(words: str) -> str:
    return hashlib.sha256(words.encode()).hexdigest()[:16]


def _section_keys() -> frozenset:
    """Fingerprints of numbered section titles, as the scan makes them, so a split's own pages never count as copies."""
    names = []
    for num in {n for i in range(200) for n in (f"{i:02d}", str(i))}:
        names += [f"{num} {dash} {word}" for dash in "—–-" for word in ("section", "transcript section")]
        names += [f"r{r} section {num}{end}" for r in range(1, 10) for end in ("", " — intact original")]
    return frozenset(["section", *(_digest(w) for name in names for w in (name, name + name))])


SECTION_KEYS = _section_keys()


def secret_shaped(text: str) -> bool:
    return any(p.search(text or "") for p in _SECRET)


def _chars(rec: dict) -> int:
    chars = int(rec.get("chars") or 0)
    return chars if rec.get("chars_v") in (2, 3) else chars // 2  # counts before version 2 were doubled


def system_ids(env) -> set:
    """Every id the code names (LIFEOS_NOTION_IDS and LIFEOS_NOTION_<NAME>): canon, rule pages, the Job Ledger."""
    try:
        mapped = json.loads(env.get("LIFEOS_NOTION_IDS") or "{}")
    except ValueError:
        mapped = {}
    values = list(mapped.values()) if isinstance(mapped, dict) else []
    values += [v for k, v in env.items() if k.startswith("LIFEOS_NOTION_") and k != "LIFEOS_NOTION_IDS"]
    return {_id(v) for v in values if isinstance(v, str) and len(_id(v)) == 32}


def policy_ids(policy: dict):
    """The policy file's "system" pages: a set, or None unless it is there, not empty and every id in it is valid."""
    listed = policy.get("system")
    if not isinstance(listed, dict) or not listed or not all(re.fullmatch("[0-9a-f]{32}", _id(k)) for k in listed):
        return None
    return {_id(k) for k in listed}


def _records(found) -> dict:
    return {_id(k): v for k, v in (found or {}).items() if isinstance(v, dict)}


def candidates(manifest: dict, policy: dict, held: set, links: dict, system: set) -> tuple[list, dict]:
    """-> ([(case, page ids)], counts skipped) from the manifest and every page's links. Pure: no Notion calls."""
    pages = _records(manifest["pages"])
    gone = {k for k, v in pages.items() if _off(v)}
    sources = {k: _id((v.get("parent") or ["", ""])[1]) for k, v in _records(manifest.get("data_sources")).items()}
    parents = {**sources, **{k: _parent_of(v) for k, v in pages.items()}}
    protected, creative = _named(policy, "protected"), _named(policy, "creative")
    accepted = _records(policy.get("accepted"))
    found, skipped, titles = [], Counter(), {}

    def held_back(pid: str, up: set) -> str:
        """Why this page is never changed, "" when it may be."""
        rec = pages[pid]
        kind, above = [*(rec.get("parent") or []), "", ""][:2]
        if (protected | creative | held) & up or pid in system or (
                kind in ROW and {_id(above), sources.get(_id(above))} & system):
            return "protected_or_creative"
        return "credential_or_unread" if rec.get("findings") or rec.get("ok") is False else ""

    for pid, rec in pages.items():
        up = {pid, *_ancestors(pid, parents)}
        if pid in gone or protected & up:
            continue
        cases, chars, key = [], _chars(rec), rec.get("title_key")
        if not creative & up and chars > SIZE["size_remediation"]:
            cases.append("size_critical" if chars > SIZE["size_critical"] else "size_remediation")
        if links[pid] & gone:
            cases.append("broken_link")
        standalone = (rec.get("parent") or [""])[0] in STANDALONE
        if standalone and key == "":
            cases.append("untitled")
        elif standalone and key and key != "withheld" and key not in SECTION_KEYS:
            titles.setdefault((parents.get(pid, ""), key), []).append(pid)
        for case in cases:
            if case in accepted.get(pid, ()):
                continue
            why = held_back(pid, up) or ("" if standalone else "database_row")
            if why:
                skipped[why] += 1
            else:
                found.append(("size" if case in SIZE else case, [pid]))
    for (parent, _), same in sorted(titles.items()):
        if len(same) < 2:
            continue
        same = [p for p in same if "duplicate_title" not in accepted.get(p, ())]
        if len(same) < 2 or any(held_back(p, {p, *_ancestors(p, parents)}) for p in same):
            skipped["duplicate_partly_held"] += len(same)
        else:
            found.append(("duplicate_title", sorted(same)))
    return found, skipped


def _chain(client: Client, parent: dict, never: Holds) -> set:
    """Read every parent live up to the workspace -> their ids. A protected step, a system database right above a row,
    or any gap is a skip."""
    seen, row = set(), True
    for _ in range(CHAIN_MAX):
        kind = parent.get("type") if isinstance(parent, dict) else None
        if kind == "workspace":
            return seen
        if kind not in PARENT_PATHS or not isinstance(parent.get(kind), str):
            break
        row = row and kind in ROW  # a row's data source and then its database: the list may name either
        ids = {_id(v) for k, v in parent.items() if k.endswith("_id") and isinstance(v, str)}
        _skip_if(ids & never or (row and ids & never.single), "protected_or_creative")
        ident = _id(parent[kind])
        if ident in seen:
            break
        seen.add(ident)
        try:
            parent = (client.call("GET", f"/{PARENT_PATHS[kind]}/{ident}") or {}).get("parent") or {}
        except NotionError:
            break
    raise Skip("parent_chain_incomplete")


def _fresh(client: Client, pid: str, rec: dict, never: Holds) -> tuple[dict, set]:
    """-> (the page as it is now, every id above it); a skip when it may not be changed."""
    _skip_if(pid in never or pid in never.single, "protected_or_creative")
    page = client.call("GET", f"/pages/{pid}")
    _skip_if(not isinstance(page, dict) or _off(page), "gone")
    _skip_if(rec.get("edited") and str(page.get("last_edited_time") or "")[:30] != rec["edited"], "changed_since_scan")
    return page, _chain(client, page.get("parent") or {}, never)


def read_tree(client: Client, block_id: str, depth: int = 0) -> list:
    """[{"block", "kids"}] under one page or block; child pages and databases are not entered."""
    if depth > DEPTH_MAX:
        raise Skip("too_deep")
    out, cursor = [], ""
    while True:
        reply = client.call("GET", f"/blocks/{_id(block_id)}/children?page_size=100" + (f"&start_cursor={cursor}" if cursor else ""))
        for block in reply.get("results") or []:
            nested = block.get("has_children") and block.get("type") not in LEAF
            out.append({"block": block, "kids": read_tree(client, block["id"], depth + 1) if nested else []})
        if not reply.get("has_more"):
            return out
        cursor = str(reply.get("next_cursor") or "")
        if not cursor:
            raise Skip("read_incomplete")


def _walk(trees: list):
    for tree in trees:
        yield tree["block"]
        yield from _walk(tree["kids"])


def _read(client: Client, pid: str) -> list:
    trees = read_tree(client, pid)
    if any(block.get("type") == "unsupported" for block in _walk(trees)):
        raise Skip("unsupported_block")
    return trees


def _body(block: dict) -> dict:
    return block.get(block.get("type")) or {}


def _parts(block: dict) -> list:
    return list(_body(block).get("rich_text") or []) + [p for cell in _body(block).get("cells") or [] for p in cell]


def _caption(block: dict) -> list:
    return _body(block).get("caption") or []


def _plain(parts: list) -> str:
    return "".join(str(p.get("plain_text") or "") for p in parts)


def _text(block: dict) -> str:
    return _plain(_parts(block))


def _url(part: dict):
    return ((part.get("text") or {}).get("link") or {}).get("url")


def _what(part: dict) -> str:
    """What one piece of rich text says: its words, or which page, person, date or formula it is."""
    kind = part.get("type")
    if kind == "mention":
        mention = part.get("mention") or {}
        sort = mention.get("type")
        named = mention.get(sort) or {}
        return f"{sort}:{_id(named.get('id')) or _goes(named.get('url')) or json.dumps(named, sort_keys=True)}"
    if kind == "equation":
        return str((part.get("equation") or {}).get("expression"))
    return str(part.get("plain_text") or "")


def _merge(out: list, parts: list) -> list:
    """Add rich text to a list of [what, kind, formatting, link]; text that differs only by where it is cut joins."""
    for p in parts or []:
        marks = [p.get("type"), json.dumps(p.get("annotations") or {}, sort_keys=True), _goes(_url(p))]
        if out and p.get("type") == "text" and out[-1][1:] == marks:
            out[-1][0] += _what(p)
        else:
            out.append([_what(p), *marks])
    return out


def _icon(icon: dict) -> list:
    kind = icon.get("type")
    value = icon.get(kind)
    if kind in ("external", "file"):
        return [kind, _goes(_canon((value or {}).get("url")))]  # without a file's signed query
    if kind == "custom_emoji":
        return [kind, _id((value or {}).get("id"))]
    return [kind, value]


def _line(b: dict) -> list:
    """What a reader sees of one block: its kind, the settings a copy is written with, and its words with their
    formatting, links and mentions."""
    kind, body = b.get("type"), _body(b)
    settings = {k: _icon(body[k]) if k == "icon" else body[k] for k in MOVABLE.get(kind, ())
                if k not in WORDS and body.get(k) not in (None, False, "default")}
    return [kind, settings, _merge([], body.get("rich_text")), [_merge([], cell) for cell in body.get("cells") or []],
            _merge([], body.get("caption"))]


def _lines(trees: list) -> list:
    return [_line(b) for b in _walk(trees)]


def _same(originals: list, copies: list) -> bool:
    """Each block paired with its copy by position at every nesting level: reads the same, with the same under it."""
    return len(originals) == len(copies) and all(
        _line(a["block"]) == _line(b["block"]) and _same(a["kids"], b["kids"]) for a, b in zip(originals, copies))


def _target(part: dict) -> str:
    mention = part.get("mention") or {}
    if part.get("type") == "mention" and mention.get("type") == "page":
        return _id((mention.get("page") or {}).get("id"))
    return ""


def address_id(address: str) -> str:
    """The page a Notion web address opens (a ?p= peek, else the id ending its path), "" for any other address."""
    if not isinstance(address, str) or not _ADDRESS.match(address):
        return ""
    path, _, query = address.split("#", 1)[0].partition("?")
    found = re.search(r"(?:^|&)p=([0-9a-fA-F]{32})(?:&|$)", query) or _ADDRESS_ID.search(path.rstrip("/"))
    return _id(found.group(1)) if found else ""


def addresses_in(value, at_a_block: bool = False) -> set:
    """Every page a block tree links to by Notion web address (text links, bookmarks, embeds, link previews); with
    at_a_block, only the pages an address opens at one of their blocks."""
    found = set()
    if isinstance(value, dict):
        for name in ("url", "href"):
            url = value.get(name)
            if at_a_block:
                if not (isinstance(url, str) and "#" in url):
                    continue
                url = "https://www.notion.so" + url if url.startswith("/") else url
            ident = address_id(url)
            if ident:
                found.add(ident)
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            if isinstance(item, (dict, list)):
                found |= addresses_in(item, at_a_block)
    return found


def _goes(url) -> str:
    """Where a link leads, however Notion writes the address back; "" for no link."""
    url = str(url or "")
    return address_id("https://www.notion.so" + url if url.startswith("/") else url) or url.rstrip("/")


def _linked(part: dict) -> str:
    """The page a text link opens by web address, "" for none."""
    return address_id(_url(part)) if part.get("type") == "text" else ""


def _runs(trees: list) -> list:
    """Every word of a block tree in order with its formatting and link, however it is cut into blocks and pieces."""
    out = []
    for block in _walk(trees):
        _merge(out, [*_parts(block), *_caption(block)])
    return out


def _reach(words: str, start: int = 0) -> int:
    """Where one write can end: Notion counts UTF-16 units, so most emoji count twice."""
    units = 0
    for i in range(start, len(words)):
        units += 2 if ord(words[i]) > 0xFFFF else 1
        if units > TEXT_PIECE_MAX:
            return i
    return len(words)


def _long(parts: list) -> bool:
    words = (str((p.get("text") or {}).get("content") or "") for p in parts)
    return any(_reach(w) < len(w) for w in words)


def _ends_line(words: str) -> bool:
    return words.endswith(("\n", "\\n"))


def _pieces(parts: list) -> list:
    """One block's rich text as several, each short enough to write, cut at a line end (typed or real) where one is in
    the second half of what fits, else between words."""
    spans, full = [], ""
    for p in parts:
        words = str((p.get("text") or {}).get("content") if p.get("type") == "text" else p.get("plain_text") or "")
        spans.append((len(full), len(full) + len(words), p))
        full += words
    solid = [(a, b) for a, b, p in spans if p.get("type") != "text"]  # a mention or formula is never cut
    cuts = [0]
    while (end := _reach(full, cuts[-1])) < len(full):
        free = [i for i in range(end, cuts[-1], -1) if not any(a < i < b for a, b in solid)]
        half = cuts[-1] + (end - cuts[-1]) // 2
        ends = {i for i in free if _ends_line(full[max(cuts[-1], i - 2):i])}
        at = (next((i for i in free if i > half and i in ends), 0)
              or next((i for i in free if full[i - 1].isspace() or i in ends), 0))
        _skip_if(not at, "long_text_piece")
        cuts.append(at)
    out = []
    for a, b in zip(cuts, [*cuts[1:], len(full)]):
        chunk = []
        for start, end, p in spans:
            words = full[max(a, start):min(b, end)]
            if p.get("type") != "text":
                chunk += [p] if a <= start < b else []
            elif words:
                chunk.append({**p, "text": {**p["text"], "content": words}, "plain_text": words})
        out.append(chunk)
    return out


def _cut(trees: list) -> list:
    """The blocks as a split writes them: one with a text too long to write, or longer than a part, becomes several of
    its kind. A text too long to write that cannot be cut skips the page."""
    out = []
    for tree in trees:
        block, kind = tree["block"], tree["block"]["type"]
        cuttable = kind in CUTTABLE and not tree["kids"]  # else where its sub-blocks belong cannot be kept
        long = _long(_parts(block))
        if _long(_caption(block)) or (long and not cuttable):  # a caption is never cut
            raise Skip("long_text_piece")
        if not long and not (cuttable and len(_text(block)) > PART_CHARS):
            out.append({"block": block, "kids": _cut(tree["kids"])})
            continue
        bodies = [{**block[kind], "rich_text": chunk} for chunk in _pieces(_parts(block))]
        if kind == "code":  # the caption is said once, under the last piece
            bodies[:-1] = [{**body, "caption": []} for body in bodies[:-1]]
        out += [{"block": {**block, kind: body}, "kids": []} for body in bodies]
    return out


def _has_comments(client: Client, pid: str, trees: list) -> bool:
    ids = [pid, *(b["id"] for b in _walk(trees))]
    if len(ids) > COMMENT_CHECK_MAX:
        raise Skip("too_many_blocks_to_check_comments")
    return any((client.call("GET", f"/comments?block_id={_id(i)}&page_size=1") or {}).get("results") for i in ids)


def _previews(parts: list) -> list:
    return [p for p in parts if (p.get("mention") or {}).get("type") in ("link_preview", "link_mention")]


def _said(parts: list) -> list:
    """Words and links, the same for a part Notion returned and a part about to be sent."""
    return [(_target(p), (p.get("text") or {}).get("content"), _goes(_url(p)))
            for p in parts if p.get("type") == "text" or _target(p)]


def _canon(value):
    if isinstance(value, dict):
        return {k: _canon(v) for k, v in sorted(value.items()) if k not in VOLATILE}
    if isinstance(value, list):
        return [_canon(v) for v in value]
    if isinstance(value, str) and value.startswith("https://") and ("X-Amz-" in value or "amazonaws.com" in value):
        return value.split("?", 1)[0]  # a Notion-hosted file's signed address changes on every read
    return value


def _look(page: dict):
    return _canon({k: page.get(k) for k in ("properties", "icon", "cover")})


def _title(page: dict) -> list:
    return next((p.get("title") or [] for p in (page.get("properties") or {}).values()
                 if isinstance(p, dict) and p.get("type") == "title"), [])


def page_title(page: dict) -> str:
    return _plain(_title(page))


def _new_text(words: str) -> list:
    return [{"type": "text", "text": {"content": words}}]


def _titled(rich: list) -> dict:
    return {"properties": {"title": {"title": rich}}}


def _rich(parts: list) -> list:
    """Rich text as Notion takes it back: text with its link, or a mention, with its annotations."""
    out = []
    for part in parts or []:
        kind = part.get("type")
        if kind == "text":
            link = (part.get("text") or {}).get("link")
            item = {"type": "text", "text": {"content": (part.get("text") or {}).get("content", ""), **({"link": link} if link else {})}}
        elif kind == "mention":
            sort = part["mention"]["type"]
            item = {"type": "mention", "mention": {"type": sort, sort: part["mention"][sort]}}
        else:
            item = {"type": kind, kind: part.get(kind)}
        if part.get("annotations"):
            item["annotations"] = part["annotations"]
        out.append(item)
    return out


def replacement(gone_id: str, recs: dict) -> str:
    """The one live page with the trashed page's title under its parent; "" when there is not exactly one."""
    rec = recs.get(gone_id) or {}
    key, parent = rec.get("title_key"), _parent_of(rec)
    if not key or not parent or key in SECTION_KEYS:
        return ""
    found = [pid for pid, other in recs.items()
             if pid != gone_id and not _off(other) and other.get("title_key") == key and _parent_of(other) == parent]
    return found[0] if len(found) == 1 else ""


def _open(client: Client, pid: str):
    """The page as it is now, None when it is deleted or not shared; any other failure is raised."""
    try:
        return client.call("GET", f"/pages/{pid}")
    except NotionError as error:
        if str(error) not in ("http_403", "http_404"):
            raise
        return None


def _still_fits(client: Client, pid: str, gone: dict) -> bool:
    """The scan's record of a replacement may be a day old: it must open now, not be in the trash, and still have the
    gone page's title and parent. A replacement that sits under a block is left for Jim."""
    page = _open(client, pid)
    if not page or _off(page):
        return False
    parent = page.get("parent") or {}
    key = _digest(" ".join(page_title(page).split()).casefold())  # the scan's own rule for a title key
    return (parent.get("type") != "block_id" and key == gone.get("title_key")
            and _id(parent.get(parent.get("type"))) == _parent_of(gone))


def _lost_subpages(client: Client, trees: list) -> list:
    """The subpages among these blocks that cannot be opened now or are in the trash."""
    def opens(ident: str) -> bool:
        try:
            page = client.call("GET", f"/pages/{_id(ident)}")
        except NotionError:
            return False
        return bool(page) and not _off(page)

    return [b["id"] for b in _walk(trees) if b.get("type") == "child_page" and not opens(b["id"])]


def _bring_back(client: Client, trees: list) -> bool:
    """Un-trash whatever subpage a change lost; True when each one opens again."""
    for ident in _lost_subpages(client, trees):
        _quiet(client, "PATCH", f"/pages/{_id(ident)}", {"in_trash": False})
    return not _lost_subpages(client, trees)


def _points(block: dict) -> tuple[set, set]:
    """-> (pages its mentions and text links name, pages its cards, caption, previews or link block name)."""
    kind, body, parts = block.get("type"), _body(block), _parts(block)
    cards = addresses_in([{"url": body.get("url")} if kind in CARDS else None, body.get("caption"), _previews(parts)])
    return {_target(p) or _linked(p) for p in parts}, cards | ({_id(body.get("page_id"))} if kind == "link_to_page" else set())


def _relink(client: Client, pid: str, rec: dict, gone: set, recs: dict, never: set) -> dict:
    page, trees = _fresh(client, pid, rec, never)[0], _read(client, pid)
    spots = [(block, *_points(block)) for block in _walk(trees)]
    targets = gone & set().union(*(named | cards for _, named, cards in spots))
    _skip_if(not targets, "link_not_found")
    dead = {}  # page -> (its title, what can be done with it)
    for target in sorted(targets):
        live = _open(client, target)  # the manifest may be a day old: look now
        if live is None:
            dead[target] = ("", "cannot be opened (deleted, or no access)")
        elif _off(live):
            dead[target] = (page_title(live).strip(), "still in the Trash, can be restored")
    _skip_if(not dead, "target_not_in_trash")
    to = {target: new for target in dead
          if (new := replacement(target, recs)) and _still_fits(client, new, recs[target])}

    def swap(parts: list) -> list:
        out = _rich(parts)
        for p, item in zip(parts, out):
            if _target(p) in to:
                item["mention"] = {"type": "page", "page": {"id": to[_target(p)]}}
            elif _linked(p) in to:  # a text link: the words stay as they are
                item["text"]["link"] = {"url": f"https://www.notion.so/{to[_linked(p)]}"}
        return out

    edits, listed = [], {}
    for block, named, cards in spots:
        kind, parts = block.get("type"), _parts(block)
        # a mention with no replacement keeps its whole block as it is: writing it back might not keep the mention
        write = (kind in EDITABLE and not _long(parts) and not _previews(parts)
                 and all(_target(p) in to for p in parts if _target(p) in dead))
        stay = cards | (named - to.keys() if write else named)
        listed |= {target: dead[target] for target in sorted(stay & dead.keys())}
        if write and named & to.keys():
            field = "cells" if kind == "table_row" else "rich_text"
            value = _body(block).get(field) or []
            new, before = ([f(cell) for cell in value] if field == "cells" else f(value) for f in (swap, _rich))
            edits.append({"block": block["id"], "kind": kind, "field": field, "new": new, "old": before})
    plan = {"pages": [pid], "page": page, "trees": trees, "dead": listed}
    if not edits:
        return {**plan, "action": "for_jim_dead_link"}
    _skip_if(_lost_subpages(client, trees), "subpage_unreadable")  # it could not be proved afterwards
    return {**plan, "action": "relink", "edits": edits}


def _duplicate(client: Client, ids: list, recs: dict, inbound: set, never: set) -> dict:
    _skip_if(len(ids) != 2, "more_than_two")
    got = [(pid, _fresh(client, pid, recs.get(pid) or {}, never)[0], _read(client, pid)) for pid in ids]
    (a, pa, ta), (b, pb, tb) = got
    _skip_if(_look(pa) != _look(pb) or _canon(ta) != _canon(tb), "pages_differ")
    _skip_if(any(block.get("type") in LEAF for block in _walk(ta + tb)), "has_subpages")
    linked = [pid for pid in ids if pid in inbound]
    _skip_if(len(linked) == 2, "both_linked")
    made = [page.get("created_time") for page in (pa, pb)]
    _skip_if(not linked and (not all(made) or made[0] == made[1]), "no_way_to_choose")
    keep = linked[0] if linked else a if made[0] < made[1] else b
    _skip_if(any(_has_comments(client, pid, trees) for pid, _, trees in got), "has_comments")
    drop, page, trees = next(g for g in got if g[0] != keep)
    return {"action": "for_jim_trash_copy", "pages": [drop], "page": page, "trees": trees}


def _untitled(client: Client, pid: str, rec: dict, inbound: set, never: set) -> dict:
    page = _fresh(client, pid, rec, never)[0]
    _skip_if(page_title(page).strip(), "has_title_now")
    trees = _read(client, pid)
    plan = {"pages": [pid], "page": page, "trees": trees}
    if not trees and not page.get("cover") and not page.get("icon"):
        _skip_if(pid in inbound, "linked_from_other_pages")
        _skip_if(_has_comments(client, pid, trees), "has_comments")
        return {**plan, "action": "for_jim_trash_empty"}
    headings = (_text(t["block"]) for t in trees if t["block"].get("type") in HEADINGS)
    title = " ".join(next((h for h in headings if h.strip()), "").split())[:TITLE_MAX]
    _skip_if(not title, "no_heading")
    _skip_if(secret_shaped(title), "heading_not_usable")
    _skip_if(_lost_subpages(client, trees), "subpage_unreadable")
    return {**plan, "action": "title_from_heading", "title": title}


def _first_words(trees: list, room: int = HEADING_MAX) -> str:
    """The first readable words under these blocks: the page's own, without brackets, code signs or typed line marks."""
    for block in _walk(trees):
        words = _WORD.findall(_TYPED.sub(" ", _text(block)))[:8]
        if words:
            while len(words) > 1 and len(" ".join(words)) > room:
                words.pop()
            return " ".join(words)[:room]
    return ""


def _first_line(block: dict) -> str:
    return " ".join(_TYPED.sub("\n", _text(block)).strip().split("\n")[0].split())


def _size(trees: list) -> int:
    """Characters a reader sees under these blocks, captions included."""
    return sum(len(_text(b)) + len(_plain(_caption(b))) for b in _walk(trees))


def _mark_kind(block: dict) -> str:
    """Which of the page's own section marks a top-level block is, "" for none."""
    kind, line = block.get("type"), _first_line(block)
    if kind == "divider":
        return "divider"
    if not line or len(line) > MARK_MAX:
        return ""
    if kind in ("toggle", "callout"):
        return kind
    if kind != "paragraph" or "\n" in _TYPED.sub("\n", _text(block).strip()):
        return ""
    if _DATE.fullmatch(line):
        return "date"
    if _NUMBERED.fullmatch(line):
        return "numbered"
    words = [p for p in _parts(block) if str(p.get("plain_text") or "").strip()]
    return "bold" if all((p.get("annotations") or {}).get("bold") for p in words) else ""


def _by_marks(top: list):
    """-> (starts, headings) from the first kind of mark that gives 2 to MAX_PARTS parts, else None."""
    kinds = [_mark_kind(t["block"]) for t in top]
    for kind in MARKS:
        starts = [n for n, k in enumerate(kinds) if k == kind]
        if kind == "divider":  # it has no words: it cuts only where words follow, and they name the part
            starts = [a for a, b in zip(starts, starts[1:] + [len(top)]) if _first_words(top[a:b])]
        if 2 <= len(starts) <= MAX_PARTS:
            ends = starts[1:] + [len(top)]
            return starts, [_first_words(top[a:b]) if kind == "divider" else _first_line(top[a]["block"])[:TITLE_MAX]
                            for a, b in zip(starts, ends)]
    return None


def _by_size(top: list):
    """-> (starts, headings): parts of at most about PART_CHARS cut between these blocks (long ones already in pieces),
    never inside a list, at an empty line, a line end or the end of a list where one is near."""
    sizes = [_size([t]) for t in top]
    total = sum(sizes)
    if round(total / PART_CHARS) > MAX_PARTS:
        raise Skip("too_many_parts")
    count = min(MAX_PARTS, max(2, -(-total // PART_CHARS)))
    listed = [t["block"]["type"] in LISTS for t in top]
    empty = [t["block"]["type"] == "paragraph" and not _text(t["block"]).strip() and not t["kids"] for t in top]
    places, before = {0: (0, False)}, 0  # index a part may start at -> (characters before it, a natural break)
    for n in range(1, len(top)):
        before += sizes[n - 1]
        if not (listed[n - 1] and listed[n]):
            places[n] = (before, listed[n - 1] or empty[n - 1] or empty[n] or _ends_line(_text(top[n - 1]["block"])))
    starts = [0]
    for k in range(1, count):
        aim = total * k / count
        left = [n for n in places if n > starts[-1] and _first_words(top[starts[-1]:n]) and _first_words(top[n:])]
        if left:  # where possible, neither this part nor any still to come is over PART_CHARS
            fit = [n for n in left if places[n][0] - places[starts[-1]][0] <= PART_CHARS
                   and total - places[n][0] <= (count - k) * PART_CHARS]
            near = [n for n in fit or left if places[n][1] and abs(places[n][0] - aim) <= NEAR]
            starts.append(min(near or fit or left, key=lambda n: abs(places[n][0] - aim)))
    if len(starts) < 2:
        raise Skip("no_cut_point")
    ends = starts[1:] + [len(top)]
    heads = [f"Part {n} of {len(starts)}" for n in range(1, len(starts) + 1)]
    words = [_first_words(top[a:b], HEADING_MAX - len(h) - 2) for h, a, b in zip(heads, starts, ends)]
    return starts, [f"{h}: {w}" if w else h for h, w in zip(heads, words)]


def _stays(b: dict) -> bool:
    """A block a split cannot move: of another kind, one an automated writer looks for, or with an uploaded icon."""
    return (b.get("type") not in MOVABLE or _text(b).startswith(WRITER_MARKS) or "reconstruction/v1" in _text(b)
            or (_body(b).get("icon") or {}).get("type") == "file")


def _split(client: Client, pid: str, rec: dict, at_block: set, never: set, addresses_done: bool, areas: set) -> dict:
    _skip_if(not addresses_done, "links_by_address_not_scanned")  # a page linked by web address is not known yet
    _skip_if(pid in at_block, "linked_at_a_block")  # the link would open the page at its top
    (page, above), top = _fresh(client, pid, rec, never), _read(client, pid)
    plan, blocks = {"pages": [pid], "page": page, "trees": top}, list(_walk(top))
    _skip_if(any(b.get("type") in LEAF for b in blocks), "already_split")
    _skip_if(any(_stays(b) for b in blocks), "blocks_that_stay")
    _skip_if(any(_previews(_parts(b)) for b in blocks), "part_cannot_be_written")
    level = next((h for h in HEADINGS if sum(t["block"]["type"] == h for t in top) >= 2), None)
    if level:
        rule, starts = "headings", [n for n, t in enumerate(top) if t["block"]["type"] == level]
        titles = [" ".join(_TYPED.sub(" ", _text(top[a]["block"])).split())[:TITLE_MAX] for a in starts]
        _skip_if(len(starts) > MAX_PARTS, "too_many_parts")
    elif not above & areas:  # whether it is creative writing is Jim's to say, never guessed from the words
        return {**plan, "action": "for_jim_ask_creative"}
    elif marked := _by_marks(top):
        rule, (starts, titles) = "marks", marked
    else:  # long blocks are cut first, so a part can start inside one
        rule, flat = "size", _cut(top)
        starts, titles = _by_size(flat)
    intro = 0 if rule == "size" else starts[0]
    if rule != "size":
        groups = [_cut([t]) for t in top[intro:]]
        flat = [piece for group in groups for piece in group]
        starts = [sum(len(g) for g in groups[:a - intro]) for a in starts]
    _skip_if(_runs(top[intro:]) != _runs(flat), "text_differs")
    _skip_if(not all(titles) or any(secret_shaped(t) for t in titles), "headings_not_usable")
    titles = [f"{t} ({titles[:n].count(t) + 1})" if titles.count(t) > 1 else t for n, t in enumerate(titles)]
    moved = {_id(b["id"]) for b in _walk(top[intro:])}  # a moved block gets a new id
    hrefs = (str(p.get("href") or _url(p) or "") for b in blocks for p in _parts(b))
    _skip_if(any("#" in href and _id(href.rsplit("#", 1)[1]) in moved for href in hrefs), "linked_at_a_block")
    parts = [{"title": t, "span": [a, b]} for t, a, b in zip(titles, starts, starts[1:] + [len(flat)])]
    if max(_size(top[:intro]), *(_size(flat[slice(*p["span"])]) for p in parts)) > SIZE["size_remediation"]:
        return {**plan, "action": "for_jim_part_too_long"}
    _skip_if(_has_comments(client, pid, top), "has_comments")
    return {**plan, "action": "split_at_headings", "rule": rule, "intro": intro, "parts": parts, "flat": flat}


def _payload(tree: dict) -> dict:
    kind, body = tree["block"]["type"], _body(tree["block"])
    out = {k: body[k] for k in MOVABLE[kind] if k in body and k not in WORDS}
    out |= {k: _rich(body.get(k)) for k in ("rich_text", "caption") if k in MOVABLE[kind]}
    if kind == "table_row":
        out["cells"] = [_rich(cell) for cell in body.get("cells") or []]
    if kind == "table":
        out["children"] = [_payload(kid) for kid in tree["kids"]]  # a table is made with its rows
    return {"object": "block", "type": kind, kind: out}


def _add(client: Client, parent: str, blocks: list) -> list:
    """Add blocks at the end of a page or block -> as Notion made them; one without a reply is never searched for."""
    made = client.call("PATCH", f"/blocks/{_id(parent)}/children", {"children": blocks}, tries=1).get("results") or []
    if len(made) != len(blocks):
        raise NotionError("append_mismatch")
    return made


def _append(client: Client, parent: str, trees: list) -> None:
    """Copy block trees under a page or block, any depth: each level is written, then the blocks under it."""
    for start in range(0, len(trees), 90):
        chunk = trees[start:start + 90]
        for tree, new in zip(chunk, _add(client, parent, [_payload(t) for t in chunk])):
            if tree["kids"] and tree["block"]["type"] != "table":
                _append(client, new["id"], tree["kids"])


def _quiet(client: Client, method: str, path: str, body: dict) -> bool:
    """One put-back step. It is safe to repeat, so it is tried three times, and a failure does not stop the others."""
    for _ in range(3):
        try:
            client.call(method, path, body, tries=2)
            return True
        except NotionError:
            continue
    return False


def _proved(wanted: list, copied: list) -> bool:
    return _same(wanted, copied) and _runs(wanted) == _runs(copied)


def _split_apply(client: Client, plan: dict) -> str:
    pid, parts, flat, gone, lost = plan["pages"][0], plan["parts"], plan["flat"], [], []
    made, headings = plan["made"], plan["headings"] = [], []
    intro, moving = plan["trees"][:plan["intro"]], plan["trees"][plan["intro"]:]
    note = plan["note"]  # keeps the saved copy current; a failure there stops the split
    try:
        for part in parts:
            copy, title = flat[slice(*part["span"])], _new_text(part["title"])
            lost.append(part["title"])  # until a reply comes, a block or page may exist; it is never searched for
            headings.append(_add(client, pid, [{"object": "block", "type": "heading_2",
                                                "heading_2": {"rich_text": title}}])[0]["id"])
            note()
            made.append(client.call("POST", "/pages", {"parent": {"page_id": pid}, **_titled(title)}, tries=1)["id"])
            lost.pop()
            note()  # the new page's id is on disk before anything is put into it
            _append(client, made[-1], copy)
            if not _proved(copy, read_tree(client, made[-1])):
                raise NotionError("copy_differs")
        mine = {_id(m) for m in made + headings}
        if _canon([t for t in read_tree(client, pid) if _id(t["block"]["id"]) not in mine]) != _canon(plan["trees"]):
            return _put_back(client, plan, [], lost, changed=True)  # edited while it was copied: that edit stays
        for tree in moving:
            gone.append(tree["block"]["id"])  # before the call: a reply lost on the way may follow a done delete
            client.call("DELETE", f"/blocks/{_id(tree['block']['id'])}", tries=1)
        after = read_tree(client, pid)
        index = [(t["block"]["type"], (t["block"].get("child_page") or {}).get("title") or _text(t["block"]),
                  _id(t["block"]["id"])) for t in after[len(intro):]]
        want = [row for p, h, i in zip(parts, headings, made)
                for row in (("heading_2", p["title"], _id(h)), ("child_page", p["title"], _id(i)))]
        if index != want or _canon(after[:len(intro)]) != _canon(intro):
            raise NotionError("index_differs")
        if not _proved(flat, [t for i in made for t in read_tree(client, i)]):
            raise NotionError("text_differs")
        return "split"
    except Exception:  # noqa: BLE001 - any failure puts the page back
        return _put_back(client, plan, gone, lost)


def _put_back(client: Client, plan: dict, gone: list, lost: list = (), changed: bool = False) -> str:
    """Only pages and headings whose id this run got back from its own create call are trashed."""
    steps = [("PATCH", f"/blocks/{_id(block)}", {"in_trash": False}) for block in gone]
    steps += [("PATCH", f"/pages/{_id(child)}", {"in_trash": True}) for child in plan["made"]]
    steps += [("DELETE", f"/blocks/{_id(heading)}", None) for heading in plan["headings"]]
    ok = all([_quiet(client, *step) for step in steps])
    if changed:
        return "page_changed_while_staging" if ok else "put_back_unverified"
    back = ok and _restore_order(client, plan)
    if lost:  # a create got no reply: a leftover subpage may be there; the report names the page to check
        return "lost_subpage_check"
    return "put_back" if back else "put_back_unverified"


def _put_back_later(client: Client, plan: dict, live: set) -> str:
    """The same in a later run, from what is on the page now."""
    still = {k: [i for i in plan[k] if _id(i) in live] for k in ("made", "headings")}
    return _put_back(client, {**plan, **still}, [t["block"]["id"] for t in plan["trees"] if _id(t["block"]["id"]) not in live])


def _restore_order(client: Client, plan: dict) -> bool:
    """True only when the page reads exactly as before. Notion may put an un-trashed block at the end of the page: then
    every block from the first one out of place on is trashed and un-trashed again in the old order, so each lands last
    in turn and keeps its id."""
    def ids(trees: list) -> list:
        return [_id(t["block"]["id"]) for t in trees]

    pid, want = plan["pages"][0], ids(plan["trees"])
    try:
        live = read_tree(client, pid)
        if ids(live) != want and sorted(ids(live)) == sorted(want):
            moved = want[next(n for n, (a, b) in enumerate(zip(ids(live), want)) if a != b):]
            for block in moved:
                try:
                    client.call("DELETE", f"/blocks/{block}", tries=1)
                except NotionError:
                    pass  # un-trashed below either way
            if not all([_quiet(client, "PATCH", f"/blocks/{block}", {"in_trash": False}) for block in moved]):
                return False
            live = read_tree(client, pid)
        return ids(live) == want and _same(plan["trees"], live)
    except (NotionError, Skip):
        return False


def _within(found: list, expected: list) -> bool:
    """Every line found is one of the expected lines, in their order: nobody added or changed words."""
    rest = iter(expected)
    return all(line in rest for line in found)


def _settle(client: Client, plan: dict) -> str:
    """Put a page a run left mid-split back, and prove it. Nothing is written unless it can still read as before.
    -> settled, or why not."""
    made, heads = [_id(m) for m in plan["made"]], [_id(h) for h in plan["headings"]]
    live, old = ({_id(t["block"]["id"]): t for t in trees} for trees in (read_tree(client, plan["pages"][0]), plan["trees"]))
    if live.keys() - old.keys() - {*made, *heads}:
        return "unknown_block_on_page"  # perhaps a copy whose id never came back: a person looks
    if any(not _same([old[i]], [live[i]]) for i in live.keys() & old.keys()):
        return "page_was_edited"
    if any(h in live and _text(live[h]["block"]) != part["title"] for h, part in zip(heads, plan["parts"])):
        return "heading_was_edited"
    pieces = _cut(plan["trees"][plan["intro"]:]) if made else []
    for i, part in zip(made, plan["parts"]):
        if i in live and not _within(_lines(read_tree(client, i)), _lines(pieces[slice(*part["span"])])):
            return "copy_was_edited"
    out = _put_back_later(client, plan, set(live))
    return "settled" if out == "put_back" else out


def _json(path: str):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _load(path: str, shapes: dict, whole: bool = False) -> dict:
    """One of the fixer's own files, {} when there is none. One that cannot be read, or holds a wrong shape (or, with
    whole, lacks a key), stops the run."""
    if not os.path.exists(path):
        return {}
    try:
        data = _json(path)
    except (OSError, ValueError):
        raise Damaged from None
    if not isinstance(data, dict) or not all(isinstance(data[k], t) if k in data else not whole for k, t in shapes.items()):
        raise Damaged
    return data


def _journal(state_path: str) -> dict:
    """The one split that is not finished, {} when none."""
    return _load(state_path + ".journal", JOURNAL, whole=True)


def _steps(plan: dict, which: str) -> list:
    """The writes that set the "new" title or words, or put the "old" ones back."""
    if plan["action"] == "title_from_heading":
        words = _new_text(plan["title"]) if which == "new" else _rich(_title(plan["page"]))
        return [("PATCH", f"/pages/{plan['pages'][0]}", _titled(words))]
    return [("PATCH", f"/blocks/{_id(e['block'])}", {e["kind"]: {e["field"]: e[which]}}) for e in plan["edits"]]


def _change(client: Client, plan: dict) -> str:
    if plan["action"] == "split_at_headings":
        return _split_apply(client, plan)
    done = 0
    try:
        for step in _steps(plan, "new"):
            done += 1  # before the call: a reply lost on the way may follow a done edit
            client.call(*step, tries=1)
        for edit in plan.get("edits") or []:  # read back: each block now shows the planned words and links
            block = client.call("GET", f"/blocks/{_id(edit['block'])}") or {}
            want = [p for item in edit["new"] for p in (item if isinstance(item, list) else [item])]
            if _said(_parts(block)) != _said(want):
                raise NotionError("read_back_differs")
        if _lost_subpages(client, plan["trees"]):
            raise NotionError("subpage_lost")
        return "relinked" if plan["action"] == "relink" else "titled"
    except Exception:  # noqa: BLE001 - any failure puts the words back
        back = all([_quiet(client, *step) for step in _steps(plan, "old")[:done]])
        return "put_back" if _bring_back(client, plan["trees"]) and back else "put_back_unverified"


def _saved(plan: dict) -> dict:
    """What a saved copy holds: the page before the change and, as a split goes on, what the split made."""
    return {"page_id": plan["pages"][0], "blocks": plan["trees"], "action": plan["action"], "page": plan["page"],
            "intro": plan.get("intro") or 0, **{k: plan.get(k) or [] for k in ("edits", "made", "headings", "parts")}}


def _read_saved(path: str) -> dict:
    saved = _json(path)
    return {"made": [], "headings": [], **saved, "pages": [saved["page_id"]], "trees": saved["blocks"]}


def _create(path: str, data: dict, indent=None) -> None:
    """A new file only its owner can read; one that exists is never written over."""
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        json.dump(data, out, indent=indent)


def _undo(client: Client, plan: dict) -> bool:
    """Put the saved page back; True when its title, properties, icon, cover and every block read as the copy does."""
    pid = plan["pages"][0]
    if plan["action"] == "split_at_headings":
        if _put_back_later(client, plan, {_id(t["block"]["id"]) for t in read_tree(client, pid)}) != "put_back":
            return False
    elif not all([_quiet(client, *step) for step in _steps(plan, "old")]):
        return False
    page = client.call("GET", f"/pages/{pid}") or {}
    return _look(page) == _look(plan["page"]) and _canon(read_tree(client, pid)) == _canon(plan["trees"])


def _hold(state_path: str, page_id: str) -> None:
    state = load_state(state_path)
    save_state(state_path, {**state, "restored": sorted({*(state.get("restored") or []), page_id})})


@contextmanager
def _locked(state_path: str):
    """One run at a time; BlockingIOError when another holds the lock."""
    lock = os.open(state_path + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(lock)


def _refused(why, /, **more) -> dict:
    """A fixed reason, or for an error its fixed code or else only its kind: never its text."""
    if isinstance(why, Exception):
        why = str(why)[:40] if isinstance(why, (NotionError, Skip)) else type(why).__name__
    return {"mode": "refused", "reason": why, **more}


def checked(state_path: str) -> dict:
    """A person has looked at the page a run could not finish: keep the fixer off it and drop the open entry."""
    try:
        with _locked(state_path):
            entry = _journal(state_path)
            if not entry:
                return {"mode": "checked", "result": "nothing_open"}
            _hold(state_path, entry["page"])
            os.remove(state_path + ".journal")
            return {"mode": "checked", "result": "closed"}
    except (OSError, Damaged) as error:
        return _refused(error)


def restore(saved_path: str, client, state_path: str) -> dict:
    """Put one page back from its saved copy and keep the fixer off it."""
    try:
        with _locked(state_path):
            plan = _read_saved(saved_path)
            _hold(state_path, plan["page_id"])  # first: a restore that stops half way is not changed again either
            entry = _journal(state_path)
            if entry.get("page") == plan["page_id"]:  # a killed run of the old version: its journal knows subpages the copy does not yet
                for key in ("made", "headings"):
                    plan[key] = sorted({*plan.get(key, []), *(entry.get(key) or [])})
            back = _undo(client, plan)
            if back and entry.get("page") == plan["page_id"]:
                os.remove(state_path + ".journal")
            return {"mode": "restore", "result": "restored" if back else "restore_unverified"}
    except (OSError, ValueError, KeyError, NotionError, Skip, Damaged) as error:
        return _refused(error)


def _tell(client: Client, page_id: str, today: str, fixed: list, waiting: list) -> None:
    """Paragraphs on the report page, as many as the list needs. Page names only."""
    words = f"{today} Notion cleanup."
    for said, names in (("Fixed", fixed), ("Waiting for you", waiting)):
        words += f" {said} {len(names)}: {', '.join(names)}." if names else ""
    chunks = _pieces([{**_new_text(words)[0], "plain_text": words}])[:100]
    blocks = [{"object": "block", "type": "paragraph",
               "paragraph": {"rich_text": _new_text(c[0]["text"]["content"])}} for c in chunks]
    client.call("PATCH", f"/blocks/{page_id}/children", {"children": blocks}, tries=1)


def _shown(title: str) -> str:
    return "(name withheld)" if secret_shaped(title) else title[:TITLE_MAX]


def _name(plan: dict) -> str:
    return _shown(plan.get("title") or page_title(plan["page"]).strip() or "(untitled)")


def _dead_words(dead: dict) -> str:
    """What Jim's list says about the links a page keeps."""
    said = [f"link to {_shown(title) or 'a page of unknown title'}, {state}" for title, state in dead.values()]
    return f" ({'; '.join(said)})" if said else ""


def _mark(case: str, ids: list, recs: dict) -> str:
    """A fingerprint of a candidate as it stands: it changes when any of its pages is edited."""
    text = "|".join([RULES, case, *(f"{i}:{(recs.get(i) or {}).get('edited', '')}" for i in ids)])
    return hashlib.sha256(text.encode()).hexdigest()[:20]


def load_state(path: str) -> dict:
    return _load(path, STATE)


def save_state(path: str, state: dict) -> None:
    temporary = f"{path}.tmp"
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        json.dump(state, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def fill_links(client: Client, recs: dict, known: dict, seconds: float) -> dict:
    """Read live pages not yet read at their current edit and keep the pages each links to by web address.
    A page that cannot be read is kept as unread (None) and tried again after the others."""
    live = {k: v for k, v in recs.items() if not _off(v)}
    for pid in known.keys() - live.keys():
        del known[pid]

    def current(pid: str) -> bool:
        return len(known.get(pid) or []) == 3 and known[pid][0] == live[pid].get("edited")

    stale = sorted(p for p in live if not current(p))
    failed = sorted(p for p in live if current(p) and known[p][1] is None)
    end = time.monotonic() + seconds
    for pid in stale + failed:
        if time.monotonic() >= end:
            break
        to, at_block = [], []
        if live[pid].get("blocks") != 0:
            try:
                trees = read_tree(client, pid)
                to, at_block = sorted(addresses_in(trees) - {pid}), sorted(addresses_in(trees, True))
            except (NotionError, Skip):
                to = at_block = None
        known[pid] = [live[pid].get("edited"), to, at_block]
    unread = [known[p][1] is None for p in live if current(p)]
    read = unread.count(False)
    return {"pages_read": read, "unreadable": sum(unread), "live_pages": len(live), "splits_wait": read < len(live)}


def run(manifest, policy, client, apply=False, env=None, now=None, report=None, fill_seconds=900.0,
        run_seconds=2400.0) -> dict:
    """-> counts only. Refuses a change unless the switch is on, the system's page ids are known and a state file and
    a backup folder outside the repository exist."""
    env = os.environ if env is None else env
    if not isinstance(manifest, dict) or not isinstance(manifest.get("pages"), dict):
        return _refused("manifest_invalid")
    if not isinstance(policy, dict) or not policy.get("protected") or not policy.get("creative"):
        return _refused("policy_missing")
    listed = policy_ids(policy)
    system = system_ids(env) | (listed or set())  # ids from the environment only add holds; they never open the gate
    folder, state_path = ((env.get(f"NOTION_FIXER_{name}") or "").strip() for name in ("BACKUP_DIR", "STATE"))
    if not state_path:
        return _refused("state_path_missing")  # the lock, the day's count and the link record
    if apply:
        where = Path(folder).resolve() if folder else None
        if (env.get(SWITCH) or "").strip().lower() != "on":
            return _refused("switch_off")
        if listed is None:
            return _refused("system_ids_missing")
        if where is None or not where.is_dir() or (REPO and (where == REPO or REPO in where.parents)):
            return _refused("backup_dir_missing_or_in_repo")
    try:
        with _locked(state_path):
            summary = _run(manifest, policy, client, apply, now or datetime.now(timezone.utc),
                           [] if report is None else report, system, folder, state_path, fill_seconds,
                           time.monotonic() + run_seconds)
    except BlockingIOError:
        return _refused("another_run_holds_the_lock")
    except Damaged:
        return _refused("state_damaged")
    if summary["mode"] != "refused":
        summary["system_ids"] = ("known" if listed is not None
                                 else "missing: a preview may list a system page; apply is refused")
    return summary


def _run(manifest, policy, client, apply, now, report, system, folder, state_path, fill_seconds, end) -> dict:
    today, state = now.astimezone(CT).strftime("%Y-%m-%d"), load_state(state_path)
    report_page, restored, told = _id(policy.get("report_page")), list(state.get("restored") or []), state.get("told") or ""
    held = set(restored) | ({report_page} if report_page else set())
    done_today = int(state.get("changed") or 0) if state.get("day") == today else 0
    recs = _records(manifest["pages"])
    gone = {k for k, v in recs.items() if _off(v)}
    known = dict(state.get("links") or {})
    links = fill_links(client, recs, known, fill_seconds)
    linked = {pid: {_id(i) for i in [*(rec.get("links") or []), *((known.get(pid) or [None, []])[1] or [])]}
              for pid, rec in recs.items() if pid not in gone}
    inbound = {i for pid, found in linked.items() for i in found - {pid}}
    by_case, would, for_jim, changed = Counter(), Counter(), Counter(), Counter()
    entry = _journal(state_path)
    if entry:
        held.add(entry["page"])  # not tried again in this run, settled or not
    if entry and apply:
        plan = {"page": {}}
        try:
            plan = _read_saved(entry["saved"])
            why = _settle(client, plan)
        except (OSError, ValueError, KeyError, IndexError, NotionError, Skip):
            why = "could_not_read"
        if why != "settled":  # stop: nothing else is changed while one page is half done
            mark = _digest(f"{entry['page']}|{why}")
            if report_page and told != mark:
                try:
                    _tell(client, report_page, today, [], [f"check {_name(plan)} (split not finished: {why})"])
                    save_state(state_path, {**state, "told": mark})
                except NotionError:
                    pass
            report.append({"case": "size", "pages": [entry["page"]], "done": why, "backup": entry["saved"]})
            return _refused("split_not_settled", why=why)
        os.remove(state_path + ".journal")
        changed["split_put_back"] = 1
    never = Holds(_named(policy, "protected") | _named(policy, "creative") | held, system)
    found, skipped = candidates(manifest, policy, held, linked, system)
    areas = _named(policy, "work_areas")
    at_block = {_id(i) for p, v in known.items() if p in recs and p not in gone and len(v) == 3 for i in v[2] or []}
    still = {_mark(case, ids, recs) for case, ids in found}
    remembered = {m: d for m, d in (state.get("skipped") or {}).items() if m in still}
    by_case.update(case for case, _ in found)
    inspected = passed_over = 0
    fixed, waiting = [], {}

    def keep() -> None:
        save_state(state_path, {"day": today, "changed": done_today, "skipped": remembered, "links": known,
                                "restored": restored, "told": told})

    def look(case: str, ids: list) -> dict:
        pid, rec = ids[0], recs.get(ids[0]) or {}
        if case == "broken_link":
            return _relink(client, pid, rec, gone, recs, never)
        if case == "duplicate_title":
            return _duplicate(client, ids, recs, inbound, never)
        if case == "untitled":
            return _untitled(client, pid, rec, inbound, never)
        return _split(client, pid, rec, at_block, never, not links["splits_wait"], areas)

    for case, ids in found:
        if inspected >= INSPECT_MAX or time.monotonic() >= end or (apply and done_today >= MAX_PER_DAY):
            break
        mark = _mark(case, ids, recs)
        if mark in remembered:
            passed_over += 1
            continue
        inspected += 1
        try:
            plan = look(case, ids)
        except Skip as why:
            skipped[why.reason] += 1
            if why.reason != "links_by_address_not_scanned":
                remembered[mark] = today
            report.append({"case": case, "pages": ids, "skip": why.reason})
            continue
        except NotionError:
            skipped["read_failed"] += 1  # not remembered: tried again next run
            continue
        action, pages, dead = plan["action"], plan["pages"], plan.get("dead") or {}
        if action in FOR_JIM or dead:
            listed = action if action in FOR_JIM else "for_jim_dead_link"
            for_jim[listed] += 1
            waiting[pages[0]] = _name(plan) + _dead_words(dead) + FOR_JIM[listed]
            kept = [{"target": t, "title": title, "state": now_is} for t, (title, now_is) in dead.items()]
            report.append({"case": case, "pages": pages, "for_jim": listed, "jim_yes": "", **({"links": kept} if kept else {})})
        if action in FOR_JIM:
            continue
        parts = plan.get("parts") or []
        cost = len(parts) + 1  # the source page and each new one
        if apply and done_today + cost > MAX_PER_DAY:
            skipped["day_limit"] += 1
            continue
        would[action] += 1
        if not apply:
            shown = {"title": _name(plan), "rule": plan["rule"], "parts": len(parts),
                     "headings": [p["title"] for p in parts]} if parts else {}
            report.append({"case": case, "pages": pages, "would": action, **shown})
            continue
        if writer := getattr(client, "writer", None):
            try:
                writer.call("GET", f"/pages/{pages[0]}")
            except NotionError:
                skipped["edit_login_cannot_reach"] += 1  # not remembered: Jim may connect the page later
                continue
        backup = os.path.join(folder, f"{pages[0]}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}.json")
        _create(backup, _saved(plan))
        done_today += cost
        keep()  # the day's share is reserved before the first write, so a killed run still has spent it
        if parts:
            save_state(state_path + ".journal", {"page": pages[0], "saved": backup})
            plan["note"] = lambda backup=backup, plan=plan: save_state(backup, _saved(plan))
        try:
            outcome = _change(client, plan)
        except Exception as error:  # noqa: BLE001 - one page fails alone; the saved copy stays
            outcome = f"failed_{type(error).__name__}"
        changed[outcome] += 1
        unsettled = parts and outcome not in ("split", "put_back", "page_changed_while_staging")
        if parts and not unsettled:
            os.remove(state_path + ".journal")
        if outcome in ("split", "titled", "relinked"):
            fixed.append(_name(plan))
        elif outcome != "page_changed_while_staging":
            waiting[pages[0]] = f"check {_name(plan)} ({outcome})"
        keep()
        report.append({"case": case, "pages": pages, "done": outcome, "backup": backup})
        if unsettled:
            break  # one half-done page at a time: the next run settles it before anything else
    mark = _digest("|".join(sorted(waiting))) if waiting else ""
    report_failed = False
    if apply and report_page and (fixed or (waiting and mark != told)):
        try:
            _tell(client, report_page, today, fixed, list(waiting.values()))
            told = mark
        except NotionError:
            report_failed = True
    keep()
    return {
        "mode": "apply" if apply else "preview",
        "candidates": by_case,
        "inspected": inspected,
        "skipped_on_an_earlier_run": passed_over,
        "not_inspected": len(found) - inspected - passed_over,
        "would_change": would,
        "for_jim": for_jim,
        "changed": changed,
        "changed_today": done_today,
        "per_day_at_most": MAX_PER_DAY,
        "skipped": skipped,
        "links_by_address": links,
        "report_failed": report_failed,
        "split_left_open": bool(_journal(state_path)),
        "notion_calls": getattr(client, "calls", 0),
        "saved_copy_holds": SAVED_COPY,
    }


def vault(envfile: str) -> dict:
    """The existing scan token and the system's page ids, read by name from the Bitwarden project the host user
    already reads; in memory only, never printed."""
    token = ""
    for line in open(os.path.expanduser(envfile), encoding="utf-8"):
        line = line.strip().removeprefix("export ")
        if line.startswith("BWS_ACCESS_TOKEN="):
            token = line.split("=", 1)[1].strip().strip("'\"")
    done = subprocess.run(["bws", "secret", "list", "-o", "json"], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "BWS_ACCESS_TOKEN": token})
    if done.returncode:
        raise NotionError("vault_unreadable")
    found = {row["key"].rsplit("/", 1)[-1]: row.get("value") for row in json.loads(done.stdout)}
    out = {k: v for k, v in found.items() if k.startswith("LIFEOS_NOTION_") and isinstance(v, str)}
    out["NOTION_TOKEN"] = found.get("NOTION_SCAN_TOKEN_1") or ""
    out["NOTION_WRITE_TOKEN"] = found.get("NOTION_READONLY_TOKEN") or ""  # despite its name it can edit
    return out


def _act(args, env: dict, report: list) -> dict:
    """What the command line asks for -> its summary."""
    state_path = (env.get("NOTION_FIXER_STATE") or "").strip()
    if args.checked:
        return checked(state_path)
    if args.vault:
        env.update(vault(args.vault))
    token, write = ((env.get(name) or "").strip() for name in ("NOTION_TOKEN", "NOTION_WRITE_TOKEN"))
    if not token:
        raise NotionError("token_missing")
    apply = args.apply or (args.nightly and (env.get(SWITCH) or "").strip().lower() == "on")
    if args.vault and (apply or args.restore) and not write:
        raise NotionError("write_token_missing")
    client = Routed(Client(token), Client(write)) if write else Client(token)
    if args.restore:
        if not state_path:
            raise NotionError("state_path_missing")
        return restore(os.path.expanduser(args.restore), client, state_path)
    return run(_json(args.manifest), _json(args.policy), client, apply, env, report=report, fill_seconds=args.fill_seconds)


def main(argv=None, env=None, stdout=None) -> int:
    env = dict(os.environ if env is None else env)
    parser = argparse.ArgumentParser(prog="notion-fixer")
    parser.add_argument("--manifest", help="the nightly scan's saved manifest")
    parser.add_argument("--policy", help="the scan's policy file (protected, creative and system pages)")
    parser.add_argument("--nightly", action="store_true", help=f"change pages only when {SWITCH}=on, else preview")
    parser.add_argument("--backup-dir", help="folder for saved copies (default NOTION_FIXER_BACKUP_DIR)")
    parser.add_argument("--restore", metavar="SAVED_COPY", help="put one page back from its saved copy")
    parser.add_argument("--state", help="the fixer's own state file (default NOTION_FIXER_STATE)")
    parser.add_argument("--checked", action="store_true", help="close a split a person has checked; the page is left as it is")
    parser.add_argument("--apply", action="store_true", help=f"change pages; also needs {SWITCH}=on")
    parser.add_argument("--report", help="write page ids and outcomes to this new file (mode 0600)")
    parser.add_argument("--vault", help="read the scan token and system ids from this Bitwarden access file")
    parser.add_argument("--fill-seconds", type=float, default=900.0, help="time to read pages for web links")
    args = parser.parse_args(argv)
    if not args.restore and not args.checked and not (args.manifest and args.policy):
        parser.error("--manifest and --policy are needed")
    if args.backup_dir:
        env["NOTION_FIXER_BACKUP_DIR"] = os.path.expanduser(args.backup_dir)
    if args.state:
        env["NOTION_FIXER_STATE"] = os.path.expanduser(args.state)
        os.makedirs(os.path.dirname(env["NOTION_FIXER_STATE"]) or ".", mode=0o700, exist_ok=True)
    report_path, report = os.path.expanduser(args.report or ""), []
    if report_path and os.path.exists(report_path):
        summary = _refused("report_exists")
    else:
        try:
            summary = _act(args, env, report)
        except (NotionError, OSError, ValueError) as error:
            summary = _refused(error)
        if report_path and not args.checked:
            _create(report_path, {"saved_copy_holds": SAVED_COPY, "pages": report}, indent=1)
    (stdout or sys.stdout).write(json.dumps(summary, sort_keys=True) + "\n")
    return 0 if summary["mode"] != "refused" else 2


if __name__ == "__main__":
    raise SystemExit(main())
