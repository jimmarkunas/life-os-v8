"""One state for every row of the source list, as brain_map shows it: how its last read ended, never what was in it.

readable     read, and it gave text or records          partial      read, but not whole
empty        read, and nothing in it could be used      unavailable  the last read failed; what was held before stays
excluded     marked out, or below a page that is        unknown      nobody can say, and `reason` says why

A row with Use text has the state of the last index pass, kept in the table `row` of the index file (text.py). A row with Use
load, meta or people has that of the last refresh, which runs as another user: write() leaves it in RESULT, in the refresh's
own folder, and the gateway only reads it. That file holds a mark for each ref, fixed words and times; no id, name or text."""

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone

from brain.contract import WORKSPACES

RESULT = "/var/lib/lifeos-graph-refresh/brain-sources.json"
OLD = timedelta(hours=9)  # two passes of four hours, and one hour: a state older than that says nothing of today
STATES = ("readable", "empty", "partial", "unavailable")  # what a read can end with
GOOD = ("readable", "empty")  # the read itself worked
_WORD = re.compile(r"[a-z_]{1,40}")


def mark(ref):
    kind, _, ident = ref.strip("` ").partition(":")
    ident = ident.replace("-", "") if kind in ("notion", "notiondb") else ident.strip()
    return hashlib.sha256(f"{kind}:{ident}".encode()).hexdigest()[:16]


def kept(state, reason, now, before=None):
    """-> {"state", "reason", "at", "good"}; `good`, the last read that worked, stays when this one did not."""
    last = (before or {}).get("good")
    held = _time(last)
    good = now if state in GOOD else last if held and held <= _time(now) else None  # a damaged date is not passed on
    return {"state": state, "reason": reason, "at": now, "good": good}


def of_refresh(uses, done, failed, labels, tops):
    """-> {ref: (state, reason)} of the load, meta and people rows. `done` and `failed` are load.py's, by label; `labels`
    {ref: label} where the two differ; `tops` {ref of a page or file career.py tried: the ref of the row it belongs to}."""
    out = {}
    for ref, use in uses.items():
        if use not in ("load", "meta", "people"):
            continue
        label = labels.get(ref, ref)
        mine = [r for r, top in tops.items() if top == ref and r != ref]
        code, gave = failed.get(label), any(any(done.get(r, ())) for r in (label, *mine))
        if code and code != "EMPTY_SOURCE":
            out[ref] = "unavailable", code.lower()
        elif any(failed.get(r) for r in mine):
            out[ref] = "partial", "page_below_not_read"
        elif code and gave:
            out[ref] = "partial", "far_fewer_rows_than_before"
        elif gave:
            out[ref] = "readable", None
        elif code or label in done or ref in tops:
            out[ref] = "empty", "no_usable_rows"
        else:
            out[ref] = "unknown", "not_tried"
    return out


def by_source(done, failed, held):
    """-> the same by the name the rows of a source carry, to be written beside of_refresh()'s: a source whose rows are kept
    from an earlier load (`failed`, or `held` of load.load) is stale in every answer that shows one (graph.py)."""
    old = {*failed, *held}
    return {f"source:{s}": ("unavailable", failed.get(s, "NOT_TRIED").lower()) if s in old else ("readable", None)
            for s in {*done, *old}}  # fmt: skip


def write(found, folder, now=None):
    """Leaves the refresh's result where the gateway finds it. Only a run of the service has a `folder`."""
    now = now or datetime.now(timezone.utc).isoformat(timespec="seconds")
    path = os.path.join(folder, os.path.basename(RESULT))
    before = _result(path)
    rows = {mark(ref): kept(state, reason, now, before.get(mark(ref))) for ref, (state, reason) in found.items()}
    with open(f"{path}.new", "w", encoding="utf-8") as out:
        json.dump(rows, out)
    os.chmod(f"{path}.new", 0o644)
    os.replace(f"{path}.new", path)


def _result(path):
    try:
        with open(path, encoding="utf-8") as held:
            rows = json.load(held)
        return {k: v for k, v in rows.items() if isinstance(v, dict)}
    except (OSError, ValueError, AttributeError):
        return {}


def held(path=None):
    """The last result of the refresh, read once by who asks."""
    return _result(path or RESULT)


def loaded(found, source):
    """Whether the refresh has loaded this source well at least once. `source`: the name its rows carry."""
    return bool(_time((found.get(mark(f"source:{source}")) or {}).get("good")))


def recorded(found, source):
    """Whether the result says anything, good or damaged, of this source."""
    return mark(f"source:{source}") in found


def named(sources):
    """"2 sources: a, b": how many, and the first three by name, so that one line says it however many they are."""
    first = ", ".join(sorted(sources)[:3]) + (", ..." if len(sources) > 3 else "")
    return f"{len(sources)} source{'s' * (len(sources) != 1)}: {first}"


def stale(found, sources, now=None):
    """-> {source: day of its last good load, or None} of those `sources` whose rows cannot be taken as fresh: their last load
    did not work, or the last result is old. None: the result says nothing usable of that source, so its state is unknown."""
    now, out = now or datetime.now(timezone.utc), {}
    for source in sources:
        entry = found.get(mark(f"source:{source}"))
        said = _shown(entry, now)
        if entry is None or said.get("reason") in ("result_is_damaged", "no_result_yet"):
            out[source] = None
        elif said["state"] not in GOOD:
            out[source] = said["last_good_read"][:10]
    return out


def _time(value):
    try:
        found = datetime.fromisoformat(value)
        return found if found.tzinfo else None
    except (TypeError, ValueError):
        return None


def _shown(entry, now):
    """The fields of one row, from what was kept of its last read; what is missing, damaged or old is unknown."""
    entry = {"at": None, "good": None} if entry is None else entry
    at, good, said = _time(entry.get("at")), _time(entry.get("good")), entry.get("state")
    never = entry.get("good", "") is None  # only null says so; left out, or any other value that is no time, is damage
    if entry.get("at", "") is None:
        state, reason, at, good = "unknown", "no_result_yet", None, None
    elif said not in (*STATES, "unknown") or not at or at > now or (good != at if said in GOOD else not never and not (good and good <= at)):
        state, reason, at, good = "unknown", "result_is_damaged", None, None  # no date of it can be trusted either
    elif now - at > OLD:
        state, reason = "unknown", "last_result_is_old"
    else:
        state, reason = said, entry.get("reason")
        at = None if said == "unknown" else at  # it was not read then
    reason = reason if reason is None or _WORD.fullmatch(str(reason)) else "unknown"
    return {"state": state, **({"reason": reason} if reason else {}),
            "last_read": at.isoformat() if at else "unknown", "last_good_read": good.isoformat() if good else "unknown"}  # fmt: skip


def rows(db, held, now=None, path=None):
    """-> ([one entry for each row the caller may know of], {row number in the list: number shown}). `held`: the caller's
    workspaces. Who holds all of them sees the numbers of the list. Anyone else sees his rows counted from 1, as a gap
    would tell of the others; a row whose workspace is not known is not among them."""
    now, whole = now or datetime.now(timezone.utc), set(held) >= set(WORKSPACES)
    refreshed, out, numbers = _result(path or RESULT), [], {}
    for n, ref, ws, use, state, reason, at, good in db.execute("SELECT n, ref, ws, use, state, reason, at, good FROM row ORDER BY n"):
        if not (ws in held if ws else whole):
            continue
        numbers[n] = n if whole else len(out) + 1
        entry = {"row": numbers[n], "ws": ws or "unknown", "use": use}
        if state == "excluded":
            out.append({**entry, "state": state, "reason": reason})
        elif use == "text":
            out.append({**entry, **_shown({"state": state, "reason": reason, "at": at, "good": good}, now)})
        else:
            out.append({**entry, **_shown(refreshed.get(mark(ref)), now)})
    return out, numbers
