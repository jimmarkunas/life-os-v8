"""Previews and single-use keys on the task and calendar writes (design: LOS8-37 comment 20206).

A request with `preview: "yes"` reads the target and answers with before, after and a key; nothing is written. The same request
with that `key` writes only if the target still reads the same. The same key again returns the first answer. After an unclear
answer the key is used up: the target is read, and the write is never sent again from here. Keys live in memory only, so a
restart refuses every older key. The store is small and fixed: when it is full a new preview is refused, and no unexpired key is
ever dropped to make room, since forgetting a used one would allow a second write. A request with neither field goes to the frozen code as before. A key is not consent: the
gate, the guard's approvals and its limit all run as they always did."""

import datetime as dt
import hashlib
import json
import secrets
import sys
import threading
import time
import urllib.parse
import urllib.request

TTL = 900
MAX, SHARE, ENTRY_MAX = 1000, 100, 2000  # keys held in all, keys of one client, characters of a stored answer
EVENT = ("calendar_event_create", "calendar_event_update")
FIELDS = ("content", "description", "due", "project_id", "checked", "completed_at", "updated_at", "note_count")
REFUSED = ("rejected", "not_found", "conflict", "consent_revoked")  # the provider said no, so nothing changed
KEYS, LOCK = {}, threading.Lock()  # LOCK covers the store only and is never held across a provider call
WRITES = threading.Lock()  # one keyed write at a time, so two keys cannot both pass the same check
CALLER = threading.local()  # calendar calls carry no client name, so the gate's is noted for this request
clock = time.time


class Refused(ValueError):
    def __init__(self, reason, **detail):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def when(value):
    return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def look_task(module, op, args, state, client):
    """-> (what the target reads, before, after, why there is nothing to do, met(later reading) -> the write is in)."""
    given = {k: v for k, v in args.items() if k not in ("_client", "source")}
    guard = state.get("guard")
    if guard is not None and module.LOGINS.get(client, client) not in sys.modules["lifeos.platform.todoist_guard"].CLIENTS:
        raise module.GovernedError("verb_not_allowed")
    if not state.get("writes_enabled"):
        raise module.GovernedError("writes_disabled")
    token = module._fresh_tokens(state)[0]
    if not token:
        raise module.GovernedError("not_configured")
    opener = state.get("opener") or urllib.request.urlopen
    limit = {"content": module.CONTENT_MAX if op != "todoist_comment_add" else module.COMMENT_MAX}
    wanted = {f: module._text(given[f], limit.get(f, module.COMMENT_MAX)) for f in module.UPDATE_FIELDS if given.get(f)}
    project = given.get("project_id")
    if op in ("todoist_task_create", "todoist_task_move") and module._id(project) not in module._projects(state):
        raise module.GovernedError("project_not_allowed")
    if op in ("todoist_task_create", "todoist_comment_add") and "content" not in wanted:
        raise module.GovernedError("bad_text")
    if op == "todoist_task_create":
        text = wanted["content"].casefold()

        def same():
            rows = module._pages(token, "/tasks", {"project_id": project}, opener)
            return sorted(str(t.get("id")) for t in rows if str(t.get("content") or "").strip().casefold() == text)

        ids = same()
        nothing = "an open task with this text is already in the project" if ids else None
        return ids, {"task": None}, {**wanted, "project_id": project}, nothing, lambda: bool(set(same()) - set(ids))
    task_id = module._id(given.get("task_id"))

    def read():
        try:
            task = module._task(token, task_id, opener)
        except module.GovernedError as error:
            if error.reason != "http_404":
                raise
            return None
        return {f: task.get(f) for f in FIELDS}

    task = read()
    if task is None and op != "todoist_task_reopen":
        raise module.GovernedError("http_404")
    due = (task or {}).get("due") or {}
    done = bool((task or {}).get("checked") or (task or {}).get("completed_at"))
    shown = None if task is None else {"content": task["content"], "description": task["description"], "due": due.get("string") or due.get("date"), "project_id": task["project_id"], "done": done}  # fmt: skip
    if op == "todoist_task_update":
        if not wanted or set(given) - {"task_id", *module.UPDATE_FIELDS}:
            raise module.GovernedError("bad_fields")

        def reads_as_asked(now):
            return all((now.get("due") or {}).get("date") == v if f == "due_string" else str(now.get(f) or "").strip() == v for f, v in wanted.items())

        def met():
            now = read() or {}
            moved = "due_string" in wanted and (now.get("due") or {}) != due
            return reads_as_asked({**now, "due": {"date": wanted.get("due_string")}} if moved else now)

        return task, shown, {**shown, **{"due" if f == "due_string" else f: v for f, v in wanted.items()}}, "the task already reads as asked" if reads_as_asked(task) else None, met
    if op == "todoist_task_move":
        return task, shown, {**shown, "project_id": project}, "the task is already in that project" if task["project_id"] == project else None, lambda: (read() or {}).get("project_id") == project
    if op == "todoist_task_complete":
        repeats = bool(due.get("is_recurring"))
        after = {**shown, "due": "the next date of this repeating task"} if repeats else {**shown, "done": True}

        def met():
            now = read()
            return now is None or bool(now.get("checked") or now.get("completed_at")) or repeats and (now.get("due") or {}) != due

        return task, shown, after, "the task is already completed" if done else None, met
    if op == "todoist_task_reopen":
        def met():
            now = read()
            return now is not None and not (now.get("checked") or now.get("completed_at"))

        return task, shown, {**(shown or {}), "done": False}, "the task is already open" if task is not None and not done else None, met

    def comments():
        rows = module._pages(token, "/comments", {"task_id": task_id}, opener)
        return [c for c in rows if str(c.get("content") or "").strip() == wanted["content"]]

    had = comments()
    ids = sorted(str(c.get("id")) for c in had)
    day_ago = dt.datetime.fromtimestamp(clock() - 86400, dt.timezone.utc)
    nothing = "this comment was added in the last 24 hours" if any(c.get("posted_at") and when(c["posted_at"]) > day_ago for c in had) else None
    return [task, ids], shown, {**shown, "new_comment": wanted["content"]}, nothing, lambda: bool({str(c.get("id")) for c in comments()} - set(ids))


def look_event(module, op, args, state):
    given = dict(args)
    account = module.check_account(given.pop("account", None))
    if state["creds"] is None:
        raise module.GoogleError("not_configured")
    module._no_attendees(given.pop("attendees", None))
    client = module.GoogleWrite(state["creds"], **({"opener": state["opener"]} if state.get("opener") else {}))
    create = op == "calendar_event_create"
    event_id, request_id = (None, given.pop("request_id", None)) if create else (given.pop("event_id", None), None)
    fields = {name: given.pop(name, None) for name in ("summary", "start", "end", "timezone", "description", "location")}
    module._no_extra(given)
    body = module._event_body(fields["summary"], fields["description"], fields["location"], fields["start"], fields["end"], fields["timezone"], create=create)
    if create:
        event_id = "lo" + module._key(account, module._request_id(request_id), fields["summary"], fields["start"], fields["end"], fields["timezone"])[:40]
    elif not isinstance(event_id, str) or not module.EVENT_ID.match(event_id):
        raise module.GoogleError("bad_id")
    elif not body:
        raise module.GoogleError("nothing_to_update")
    url = f"{module.CALENDAR}/calendars/primary/events/{urllib.parse.quote(event_id)}?fields=id,status,summary,description,location,start,end,updated,attendees/email"

    def read():
        try:
            return client._go(account, "GET", url)
        except module.GoogleError as error:
            if error.reason != "not_found":
                raise
            return None

    def reads_as_asked(now):
        return all(
            when((now.get(k) or {}).get("dateTime")) == when(v["dateTime"]) and now[k].get("timeZone") == v["timeZone"] if k in ("start", "end") else now.get(k, "") == v
            for k, v in body.items()
        )

    event = read()
    if create:
        return event, None, body, "this event was already created" if event else None, lambda: (read() or {}).get("status", "cancelled") != "cancelled"
    if event is None:
        raise module.GoogleError("not_found")
    if event.get("status") == "cancelled":
        raise module.GoogleError("not_editable")
    if event.get("attendees"):
        raise module.GoogleError("has_attendees")
    shown = {k: event.get(k) for k in ("summary", "description", "location", "start", "end")}
    return event, shown, {**shown, **body}, "the event already reads as asked" if reads_as_asked(event) else None, lambda: reads_as_asked(read() or {})


def keyed(module, original, look, op, args, state):
    plain = {k: v for k, v in args.items() if k not in ("preview", "key")}
    preview, key = args.get("preview"), args.get("key")
    if preview is None and key is None:
        return original(op, args, state)
    if preview not in (None, "yes") or (preview and key):
        raise Refused("bad_argument", expected='preview "yes" or key, not both')
    client = str(plain.get("_client") or getattr(CALLER, "name", ""))
    owner = digest(client)[:16]
    request = digest([client, op, {k: v for k, v in plain.items() if k != "_client"}])
    seen = plain if look is look_event else {k: v for k, v in plain.items() if k != "_client"}

    def read():
        return look(module, op, seen, state, client) if look is look_task else look(module, op, seen, state)

    def room():  # call with LOCK held
        for old in [k for k, v in KEYS.items() if v["until"] <= clock()]:
            del KEYS[old]
        mine = [v["until"] for v in KEYS.values() if v["owner"] == owner]
        if len(mine) >= SHARE or len(KEYS) >= MAX:
            first = min(mine if len(mine) >= SHARE else [v["until"] for v in KEYS.values()])
            raise Refused("too_many_previews", retry_after=int(first - clock()) + 1, note="nothing was read or written")

    def offer():
        with LOCK:
            room()
        target, before, after, nothing, _ = read()
        if nothing:
            return {"written": False, "nothing_to_do": nothing, "before": before}
        fresh = secrets.token_urlsafe(18)
        with LOCK:
            room()
            KEYS[fresh] = {"owner": owner, "request": request, "target": digest(target), "until": clock() + TTL}
        return {"written": False, "before": before, "after": after, "key": fresh, "expires_in": TTL, "note": "a key is not consent"}

    def keep(answer):
        if len(json.dumps(answer)) <= ENTRY_MAX:
            return answer
        return {"status": "receipt_not_kept", "note": "this key is used; read the target to see the result"}

    if preview:
        return offer()
    with WRITES:
        with LOCK:
            entry = KEYS.get(key)
            if entry is not None and entry["until"] <= clock():
                del KEYS[key]
                entry = None
        if entry is None:
            raise Refused("key_expired")
        if entry["request"] != request:
            raise Refused("key_mismatch")
        if "answer" in entry:
            return {**entry["answer"], "repeat": True}
        target, _, _, _, met = read()
        if digest(target) != entry["target"]:
            with LOCK:
                KEYS.pop(key, None)
            return {"status": "target_changed", **offer()}
        sent, send = [], state.get("opener") or urllib.request.urlopen

        def watch(req, *rest, **named):
            if req.get_method() != "GET" and urllib.parse.urlparse(req.full_url).netloc != "oauth2.googleapis.com":
                sent.append(True)
            return send(req, *rest, **named)

        try:
            answer = original(op, plain, {**state, "opener": watch})
        except Exception as error:
            if not sent:
                raise  # refused before writing: the key stays usable
            reason = getattr(error, "reason", "")
            try:
                outcome = "done" if met() else "unknown"
                if outcome == "unknown" and (reason in REFUSED or reason.startswith("http_4") and reason != "http_408"):
                    outcome = "not_done"
            except Exception:  # noqa: BLE001 - an unreadable target is just unknown
                outcome = "unknown"
            answer = {"status": "unclear_answer", "write": outcome, "reason": str(reason or "error")[:200], "verified": False}
        entry["answer"] = keep(answer)
        return answer


def install(source):
    """Puts the check in front of the two frozen `run` functions and adds the two fields to the eight operations."""
    from lifeos.platform import google_write, todoist_governed

    task_names = tuple(name for name in todoist_governed.OPS if name not in todoist_governed.READS)

    try:
        from lifeos.platform import native_first
    except ImportError:  # without the gate, calendar clients share one unnamed share
        native_first = None
    if native_first and not getattr(native_first.gate, "noted", False):

        def gate(op, args, who, *rest, original=native_first.gate, **named):
            CALLER.name = str((who.get("facts") or {}).get("credential") or who.get("client") or "")
            return original(op, args, who, *rest, **named)

        gate.noted = True
        native_first.gate = gate
    for module, look, names in ((todoist_governed, look_task, task_names), (google_write, look_event, EVENT)):
        if getattr(module.run, "keyed", False):
            continue

        def run(op, args, state, module=module, look=look, names=names, original=module.run):
            if op not in names:
                return original(op, args, state)
            print(json.dumps({"event": "write_key", "operation": op, "keyed": args.get("key") is not None, "preview": args.get("preview") is not None}), file=sys.stderr, flush=True)
            return keyed(module, original, look, op, args, state)

        run.keyed = True
        module.run = run
    for row in source["operations"]:
        if row["name"] in task_names + EVENT:
            row["parameters"] = {**row["parameters"], **{field: {"type": "str", "required": False} for field in ("preview", "key")}}
    return source
