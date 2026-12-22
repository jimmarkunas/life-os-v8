#!/usr/bin/env python3
"""V8 connector: name an agent, send it a task, read its answer. Standard library only; runs on the Mac from ~/.lifeos/v8.

  agents.py list                              one line per named chat: name, live or gone, the task it is on
  agents.py send NAME TASK TICKET < text      give one task; a task id is used once, and a ticket has one owner at a time
  agents.py reply TASK                        the state of a task, then its answer
  agents.py hook claude|codex                 called by the chat itself (SessionStart, Stop, SessionEnd), never by hand

Only documented features are used: hooks (both), a Claude session's inbox socket, and `codex queue`.
The newest chat opened in VS Code has the name; an older one simply no longer has it, so no numbered names pile up."""

import fcntl
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

STATE = Path.home() / ".lifeos" / "v8"
NAMES = {"claude": "vsc-cc1", "codex": "vsc-cx1"}
TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{5,99}")
TICKET = re.compile(r"[A-Z][A-Z0-9]{1,9}-[0-9]{1,6}")
OPEN_FOR = 3600  # seconds an unanswered task holds its chat and ticket; after that it is stale and may be replaced
TEXT_MAX = 8000


def read(path):
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else None
    except (OSError, ValueError):
        return None


def write(path, record):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
        json.dump(record, out)
    os.replace(temporary, path)


def ps(field, pid):
    done = subprocess.run(["/bin/ps", "-o", field + "=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return done.stdout.strip()


def parents(pid):
    """[(pid, command)] from this process up. VS Code runs its extensions, and so their chats, under 'Code Helper (Plugin)'."""
    chain = []
    while str(pid).isdigit() and int(pid) > 1 and len(chain) < 25:
        chain.append((int(pid), ps("command", pid)))
        pid = ps("ppid", pid)
    return chain


def window(name):
    return read(STATE / "windows" / f"{name}.json")


def tasks():
    return [t for t in (read(p) for p in sorted((STATE / "tasks").glob("*.json"))) if t]


def is_open(task):
    return task["state"] == "sent" and time.time() - task["sent"] < OPEN_FOR


def live(chat):
    """Is the process that hosts this chat still the same one?"""
    return bool(chat) and ps("lstart", chat["pid"]) == chat["began"] != ""


def deliver(chat, text):
    """Hand the text to the chat. True when its program took it."""
    if chat["kind"] == "codex":
        done = subprocess.run(
            [chat["program"], "queue", "--thread", chat["session"], "--message=" + text],
            cwd=Path.home(), stdin=subprocess.DEVNULL, capture_output=True, timeout=20, check=False)
        return done.returncode == 0
    with socket.socket(socket.AF_UNIX) as inbox:
        inbox.settimeout(10)
        inbox.connect(chat["socket"])
        message = {"type": "user", "message": {"role": "user", "content": text}}
        inbox.sendall((json.dumps(message) + "\n").encode())
    return True


def send(name, task, ticket, text):
    if not (TASK.fullmatch(task) and TICKET.fullmatch(ticket) and text.strip() and len(text) <= TEXT_MAX):
        return "refused bad_request", 2
    chat = window(name)
    if not live(chat):
        return f"refused not_open {name}", 3
    path = STATE / "tasks" / f"{task}.json"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(STATE / "lock", "w") as lock:  # two senders at once: one is served first, the other sees its task
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            return f"refused duplicate {task}", 6
        for other in filter(is_open, tasks()):
            if other["session"] == chat["session"]:
                return f"refused busy {name} {other['task']}", 4
            if other["ticket"] == ticket:
                return f"refused ticket_owned {other['name']} {other['task']}", 5
        write(path, {"task": task, "ticket": ticket, "name": name, "session": chat["session"], "sent": time.time(), "state": "sent"})
    try:
        taken = deliver(chat, f"(task {task}, {ticket}) {text}")
    except subprocess.TimeoutExpired:
        return f"unconfirmed {name} {task}", 0  # it may have arrived, so the id stays used
    except OSError:
        taken = False
    if not taken:
        path.unlink()  # nothing arrived: the same id may be sent again
        return f"refused not_delivered {name}", 7
    return f"sent {name} {task}", 0


def reply(task):
    found = read(STATE / "tasks" / f"{task}.json") if TASK.fullmatch(task) else None
    if not found:
        return "refused no_such_task", 8
    if found["state"] == "sent":
        return ("working" if is_open(found) else "no_answer") + f" {found['name']} {task}", 0
    return f"answered {found['name']} {task}\n{found['answer']}", 0


def hook(kind, event, environ, me):
    """One lifecycle event from the chat itself. Prints nothing and never fails the chat."""
    name, session = NAMES[kind], str(event.get("session_id") or "")
    if not session or event.get("agent_id"):  # a subagent is not a chat of its own
        return
    what = event.get("hook_event_name")
    if what == "SessionStart":
        chain = parents(me)
        host = next((pid for pid, command in chain if os.path.basename(ps("comm", pid)) == kind), None)
        if host is None or not any("Code Helper (Plugin)" in command for _, command in chain):
            return
        write(STATE / "windows" / f"{name}.json", {
            "name": name, "kind": kind, "session": session, "pid": host, "began": ps("lstart", host),
            "program": ps("comm", host), "socket": environ.get("CLAUDE_CODE_MESSAGING_SOCKET", "")})
    elif what == "Stop":
        said = str(event.get("last_assistant_message") or "")
        for task in tasks():
            if task["session"] == session and task["state"] == "sent" and seen(event.get("transcript_path"), task["task"]):
                write(STATE / "tasks" / f"{task['task']}.json",
                      dict(task, state="answered", answer=said[:TEXT_MAX], answered=time.time()))
    elif what == "SessionEnd" and (window(name) or {}).get("session") == session:
        (STATE / "windows" / f"{name}.json").unlink()


def seen(transcript, task):
    """Did the chat really receive this task before it finished? Its own transcript says so."""
    try:
        return f"(task {task}," in Path(transcript).read_text(encoding="utf-8", errors="replace")
    except (OSError, TypeError):
        return False


def main(argv):
    if argv[:1] == ["hook"] and argv[1:] in (["claude"], ["codex"]):
        try:
            hook(argv[1], json.load(sys.stdin), os.environ, os.getppid())
        except Exception as error:  # the chat matters more than its name
            print(f"v8 connector: {type(error).__name__}", file=sys.stderr)
        return 0
    if argv == ["list"]:
        for name in NAMES.values():
            chat = window(name)
            job = next((t["task"] for t in tasks() if chat and t["session"] == chat["session"] and is_open(t)), "-")
            print(name, "live" if live(chat) else "gone", job)
        return 0
    if argv[:1] == ["send"] and len(argv) == 4:
        said, code = send(*argv[1:], sys.stdin.read(TEXT_MAX + 1))
    elif argv[:1] == ["reply"] and len(argv) == 2:
        said, code = reply(argv[1])
    else:
        said, code = __doc__, 2
    print(said)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
