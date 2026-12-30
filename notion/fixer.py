"""Notion cleanup (HOUSE-1): four of the nightly grooming scan's flags become changes or a list for Jim.

It reads the scan's saved manifest as V7 writes it today and changes nothing by default. It never trashes a page:
copies and empty pages only go on a list for Jim, one entry per page with his yes left blank. By itself it only:
(The one exception: putting a split back trashes the subpages that split's own run created, never any other page.)

    broken_link      repoints a mention or a text link to a page that is now in the trash, or cannot be opened, to its
                     one proven live replacement (a live page with the same title under the same parent, never a numbered
                     section page); in a paragraph, heading, callout, list item, to-do, toggle, quote or table cell. It
                     never removes a link or turns it into plain words: any other such link, and every bookmark, embed,
                     link preview, caption link or link block, goes on Jim's list as it is
    untitled         gives a page with content its first heading as title (an empty, unlinked page is listed for Jim)
    duplicate_title  lists for Jim the unlinked copy of two pages under one parent that are equal in every block, nesting,
                     property, icon and cover and have no comments
    size             splits a page over 30,000 characters into 2 to 9 subpages, cut by the first rule that fits:
                     "headings" the highest level with at least two; "marks" two or more of one kind of the page's own
                     section marks (an all-bold short line, a short numbered title line, a divider, a date line, a toggle
                     or callout with a short first line); "size" parts of about 15,000 characters between top-level
                     blocks, never inside a list, after long blocks are cut into pieces. Text before the first cut stays on the page as its introduction. The
                     page gets one added heading above each subpage, made only of its own words ("Part 2 of 5: " and
                     the first readable words, about 60 characters in all, for a size cut). A backslash-n typed into the text stays
                     there; it counts as a line end for cuts and is left out of headings. A split that would leave a part
                     over 30,000 characters is not made: the page goes on Jim's list with that reason. "marks" and "size" apply only under a policy "work_areas" page;
                     any other long page without headings goes on Jim's list with the question whether it is creative.
                     The page needs no comments and no link to a block inside it (links to the whole page are fine).
                     A paragraph, bulleted item, quote, callout or code block with a text too long to write is written
                     or a block longer than a part, as several blocks of its kind, cut at a line end or else between words. Each subpage's words, formatting, links, mentions
                     and block settings (colour, icon, language, tick) are proved equal to its part before the old
                     blocks go, and the page is proved to read the same after; a failed proof puts the page back.

Safety: a page changes only when its whole parent chain was read live up to the workspace and no step is protected or
creative, and the page itself is not a system page; any gap, unsupported block, database row or credential flag is a
skip. After a change to a page's words or title every subpage is read back; one missing or in the trash is brought back
and the change undone. Preview is the default.
A change needs NOTION_FIXER_SWITCH=on and --apply or --nightly (deploy/notion-fixer.conf runs --nightly after the scan:
preview until the switch is on). Reads use the scan's login; changes use the login that can already edit. Before each change the page and its blocks are
saved to a new file (mode 0600) in a folder outside the repository. At most 10 pages change a day; a split counts as
the pages it makes. One run at a time holds a lock beside the state file; a damaged state file stops the run. Output
is counts only; page ids go only to --report FILE (mode 0600).

The policy file may also hold "system" ({page id: name}: canon and rule pages, never changed; a listed database's rows
are held too, the pages further below are not) and "report_page" (the page that is told, by name, what changed and what
newly waits for Jim), and "work_areas" ({page id: name}: non-creative areas, see size above). "protected" and
"creative" hold the page and everything under it.

--restore SAVED_COPY puts one changed page back and keeps the fixer off it from then on. A split's subpages and added
headings go to the trash, with anything written in them since. A run killed in the middle of a split leaves the copies where they are.

Web links: the scan does not record links by Notion web address, so each run reads up to --fill-seconds of pages and
keeps the pages each one links to by address in the state file, until every live page is read at its current edit.
Splits wait until then.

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
CASES = ("broken_link", "duplicate_title", "untitled", *SIZE)
STANDALONE = ("page_id", "workspace", "block_id")  # database rows are never changed
EDITABLE = ("paragraph", "heading_1", "heading_2", "heading_3", "callout")
MORE_TEXT = ("bulleted_list_item", "numbered_list_item", "to_do", "toggle", "quote")
HEADINGS = ("heading_1", "heading_2", "heading_3")
CUTTABLE = ("paragraph", "bulleted_list_item", "quote", "callout", "code")  # a long one can become several of its kind
CARDS = ("bookmark", "embed", "link_preview")  # never removed: a dead one goes on Jim's list
LEAF = ("child_page", "child_database")
MOVABLE = {
    "paragraph": ("rich_text", "color"),
    "heading_1": ("rich_text", "color", "is_toggleable"),
    "heading_2": ("rich_text", "color", "is_toggleable"),
    "heading_3": ("rich_text", "color", "is_toggleable"),
    "bulleted_list_item": ("rich_text", "color"),
    "numbered_list_item": ("rich_text", "color"),
    "to_do": ("rich_text", "checked", "color"),
    "quote": ("rich_text", "color"),
    "callout": ("rich_text", "icon", "color"),
    "toggle": ("rich_text", "color"),
    "code": ("rich_text", "language", "caption"),
    "divider": (),
    "table": ("table_width", "has_column_header", "has_row_header"),
    "table_row": ("cells",),
}
WRITER_MARKS = ("v7-", "Source: Granola transcript")  # blocks an automated writer finds again: never moved
PARENT_PATHS = {"page_id": "pages", "database_id": "databases", "data_source_id": "data_sources", "block_id": "blocks"}
FOR_JIM = ("for_jim_trash_copy", "for_jim_trash_empty", "for_jim_dead_link", "for_jim_ask_creative",
           "for_jim_part_too_long")
VOLATILE = frozenset(
    {"id", "created_time", "last_edited_time", "created_by", "last_edited_by", "parent", "request_id", "expiry_time"}
)
SAVED_COPY = "the page and its blocks; comments are not in it"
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


class Client:
    """Notion over HTTPS, under 3 calls a second. 429 waits and repeats; a failed write is never repeated."""

    def __init__(self, token: str) -> None:
        self.token, self.calls, self._last = token, 0, 0.0

    def call(self, method: str, path: str, body=None, tries: int = 4):
        for attempt in range(tries):
            time.sleep(max(0.0, self._last + 0.34 - time.monotonic()))
            self._last = time.monotonic()
            self.calls += 1
            data = None if body is None else json.dumps(body).encode()
            request = urllib.request.Request(API + path, data=data, method=method)
            request.add_header("Authorization", f"Bearer {self.token}")
            request.add_header("Notion-Version", VERSION)
            request.add_header("Content-Type", "application/json")
            try:
                with urllib.request.urlopen(request, timeout=60) as reply:
                    return json.loads(reply.read() or b"{}")
            except urllib.error.HTTPError as error:
                again = error.code == 429 or (error.code >= 500 and method == "GET")
                if not again or attempt == tries - 1:
                    raise NotionError(f"http_{error.code}") from None
                time.sleep(min(30.0, float(error.headers.get("Retry-After") or 2 ** attempt)))
            except (http.client.HTTPException, OSError, ValueError):  # dropped, reset, cut short, timed out
                if method != "GET" or attempt == tries - 1:
                    raise NotionError("network") from None
        raise NotionError("network")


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
    for n in range(200):
        for num in {f"{n:02d}", str(n)}:
            for dash in "—–-":
                names += [f"{num} {dash} section", f"{num} {dash} transcript section"]
            names += [f"r{r} section {num}" for r in range(1, 10)]
    names += [f"{name} — intact original" for name in names if name.startswith("r")]
    return frozenset(_digest(w) for name in names for w in (name, name + name))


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


def candidates(manifest: dict, policy: dict, held: set, known: dict | None = None,
               system: set = frozenset()) -> tuple[list, dict]:
    """-> ([(case, page ids)], counts skipped) from the manifest and the links by address. Pure: no Notion calls."""
    pages = {_id(k): v for k, v in manifest["pages"].items() if isinstance(v, dict)}
    gone = {k for k, v in pages.items() if v.get("trashed") or v.get("archived")}
    parents = {k: _parent_of(v) for k, v in pages.items()}
    for sid, source in (manifest.get("data_sources") or {}).items():
        if isinstance(source, dict):
            parents.setdefault(_id(sid), _id((source.get("parent") or ["", ""])[1]))
    protected = {_id(k) for k in policy.get("protected") or {}}
    creative = {_id(k) for k in policy.get("creative") or {}}
    accepted = {_id(k): set(v) for k, v in (policy.get("accepted") or {}).items() if isinstance(v, dict)}
    never = protected | creative | held
    found, skipped, titles = [], {}, {}
    sources = {_id(k): _id((v.get("parent") or ["", ""])[1]) for k, v in (manifest.get("data_sources") or {}).items()
               if isinstance(v, dict)}

    def is_system(pid: str) -> bool:
        kind, above = [*(pages[pid].get("parent") or []), "", ""][:2]
        row = kind in ("data_source_id", "database_id") and {_id(above), sources.get(_id(above))} & system
        return pid in system or bool(row)

    def skip(why: str, n: int = 1) -> None:
        skipped[why] = skipped.get(why, 0) + n

    for pid, rec in pages.items():
        if pid in gone or protected & {pid, *_ancestors(pid, parents)}:
            continue
        up = {pid, *_ancestors(pid, parents)}
        cases = []
        chars = _chars(rec)
        if not creative & up and chars > SIZE["size_remediation"]:
            cases.append("size_critical" if chars > SIZE["size_critical"] else "size_remediation")
        by_address = ((known or {}).get(pid) or [None, None])[1] or []
        if any(_id(link) in gone for link in [*(rec.get("links") or []), *by_address]):
            cases.append("broken_link")
        standalone = (rec.get("parent") or [""])[0] in STANDALONE
        key = rec.get("title_key")
        if standalone and key == "":
            cases.append("untitled")
        elif standalone and key and key != "withheld" and key != "section" and key not in SECTION_KEYS:
            titles.setdefault((parents.get(pid, ""), key), []).append(pid)
        cases = [c for c in cases if c not in accepted.get(pid, ())]
        for case in cases:
            if never & up or is_system(pid):
                skip("protected_or_creative")
            elif rec.get("findings") or rec.get("ok") is False:
                skip("credential_or_unread")
            elif not standalone:
                skip("database_row")
            else:
                found.append(("size" if case in SIZE else case, [pid]))
    for (parent, _), same in sorted(titles.items()):
        if len(same) < 2:
            continue
        same = [p for p in same if "duplicate_title" not in accepted.get(p, ())]
        bad = [p for p in same if never & {p, *_ancestors(p, parents)} or is_system(p) or pages[p].get("findings") or pages[p].get("ok") is False]
        if bad or len(same) < 2:
            skip("duplicate_partly_held", len(same))
        else:
            found.append(("duplicate_title", sorted(same)))
    return found, skipped


def _chain(client: Client, found: dict, never: set) -> set:
    """Read every parent live up to the workspace; a protected step or any gap is a skip."""
    seen, parent = set(), found.get("parent") or {}
    for _ in range(CHAIN_MAX):
        kind = parent.get("type") if isinstance(parent, dict) else None
        if kind == "workspace":
            return seen
        if kind not in PARENT_PATHS or not isinstance(parent.get(kind), str):
            raise Skip("parent_chain_incomplete")
        if {_id(v) for k, v in parent.items() if k.endswith("_id") and isinstance(v, str)} & never:
            raise Skip("protected_or_creative")
        ident = _id(parent[kind])
        if ident in seen:
            raise Skip("parent_chain_incomplete")
        seen.add(ident)
        try:
            above = client.call("GET", f"/{PARENT_PATHS[kind]}/{ident}")
        except NotionError:
            raise Skip("parent_chain_incomplete") from None
        parent = (above or {}).get("parent") or {}
    raise Skip("parent_chain_incomplete")


def _fresh(client: Client, pid: str, rec: dict, never: Holds, above: set | None = None) -> dict:
    if pid in never or pid in never.single:
        raise Skip("protected_or_creative")
    page = client.call("GET", f"/pages/{pid}")
    if not isinstance(page, dict) or page.get("in_trash") or page.get("archived"):
        raise Skip("gone")
    if rec.get("edited") and str(page.get("last_edited_time") or "")[:30] != rec["edited"]:
        raise Skip("changed_since_scan")
    parent = page.get("parent") or {}
    if never.single and parent.get("type") in ("data_source_id", "database_id"):  # a row
        holders = [parent]
        if parent.get("data_source_id"):  # the list may name the database that holds the data source
            try:
                source = client.call("GET", f"/data_sources/{_id(parent['data_source_id'])}") or {}
            except NotionError:
                raise Skip("parent_chain_incomplete") from None
            holders.append(source.get("parent") or {})
        if {_id(v) for h in holders for k, v in h.items() if k.endswith("_id") and isinstance(v, str)} & never.single:
            raise Skip("protected_or_creative")  # a row of a system database
    seen = _chain(client, page, never)
    if above is not None:
        above |= seen
    return page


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


def _parts(block: dict) -> list:
    body = block.get(block.get("type")) or {}
    return list(body.get("rich_text") or []) + [p for cell in body.get("cells") or [] for p in cell]


def _text(block: dict) -> str:
    return "".join(str(p.get("plain_text") or "") for p in _parts(block))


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
        marks = [p.get("type"), json.dumps(p.get("annotations") or {}, sort_keys=True),
                 _goes(((p.get("text") or {}).get("link") or {}).get("url"))]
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
    kind = b.get("type")
    body = b.get(kind) or {}
    settings = {k: _icon(body[k]) if k == "icon" else body[k] for k in MOVABLE.get(kind, ())
                if k not in ("rich_text", "cells", "caption") and body.get(k) not in (None, False, "default")}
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
    return address_id(((part.get("text") or {}).get("link") or {}).get("url")) if part.get("type") == "text" else ""


def _runs(trees: list) -> list:
    """Every word of a block tree in order with its formatting and link, however it is cut into blocks and pieces."""
    out = []
    for block in _walk(trees):
        _merge(out, [*_parts(block), *((block.get(block.get("type")) or {}).get("caption") or [])])
    return out


def _reach(words: str, start: int = 0) -> int:
    """Where one write can end: Notion counts UTF-16 units, so most emoji count twice."""
    units = 0
    for i in range(start, len(words)):
        units += 2 if ord(words[i]) > 0xFFFF else 1
        if units > TEXT_PIECE_MAX:
            return i
    return len(words)


def _long(block: dict) -> bool:
    words = (str((p.get("text") or {}).get("content") or "") for p in _parts(block))
    return any(_reach(w) < len(w) for w in words)


def _ends_line(words: str) -> bool:
    return words.endswith(("\n", "\\n"))


def _pieces(parts: list) -> list:
    """One block's rich text as several, each short enough to write, cut at a line end (typed or real) where one is in
    the second half of what fits, else between words."""
    spans, solid, full = [], [], ""
    for p in parts:
        words = str((p.get("text") or {}).get("content") if p.get("type") == "text" else p.get("plain_text") or "")
        spans.append((len(full), len(full) + len(words), p))
        if p.get("type") != "text":
            solid.append((len(full), len(full) + len(words)))  # a mention or formula is never cut
        full += words
    cuts = [0]
    while (end := _reach(full, cuts[-1])) < len(full):
        free = [i for i in range(end, cuts[-1], -1) if not any(a < i < b for a, b in solid)]
        half = cuts[-1] + (end - cuts[-1]) // 2
        at = (next((i for i in free if i > half and _ends_line(full[cuts[-1]:i])), 0)
              or next((i for i in free if full[i - 1].isspace() or _ends_line(full[cuts[-1]:i])), 0))
        if not at:
            raise Skip("long_text_piece")
        cuts.append(at)
    cuts.append(len(full))
    out = []
    for a, b in zip(cuts, cuts[1:]):
        chunk = []
        for start, end, p in spans:
            if p.get("type") != "text":
                if a <= start < b:
                    chunk.append(p)
            elif max(a, start) < min(b, end):
                words = full[max(a, start):min(b, end)]
                chunk.append({**p, "text": {**p["text"], "content": words}, "plain_text": words})
        out.append(chunk)
    return out


def _cut(trees: list) -> list:
    """The blocks as a split writes them: one with a text too long to write, or longer than a part, becomes several of
    its kind. A text too long to write that cannot be cut skips the page."""
    out = []
    for tree in trees:
        block = tree["block"]
        caption = (block.get(block["type"]) or {}).get("caption") or []
        if _long({"type": "caption", "caption": {"rich_text": caption}}):
            raise Skip("long_text_piece")  # a caption is never cut
        oversize = block["type"] in CUTTABLE and not tree["kids"] and len(_text(block)) > PART_CHARS
        if not (_long(block) or oversize):
            out.append({"block": block, "kids": _cut(tree["kids"])})
            continue
        kind = block["type"]
        if kind not in CUTTABLE or tree["kids"]:  # where its sub-blocks belong cannot be kept
            raise Skip("long_text_piece")
        chunks = _pieces(_parts(block))
        for n, chunk in enumerate(chunks, 1):
            body = {**block[kind], "rich_text": chunk}
            if kind == "code" and n < len(chunks):
                body["caption"] = []  # said once, under the last piece
            out.append({"block": {**block, kind: body}, "kids": []})
    return out


def _has_comments(client: Client, pid: str, trees: list) -> bool:
    ids = [pid, *(b["id"] for b in _walk(trees))]
    if len(ids) > COMMENT_CHECK_MAX:
        raise Skip("too_many_blocks_to_check_comments")
    return any((client.call("GET", f"/comments?block_id={_id(i)}&page_size=1") or {}).get("results") for i in ids)


def _said(parts: list) -> list:
    """Words and links, the same for a part Notion returned and a part about to be sent."""
    return [(_target(p), (p.get("text") or {}).get("content"), _goes(((p.get("text") or {}).get("link") or {}).get("url")))
            for p in parts if p.get("type") == "text" or _target(p)]


def _canon(value):
    if isinstance(value, dict):
        return {k: _canon(v) for k, v in sorted(value.items()) if k not in VOLATILE}
    if isinstance(value, list):
        return [_canon(v) for v in value]
    if isinstance(value, str) and value.startswith("https://") and ("X-Amz-" in value or "amazonaws.com" in value):
        return value.split("?", 1)[0]  # a Notion-hosted file's signed address changes on every read
    return value


def _shape(trees: list) -> list:
    return [{"block": t["block"], "kids": _shape(t["kids"])} for t in trees]


def page_title(page: dict) -> str:
    for prop in (page.get("properties") or {}).values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            return "".join(str(p.get("plain_text") or "") for p in prop.get("title") or [])
    return ""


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
    if not key or not parent or key == "section" or key in SECTION_KEYS:
        return ""
    found = [
        pid for pid, other in recs.items()
        if pid != gone_id and not other.get("trashed") and not other.get("archived")
        and other.get("title_key") == key and _parent_of(other) == parent
    ]
    return found[0] if len(found) == 1 else ""


def _still_fits(client: Client, pid: str, gone: dict) -> bool:
    """The scan's record of a replacement may be a day old: it must open now, not be in the trash, and still have the
    gone page's title and parent. A replacement that sits under a block is left for Jim."""
    try:
        page = client.call("GET", f"/pages/{pid}")
    except NotionError as error:
        if str(error) not in ("http_403", "http_404"):
            raise
        return False
    if not page or page.get("in_trash") or page.get("archived"):
        return False
    parent = page.get("parent") or {}
    words = " ".join(page_title(page).split()).casefold()  # the scan's own rule for a title key
    return parent.get("type") != "block_id" and _digest(words) == gone.get("title_key") and _id(parent.get(parent.get("type"))) == _parent_of(gone)


def _lost_subpages(client: Client, trees: list) -> list:
    """The subpages among these blocks that cannot be opened now or are in the trash."""
    lost = []
    for block in _walk(trees):
        if block.get("type") == "child_page":
            try:
                page = client.call("GET", f"/pages/{_id(block['id'])}")
            except NotionError:
                page = None
            if not page or page.get("in_trash") or page.get("archived"):
                lost.append(block["id"])
    return lost


def _bring_back(client: Client, trees: list) -> bool:
    """Un-trash whatever subpage a change lost; True when each one opens again."""
    for ident in _lost_subpages(client, trees):
        _quiet(client, "PATCH", f"/pages/{_id(ident)}", {"in_trash": False})
    return not _lost_subpages(client, trees)


def _relink(client: Client, pid: str, rec: dict, gone: set, recs: dict, never: set) -> dict:
    page, trees = _fresh(client, pid, rec, never), _read(client, pid)
    found = []  # (block, pages its mentions and text links name, pages its cards name, its link previews)
    for block in _walk(trees):
        kind = block.get("type")
        body = block.get(kind) or {}
        parts = _parts(block)
        previews = [p for p in parts if (p.get("mention") or {}).get("type") in ("link_preview", "link_mention")]
        cards = addresses_in([body.get("url") and {"url": body["url"]} if kind in CARDS else None,
                              body.get("caption"), previews]) & gone
        if kind == "link_to_page":
            cards |= {_id(body.get("page_id"))} & gone
        named = {_target(p) or _linked(p) for p in parts} & gone
        if named or cards:
            found.append((block, named, cards, previews))
    if not found:
        raise Skip("link_not_found")
    dead = {}  # page -> (its title, what can be done with it)
    for target in sorted(set().union(*(named | cards for _, named, cards, _ in found))):
        try:
            live = client.call("GET", f"/pages/{target}")  # the manifest may be a day old: look now
        except NotionError as error:
            if str(error) not in ("http_403", "http_404"):
                raise
            dead[target] = ("", "cannot be opened (deleted, or no access)")
            continue
        if isinstance(live, dict) and (live.get("in_trash") or live.get("archived")):
            dead[target] = (page_title(live).strip(), "still in the Trash, can be restored")
    if not dead:
        raise Skip("target_not_in_trash")
    to = {target: new for target in dead if (new := replacement(target, recs)) and _still_fits(client, new, recs[target])}
    hits, listed = [], {}
    for block, named, cards, previews in found:
        parts, mine = _parts(block), named & set(dead)
        kind = block.get("type")
        # a mention with no replacement keeps its whole block as it is: writing it back might not keep the mention
        write = ((kind == "table_row" or kind in EDITABLE + MORE_TEXT) and not _long(block) and not previews
                 and all(_target(p) in to for p in parts if _target(p) in dead))
        if write and mine & set(to):
            hits.append(block)
        for target in (cards & set(dead)) | (mine - set(to) if write else mine):
            listed[target] = dead[target]
    plan = {"case": "broken_link", "pages": [pid], "page": page, "trees": trees, "dead": listed}
    if not hits:
        return {**plan, "action": "for_jim_dead_link"}
    if _lost_subpages(client, trees):
        raise Skip("subpage_unreadable")  # it could not be proved afterwards

    def swap(parts: list) -> list:
        out = []
        for p in parts:
            if _target(p) in to:
                item = {"type": "mention", "mention": {"type": "page", "page": {"id": to[_target(p)]}}}
            elif _linked(p) in to:  # a text link: the words stay as they are
                link = {"url": f"https://www.notion.so/{to[_linked(p)]}"}
                item = {"type": "text", "text": {"content": p["text"].get("content", ""), "link": link}}
            else:
                out += _rich([p])
                continue
            out.append({**item, **({"annotations": p["annotations"]} if p.get("annotations") else {})})
        return out

    edits = []
    for block in hits:
        kind, body = block["type"], block.get(block["type"]) or {}
        if kind == "table_row":
            cells = body.get("cells") or []
            edits.append({"block": block["id"], "kind": kind, "field": "cells", "new": [swap(c) for c in cells], "old": [_rich(c) for c in cells]})
        else:
            rich = body.get("rich_text") or []
            edits.append({"block": block["id"], "kind": kind, "field": "rich_text", "new": swap(rich), "old": _rich(rich)})
    return {**plan, "action": "relink", "edits": edits}


def _duplicate(client: Client, ids: list, recs: dict, inbound: dict, never: set) -> dict:
    if len(ids) != 2:
        raise Skip("more_than_two")
    got = [(pid, _fresh(client, pid, recs.get(pid) or {}, never), _read(client, pid)) for pid in ids]
    (a, pa, ta), (b, pb, tb) = got
    look = ("properties", "icon", "cover")
    if _canon({k: pa.get(k) for k in look}) != _canon({k: pb.get(k) for k in look}) or _canon(_shape(ta)) != _canon(_shape(tb)):
        raise Skip("pages_differ")
    if any(block.get("type") in LEAF for block in [*_walk(ta), *_walk(tb)]):
        raise Skip("has_subpages")
    linked = [pid for pid in ids if inbound.get(pid)]
    if len(linked) == 2:
        raise Skip("both_linked")
    if linked:
        keep = linked[0]
    elif pa.get("created_time") and pb.get("created_time") and pa["created_time"] != pb["created_time"]:
        keep = a if pa["created_time"] < pb["created_time"] else b
    else:
        raise Skip("no_way_to_choose")
    if any(_has_comments(client, pid, trees) for pid, _, trees in got):
        raise Skip("has_comments")
    drop, page, trees = next(g for g in got if g[0] != keep)
    return {"case": "duplicate_title", "action": "for_jim_trash_copy", "pages": [drop], "page": page, "trees": trees}


def _untitled(client: Client, pid: str, rec: dict, inbound: dict, never: set) -> dict:
    page = _fresh(client, pid, rec, never)
    if page_title(page).strip():
        raise Skip("has_title_now")
    trees = _read(client, pid)
    plan = {"case": "untitled", "pages": [pid], "page": page, "trees": trees}
    if not trees and not page.get("cover") and not page.get("icon"):
        if inbound.get(pid):
            raise Skip("linked_from_other_pages")
        if _has_comments(client, pid, trees):
            raise Skip("has_comments")
        return {**plan, "action": "for_jim_trash_empty"}
    heading = next((t["block"] for t in trees if t["block"].get("type") in HEADINGS and _text(t["block"]).strip()), None)
    if heading is None:
        raise Skip("no_heading")
    title = " ".join(_text(heading).split())[:TITLE_MAX]
    if secret_shaped(title):
        raise Skip("heading_not_usable")
    if _lost_subpages(client, trees):
        raise Skip("subpage_unreadable")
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
    return sum(len(_text(b)) + sum(len(str(p.get("plain_text") or ""))
                                   for p in (b.get(b["type"]) or {}).get("caption") or []) for b in _walk(trees))


def _mark_kind(block: dict) -> str:
    """Which of the page's own section marks a top-level block is, "" for none."""
    kind, words, line = block.get("type"), _text(block).strip(), _first_line(block)
    if kind == "divider":
        return "divider"
    if not line or len(line) > MARK_MAX:
        return ""
    if kind in ("toggle", "callout"):
        return kind
    if kind != "paragraph" or "\n" in _TYPED.sub("\n", words):
        return ""
    if _DATE.fullmatch(line):
        return "date"
    if _NUMBERED.fullmatch(line):
        return "numbered"
    bold = all((p.get("annotations") or {}).get("bold") for p in _parts(block) if str(p.get("plain_text") or "").strip())
    return "bold" if bold else ""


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


def _split(client: Client, pid: str, rec: dict, at_block: set, never: set, addresses_done: bool, areas: set) -> dict:
    if not addresses_done:
        raise Skip("links_by_address_not_scanned")  # a page linked by web address is not known yet
    if pid in at_block:
        raise Skip("linked_at_a_block")  # the link would open the page at its top
    above: set = set()
    page, top = _fresh(client, pid, rec, never, above), _read(client, pid)
    blocks = list(_walk(top))
    if any(b.get("type") in LEAF for b in blocks):
        raise Skip("already_split")
    if any(b.get("type") not in MOVABLE for b in blocks):
        raise Skip("blocks_that_stay")
    if any(_text(b).startswith(WRITER_MARKS) or "reconstruction/v1" in _text(b) for b in blocks):
        raise Skip("blocks_that_stay")
    if any(((b.get(b["type"]) or {}).get("icon") or {}).get("type") == "file" for b in blocks):
        raise Skip("blocks_that_stay")  # an uploaded icon cannot be written again
    if any((p.get("mention") or {}).get("type") in ("link_preview", "link_mention") for b in blocks for p in _parts(b)):
        raise Skip("part_cannot_be_written")
    level = next((h for h in HEADINGS if sum(t["block"]["type"] == h for t in top) >= 2), None)
    if level:
        rule, starts = "headings", [n for n, t in enumerate(top) if t["block"]["type"] == level]
        titles = [" ".join(_TYPED.sub(" ", _text(top[a]["block"])).split())[:TITLE_MAX] for a in starts]
        if len(starts) > MAX_PARTS:
            raise Skip("too_many_parts")
    elif not above & areas:  # whether it is creative writing is Jim's to say, never guessed from the words
        return {"case": "size", "action": "for_jim_ask_creative", "pages": [pid], "page": page, "trees": top}
    else:
        marked = _by_marks(top)
        if marked:
            rule, (starts, titles) = "marks", marked
        else:  # long blocks are cut first, so a part can start inside one
            rule, flat = "size", _cut(top)
            starts, titles = _by_size(flat)
    intro = 0 if rule == "size" else starts[0]
    if rule != "size":
        groups = [_cut([t]) for t in top[intro:]]
        flat = [piece for group in groups for piece in group]
        starts = [sum(len(g) for g in groups[:a - intro]) for a in starts]
    if _runs(top[intro:]) != _runs(flat):
        raise Skip("text_differs")
    if not all(titles) or any(secret_shaped(t) for t in titles):
        raise Skip("headings_not_usable")
    titles = [f"{t} ({titles[:n].count(t) + 1})" if titles.count(t) > 1 else t for n, t in enumerate(titles)]
    moved = {_id(b["id"]) for b in _walk(top[intro:])}  # a moved block gets a new id
    for b in blocks:
        for p in _parts(b):
            href = str(p.get("href") or ((p.get("text") or {}).get("link") or {}).get("url") or "")
            if "#" in href and _id(href.rsplit("#", 1)[1]) in moved:
                raise Skip("linked_at_a_block")
    parts = [{"title": t, "copy": flat[a:b], "span": (a, b)}
             for t, a, b in zip(titles, starts, starts[1:] + [len(flat)])]
    if max(_size(top[:intro]), *(_size(p["copy"]) for p in parts)) > SIZE["size_remediation"]:
        return {"case": "size", "action": "for_jim_part_too_long", "pages": [pid], "page": page, "trees": top}
    if _has_comments(client, pid, top):
        raise Skip("has_comments")
    return {"case": "size", "action": "split_at_headings", "rule": rule, "intro": intro, "pages": [pid],
            "page": page, "trees": top, "parts": parts}


def _payload(tree: dict, with_kids: bool) -> dict:
    block = tree["block"]
    kind = block["type"]
    body = block.get(kind) or {}
    out = {k: body[k] for k in MOVABLE[kind] if k in body and k not in ("rich_text", "cells", "caption")}
    for k in ("rich_text", "caption"):
        if k in MOVABLE[kind]:
            out[k] = _rich(body.get(k))
    if kind == "table_row":
        out["cells"] = [_rich(cell) for cell in body.get("cells") or []]
    if kind == "table" or (with_kids and tree["kids"]):
        out["children"] = [_payload(kid, False) for kid in tree["kids"]]  # a table is made with its rows
    return {"object": "block", "type": kind, kind: out}


def _append(client: Client, parent: str, trees: list) -> None:
    """Copy block trees under a page or block, any depth: each level is written, then the blocks under it."""
    for start in range(0, len(trees), 90):
        chunk = trees[start:start + 90]
        made = client.call("PATCH", f"/blocks/{_id(parent)}/children", {"children": [_payload(t, False) for t in chunk]}, tries=1)
        results = made.get("results") or []
        if len(results) != len(chunk):
            raise NotionError("append_mismatch")
        for tree, new in zip(chunk, results):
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


def _split_apply(client: Client, plan: dict) -> str:
    pid, made, gone, lost, headings = plan["pages"][0], [], [], [], []
    plan["made"], plan["headings"] = made, headings
    intro, moving = plan["trees"][:plan["intro"]], plan["trees"][plan["intro"]:]
    note = plan.get("note") or (lambda step: None)  # keeps the journal current; a failure there stops the split
    try:
        for part in plan["parts"]:
            note("creating")
            lost.append(part["title"])  # until a reply comes, a block or page may exist; it is never searched for
            heading = {"object": "block", "type": "heading_2",
                       "heading_2": {"rich_text": [{"type": "text", "text": {"content": part["title"]}}]}}
            added = client.call("PATCH", f"/blocks/{pid}/children", {"children": [heading]}, tries=1).get("results") or []
            if len(added) != 1:
                raise NotionError("append_mismatch")
            headings.append(added[0]["id"])
            note("creating")
            child = client.call("POST", "/pages", {"parent": {"page_id": pid}, "properties": {"title": {"title": [{"type": "text", "text": {"content": part["title"]}}]}}}, tries=1)
            made.append(child["id"])
            lost.pop()
            note("copying")  # the new page's id is on disk before anything is put into it
            _append(client, child["id"], part["copy"])
            copied = read_tree(client, child["id"])
            if not _same(part["copy"], copied) or _runs(part["copy"]) != _runs(copied):
                raise NotionError("copy_differs")
        mine = {_id(m) for m in made + headings}
        if _canon(_shape([t for t in read_tree(client, pid) if _id(t["block"]["id"]) not in mine])) != _canon(_shape(plan["trees"])):
            return _put_back(client, plan, made, [], lost, changed=True)  # someone edited it while it was copied: theirs stays
        note("removing")
        for tree in moving:
            gone.append(tree["block"]["id"])  # before the call: a reply lost on the way may follow a done delete
            client.call("DELETE", f"/blocks/{_id(tree['block']['id'])}", tries=1)
        after = read_tree(client, pid)
        index = [(t["block"]["type"], (t["block"].get("child_page") or {}).get("title") or _text(t["block"]),
                  _id(t["block"]["id"])) for t in after[len(intro):]]
        want = [row for p, h, i in zip(plan["parts"], headings, made)
                for row in (("heading_2", p["title"], _id(h)), ("child_page", p["title"], _id(i)))]
        if index != want or _canon(_shape(after[:len(intro)])) != _canon(_shape(intro)):
            raise NotionError("index_differs")
        copied = [t for i in made for t in read_tree(client, i)]
        if not _same([t for p in plan["parts"] for t in p["copy"]], copied) or _runs(moving) != _runs(copied):
            raise NotionError("text_differs")
        return "split"
    except Exception:  # noqa: BLE001 - any failure puts the page back
        return _put_back(client, plan, made, gone, lost)


def _put_back(client: Client, plan: dict, made: list, gone: list, lost: list, changed: bool = False) -> str:
    """Only pages and headings whose id this run got back from its own create call are trashed."""
    ok = True
    for block in gone:
        ok = _quiet(client, "PATCH", f"/blocks/{_id(block)}", {"in_trash": False}) and ok
    for child in made:
        ok = _quiet(client, "PATCH", f"/pages/{_id(child)}", {"in_trash": True}) and ok
    for heading in plan.get("headings") or []:
        ok = _quiet(client, "DELETE", f"/blocks/{_id(heading)}", None) and ok
    if changed:
        return "page_changed_while_staging" if ok else "put_back_unverified"
    back = ok and _restore_order(client, plan)
    if lost:  # a create got no reply: a leftover subpage may be there; the report names the page to check
        return "lost_subpage_check"
    return "put_back" if back else "put_back_unverified"


def _restore_order(client: Client, plan: dict) -> bool:
    """True only when the page reads exactly as before. Notion may put an un-trashed block at the end of the page: then
    every block from the first one out of place on is trashed and un-trashed again in the old order, so each lands last
    in turn and keeps its id."""
    pid, want = plan["pages"][0], [_id(t["block"]["id"]) for t in plan["trees"]]
    try:
        for attempt in range(2):
            live = read_tree(client, pid)
            ids = [_id(t["block"]["id"]) for t in live]
            if ids == want:
                return _same(plan["trees"], live)
            if attempt or sorted(ids) != sorted(want):
                return False
            first = next(n for n, (a, b) in enumerate(zip(ids, want)) if a != b)
            for block in want[first:]:
                try:
                    client.call("DELETE", f"/blocks/{block}", tries=1)
                except NotionError:
                    pass  # un-trashed below either way
            if not all([_quiet(client, "PATCH", f"/blocks/{block}", {"in_trash": False}) for block in want[first:]]):
                return False
    except (NotionError, Skip):
        return False
    return False


def _within(found: list, expected: list) -> bool:
    """Every line found is one of the expected lines, in their order: nobody added or changed words."""
    rest = iter(expected)
    return all(line in rest for line in found)


def _settle(client: Client, entry: dict, saved: dict) -> str:
    """Put a page a run left mid-split back, and prove it. Nothing is written unless it can still read as before.
    -> settled, or why not."""
    pid, trees, made = entry["page"], saved["blocks"], [_id(m) for m in entry["made"]]
    heads = [_id(h) for h in entry.get("headings") or []]
    live = {_id(t["block"]["id"]): t for t in read_tree(client, pid)}
    old = {_id(t["block"]["id"]): t for t in trees}
    if any(i not in old and i not in made and i not in heads for i in live):
        return "unknown_block_on_page"  # perhaps a copy whose id never came back: a person looks
    if any(not _same([old[i]], [live[i]]) for i in live if i in old):
        return "page_was_edited"
    if any(h in live and _text(live[h]["block"]) != title for h, title in zip(heads, entry.get("titles") or [])):
        return "heading_was_edited"
    copies = [i for i in made if i in live]
    pieces = _cut(trees[entry["intro"]:]) if copies else []
    for i in copies:
        a, b = entry["parts"][made.index(i)]
        if not _within(_lines(read_tree(client, i)), _lines(pieces[a:b])):
            return "copy_was_edited"
    gone = [t["block"]["id"] for t in trees if _id(t["block"]["id"]) not in live]
    plan = {"pages": [pid], "trees": trees, "headings": [h for h in heads if h in live]}
    out = _put_back(client, plan, copies, gone, [])
    return "settled" if out == "put_back" else out


def _journal(state_path: str) -> dict:
    """The one split that is not finished, {} when none. A journal that cannot be read stops the run."""
    path = state_path + ".journal"
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            entry = json.load(handle)
        if not (isinstance(entry["page"], str) and isinstance(entry["saved"], str)
                and isinstance(entry["made"], list) and isinstance(entry["parts"], list)
                and isinstance(entry["intro"], int)):
            raise Damaged
    except (OSError, ValueError, KeyError, TypeError):
        raise Damaged from None
    return entry


def _change(client: Client, plan: dict) -> str:
    pid = plan["pages"][0]
    if plan["action"] == "title_from_heading":
        try:
            client.call("PATCH", f"/pages/{pid}", {"properties": {"title": {"title": [{"type": "text", "text": {"content": plan["title"]}}]}}}, tries=1)
            if not _lost_subpages(client, plan["trees"]):
                return "titled"
        except NotionError:
            pass  # the reply may be lost after the title was set: put it back and look at the subpages
        old = next((p.get("title") for p in plan["page"].get("properties", {}).values() if p.get("type") == "title"), [])
        ok = _quiet(client, "PATCH", f"/pages/{pid}", {"properties": {"title": {"title": _rich(old)}}})
        return "put_back" if _bring_back(client, plan["trees"]) and ok else "put_back_unverified"
    if plan["action"] == "split_at_headings":
        return _split_apply(client, plan)
    done = []
    try:
        for edit in plan["edits"]:
            done.append(edit)  # before the call: a reply lost on the way may follow a done edit
            client.call("PATCH", f"/blocks/{_id(edit['block'])}", {edit["kind"]: {edit["field"]: edit["new"]}}, tries=1)
        for edit in plan["edits"]:  # read back: each block now shows the planned words and links
            block = client.call("GET", f"/blocks/{_id(edit['block'])}") or {}
            want = [p for item in edit["new"] for p in (item if isinstance(item, list) else [item])]
            if _said(_parts(block)) != _said(want):
                raise NotionError("read_back_differs")
        if _lost_subpages(client, plan["trees"]):
            raise NotionError("subpage_lost")
        return plan["action"] + "ed"
    except Exception:  # noqa: BLE001 - any failure puts the words back
        back = [_quiet(client, "PATCH", f"/blocks/{_id(e['block'])}", {e["kind"]: {e["field"]: e["old"]}}) for e in done]
        return "put_back" if _bring_back(client, plan["trees"]) and all(back) else "put_back_unverified"


def _saved(plan: dict) -> dict:
    return {"page_id": plan["pages"][0], "action": plan["action"], "page": plan["page"], "blocks": plan["trees"],
            "edits": plan.get("edits") or [], "made": plan.get("made") or [],
            "headings": plan.get("headings") or []}


def _rewrite(path: str, plan: dict) -> None:
    """The saved copy again, now naming the subpages; never left half written."""
    save_state(path, _saved(plan))


def _backup(folder: str, plan: dict) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = os.path.join(folder, f"{plan['pages'][0]}-{stamp}.json")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        json.dump(_saved(plan), out)
    return path


def _as_saved(client: Client, saved: dict) -> bool:
    """Title, properties, icon, cover and every block read back as the saved copy holds them."""
    page = client.call("GET", f"/pages/{saved['page_id']}") or {}
    look = ("properties", "icon", "cover")
    if _canon({k: page.get(k) for k in look}) != _canon({k: saved["page"].get(k) for k in look}):
        return False
    return _canon(_shape(read_tree(client, saved["page_id"]))) == _canon(_shape(saved["blocks"]))


def _undo(client: Client, saved: dict) -> str:
    done = _put_old(client, saved)
    return done if done != "restored" or _as_saved(client, saved) else "restore_unverified"


def _put_old(client: Client, saved: dict) -> str:
    pid = saved["page_id"]
    if saved["action"] == "title_from_heading":
        old = next((p.get("title") for p in saved["page"].get("properties", {}).values() if p.get("type") == "title"), [])
        client.call("PATCH", f"/pages/{pid}", {"properties": {"title": {"title": _rich(old)}}}, tries=1)
        return "restored"
    if saved["action"] == "split_at_headings":
        live = {_id(t["block"]["id"]) for t in read_tree(client, pid)}
        made = [m for m in saved["made"] if _id(m) in live]
        gone = [t["block"]["id"] for t in saved["blocks"] if _id(t["block"]["id"]) not in live]
        plan = {"pages": [pid], "trees": saved["blocks"],
                "headings": [h for h in saved.get("headings") or [] if _id(h) in live]}
        return "restored" if _put_back(client, plan, made, gone, []) == "put_back" else "restore_unverified"
    done = [_quiet(client, "PATCH", f"/blocks/{_id(e['block'])}", {e["kind"]: {e["field"]: e["old"]}}) for e in saved["edits"]]
    return "restored" if all(done) else "restore_unverified"


def _hold(state_path: str, page_id: str) -> None:
    state = load_state(state_path)
    state["restored"] = sorted({*(state.get("restored") or []), page_id})
    save_state(state_path, state)


def checked(state_path: str) -> dict:
    """A person has looked at the page a run could not finish: keep the fixer off it and drop the open entry."""
    lock = os.open(state_path + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        entry = _journal(state_path)
        if not entry:
            return {"mode": "checked", "result": "nothing_open"}
        _hold(state_path, entry["page"])
        os.remove(state_path + ".journal")
        return {"mode": "checked", "result": "closed"}
    except (OSError, Damaged) as error:
        return {"mode": "refused", "reason": type(error).__name__}
    finally:
        os.close(lock)


def restore(saved_path: str, client, state_path: str) -> dict:
    """Put one page back from its saved copy and keep the fixer off it."""
    lock = os.open(state_path + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with open(saved_path, encoding="utf-8") as handle:
            saved = json.load(handle)
        _hold(state_path, saved["page_id"])  # first: a restore that stops half way is not changed again either
        entry = _journal(state_path)
        if entry.get("page") == saved["page_id"]:  # a killed run: the journal knows subpages the copy does not yet
            saved["made"] = sorted({*saved.get("made", []), *entry["made"]})
            saved["headings"] = sorted({*saved.get("headings", []), *(entry.get("headings") or [])})
        result = _undo(client, saved)
        if result == "restored" and entry.get("page") == saved["page_id"]:
            os.remove(state_path + ".journal")
        return {"mode": "restore", "result": result}
    except (OSError, ValueError, KeyError, NotionError, Skip, Damaged) as error:
        return {"mode": "refused", "reason": str(error)[:40] if isinstance(error, (NotionError, Skip)) else type(error).__name__}
    finally:
        os.close(lock)


def _tell(client: Client, page_id: str, today: str, fixed: list, waiting: list) -> None:
    """Paragraphs on the report page, as many as the list needs. Page names only."""
    words = f"{today} Notion cleanup."
    if fixed:
        words += f" Fixed {len(fixed)}: {', '.join(fixed)}."
    if waiting:
        words += f" Waiting for you {len(waiting)}: {', '.join(waiting)}."
    chunks = _pieces([{"type": "text", "text": {"content": words}, "plain_text": words}])
    body = {"children": [{"object": "block", "type": "paragraph", "paragraph": {
        "rich_text": [{"type": "text", "text": {"content": c[0]["text"]["content"]}}]}} for c in chunks[:100]]}
    client.call("PATCH", f"/blocks/{page_id}/children", body, tries=1)


def _name(plan: dict) -> str:
    title = plan.get("title") or page_title(plan["page"]).strip() or "(untitled)"
    return "(name withheld)" if secret_shaped(title) else title[:TITLE_MAX]


def _dead_words(dead: dict) -> str:
    """What Jim's list says about the links a page keeps."""
    said = [f"link to {'(name withheld)' if secret_shaped(title) else title[:TITLE_MAX] or 'a page of unknown title'}, "
            f"{state}" for title, state in dead.values()]
    return f" ({'; '.join(said)})" if said else ""


def _mark(case: str, ids: list, recs: dict) -> str:
    """A fingerprint of a candidate as it stands: it changes when any of its pages is edited."""
    text = "|".join([RULES, case, *(f"{i}:{(recs.get(i) or {}).get('edited', '')}" for i in ids)])
    return hashlib.sha256(text.encode()).hexdigest()[:20]


def load_state(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        raise Damaged from None
    shapes = (("day", str, ""), ("changed", int, 0), ("skipped", dict, {}), ("links", dict, {}), ("restored", list, []),
              ("told", str, ""))
    if not isinstance(data, dict) or not all(isinstance(data.get(k, d), t) for k, t, d in shapes):
        raise Damaged
    return data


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
    live = {k: v for k, v in recs.items() if not v.get("trashed") and not v.get("archived")}
    for pid in [k for k in known if k not in live]:
        del known[pid]
    current = lambda p: len(known.get(p) or []) == 3 and known[p][0] == live[p].get("edited")  # noqa: E731
    stale = sorted(p for p in live if not current(p))
    failed = sorted(p for p in live if current(p) and known[p][1] is None)
    end = time.monotonic() + seconds
    for pid in stale + failed:
        if time.monotonic() >= end:
            break
        if live[pid].get("blocks") == 0:
            known[pid] = [live[pid].get("edited"), [], []]
            continue
        try:
            trees = read_tree(client, pid)
            known[pid] = [live[pid].get("edited"), sorted(addresses_in(trees) - {pid}), sorted(addresses_in(trees, True))]
        except (NotionError, Skip):
            known[pid] = [live[pid].get("edited"), None, None]
    read = sum(current(p) and known[p][1] is not None for p in live)
    unread = sum(current(p) and known[p][1] is None for p in live)
    return {"pages_read": read, "unreadable": unread, "live_pages": len(live), "splits_wait": read < len(live)}


def run(manifest, policy, client, apply=False, env=None, now=None, report=None, fill_seconds=900.0,
        run_seconds=2400.0) -> dict:
    """-> counts only. Refuses a change unless the switch is on, the system's page ids are known and a state file and
    a backup folder outside the repository exist."""
    env = os.environ if env is None else env
    now = now or datetime.now(timezone.utc)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("pages"), dict):
        return {"mode": "refused", "reason": "manifest_invalid"}
    if not isinstance(policy, dict) or not policy.get("protected") or not policy.get("creative"):
        return {"mode": "refused", "reason": "policy_missing"}
    listed = policy_ids(policy)
    system = system_ids(env) | (listed or set())  # ids from the environment only add holds; they never open the gate
    folder = (env.get("NOTION_FIXER_BACKUP_DIR") or "").strip()
    state_path = (env.get("NOTION_FIXER_STATE") or "").strip()
    if not state_path:
        return {"mode": "refused", "reason": "state_path_missing"}  # the lock, the day's count and the link record
    if apply:
        where = Path(folder).resolve() if folder else None
        if (env.get(SWITCH) or "").strip().lower() != "on":
            return {"mode": "refused", "reason": "switch_off"}
        if listed is None:
            return {"mode": "refused", "reason": "system_ids_missing"}
        if where is None or not where.is_dir() or (REPO and (where == REPO or REPO in where.parents)):
            return {"mode": "refused", "reason": "backup_dir_missing_or_in_repo"}
    lock = os.open(state_path + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock)
        return {"mode": "refused", "reason": "another_run_holds_the_lock"}
    try:
        return _run(manifest, policy, client, apply, now, report, system, listed is not None, folder, state_path,
                    fill_seconds, time.monotonic() + run_seconds)
    except Damaged:
        return {"mode": "refused", "reason": "state_damaged"}
    finally:
        os.close(lock)


def _run(manifest, policy, client, apply, now, report, system, known_system, folder, state_path, fill_seconds, end) -> dict:
    today = now.astimezone(CT).strftime("%Y-%m-%d")
    state = load_state(state_path)
    report_page = _id(policy.get("report_page"))
    restored = list(state.get("restored") or [])
    held = set(restored) | ({report_page} if report_page else set())
    never = Holds({_id(k) for name in ("protected", "creative") for k in policy.get(name) or {}} | held, system)
    done_today = int(state.get("changed") or 0) if state.get("day") == today else 0
    recs = {_id(k): v for k, v in manifest["pages"].items() if isinstance(v, dict)}
    gone = {k for k, v in recs.items() if v.get("trashed") or v.get("archived")}
    known = dict(state.get("links") or {})
    links = fill_links(client, recs, known, fill_seconds)
    inbound: dict = {}
    for pid, rec in recs.items():
        if pid not in gone:
            for link in set(rec.get("links") or []) | set((known.get(pid) or [None, []])[1] or []):
                if _id(link) != pid:
                    inbound[_id(link)] = inbound.get(_id(link), 0) + 1
    entry, settled = _journal(state_path), 0
    if entry:
        held = held | {entry["page"]}  # not tried again in this run, settled or not
        never.add(entry["page"])
    if entry and apply:
        try:
            with open(entry["saved"], encoding="utf-8") as handle:
                saved = json.load(handle)
            why = _settle(client, entry, saved)
        except (OSError, ValueError, KeyError, IndexError, NotionError, Skip):
            saved, why = {}, "could_not_read"
        if why != "settled":  # stop: nothing else is changed while one page is half done
            mark = _digest(f"{entry['page']}|{why}")
            if report_page and state.get("told") != mark:
                name = _name({"page": saved.get("page") or {}})
                try:
                    _tell(client, report_page, today, [], [f"check {name} (split not finished: {why})"])
                    save_state(state_path, {**state, "told": mark})
                except NotionError:
                    pass
            if report is not None:
                report.append({"case": "size", "pages": [entry["page"]], "done": why, "backup": entry["saved"]})
            return {"mode": "refused", "reason": "split_not_settled", "why": why}
        os.remove(state_path + ".journal")
        settled = 1
    found, skipped = candidates(manifest, policy, held, known, system)
    areas = {_id(k) for k in policy.get("work_areas") or {}}
    at_block = {_id(i) for p, v in known.items() if p in recs and p not in gone and len(v) == 3 for i in v[2] or []}
    remembered = {m: d for m, d in (state.get("skipped") or {}).items() if m in {_mark(c, i, recs) for c, i in found}}
    count = lambda box, key, n=1: box.__setitem__(key, box.get(key, 0) + n)  # noqa: E731
    by_case, would, for_jim, changed = {}, {}, {}, {}
    if settled:
        changed["split_put_back"] = settled
    for case, _ in found:
        count(by_case, case)
    inspected = passed_over = 0
    fixed, waiting, told = [], {}, state.get("told") or ""

    def keep() -> None:
        save_state(state_path, {"day": today, "changed": done_today, "skipped": remembered, "links": known,
                                "restored": restored, "told": told})

    for case, ids in found:
        if inspected >= INSPECT_MAX or time.monotonic() >= end or (apply and done_today >= MAX_PER_DAY):
            break
        mark = _mark(case, ids, recs)
        if mark in remembered:
            passed_over += 1
            continue
        inspected += 1
        try:
            if case == "broken_link":
                plan = _relink(client, ids[0], recs.get(ids[0]) or {}, gone, recs, never)
            elif case == "duplicate_title":
                plan = _duplicate(client, ids, recs, inbound, never)
            elif case == "untitled":
                plan = _untitled(client, ids[0], recs.get(ids[0]) or {}, inbound, never)
            else:
                plan = _split(client, ids[0], recs.get(ids[0]) or {}, at_block, never, not links["splits_wait"], areas)
        except Skip as why:
            count(skipped, why.reason)
            if why.reason != "links_by_address_not_scanned":
                remembered[mark] = today
            if report is not None:
                report.append({"case": case, "pages": ids, "skip": why.reason})
            continue
        except NotionError:
            count(skipped, "read_failed")  # not remembered: tried again next run
            continue
        action, dead = plan["action"], plan.get("dead") or {}
        for listed in [action] if action in FOR_JIM else ["for_jim_dead_link"] if dead else []:
            count(for_jim, listed)
            asked = {"for_jim_ask_creative": " (long, without headings: is it creative writing?)",
                     "for_jim_part_too_long": " (long: a split would still leave a part over 30,000 characters)"}.get(listed, "")
            waiting[plan["pages"][0]] = _name(plan) + _dead_words(dead) + asked
            if report is not None:
                links_kept = [{"target": t, "title": title, "state": state} for t, (title, state) in dead.items()]
                report.append({"case": case, "pages": plan["pages"], "for_jim": listed, "jim_yes": "",
                               **({"links": links_kept} if links_kept else {})})
        if action in FOR_JIM:
            continue
        cost = len(plan["parts"]) + 1 if plan["action"] == "split_at_headings" else 1  # the source page and each new one
        if apply and done_today + cost > MAX_PER_DAY:
            count(skipped, "day_limit")
            continue
        count(would, plan["action"])
        if not apply:
            if report is not None:
                shown = {"title": _name(plan), "rule": plan["rule"], "parts": len(plan["parts"]),
                         "headings": [p["title"] for p in plan["parts"]]} if "parts" in plan else {}
                report.append({"case": case, "pages": plan["pages"], "would": plan["action"], **shown})
            continue
        writer = getattr(client, "writer", None)
        if writer is not None:
            try:
                writer.call("GET", f"/pages/{plan['pages'][0]}")
            except NotionError:
                count(skipped, "edit_login_cannot_reach")  # not remembered: Jim may connect the page later
                continue
        backup = _backup(folder, plan)
        done_today += cost
        keep()  # the day's share is reserved before the first write, so a killed run still has spent it
        split = plan["action"] == "split_at_headings"
        if split:
            entry = {"page": plan["pages"][0], "saved": backup, "intro": plan["intro"],
                     "parts": [part["span"] for part in plan["parts"]], "made": [],
                     "titles": [part["title"] for part in plan["parts"]]}

            def note(step, entry=entry, plan=plan):
                save_state(state_path + ".journal", {**entry, "made": list(plan.get("made") or []),
                                                     "headings": list(plan.get("headings") or []), "step": step})

            note("saved")
            plan["note"] = note
        try:
            outcome = _change(client, plan)
        except Exception as error:  # noqa: BLE001 - one page fails alone; the saved copy stays
            outcome = f"failed_{type(error).__name__}"
        count(changed, outcome)
        if plan.get("made") or plan.get("headings"):  # the copy also names what was added, so a restore can find it
            _rewrite(backup, plan)
        unsettled = split and outcome not in ("split", "put_back", "page_changed_while_staging")
        if split and not unsettled:
            os.remove(state_path + ".journal")
        if outcome in ("split", "titled", "relinked"):
            fixed.append(_name(plan))
        elif outcome != "page_changed_while_staging":
            waiting[plan["pages"][0]] = f"check {_name(plan)} ({outcome})"
        keep()
        if report is not None:
            report.append({"case": case, "pages": plan["pages"], "done": outcome, "backup": backup})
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
        "system_ids": "known" if known_system else "missing: a preview may list a system page; apply is refused",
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


def main(argv=None, env=None, stdout=None) -> int:
    env = dict(os.environ if env is None else env)
    out = stdout or sys.stdout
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
    report = [] if args.report else None
    if args.report and os.path.exists(os.path.expanduser(args.report)):
        out.write(json.dumps({"mode": "refused", "reason": "report_exists"}) + "\n")
        return 2
    if args.checked:
        summary = checked(env.get("NOTION_FIXER_STATE") or "")
        out.write(json.dumps(summary, sort_keys=True) + "\n")
        return 0 if summary["mode"] != "refused" else 2
    try:
        if args.vault:
            env.update(vault(args.vault))
        token = (env.get("NOTION_TOKEN") or "").strip()
        if not token:
            raise NotionError("token_missing")
        apply = args.apply or (args.nightly and (env.get(SWITCH) or "").strip().lower() == "on")
        write = (env.get("NOTION_WRITE_TOKEN") or "").strip()
        if args.vault and (apply or args.restore) and not write:
            raise NotionError("write_token_missing")
        client = Routed(Client(token), Client(write)) if write else Client(token)
        if args.restore:
            state_path = (env.get("NOTION_FIXER_STATE") or "").strip()
            if not state_path:
                raise NotionError("state_path_missing")
            summary = restore(os.path.expanduser(args.restore), client, state_path)
        else:
            with open(args.manifest, encoding="utf-8") as m, open(args.policy, encoding="utf-8") as p:
                manifest, policy = json.load(m), json.load(p)
            summary = run(manifest, policy, client, apply, env, report=report, fill_seconds=args.fill_seconds)
    except (NotionError, OSError, ValueError) as error:
        summary = {"mode": "refused", "reason": str(error)[:40] if isinstance(error, NotionError) else type(error).__name__}
    if args.report and report is not None:
        with os.fdopen(os.open(os.path.expanduser(args.report), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            json.dump({"saved_copy_holds": SAVED_COPY, "pages": report}, file, indent=1)
    out.write(json.dumps(summary, sort_keys=True) + "\n")
    return 0 if summary.get("mode") != "refused" else 2


if __name__ == "__main__":
    raise SystemExit(main())
