"""A call that was refused or waits for an answer, or a task that cannot go on: kept the moment it happens, and told to Buzz once. Fixed words only, never the call,
its arguments or what a provider said."""

import hashlib
import json
import re
import time

from connector import outside, store

CALL = re.compile(r"[A-Za-z0-9_-]{1,80}")
KINDS = {"Bash": "shell command", "Edit": "file change", "Write": "file change", "NotebookEdit": "file change", "Read": "file read",
         "WebFetch": "web request", "WebSearch": "web request", "Agent": "agent start"}
GIVE_UP = 86400  # seconds a message that Buzz refuses is tried
# A failed call counts as a refusal only by these words, and only the word found is kept. The first group needs Jim himself.
JIM = "approval_required|delete_needs_approval|bulk_needs_approval|not_consented|consent_revoked"
CODE = re.compile(r"(?<![a-z_])(" + JIM + r"|(?:[a-z]+_){0,3}(?:denied|not_granted|not_allowed|not_authorized)|unauthorized|forbidden|write_disabled|"
                  r"operation_disabled|insufficient_scope|permission denied)(?![a-z_])", re.IGNORECASE)
GATEWAY = re.compile(r"mcp__(?:claude_ai_)?(?:lifeos|LIFE_OS|concord)")
SANDBOX = "<sandbox_violations>"  # the sandbox's own mark: "permission denied" alone is also what a server says to a wrong key
HTTP = re.compile(r"\bHTTP (40[13])\b")  # all a shell command's output says of a provider: its own text may name anything, a test "x_denied" too


def kind_of(tool):
    return KINDS.get(tool) or ("connector call" if tool.startswith("mcp__") else "tool call")


def call_mark(session, tool, asked):
    """The file that stands for one refused call. It holds the ids of its records, one a line; only a hash of the call names it; a new description is the same call."""
    what = {key: value for key, value in asked.items() if key not in ("description", "timeout")} if isinstance(asked, dict) else asked
    return store.STATE / "refused" / hashlib.sha256(json.dumps([session, tool, what], sort_keys=True).encode()).hexdigest()[:32]


def waiting(session, tool):
    """The file that says a question about this tool waits for Jim in this chat: a call that ran looks here, not in every record."""
    return store.STATE / "asking" / hashlib.sha256(json.dumps([session, tool]).encode()).hexdigest()[:32]


def lift(session, mark, task):
    """A refused call ran after all. Each of its records is over once no other refused call shares it. -> the line of what is still refused
    for this task, or "". The caller holds the lock."""
    keys = mark.read_text().split()
    mark.unlink()
    shared = {key for other in mark.parent.glob("*") for key in other.read_text().split()}
    for key in set(keys) - shared:
        path = store.STATE / "blocked" / f"{key}.json"
        if path.is_file():
            store.write(path, dict(store.read(path), over=True))
    left = [record for record in map(store.read, (store.STATE / "blocked").glob("*.json"))
            if record.get("session") == session and record.get("task") == task and record.get("refused") and not record.get("over")]
    return block_line(max(left, key=lambda record: record["at"])) if left else ""


def guard(session, event):
    """Before a call: one that was refused in this chat goes to Jim, whatever a prompt said since; only Jim's answer lets it run."""
    if not call_mark(session, str(event.get("tool_name") or ""), event.get("tool_input")).exists():
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                   "permissionDecisionReason": "This same call was refused before in this chat. It runs only if you allow it."}}


def failure(tool, error):
    """-> (state, fixed reason) when a failed call was refused by the gateway, a provider or the sandbox, else None: an ordinary error is not one."""
    text, kind = str(error or ""), kind_of(tool)
    if tool in ("Bash", "Edit", "Write", "NotebookEdit") and SANDBOX in text:
        return "BLOCKED", f"the sandbox or the system refused a {kind}"
    found = HTTP.search(text) if tool == "Bash" else CODE.search(text) if tool.startswith("mcp__") else None
    if not found:
        return None
    who = "the Edge Gateway" if GATEWAY.match(tool) else "a provider"
    word = f"HTTP {found[1]}" if tool == "Bash" else found[1].lower()
    return ("YOUR STEP" if re.fullmatch(JIM, word) else "BLOCKED"), f"{who} refused a {kind} ({word})"


def block_line(record):
    return f"{record['state']}: {record['reason']}. Recovery: {record['recovery']}."


def note_block(session, actor, task, reason, recovery, call="", wait=0, state="BLOCKED", asks="", refused=False):
    """One record for this chat, task and reason; the same again only counts up, so Jim hears it once. The caller holds the lock."""
    key = hashlib.sha256(f"{session} {task.get('task', '')} {reason}".encode()).hexdigest()[:24]
    path, now = store.STATE / "blocked" / f"{key}.json", time.time()
    had = store.read(path)
    again = {} if had.get("over") else had  # solved and refused anew is news
    record = {"id": key, "session": session, "actor": actor, "task": task.get("task", ""), "ticket": task.get("ticket", ""),
              "stage": (task.get("flow") or {}).get("stage", ""), "state": state, "reason": reason, "recovery": recovery, "asks": asks,
              "call": call if CALL.fullmatch(call) else "", "refused": refused, "first": again.get("first", now), "at": now, "count": again.get("count", 0) + 1,
              "due": again.get("due", now + wait), "posted": again.get("posted", False), "over": False}
    store.write(path, record)
    return record


def resolved(session, prompted=False):
    """This chat ended its task, or got a new prompt: what still waits to be told about it is not news any more. A prompt changes nothing that was
    refused, so a task's refusal is still told. The caller holds the lock."""
    for path in (store.STATE / "blocked").glob("*.json"):
        record = store.read(path)
        if record.get("session") == session and not record.get("over") and not (prompted and record.get("refused") and record.get("task")):
            store.write(path, dict(record, over=True))


def answered(session, tool=None):
    """The chat's question was answered, or its turn ended: nothing asks for Jim any more. The caller holds the lock."""
    for path in (store.STATE / "blocked").glob("*.json"):
        record = store.read(path)
        if record.get("session") == session and record.get("asks") and tool in (None, record["asks"]) and not record.get("over"):
            store.write(path, dict(record, over=True))


def unsent():
    """The records that Buzz has not heard yet and should now."""
    now = time.time()
    for path in [*(store.STATE / "refused").glob("*"), *(store.STATE / "asking").glob("*")]:
        if now - path.stat().st_mtime > store.KEEP:
            path.unlink(missing_ok=True)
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
