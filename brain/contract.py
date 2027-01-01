"""The one place that names every tool, field, link and answer shape of the brain. All other files import from here.

WHO DOES WHAT
  graph.py   brain_map and brain_find          text.py    brain_search and brain_read
  load.py    companies, TGP and Bytalos        career.py  resumes, CVs and matrices
  people.py  job title and connected day, from the LinkedIn export
  commitments.py  who owes whom, from the follow-up store
  server.py  registers the four tools with the gateway through `Host`

RULES FOR ALL
- Permission first. Every tool calls `host.scope(caller)` before it reads anything, a cache included, and again before it
  returns a held answer. Only rows of those workspaces may be read, counted, embedded, cached or named. A cache key holds
  the workspace. Who may not see a workspace gets no count and no hint that something was left out.
- No keyword rules. A tool never guesses what a question means. The assistant sends an exact request.
- Every fact carries `source`, a date and `ws`. What is not known is said, never filled in.
- Refuse with `Refused(code)`, a fixed word from CODES. Never put a value, name or provider message in an error or a log.
- Public repository: no real names, titles, ids, addresses or test questions in code, tests, commits or PRs.
- Standard library only. `brain/` never imports lifeos; the gateway hands it a `Host`. (load.py, career.py, people.py
  and commitments.py run in the refresh job on Oracle, where the lifeos package is installed; only those may import it,
  inside functions.)
"""

from __future__ import annotations

import json
import re
from typing import Protocol

WORKSPACES = ("Personal", "Bytalos", "TGP")
# Two areas of the one AuraDB. V7 fills the first and hides there whatever it did not load itself, so V8 writes only to the
# second. A record in both has the same id (`<ws>/<Kind>:<key>`): graph.py merges them into one, by id. A link never joins
# two areas: V8 writes its own copy of an end it needs (id, kind, ws, key, name, source, source_version).
AREA_V7, AREA_V8 = "gi4-real-v1", "v8-brain-v1"
AREAS = (AREA_V7, AREA_V8)

# ---------------------------------------------------------------------------------------------- the graph
KINDS = (
    "Goal", "Project", "Decision", "Task", "Skill", "Role", "Industry", "Company", "Person", "Meeting", "Page",
    "Concept", "Experience", "Evidence", "Outcome", "Commitment", "Asset", "Place",
)  # fmt: skip
# A record: {"id", "kind", "ws", "key", "source", "source_version", "name"?} and the fields of its kind below, if known.
# Dates are "YYYY-MM-DD". A list is a list of strings.
FIELDS = {
    "Company": ("visa_route[]", "search_tier", "markets[]"),
    "Task": ("ticket", "status", "due"),
    "Project": ("ticket", "status", "due"),
    "Goal": ("status", "quarter"),
    "Commitment": ("status", "due", "owed", "due_basis", "ticket"),
    "Meeting": ("day",),
    "Person": ("job_title", "connected_on"),  # both of the LinkedIn export; the day they connected there, not how they met
    "Decision": ("decided", "status"),
    "Skill": ("claimed",),  # "yes" when Jim's own Skills & Tools page lists it
    "Experience": ("dates", "scale"),
    "Evidence": ("ref",),  # what brain_read opens
}
# For a given record kind, the owning source is first. These are prefixes because source ids carry a table or project
# after the colon. A kind with no matching source keeps the existing V8-over-V7 (or later-reader) fallback.
OWNERS = {
    "Goal": ("jira:", "notion:"),
    "Project": ("jira:", "notion:"),
    "Task": ("jira:", "todoist:"),
    "Commitment": ("jira:", "todoist:", "calendar:", "gmail:", "granola:", "followup:"),
    "Meeting": ("calendar:", "granola:"),
    "Decision": ("notion:", "memory:"),
    "Requirement": ("notion:",),
    "Rule": ("notion:", "github:"),
    "Software": ("github:",),
}


def merge_versions(current, incoming):
    """Merge two rows of the same id; an owner wins, then the newer version, then the caller's current fallback.

    Keep the losing value and its source/date in `conflicts`. Existing conflicts are carried forward and deduplicated.
    The caller supplies rows in its existing fallback order (later reader or V8 over V7).
    """
    if not current:
        return dict(incoming)
    if not incoming:
        return dict(current)
    if current.get("suppressed"):
        merged = dict(incoming)
        if current.get("source") and "conflicts" in merged:
            merged["conflicts"] = [c for c in merged["conflicts"] if c.get("source") != current["source"]]
            if not merged["conflicts"]:
                merged.pop("conflicts")
        return merged
    if incoming.get("suppressed"):
        merged = dict(current)
        if incoming.get("source") and "conflicts" in merged:
            merged["conflicts"] = [c for c in merged["conflicts"] if c.get("source") != incoming["source"]]
            if not merged["conflicts"]:
                merged.pop("conflicts")
        return merged

    kind = incoming.get("kind") or current.get("kind")
    owners = OWNERS.get(kind, ())

    def rank(row):
        source = row.get("source", "")
        return next((i for i, prefix in enumerate(owners) if isinstance(source, str) and source.startswith(prefix)), None)

    left_rank, right_rank = rank(current), rank(incoming)
    left_day, right_day = current.get("source_version"), incoming.get("source_version")
    left_valid = isinstance(left_day, str) and re.fullmatch(r"20\d\d-\d\d-\d\d", left_day)
    right_valid = isinstance(right_day, str) and re.fullmatch(r"20\d\d-\d\d-\d\d", right_day)
    if left_rank is not None and right_rank is not None and left_rank != right_rank:
        winner, loser = (current, incoming) if left_rank < right_rank else (incoming, current)
    elif left_rank is not None and right_rank is None:
        winner, loser = current, incoming
    elif right_rank is not None and left_rank is None:
        winner, loser = incoming, current
    elif left_valid and right_valid and left_day != right_day:
        winner, loser = (current, incoming) if left_day > right_day else (incoming, current)
    else:
        winner, loser = incoming, current

    merged = {**loser, **winner}
    merged["source"] = winner.get("source", "unknown")
    merged["source_version"] = winner.get("source_version", "unknown")
    prior = [*current.get("conflicts", []), *incoming.get("conflicts", [])]
    conflicts = list(prior)
    if current.get("source") != incoming.get("source"):
        for field in current:
            if field not in incoming:
                continue
            if field in {"id", "kind", "ws", "key", "source", "source_version", "conflicts"}:
                continue
            if current[field] != incoming[field]:
                conflict = {
                    "field": field,
                    "value": loser[field],
                    "source": loser.get("source", "unknown"),
                    "date": loser.get("source_version") if isinstance(loser.get("source_version"), str) else "unknown",
                }
                if conflict not in conflicts:
                    conflicts.append(conflict)
    if conflicts:
        merged["conflicts"] = conflicts
    else:
        merged.pop("conflicts", None)
    return merged


def encode_conflicts(conflicts):
    """Store conflict maps as Neo4j-safe strings with a stable JSON key order."""
    if conflicts is None:
        return None
    keys = ("field", "value", "source", "date")
    return [
        json.dumps({key: item[key] for key in keys}, ensure_ascii=False, separators=(",", ":")) for item in conflicts
    ]


def decode_conflicts(conflicts):
    """Decode the Neo4j property representation; the in-memory contract remains a list of maps."""
    if conflicts is None:
        return None
    keys = {"field", "value", "source", "date"}
    decoded = []
    for item in conflicts:
        if isinstance(item, str):
            try:
                item = json.loads(item)
            except (TypeError, ValueError):
                raise ValueError("CONFLICTS_NOT_ALLOWED") from None
        if not isinstance(item, dict) or set(item) != keys or not all(
            isinstance(item.get(key), str) for key in ("field", "source", "date")
        ):
            raise ValueError("CONFLICTS_NOT_ALLOWED")
        decoded.append({key: item[key] for key in ("field", "value", "source", "date")})
    return decoded


# link: (from, to). `basis` is "confirmed" or "inferred"; an inferred link is always shown as inferred. INVITED_TO is made
# by graph.py when it reads: an ATTENDED of V7 that does not come from a Granola note. It is never written.
LINKS = {
    "WORKS_AT": "Person > Company", "WORKED_FOR": "Person > Company", "CO_FOUNDER_OF": "Person > Company",
    "CONTACT_FOR": "Person > Role, Company", "KNOWS": "Person > Person", "ATTENDED": "Person > Meeting",
    "INVITED_TO": "Person > Meeting",
    "ABOUT": "Meeting, Page, Asset > Company, Role, Goal, Project, Concept", "IN_INDUSTRY": "Role, Company > Industry",
    "AT": "Role, Experience > Company; Company, Meeting, Task > Place", "USES": "Role > Skill",
    "DEMONSTRATES": "Experience > Skill", "SUPPORTED_BY": "Experience, Outcome, Concept, Skill > Evidence",
    "LED_TO": "Decision, Project, Experience, Concept > Outcome, Asset, Decision",
    "PART_OF": "Task > Goal, Task, Project, Commitment; Commitment, Experience > Project; Project > Project; Place > Place",
    "SUPPORTS": "Role, Task, Project > Goal", "BLOCKS": "Task > Task", "DUE_BEFORE": "Task, Commitment > Task, Commitment",
    "OWES": "Person > Commitment; Commitment > Person", "REQUIRES": "Role, Goal, Task > Skill, Concept, Evidence",
    "AFFECTS": "Decision > Project, Place, Task", "DOCUMENTED_IN": "Decision, Project, Concept, Outcome, Asset > Page",
    "REPLACES": "Decision > Decision; Page > Page; Concept > Concept", "HELPS_WITH": "Person > Project, Concept",
}  # fmt: skip
# A link: {"type", "src", "dst", "ws", "source", "source_version", "seen_on", "true_from", "true_until", "basis",
# "confidence"} with src and dst as record ids. "MAY_RELATE_TO" exists in V7's area and is never read or shown.

# In the database: records are (:WsRecord:<Kind> {ns, id, suppressed, ...}), links are -[:TYPE {ns, id, suppressed, ...}]-.
# graph.py reads with these three statements only, a page at a time, then filters in memory, one cache per area and
# workspace, renewed when LOAD's number changes. `ws` is always the caller's own list.
READ_LOAD = "MATCH (m:WsLoad) WHERE m.ns IN $ns RETURN m.ns AS ns, m.load AS load"
READ_RECORDS = (
    "MATCH (n:WsRecord) WHERE n.ns = $ns AND n.ws = $ws AND n.suppressed = false AND n.id > $after "
    "RETURN properties(n) AS p ORDER BY n.id LIMIT $limit"
)
READ_LINKS = (
    "MATCH (a:WsRecord)-[r]->(b:WsRecord) WHERE r.ns = $ns AND r.ws = $ws AND r.suppressed = false AND a.ns = $ns "
    "AND b.ns = $ns AND a.ws = $ws AND b.ws = $ws AND a.suppressed = false AND b.suppressed = false "
    "AND type(r) <> 'MAY_RELATE_TO' AND r.id > $after "
    "RETURN type(r) AS type, a.id AS src, b.id AS dst, properties(r) AS p ORDER BY r.id LIMIT $limit"
)
STATEMENTS = frozenset({READ_LOAD, READ_RECORDS, READ_LINKS})

# ---------------------------------------------------------------------------------------------- the tools
# How to answer when advising: in brain_map once, and as one line beside what brain_find and brain_search give.
ADVISE = ("When you advise him, use his own framework for that kind of question first, found in his records, and state the "
          "limits it sets. Finish every item you suggest: the record behind it with its date, how it connects to him, and a "
          "first step. Say what the records leave open.")
ADVISE_LINE = "Advising him? His framework and its limits first; each item with its dated record, its link to him and a first step."
# name: (description for the assistant, {argument: (type, required)}). The gateway takes only "str" and "int".
TOOLS = {
    "brain_map": (
        ("Start here once per conversation: what Jim's brain holds (kinds, fields, links, counts, how fresh), how to ask it, "
        "and where his judgment rules (Saturn), current goals and corrections are."),
        {},
    ),
    "brain_find": (
        ("Exact answers from Jim's graph of people, companies, goals, tasks, promises, meetings, skills, experience and "
        "projects: filters, several links in a row, records that have NO such link, sorting and counting. Also the shape of the "
        "graph: the most linked records, those that join groups, the shortest chain between two, those with no link. `query` is JSON; "
        "brain_map shows the form."),
        {"query": ("str", True)},
    ),
    "brain_search": (
        ("Find passages by meaning in Jim's notes, files, tickets and memory. Say what you are looking for in a full "
        "sentence; try a second wording before you say nothing is there. Gives whole sections with a `ref` to open."),
        {"question": ("str", True), "workspace": ("str", False), "limit": ("int", False)},
    ),
    "brain_read": (
        ("Open the original: a whole page, file, ticket with its sub-tasks, calendar period or memory. `ref` comes from "
        "another brain tool, or is one of the forms brain_map lists. `part` gets the next part of a long one."),
        {"ref": ("str", True), "part": ("int", False)},
    ),
}

# brain_find: query = NODE, where
# NODE = {"kind": "Person", "where": [[field, op, value], ...], "links": [LINK, ...],
#         "sort": [field or "links", "asc" | "desc"], "limit": 1-100 (25), "count": true, "by": field}      <- the last four: top only
# Or, in place of sort, count and by: "analyze": "hubs" (most links) | "bridges" (join groups that nothing else joins) | "alone" (no link).
# The shortest chain is a query of its own: {"analyze": "path", "from": id, "to": id}, at most MAX_DEPTH links.
# LINK = {"link": "WORKS_AT", "dir": "out" | "in", "to": NODE, "none": true}   "none": there is NO such link
# All conditions of a NODE must hold. "id" names one record. At most 5 links deep.
OPS = ("is", "not", "contains", "has", "before", "after", "exists", "missing")
# is/not: equal, case ignored, value may be a list (any of). contains: part of the text. has: the list holds it.
# before/after: dates, the day itself included. "today" and "today+30" / "today-90" are allowed as a date.
MAX_DEPTH, MAX_ROWS = 5, 100
# Answer: {"status": "ok" | "empty", "total": int, "rows": [ROW], "groups"?: {value: count}, "not_recorded": [text], "as_of"}
# ROW  = the record without ns and suppressed, plus "via": [{"link", "dir", "basis", "source", "seen_on", "record": ROW}]
# With "analyze": hubs: ROW plus "links" (how many), "by_link" {type: count} and "inferred" {type: count}. bridges: ROW plus "cut_off"
# (records that lose the largest group without it), "group_count" and "groups" [{"records": size, and one link into it as in "via"}].
# path: one ROW, the chain in its "via". alone: ROW. An analysis of more than 5 seconds, the read of the graph
# not counted: TIMEOUT, never a part of the answer.
# "not_recorded" names what the graph cannot know for these rows ("3 of 9 have no due date", "no company for 4 people").

# brain_map "sources": one entry for each row of the source list the caller may know of, or "unknown": {"row", "ws", "use", "state",
#            "reason"?, "last_read", "last_good_read"}; the states are explained in states.py, an excluded row has no dates
# brain_search answer: {"status": "ok" | "empty" | "partial", "passages": [PASSAGE], "could_not_read": [source], "as_of"}
# PASSAGE = {"ref", "source", "ws", "title", "heading", "text" (the whole section, at most 2,500 characters), "more": bool,
#            "edited", "score" (0 to 1, by meaning), "checked"?: {"note", "refs": [{"ref", "title"}]}}  <- it names an
#            employer that a reviewed Career Evidence row holds
# brain_read answer: {"status": "ok", "ref", "source", "ws", "title", "edited", "text" (at most 12,000), "part", "parts",
#            "children"?: [{"ref", "title", "status"?, "due"?}], and when its text was cut to fit one reply "cut" (says so) and
#            "rest" (the `part` that goes on at the next character); such a rest has "starts_at"}
# brain_find, brain_search and brain_read also give (context.py):
# "context": {"version", "claims": [CLAIM], "current_goals", "saturn"}; CLAIM = {"claim", "source", "revision", "date", "basis"
#            ("confirmed" | "inferred" | "unknown"), "owner" (its workspace), "conflicts", "missing", "why_it_matters"}
# "check":   what the answer must not pass over; a part with nothing in it is left out: {"found_but_left_out", "sources_disagree",
#            "inferred_not_confirmed", "could_not_read": {"count", "first": [...]}, "claims_not_listed": int}
# brain_read opens a notion:, drive: or jira: ref only when it is known: held in a text index, named in the source list (or
# below a page of it), or the source of a graph record the caller may see. Any other id is UNKNOWN_REF: the same logins can
# reach pages about health, money and keys, and those must stay closed.
REFS = {
    "notion:<page id>": "a page with all its text, table rows and the list of pages below it",
    "drive:<file id>": "a file",
    "jira:<KEY>": "a ticket with its text, comments, parent and every sub-task with status and due date",
    "calendar:<from>..<to>": "events of a period, dates as YYYY-MM-DD, today or today+7",
    "memory:<what>": "his stored decisions, preferences and corrections about something",
    "history:<what>": "his stored decisions and the versions they replaced; revoked versions stay hidden",
    "saturn": "his judgment rules: how to weigh, rank and decide",
    "goals": "Vision Master and the current quarter",
    "recent": "what changed in the last 7 days: decisions, tickets done or with a new due date, listed pages",
}

# The lookup log (server.py) opens as brain_read "lookups" for these callers only: Jim's claude.ai chat. It is not in REFS,
# so brain_map offers it to nobody.
LOOKUP_READERS = ("claude",)

# ---------------------------------------------------------------------------------------------- the source list
# What V8 indexes and loads besides V7's sources is ONE Notion table Jim can edit. Columns: Ref, What, Workspace, Use.
# Ref: notion:<page id> (with the pages below it), notiondb:<data source id> (its rows), drive:<file id>, jira:project <KEY>,
# followup:personal (always "meta": commitments.py takes who owes whom from it, and no words).
# Use: "load" (into the graph and the text index), "text" (index only), "meta" (title, date and people only), "people" (the
# LinkedIn export: people.py takes two facts from it and no tool opens it), "out" (never read, and removed when it was held). Below the table are rules for single sources; follow them. It is found by its title below
# the V8 master page and proven by its mark: the first 16 characters of the sha256 of its id without dashes.
SOURCES_TITLE = "V8 brain source list"
SOURCES_MARK = "2bfa3873294e968c"

CODES = (
    "NOT_ALLOWED", "BAD_QUERY", "UNKNOWN_KIND", "UNKNOWN_FIELD", "UNKNOWN_LINK", "UNKNOWN_REF", "TOO_DEEP",
    "SOURCE_UNAVAILABLE", "TIMEOUT", "NOT_LOADED",
)  # fmt: skip


# A workbook as text: "[Tab, header] Name | Status", then "[Tab, row 7] A | done". A row with a private value says so only.
DRIVE_ROWS = r"^\[(?P<tab>.*), (?:header|row (?P<row>\d+))\] (?P<cells>.*)$"

# LOADING. load.py and career.py get `readers`: an object with the Host methods notion, drive, jira and today, no others.
# V7's `graph_workspace.apply` refuses any area but its own, and its checks refuse the new fields. So load.py checks rows
# itself, against FIELDS and LINKS, and writes with V7's fixed statements NODE_WRITE, LINK_WRITE and LOAD_BUMP and reads
# back with READ_AREA_NODES and READ_AREA_LINKS, always with ns = AREA_V8 and never another. A row the load does not bring is
# hidden (suppressed = true), never deleted.


class Refused(ValueError):
    """`reason` is a word from CODES; `detail` may name a field, op, kind or link of this file, never a value of Jim's."""

    def __init__(self, reason, **detail):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


class Host(Protocol):
    """What the gateway gives the brain. Each call uses a login the gateway already has, and reads only."""

    def scope(self, caller: str) -> frozenset: ...  # the caller's workspaces now, from live grants; Refused when none
    def held_scopes(self) -> frozenset: ...  # what some live caller's scope holds now, for the warm-up; optional
    def aura(self, statement: str, **params) -> list: ...  # rows as dicts; only STATEMENTS
    def embed(self, text: str, query: bool) -> list: ...  # 768 numbers, made on Oracle; raises when it is down
    def embed_questions(self, texts: list) -> list: ...  # the vectors of several questions from one model call; optional
    def embed_model(self) -> str: ...  # names the model now, another name for a changed one; optional, else no vector is kept
    def sections(self) -> str: ...  # path of V7's Notion section file (SQLite; open it read-only); see text.py
    # Notion paths start after /v1, as "/pages/<id>"; events carry Chicago times as "YYYY-MM-DD 09:00 AM", whole days a date only.
    def notion(self, path: str, body: dict | None = None) -> dict: ...  # GET, or POST for search and database query
    def drive(self, file_id: str) -> dict: ...  # {"title", "edited", "text"}; a sheet comes one row a line, see DRIVE_ROWS; an error's detail may say in `file` why there is no text
    def jira(self, path: str, params: dict) -> dict: ...  # GET /rest/api/3/...
    def calendar(self, start: str, end: str) -> list: ...  # [{"title", "start", "end", "where", "people", "ws"}]
    def memory(self, caller: str, what: str) -> list: ...  # [{"text", "source", "day", "id"}], every live one
    def memories(self) -> list: ...  # the texts of all live memories, for their vectors only; optional
    def memory_history(self, caller: str, what: str) -> list: ...  # current/replaced versions newest first; revoked is only a missing marker
    def state_dir(self) -> str: ...  # a folder only the gateway can read, for V8's own index file
    def today(self) -> str: ...  # Chicago date
