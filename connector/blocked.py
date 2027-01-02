"""A call that was refused, or a task that cannot go on: kept the moment it happens, and told to Buzz once. Fixed words only, never the call,
its arguments or what a provider said."""

import hashlib
import re
import time

from connector import outside, store

LABEL = re.compile(r"\[[A-Za-z][A-Za-z ]{0,59}\]")  # the auto mode check's own name for its rule, as "[Undermining Oversight]"
CALL = re.compile(r"[A-Za-z0-9_-]{1,80}")
KINDS = {"Bash": "shell command", "Edit": "file change", "Write": "file change", "NotebookEdit": "file change", "Read": "file read",
         "WebFetch": "web request", "WebSearch": "web request", "Agent": "agent start"}
GIVE_UP = 86400  # seconds a message that Buzz refuses is tried


def refusal(tool, said):
    """-> the fixed reason of a refused call, from the tool's name and the rule's label alone."""
    kind = KINDS.get(tool) or ("connector call" if tool.startswith("mcp__") else "tool call")
    label = LABEL.match(str(said or "").strip())
    return f"auto mode refused a {kind}" + (f" {label[0]}" if label else "")


def block_line(record):
    return f"BLOCKED: {record['reason']}. Recovery: {record['recovery']}."


def note_block(session, actor, task, reason, recovery, call="", wait=0):
    """One record for this chat, task and reason; the same again only counts up, so Jim hears it once. The caller holds the lock."""
    key = hashlib.sha256(f"{session} {task.get('task', '')} {reason}".encode()).hexdigest()[:24]
    path, now = store.STATE / "blocked" / f"{key}.json", time.time()
    had = store.read(path)
    again = {} if had.get("over") else had  # solved and refused anew is news
    record = {"id": key, "session": session, "actor": actor, "task": task.get("task", ""), "ticket": task.get("ticket", ""),
              "stage": (task.get("flow") or {}).get("stage", ""), "reason": reason, "recovery": recovery,
              "call": call if CALL.fullmatch(call) else "", "first": again.get("first", now), "at": now, "count": again.get("count", 0) + 1,
              "due": again.get("due", now + wait), "posted": again.get("posted", False), "over": False}
    store.write(path, record)
    return record


def resolved(session):
    """This chat got a new prompt: whatever still waits to be told about it is not news any more. The caller holds the lock."""
    for path in (store.STATE / "blocked").glob("*.json"):
        record = store.read(path)
        if record.get("session") == session and not record.get("over"):
            store.write(path, dict(record, over=True))


def unsent():
    """The records that Buzz has not heard yet and should now."""
    now = time.time()
    for path in (store.STATE / "blocked").glob("*.json"):
        record = store.read(path)
        if now - record.get("at", now) > store.KEEP:
            path.unlink(missing_ok=True)
        elif not record.get("posted") and not record.get("over") and record["due"] <= now < record["due"] + GIVE_UP:
            yield path, record


def post(channel, reader):
    for path, record in list(unsent()):
        about = f"{record['actor'].upper()}" + (f", task {record['task']}" if record["task"] else ", no task") + (
            f", stage {record['stage']}" if record["stage"] else "")
        text = f"{record['ticket'] or 'No ticket'} ({about}) {block_line(record)}\n\nLIFE OS connector"
        if not outside.edge("message", channel=channel, recipient=reader, text=text, idempotency_key=f"blocked-{record['id']}-{int(record['first'])}")[1]:
            with store.locked():
                store.write(path, dict(store.read(path), posted=True))
