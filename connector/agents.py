#!/usr/bin/env python3
"""V8 connector: name an agent, send it a task, read its answer. Standard library only; runs on the Mac as ~/.lifeos/bin/v8_agents.py.

  agents.py list                              one line per name: the chat is live or gone, and the task it is on
  agents.py send NAME TASK TICKET < text      give one task; a task id is used once, and a ticket has one owner at a time
  agents.py reply TASK                        where the task stands, then its answer
  agents.py hook claude|codex                 called by the chat itself on its lifecycle events, never by hand
  agents.py wait                              a Claude chat's own background hook: sleeps until a task comes, then wakes it

A task goes sent -> taken -> answered, and only the chat moves it: it takes the task itself, and it answers by ending its message
with [done TASK]. Only documented features are used: hooks (both), asyncRewake (Claude) and `codex queue` (Codex).
A sandboxed chat cannot check processes, write here or reach Codex. Its `send` and `list` leave the request in the project's .v8 folder
and the open Claude chat's `wait` hook, which runs outside the sandbox, makes the same checks, does it and gives back the result.
The newest chat opened in VS Code has the name; an older one simply no longer has it, so no numbered names pile up."""

import fcntl
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

STATE = Path.home() / ".lifeos" / "v8"
NAMES = {"claude": "vsc-cc1", "codex": "vsc-cx1"}
TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{5,99}")
TICKET = re.compile(r"[A-Z][A-Z0-9]{1,9}-[0-9]{1,6}")
GIVEN = re.compile(r"\(task (" + TASK.pattern + r"), ")
TAKE_BY = 600  # seconds a chat has to take a task; later it is refused, so a chat opened again tomorrow never runs an old one
DONE_BY = 7200  # seconds a taken task holds its chat and ticket
TEXT_MAX = 8000
PATIENCE = 40  # seconds a sandboxed sender waits for the relay; longer than one delivery to Codex may take


def read(path):
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def write(path, record):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
        json.dump(record, out)
    os.replace(temporary, path)


def locked(name="lock", wait=True):
    """An open lock file (close it to let go), or None when another process has it and we do not wait."""
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle = open(STATE / name, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        return handle
    except BlockingIOError:
        handle.close()
        return None


def ps(field, pid):
    # One clock and language for everyone: a chat and a sender with different settings must read the same start time.
    done = subprocess.run(["/bin/ps", "-o", field + "=", "-p", str(pid)], capture_output=True, text=True, check=False,
                          env={"LC_ALL": "C", "TZ": "UTC"})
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


def task_path(task):
    return STATE / "tasks" / f"{task}.json"


def is_open(task):
    age = time.time() - task.get("sent", 0)
    return age < {"sent": TAKE_BY, "taken": DONE_BY}.get(task.get("state"), 0)


def open_tasks():
    return [t for t in map(read, sorted((STATE / "tasks").glob("*.json"))) if is_open(t)]


def live(chat):
    """Is the process that hosts this chat still the same one?"""
    return bool(chat) and ps("lstart", chat["pid"]) == chat["began"] != ""


def wording(task):
    return (f"(task {task['task']}, {task['ticket']}) {task['text']}\n\n"
            f"When you finish, or stop for any reason, end your last message with [done {task['task']}].")


def send(name, task, ticket, text):
    if not (name in NAMES.values() and TASK.fullmatch(task) and TICKET.fullmatch(ticket) and text.strip() and len(text) <= TEXT_MAX):
        return "refused bad_request", 2
    with locked():  # two senders at once: one is served first, the other sees its task
        chat = window(name)
        if not live(chat):
            return f"refused not_open {name}", 3
        if task_path(task).exists():
            return f"refused duplicate {task}", 6
        for other in open_tasks():
            if other["name"] == name:
                return f"refused busy {name} {other['task']}", 4
            if other["ticket"] == ticket:
                return f"refused ticket_owned {other['name']} {other['task']}", 5
        record = {"task": task, "ticket": ticket, "name": name, "session": chat["session"], "text": text,
                  "sent": time.time(), "state": "sent"}
        write(task_path(task), record)
    if chat["kind"] == "codex":  # a waiting Claude chat finds the task by itself; Codex is handed it
        try:
            done = subprocess.run([chat["program"], "queue", "--thread", chat["session"], "--message=" + wording(record)],
                                  cwd=Path.home(), stdin=subprocess.DEVNULL, capture_output=True, timeout=20, check=False)
            refused = done.returncode != 0
        except subprocess.TimeoutExpired:
            refused = False  # it may have arrived: the id stays used
        except OSError:
            refused = True
        if refused:
            task_path(task).unlink()  # nothing arrived: the same id may be sent again
            return f"refused not_delivered {name}", 7
    return f"sent {name} {task}", 0


def take(task, session):
    """The chat takes its task, once and in time. -> the task, or {} when it may not run."""
    with locked():
        found = read(task_path(task))
        if found.get("state") != "sent" or found["session"] != session or not is_open(found):
            return {}
        write(task_path(task), dict(found, state="taken", taken=time.time()))
        return found


def reply(task):
    found = read(task_path(task)) if TASK.fullmatch(task) else {}
    if not found:
        last = read(said_path(["send", "", task, ""]))  # a relayed send that was refused after its sender stopped waiting
        return (last["said"], last["code"]) if last and TASK.fullmatch(task) else ("refused no_such_task", 8)
    if found["state"] == "answered":
        return f"answered {found['name']} {task}\n{found['answer']}", 0
    late = {"sent": "never_taken", "taken": "no_answer"}[found["state"]]
    return f"{found['state'] if is_open(found) else late} {found['name']} {task}", 0


def act(argv, text):
    if argv == ["list"]:
        jobs = {t["name"]: t["task"] for t in open_tasks()}
        return "\n".join(f"{name} {'live' if live(window(name)) else 'gone'} {jobs.get(name, '-')}" for name in NAMES.values()), 0
    if argv[:1] == ["send"] and len(argv) == 4:
        return send(*argv[1:], text)
    return __doc__, 2


def outbox():
    project = window(NAMES["claude"]).get("project")
    return Path(project) / ".v8" / "send.json" if project else None


def said_path(argv):
    task = argv[2] if len(argv) == 4 else ""
    return STATE / "said" / f"{task if TASK.fullmatch(task) else 'other'}.json"  # no task id is this short


def ask(argv, text):
    """Inside a sandbox: leave the request for the relay, and wait for what it says."""
    box, mine = outbox(), uuid.uuid4().hex
    if not box:
        return "refused no_relay: open a new Claude chat in VS Code", 9
    draft = box.with_name(f"send.{mine}")
    try:
        write(draft, {"id": mine, "argv": argv, "text": text})
        os.link(draft, box)  # whole, and only when no other request is waiting; only the relay removes one, old or not
    except FileExistsError:
        return "refused relay_busy: another request is waiting", 9
    except OSError as error:
        return f"refused no_relay: {error.strerror}", 9
    finally:
        draft.unlink(missing_ok=True)
    until = time.time() + PATIENCE
    while time.time() < until:
        last = read(said_path(argv))
        if last.get("id") == mine:
            return last["said"], last["code"]
        time.sleep(0.2)
    if read(box).get("id") == mine:
        return "queued: goes out when the open Claude chat ends its turn, or never after 10 minutes; `reply` tells which", 0
    return "unknown: the relay took it but has not answered; ask `reply` before sending again", 9


def relay():
    """Outside the sandbox: do the one waiting request. It is only data, never a path or a command, and no link is followed on the way."""
    box, folder = outbox(), None
    try:
        folder = os.open(box.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        with open(os.open(box.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder), "rb") as waiting:
            age, raw = time.time() - os.fstat(waiting.fileno()).st_mtime, waiting.read(TEXT_MAX * 8)
        os.unlink(box.name, dir_fd=folder)  # before acting: a request is done at most once
        asked = json.loads(raw)
        argv, text = asked["argv"], asked["text"]
        if not -1 < age < TAKE_BY or not all(isinstance(part, str) for part in [asked["id"], text, *argv]):
            return
        said, code = act(argv, text)
        write(said_path(argv), {"id": asked["id"], "said": said, "code": code})
    except (AttributeError, OSError, ValueError, KeyError, TypeError):
        return  # nothing waiting, or not a request
    finally:
        if folder is not None:
            os.close(folder)


def hook(kind, event, me):
    """One lifecycle event from the chat itself. -> what to print, usually nothing."""
    name, session, what = NAMES[kind], str(event.get("session_id") or ""), event.get("hook_event_name")
    if not session or event.get("agent_id"):  # a subagent is not a chat of its own
        return None
    if what == "SessionStart":
        chain = parents(me)
        host = next((pid for pid, _ in chain if os.path.basename(ps("comm", pid)) == kind), None)
        if host and any("Code Helper (Plugin)" in command for _, command in chain):
            project = os.environ.get("CLAUDE_PROJECT_DIR") or str(event.get("cwd") or "")
            write(STATE / "windows" / f"{name}.json", {"name": name, "kind": kind, "session": session, "pid": host, "project": project,
                                                       "began": ps("lstart", host), "program": ps("comm", host)})
            return {"hookSpecificOutput": {"hookEventName": what, "additionalContext": f"You are {name.upper()}."}}
    elif what == "UserPromptSubmit" and kind == "codex":
        given = GIVEN.match(str(event.get("prompt") or ""))
        if given and task_path(given.group(1)).exists() and not take(given.group(1), session):
            return {"decision": "block", "reason": f"Task {given.group(1)} is too old, or was already taken."}
    elif what == "Stop":
        said = str(event.get("last_assistant_message") or "")
        for task in open_tasks():  # the mark counts only as the very last words; whitespace and closing ` * . may follow
            ended = re.fullmatch(r"(.*)\[done " + re.escape(task["task"]) + r"\][\s`*.]*", said, re.DOTALL)
            if ended and task["session"] == session and task["state"] == "taken":
                write(task_path(task["task"]), dict(task, state="answered", answer=ended.group(1).rstrip("`* \t\r\n")[:TEXT_MAX]))
    elif what == "SessionEnd" and window(name).get("session") == session:
        (STATE / "windows" / f"{name}.json").unlink()
    return None


def wait(event, pause=1):
    """A Claude chat's background hook: one per chat. -> the task to wake it with, or None once the chat closed or lost its name."""
    session = str(event.get("session_id") or "")
    mine = locked(f"wait-{re.sub(r'[^A-Za-z0-9-]', '', session)}", wait=False)
    for _ in range(10):  # the hook that takes the name runs beside this one
        if window(NAMES["claude"]).get("session") == session:
            break
        time.sleep(pause)
    while mine and session and window(NAMES["claude"]).get("session") == session and live(window(NAMES["claude"])):
        relay()
        for task in open_tasks():
            if task["session"] == session and task["state"] == "sent" and take(task["task"], session):
                return wording(task)
        time.sleep(pause)
    return None


def main(argv):
    if argv in (["hook", "claude"], ["hook", "codex"], ["wait"]):
        try:
            event = json.load(sys.stdin)
            said = wait(event) if argv == ["wait"] else hook(argv[1], event, os.getppid())
        except Exception as error:  # the chat matters more than its name
            print(f"v8 connector: {type(error).__name__}", file=sys.stderr)
            return 0
        if argv == ["wait"] and said:
            print(said, file=sys.stderr)
            return 2  # asyncRewake: exit code 2 wakes the chat with this text
        if said:
            print(json.dumps(said))
        return 0
    if argv[:1] == ["reply"] and len(argv) == 2:
        said, code = reply(argv[1])
    else:
        text = sys.stdin.read(TEXT_MAX + 1) if argv[:1] == ["send"] else ""
        try:
            said, code = act(argv, text)
        except PermissionError:  # a sandbox: nothing was recorded or sent
            said, code = ask(argv, text)
    print(said)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
