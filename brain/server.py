"""The four tools as the gateway calls them: one entry, one set of refusals, answers that fit one reply."""

import json
import threading

from brain import graph, text
from brain.contract import CODES, TOOLS, Host, Refused

MAX_REPLY = 60_000  # characters of one answer; a client cuts longer ones, and a cut answer looks whole
INDEX_SECONDS = 4 * 3600
STATE = {}  # "host", set by wire()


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
        getattr(host, "after_index", lambda: None)()  # the gateway's own work on the same pass
        state["stop"].wait(INDEX_SECONDS)


def run(op, args, state=STATE):
    """One call. `_client` is who the gateway says is calling; without it nothing is read."""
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
        return text.brain_read(host, caller, given["ref"], given.get("part"))
    except Refused as refusal:
        if refusal.reason in CODES:
            raise
        raise Refused("SOURCE_UNAVAILABLE") from None
    except Exception:  # noqa: BLE001  its text may hold a name
        raise Refused("SOURCE_UNAVAILABLE") from None


def fit(answer, field):
    """Drop the last items until the answer fits, and say how many are shown, so the assistant narrows its request."""
    items, shown = answer.get(field) or [], len(answer.get(field) or [])
    while shown and len(json.dumps({**answer, field: items[:shown]})) > MAX_REPLY:
        shown = shown * 3 // 4
    if shown == len(items):
        return answer
    return {**answer, field: items[:shown], "shown": shown, "cut": "Too long for one reply. Narrow the request."}
