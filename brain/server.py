"""The four tools as the gateway calls them: one entry, one set of refusals, answers that fit one reply.

Each call leaves one line in `lookups.jsonl` in host.state_dir(), so that a test can see what an assistant looked up:
time, caller, operation, ids returned or opened, their number, status and milliseconds; never a word of the question or
the answer. Only LOOKUP_READERS get it back, as brain_read "lookups", newest first."""

import json
import os
import re
import threading
import time
from datetime import datetime, timezone

from brain import graph, text
from brain.contract import CODES, LOOKUP_READERS, TOOLS, Host, Refused

MAX_REPLY = 60_000  # characters of one answer; a client cuts longer ones, and a cut answer looks whole
INDEX_SECONDS = 4 * 3600
STATE = {}  # "host", set by wire()
LOG, LOG_LINES, LOG_KEPT, LOG_REFS = "lookups.jsonl", 5000, 4500, 20  # over LOG_LINES, the newest LOG_KEPT stay
_DAY = r"(?:\d{4}-\d{2}-\d{2}|today(?:[+-]\d{1,3})?)"
# The only shapes of a ref that are written: what else a caller sends, as the question in "memory:<what>", may hold words.
_ID = re.compile(
    r"(?:notion|notiondb):[0-9a-f]{32}|jira:[A-Z][A-Z0-9]{0,9}-\d{1,7}|drive:(?=[\w-]*\d)[\w-]{20,80}|saturn|goals|lookups"
    rf"|calendar:{_DAY}(?:\.\.{_DAY})?|(?:Personal|Bytalos|TGP)/[A-Za-z]{{1,20}}:[0-9a-f]{{16}}",
    re.ASCII,
)
_KINDS = ("notion", "notiondb", "drive", "jira", "calendar", "memory", "history")
_WRITING, _LINES = threading.Lock(), {}  # path of a log -> the lines it holds


def wire(host: Host, state=STATE, loop=True):
    """Start the tools. The text index is brought up to date now and then every four hours, in a thread of its own."""
    state["host"], state["stop"] = host, threading.Event()
    if loop:
        threading.Thread(target=_index, args=(host, state), name="brain-index", daemon=True).start()


def _index(host, state):
    while not state["stop"].is_set():
        try:
            state["index"] = text.index(host)
        except Exception:  # noqa: BLE001  what is held stays; brain_map says how old it is
            state["index"] = {"status": "SOURCE_UNAVAILABLE"}
        state["stop"].wait(INDEX_SECONDS)


def run(op, args, state=STATE):
    """One call, and its line in the lookup log."""
    started, answer, status = time.monotonic(), None, "SOURCE_UNAVAILABLE"
    try:
        answer = _run(op, args, state)
        return answer
    except Refused as refusal:
        status = refusal.reason
        raise
    finally:
        _log(state.get("host"), op, args, answer, status, started)


def _run(op, args, state):
    """`_client` is who the gateway says is calling; without it nothing is read."""
    given = dict(args)
    caller, host = given.pop("_client", None), state.get("host")
    if op not in TOOLS or not caller:
        raise Refused("NOT_ALLOWED")
    if host is None:
        raise Refused("NOT_LOADED")
    try:
        if op == "brain_map":
            index = state.get("index") or {"status": "NOT_LOADED"}  # no counts: they span every workspace
            return {**graph.brain_map(host, caller), "text_index": {k: index[k] for k in ("status", "as_of") if k in index}}
        if op == "brain_find":
            return fit(graph.brain_find(host, caller, given["query"]), "rows")
        if op == "brain_search":
            found = text.brain_search(host, caller, given["question"], given.get("workspace"), given.get("limit"))
            return fit(found, "passages")
        if str(given["ref"]).strip() == "lookups":
            return _lookups(host, caller, given.get("part"))
        return text.brain_read(host, caller, given["ref"], given.get("part"))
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


def _log(host, op, args, answer, status, started):
    """A log that fails changes no answer and is not waited for."""
    try:
        if host is None or op not in TOOLS:
            return
        if answer is None:
            refs, n = [args["ref"]] if op == "brain_read" and "ref" in args else [], 0
        elif op in ("brain_find", "brain_search"):
            rows = answer.get("rows" if op == "brain_find" else "passages") or []
            refs, n = [r.get("id" if op == "brain_find" else "ref") for r in rows], len(rows)
        else:
            refs, n = [answer["ref"]] if op == "brain_read" else [], 1
        line = {
            "t": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "caller": re.sub(r"[^A-Za-z0-9_.:-]", "_", str(args.get("_client") or ""))[:64],
            "op": op,
            "refs": list(dict.fromkeys(_kept(r) for r in refs if r))[:LOG_REFS],
            "n": n,
            "status": answer["status"] if answer else status,
            "ms": round((time.monotonic() - started) * 1000),
        }
        _append(os.path.join(host.state_dir(), LOG), json.dumps(line, separators=(",", ":")))
    except Exception:  # noqa: BLE001
        return


def _private(path, flags):
    return os.open(path, flags, 0o600)


def _append(path, line):
    if not _WRITING.acquire(timeout=0.2):
        return
    try:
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
    finally:
        _WRITING.release()


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as held:
            return held.read().splitlines()
    except FileNotFoundError:
        return []


def _lookups(host, caller, part):
    """The log as brain_read gives it. To anyone else "lookups" is as unknown as any other hidden ref."""
    if caller not in LOOKUP_READERS or "Personal" not in host.scope(caller):
        raise Refused("UNKNOWN_REF")
    parts = [""]
    for line in reversed(_read(os.path.join(host.state_dir(), LOG))):
        if parts[-1] and len(parts[-1]) + len(line) + 1 > text.READ:
            parts.append("")
        parts[-1] += line + "\n"
    part = max(1, int(part or 1))
    if part > len(parts):
        raise Refused("BAD_QUERY")
    return {"status": "ok", "ref": "lookups", "ws": "Personal", "source": "lookups", "title": "Brain lookups",
            "edited": host.today(), "text": parts[part - 1], "part": part, "parts": len(parts)}  # fmt: skip


def fit(answer, field):
    """Drop the last items until the answer fits, and say how many are shown, so the assistant narrows its request."""
    items, shown = answer.get(field) or [], len(answer.get(field) or [])
    while shown and len(json.dumps({**answer, field: items[:shown]})) > MAX_REPLY:
        shown = shown * 3 // 4
    if shown == len(items):
        return answer
    return {**answer, field: items[:shown], "shown": shown, "cut": "Too long for one reply. Narrow the request."}
