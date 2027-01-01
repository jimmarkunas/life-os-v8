"""The four tools as the gateway calls them: one entry, one set of refusals, answers that fit one reply.

Each call leaves one line in `lookups.jsonl` in host.state_dir(), so that a test can see what an assistant looked up:
time, caller, operation, ids returned or opened, their workspaces and number, status and milliseconds; never a word of the
question or the answer. A brain_search or brain_read also leaves `stages`, the milliseconds spent embedding the question or
memory, on the index and source reads, or on a page (or file, ticket, calendar, memory), its blocks, the sections of a split
page and the list of recent changes, never two at once, so what they leave of
the total is the brain's own work; and `notion`, the calls it made to Notion. How often V7's client repeated a call and how
long it waited is inside those times and not known here. A refused or failed call leaves only time, operation and status.
A thread of its own writes the file, so an answer never waits for it. Only LOOKUP_READERS get it back, as brain_read
"lookups", newest first, and a line's ids only when they hold every workspace those came from."""

import json
import os
import queue
import re
import sys
import threading
import time
from bisect import bisect_right
from datetime import datetime, timezone
from itertools import accumulate

from brain import context, graph, text
from brain.contract import ADVISE_LINE, CODES, LOOKUP_READERS, TOOLS, WORKSPACES, Host, Refused

MAX_REPLY = 60_000  # characters of one answer; a client cuts longer ones, and a cut answer looks whole
REST = 100_000  # a brain_read `part` from here on is the rest of a cut one: characters already given * REST + the part's number
INDEX_SECONDS = 4 * 3600
RETRY_SECONDS = (300, 900, 3600)  # after a failed or partial refresh: the first, the second, every later try
GRAPH_SECONDS = 60  # how often a newly loaded graph is looked for, and read before anyone asks
STATE = {}  # "host", set by wire()
LOG, LOG_LINES, LOG_KEPT, LOG_REFS = "lookups.jsonl", 5000, 4500, 20  # over LOG_LINES, the newest LOG_KEPT stay
# The gateway refuses a whole answer in which its secret check (life-os-v7 authorization_gate.SECRET, copied here) finds
# anything. It reads the answer as JSON, where a line end is two plain characters, so a label at the end of a line with
# ordinary words below it counts. Such a text is hidden here, so the rest of the answer still arrives.
_LABEL_VALUE = r"(?!(?-i:[`*]*[A-Z]+(?:[_-][A-Z]+)+[`*]*)(?![A-Za-z0-9]))"
_GATE = re.compile(
    r"(?i)(?:api[_-]?key|secret|password|token)\s*[:=]\s*"
    + _LABEL_VALUE
    + r"\S{8,}|-----BEGIN [A-Z ]*PRIVATE KEY|\b(?:ghp_|sk-|xox[abprs]-)[A-Za-z0-9_-]{10,}"
)
_DAY = r"(?:\d{4}-\d{2}-\d{2}|today(?:[+-]\d{1,3})?)"
# The only shapes of a ref that are written: what else a caller sends, as the question in "memory:<what>", may hold words.
_ID = re.compile(
    r"(?:notion|notiondb):[0-9a-f]{32}|jira:[A-Z][A-Z0-9]{0,9}-\d{1,7}|drive:(?=[\w-]*\d)[\w-]{20,80}|saturn|goals|recent|lookups"
    rf"|calendar:{_DAY}(?:\.\.{_DAY})?|(?:Personal|Bytalos|TGP)/[A-Za-z]{{1,20}}:[0-9a-f]{{16}}",
    re.ASCII,
)
_KINDS = ("notion", "notiondb", "drive", "jira", "calendar", "memory", "history")
LOG_QUEUE = 500  # lines that wait for the writer; a further one is dropped
_WAITING, _LINES = queue.Queue(LOG_QUEUE), {}  # _LINES: path of a log -> the lines it holds


def wire(host: Host, state=STATE, loop=True):
    """Start the tools and return while the text index warms in its own thread. It is brought up to date every four hours;
    after a failed or partial refresh, it is tried again sooner. A search before vectors are ready names its memory part as
    missing. Kept vectors are loaded from the file first by text.warm()."""
    state["host"], state["stop"], state["warm"] = host, threading.Event(), threading.Event()
    if loop:
        threading.Thread(target=_index, args=(host, state), name="brain-index", daemon=True).start()
        threading.Thread(target=_watch, args=(host, state["stop"]), name="brain-graph", daemon=True).start()


def _warm_graph(host):
    graph.warm(host, getattr(host, "held_scopes", frozenset))  # no more than a live login holds


def _warm(host, state):
    """The graph, then the memory vectors, into what is held. Warm only when both are; a search meanwhile says what it lacks."""
    held = True
    for read in (_warm_graph, text.warm):
        try:
            read(host)
        except Exception:  # noqa: BLE001  a search then reads for itself, and this is tried again
            held = False
    if held and "warm" in state:
        state["warm"].set()


def _watch(host, stop):
    """A graph load comes from another process at any time: look for a newer one and read it before anyone asks."""
    while not stop.wait(GRAPH_SECONDS):
        try:
            _warm_graph(host)  # only a newer load is read
        except Exception:  # noqa: BLE001  the next look, or a search, reads it
            pass


def _index(host, state):
    tries, since = 0, INDEX_SECONDS  # `since`: seconds since the gateway's own work ran
    while not state["stop"].is_set():
        _warm(host, state)
        try:
            state["index"] = text.index(host)
        except Exception as error:  # noqa: BLE001  what is held stays; brain_map says how old it is
            state["index"] = {"status": "SOURCE_UNAVAILABLE", "failure": text.failure(error)}
        if since >= INDEX_SECONDS:  # once a normal pass, not at every retry
            try:
                text._recent(host, frozenset(WORKSPACES))  # so that the next `recent` need not read the text of these pages
            except Exception:  # noqa: BLE001  it then reads them itself
                pass
            getattr(host, "after_index", lambda: None)()
            since = 0
        if state["index"].get("status") == "ok":
            tries, wait = 0, INDEX_SECONDS
        else:
            tries, wait = tries + 1, min(RETRY_SECONDS[min(tries, len(RETRY_SECONDS) - 1)], INDEX_SECONDS - since)
        state["stop"].wait(wait)
        since += wait


def run(op, args, state=STATE):
    """One call, and its line in the lookup log."""
    started, answer, status, timed = time.monotonic(), None, "SOURCE_UNAVAILABLE", text.Timed(state.get("host"))
    try:
        answer = _sendable(_within(op, args, lambda asked: _run(op, asked, state, timed)))
        return answer
    except Refused as refusal:
        status = refusal.reason
        raise
    finally:
        _log(state.get("host"), op, args, answer, status, started, timed)


def _found(value):
    return _GATE.search(repr(value)) or _GATE.search(repr(json.dumps(value)))


def _sendable(value, ref=""):
    """The answer with no text in it that the gateway's secret check would refuse it for. The server's log says which part
    of the check matched and in which source, never what matched."""
    if isinstance(value, dict):
        ref = value.get("ref") or ref
        return {k: _sendable(v, ref) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sendable(v, ref) for v in value]
    if not isinstance(value, str) or not (found := _found(value)):
        return value
    _say_hidden(found[0], str(ref))
    shown = _GATE.sub("[hidden]", value)
    return "[hidden]" if _found(shown) else shown


def _say_hidden(match, ref):
    word = re.match(r"(?i)api[_-]?key|secret|password|token", match)  # the label only, one of four fixed words
    part = f"label:{word[0].lower()}" if word else "private_key" if match.startswith("-----") else "token_prefix"
    line = {"event": "brain_text_hidden", "part": part, "ref": ref if _ID.fullmatch(ref) else "other"}
    print(json.dumps(line), file=sys.stderr, flush=True)


def _within(op, args, run_with):
    """A brain_read answer that fits one reply. Only its text is cut, never its sources or check: a character outside ASCII takes 6 or 12
    in JSON. A cut answer names the `part` that goes on at the next character, so nothing is out of reach."""
    part = args.get("part")
    if op != "brain_read":
        return run_with(args)
    start, number = divmod(part, REST) if isinstance(part, int) and part >= REST else (0, part)
    answer = run_with({**args, "part": number} if start else args)
    if not start and len(json.dumps(answer)) <= MAX_REPLY - context.CHECK_ROOM:  # above that _checked may have shortened the check
        return answer
    said, number = answer["text"][start:], answer["part"]
    if not said:
        raise Refused("BAD_QUERY")
    plain = {k: v for k, v in answer.items() if k not in ("check", "context")} | ({"starts_at": start} if start else {})

    def give(shown):
        rest = (start + shown) * REST + number
        after = f", then part {number + 1}" if number < answer["parts"] else ""
        cut = {"cut": f"Too long for one reply: the text of part {number} stops early. brain_read the same ref with part {rest} for the rest of it{after}.", "rest": rest}
        return _checked(op, {**plain, "text": said[:shown], **(cut if shown < len(said) else {})}, None, ref=args["ref"])

    room = MAX_REPLY - 200 - len(json.dumps(give(0)))  # 200: what _checked keeps free, and a longer number
    shown = bisect_right(list(accumulate(len(json.dumps(c)) - 2 for c in said)), room)
    if shown < min(len(said), 1000):  # the list of pages below it fills the reply by itself: cutting the text would not help
        shown = len(said)
    return answer if shown == len(said) and not start else give(shown)


def _run(op, args, state, timed):
    """`_client` is who the gateway says is calling; without it nothing is read."""
    given = dict(args)
    caller, host = given.pop("_client", None), state.get("host")
    if op not in TOOLS or not caller:
        raise Refused("NOT_ALLOWED")
    if host is None:
        raise Refused("NOT_LOADED")
    try:
        if op == "brain_map":
            index = state.get("index") or {"status": "NOT_LOADED"}  # its own counts span every workspace
            shown = {k: index[k] for k in ("status", "as_of", "failure") if k in index}
            failed = text.failed_rows(host, caller, index)
            if index.get("status") == "partial" and not set(WORKSPACES) <= set(host.scope(caller)):
                shown.pop("failure", None)  # it may be about a workspace this caller cannot see
                if not failed:
                    shown["status"] = "ok"
            answer = graph.brain_map(host, caller)
            try:
                rows, numbers = text.source_rows(host, caller)
            except Refused:
                raise
            except Exception:  # noqa: BLE001  the map is still true without them
                rows, numbers = [], {}
            for row in failed.get("failed_rows", ()):
                row["row"] = numbers.get(row["row"], "unknown")
            return {**answer, "sources": rows or "unknown", "text_index": {**shown, **failed}}
        if op == "brain_find":
            answer = graph.brain_find(host, caller, given["query"])
            text.find_rows(timed, answer.get("rows") or [])
            return _checked(op, {**answer, "advise": ADVISE_LINE}, "rows")
        if op == "brain_search":
            found = text.brain_search(timed, caller, given["question"], given.get("workspace"), given.get("limit"))
            index = state.get("index") or {}
            lost = text.failed_rows(host, caller, index).get("failed_total")
            failed = [f"{lost} rows of the source list"] * bool(lost) + ["the last index pass"] * (index.get("status") == "SOURCE_UNAVAILABLE")
            return _checked(op, {**found, "advise": ADVISE_LINE}, "passages", failed)
        if str(given["ref"]).strip() == "lookups":
            return _lookups(host, caller, given.get("part"))
        got = text.brain_read(timed, caller, given["ref"], given.get("part"))
        return _checked(op, got, None, ref=given["ref"])
    except Refused as refusal:
        if refusal.reason in CODES:
            raise
        raise Refused("SOURCE_UNAVAILABLE") from None
    except Exception:  # noqa: BLE001  its text may hold a name
        raise Refused("SOURCE_UNAVAILABLE") from None


def _kept(ref):
    ref = str(ref).strip()
    kind, _, ident = ref.partition(":")
    if kind in ("notion", "notiondb"):
        ref = f"{kind}:{ident.replace('-', '')}"
    if _ID.fullmatch(ref):
        return ref
    return kind if kind in _KINDS else "other"


def _log(host, op, args, answer, status, started, timed):
    """The line of one call, left for the writer: nothing is waited for, and a log that fails changes no answer."""
    try:
        if host is None or op not in TOOLS:
            return
        line = {"t": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "op": op}
        if answer is None:  # refused or failed: no ref at all, not the one that was asked for
            line["status"] = status
        else:
            if op in ("brain_find", "brain_search"):
                rows = answer.get("rows" if op == "brain_find" else "passages") or []
                found, n = [(r.get("id" if op == "brain_find" else "ref"), r.get("ws")) for r in rows], len(rows)
            else:
                found, n = [(answer["ref"], answer.get("ws"))] if op == "brain_read" else [], 1
            refs, spaces = {}, set()
            for ref, ws in found:
                kept = _kept(ref) if ref else None
                if kept and (kept in refs or len(refs) < LOG_REFS):
                    refs[kept] = None
                    spaces |= set(WORKSPACES) if ws is None else {w for w in ws.split("+") if w}
            line |= {
                "caller": re.sub(r"[^A-Za-z0-9_.:-]", "_", str(args.get("_client") or ""))[:64],
                "refs": list(refs),
                "ws": sorted(spaces),
                "n": n,
                "status": answer["status"],
                "ms": round((time.monotonic() - started) * 1000),
            }
            if timed.spent:
                line |= {"stages": {k: round(v * 1000) for k, v in timed.spent.items()}, "notion": timed.requests}
                if getattr(timed, "pace", None):  # the gap before and after; limits that any Notion read of the gateway met meanwhile
                    (before, had), (after, has) = timed.pace, timed.notion_pace()
                    line |= {"notion_gap_ms": [round(before * 1000), round(after * 1000)], "notion_limits": has - had}
                parallel = getattr(timed, "parallel_stages", None)
                if isinstance(parallel, set) and parallel:
                    line["parallel_stage_sums"] = sorted(parallel)
        _WAITING.put_nowait((host, json.dumps(line, separators=(",", ":"))))
    except Exception:  # noqa: BLE001  a full queue too: the line is dropped
        return


def _write():
    while True:
        host, line = _WAITING.get()
        try:
            _append(os.path.join(host.state_dir(), LOG), line)
        except Exception:  # noqa: BLE001
            pass
        finally:
            _WAITING.task_done()


threading.Thread(target=_write, name="brain-lookups", daemon=True).start()


def _private(path, flags):
    return os.open(path, flags, 0o600)


def _append(path, line):
    """Only the writer calls this."""
    if path not in _LINES:
        _LINES[path] = len(_read(path))
    with open(path, "a", encoding="utf-8", opener=_private) as out:
        out.write(line + "\n")
    _LINES[path] += 1
    if _LINES[path] > LOG_LINES:
        kept = _read(path)[-LOG_KEPT:]
        with open(f"{path}.new", "w", encoding="utf-8", opener=_private) as out:
            out.writelines(f"{x}\n" for x in kept)
        os.replace(f"{path}.new", path)
        _LINES[path] = len(kept)


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as held:
            return held.read().splitlines()
    except FileNotFoundError:
        return []


def _lookups(host, caller, part):
    """The log as brain_read gives it. To anyone else "lookups" is as unknown as any other hidden ref."""
    held = host.scope(caller) if caller in LOOKUP_READERS else ()
    if "Personal" not in held:
        raise Refused("UNKNOWN_REF")
    parts = [""]
    for text_line in reversed(_read(os.path.join(host.state_dir(), LOG))):
        try:
            entry = json.loads(text_line)
            if not set(entry.pop("ws", WORKSPACES)) <= set(held):
                entry.pop("refs", None)
        except (ValueError, TypeError, AttributeError):
            continue  # a line cut off while it was written
        line = json.dumps(entry, separators=(",", ":"))
        if parts[-1] and len(parts[-1]) + len(line) + 1 > text.READ:
            parts.append("")
        parts[-1] += line + "\n"
    part = max(1, int(part or 1))
    if part > len(parts):
        raise Refused("BAD_QUERY")
    return {"status": "ok", "ref": "lookups", "ws": "Personal", "source": "lookups", "title": "Brain lookups",
            "edited": host.today(), "text": parts[part - 1], "part": part, "parts": len(parts)}  # fmt: skip


def _checked(op, answer, field, failed=(), ref=""):
    """The answer cut to fit, with its evidence and its check (context.py). Without them it still leaves, and says so."""
    if op == "brain_read" and "basis" not in answer and answer.get("source") not in ("memory", "lookups", "changes", "calendar"):
        owner = answer.get("ref", "unknown") if answer.get("source") == "jira" else "unknown"
        answer.update(basis="confirmed", owner=owner,
                      why_it_matters="the original source states this on its read date; current ownership is unknown" if owner == "unknown"
                      else "the owning Jira record states this on its read date")
    if "a part of the graph is not loaded yet" in answer.get("not_recorded", ()):
        failed = [*failed, "a part of the graph"]
    shown = fit(answer, field) if field else answer
    try:
        got = context.account(op, answer, shown, ref, failed, MAX_REPLY)
        if field and len(json.dumps(got)) > MAX_REPLY:  # no room even for the check: fewer rows, and those left out are named
            got = context.account(op, answer, fit(answer, field, MAX_REPLY - context.CHECK_ROOM), ref, failed, MAX_REPLY)
        if len(json.dumps(got)) > MAX_REPLY:  # names in long escapes: the counts alone
            got["check"] = {k: {"count": v["count"]} if isinstance(v, dict) else v for k, v in got["check"].items()}
        return got
    except Exception:  # noqa: BLE001  a row of a shape it does not know
        plain = {k: v for k, v in shown.items() if k not in ("beyond", "differ")}
        return {**plain, "check": {"could_not_read": {"count": 1, "first": ["the evidence of this answer"]}}}


def fit(answer, field, most=MAX_REPLY):
    """Drop the last items until the answer fits, and say how many are shown, so the assistant narrows its request."""
    items, shown = answer.get(field) or [], len(answer.get(field) or [])
    while shown and len(json.dumps({**answer, field: items[:shown]})) > most:
        shown = shown * 3 // 4
    if shown == len(items):
        return answer
    return {**answer, field: items[:shown], "shown": shown, "cut": "Too long for one reply. Narrow the request."}
