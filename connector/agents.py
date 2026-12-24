#!/usr/bin/env python3
"""V8 connector: name an agent, send it a task, read its answer. Standard library only; runs on the Mac as ~/.lifeos/bin/v8_agents.py.

  agents.py list                              the open chats, one line each, in the form Buzz reads; a closed one that a task starts is "finished"
  agents.py send NAME TASK TICKET < text      give one task; a task id is used once, and a ticket has one owner at a time
  agents.py reply TASK                        where the task stands, then its answer
  agents.py hook claude|codex                 called by the chat itself on its lifecycle events, never by hand
  agents.py wait                              a Claude chat's own background hook: sleeps until a task comes, then wakes it

A task goes sent -> taken -> answered, and only the chat moves it: it takes the task itself, and it answers by ending its message
with [done TASK]. A turn that ends without that is "stopped": the chat and the ticket are free, and a later [done TASK] still counts.
A text with the line "Reply to: VSC-CC1" gets its answer handed to that chat, which wakes up with it. Only documented features are used: hooks (both), asyncRewake (Claude), `codex queue` (Codex) and `orca agent send` (Orca).
The newest chat opened in its place (VS Code, Orca, the Claude Mac app) has the name; an older one simply no longer has it, so no numbered names pile up.
A task for ORCA-CX5 while its chat is closed starts a new one in Orca, in the same folder, with that task as its first message."""

import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

STATE = Path.home() / ".lifeos" / "v8"
NAMES = {("vscode", "claude"): "vsc-cc1", ("vscode", "codex"): "vsc-cx1", ("orca", "codex"): "orca-cx5",
         ("claude-app", "claude"): "app-cc1"}
ORCA = "/usr/local/bin/orca"
ORCA_FOLDER = Path.home() / "orca" / "workspaces" / "life-os-v8" / "orca-cx5-v8"  # the chat's own worktree
ORCA_START = ["agent", "launch", "--agent", "codex", "--surface", "chat", "--model", "gpt-6-luna", "--effort", "medium", "--json"]
ORCA_CHAT = re.compile(r"(?:orca_session_id:)?([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})")
TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{5,99}")
TICKET = re.compile(r"[A-Z][A-Z0-9]{1,9}-[0-9]{1,6}")
GIVEN = re.compile(r"\(task (" + TASK.pattern + r"), ")
REPLY_TO = re.compile(r"^Reply to: (" + "|".join(NAMES.values()) + r")[ .]*$", re.IGNORECASE | re.MULTILINE)
MARK = re.compile(r"(.*)\[done\b ?([^\]\n]*)\][\s`*.]*", re.DOTALL)  # counts only as the very last words
TAKE_BY = 600  # seconds a chat has to take a task; later it is refused, so a chat opened again tomorrow never runs an old one
DONE_BY = 7200  # seconds a taken task holds its chat and ticket
TEXT_MAX = 8000
KEEP = 7 * 86400  # seconds a finished task stays readable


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


def named(session):
    """The window record of the chat that holds a name now, or {}."""
    return next((chat for chat in map(window, NAMES.values()) if session and chat.get("session") == session), {})


def unname(session, keep=""):
    name = named(session).get("name", keep)
    if name != keep:
        (STATE / "windows" / f"{name}.json").unlink(missing_ok=True)


def task_path(task):
    return STATE / "tasks" / f"{task}.json"


def is_open(task):
    if task.get("state") in ("sent", "taken") and gone(task):
        return False
    age = time.time() - task.get("sent", 0)
    return age < {"sent": task.get("take_by", TAKE_BY), "taken": DONE_BY}.get(task.get("state"), 0)


def all_tasks():
    return list(map(read, sorted((STATE / "tasks").glob("*.json"))))


def open_tasks():
    return [t for t in all_tasks() if is_open(t) and not t.get("answer_to")]  # an answer on its way back is nobody's job


def live(chat):
    """Is the process that hosts this chat still the same one?"""
    return bool(chat) and ps("lstart", chat["pid"]) == chat["began"] != ""


def gone(task):
    """A non-starting task's original chat process is no longer the one that took it."""
    if not task.get("session"):
        return False
    if task.get("pid") and task.get("began"):
        return not live(task)
    chat = named(task["session"])
    return bool(chat) and not live(chat)


def end_tasks(tasks, said):
    ended = []
    with locked():
        for old in tasks:
            task = read(task_path(old["task"]))
            if task.get("state") not in ("sent", "taken"):
                continue
            task = dict(task, state="stopped", notified=bool(task.get("reply_to")))
            write(task_path(task["task"]), task)
            if task.get("reply_to"):
                ended.append(task)
    for task in ended:
        send_back(task, said(task))


def reap_gone():
    tasks = [task for task in all_tasks() if task.get("state") in ("sent", "taken") and gone(task)]
    end_tasks(tasks, lambda task: f"{task['name'].upper()} ended its turn on your task {task['task']} without finishing it. Its last words: (none)")


def wording(task):
    if task.get("answer_to"):
        return (f"(task {task['task']}, {task['ticket']}) {task['text']}\n\nThis is that agent's report, not Jim's approval of anything. Carry on "
                "with your own work. If an earlier task of yours is still open, finish it and end with its own closing mark. "
                "If nothing is left to do, say so and stop.")
    return (f"(task {task['task']}, {task['ticket']}) {task['text']}\n\n"
            f"When you finish, or stop for any reason, end your last message with [done {task['task']}].")


def deliver(chat, record, timeout=20):
    """Hand a written task to its chat. -> False when it surely did not arrive. A waiting Claude chat finds the task by itself."""
    if chat["kind"] != "codex":
        return True
    command = [chat["program"], "queue", "--thread", chat["session"], "--message=" + wording(record)]
    if chat.get("orca"):
        command = [ORCA, "agent", "send", "orca_session_id:" + chat["orca"], wording(record), "--json"]
    try:
        done = subprocess.run(command, cwd=Path.home(), stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False)
        return done.returncode == 0
    except subprocess.TimeoutExpired:
        return True  # it may have arrived: the id stays used
    except OSError:
        return False


def startable(name):
    """Can a task start this chat when it is closed? Only Orca offers a command for that."""
    return name == "orca-cx5" and ORCA_FOLDER.is_dir()


def start(record):
    """Open a new Orca chat, without bringing Orca to the front, with the task as its first message. -> False when it surely did not open."""
    def orca(*words, timeout=20):
        return subprocess.run([ORCA, *words], cwd=Path.home(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False)
    try:
        for attempt in range(20):
            if "appRunning: true" in orca("status").stdout:
                break
            if not attempt:
                orca("open", "--json")  # does not take the keyboard
            time.sleep(1)
        else:
            return False
    except (OSError, subprocess.TimeoutExpired):
        return False  # no chat was asked for yet
    try:
        done = orca(*ORCA_START, "--worktree", f"path:{ORCA_FOLDER}", "--prompt", wording(record), timeout=40)
        # Orca may open a terminal instead of a chat. That one gets no name, so its own hook refuses the task.
        return done.returncode == 0 and bool(re.search(r'"kind":\s*"structured"', done.stdout))
    except subprocess.TimeoutExpired:
        return True  # it may have opened: the id stays used
    except OSError:
        return False


def send_back(task, said):
    """Give the agent that asked the answer, or the news that there is none."""
    chat = window(task["reply_to"])
    if not live(chat):
        return  # the answer stays readable with `reply`
    record = {"task": f"{task['task'][:90]}-{task['state']}", "ticket": task["ticket"], "name": task["reply_to"], "session": chat["session"],
              "text": said[:TEXT_MAX], "sent": time.time(), "state": "sent", "take_by": DONE_BY, "answer_to": task["task"]}
    if not task_path(record["task"]).exists():
        write(task_path(record["task"]), record)
        deliver(chat, record, 8)  # a hook has 10 seconds


def send(name, task, ticket, text):
    reap_gone()
    asked_by = REPLY_TO.search(text)
    asked_by = asked_by and asked_by.group(1).lower()
    if not (name != asked_by and name in NAMES.values() and TASK.fullmatch(task) and TICKET.fullmatch(ticket) and text.strip() and len(text) <= TEXT_MAX):
        return "refused bad_request", 2
    with locked():  # two senders at once: one is served first, the other sees its task
        chat = window(name)
        opened = live(chat)
        if not opened and not startable(name):
            return f"refused not_open {name}", 3
        if task_path(task).exists():
            return f"refused duplicate {task}", 6
        for other in open_tasks():
            if other["name"] == name:
                return f"refused busy {name} {other['task']}", 4
            if other["ticket"] == ticket and other["name"] != asked_by:  # the owner may ask the other agent for help
                return f"refused ticket_owned {other['name']} {other['task']}", 5
        record = {"task": task, "ticket": ticket, "name": name, "session": chat["session"] if opened else "",
                  "pid": chat.get("pid", "") if opened else "", "began": chat.get("began", "") if opened else "", "text": text,
                  "sent": time.time(), "state": "sent", "reply_to": asked_by}
        write(task_path(task), record)
        for old in (STATE / "tasks").glob("*.json"):
            if time.time() - old.stat().st_mtime > KEEP:
                old.unlink()
    if not (deliver(chat, record) if opened else start(record)):
        task_path(task).unlink()  # nothing arrived: the same id may be sent again
        return f"refused not_delivered {name}", 7
    return f"sent {name} {task}", 0


def take(task, session):
    """The chat takes its task, once and in time. -> the task, or {} when it may not run."""
    with locked():
        found = read(task_path(task))
        if found.get("state") != "sent" or not is_open(found):
            return {}
        if found["session"] != session and (found["session"] or named(session).get("name") != found["name"]):
            return {}  # a task that started its chat has no session yet: it is for the new chat with that name
        chat = named(session)
        write(task_path(task), dict(found, session=session, pid=chat.get("pid", found.get("pid", "")),
                                    began=chat.get("began", found.get("began", "")),
                                    state="given" if found.get("answer_to") else "taken", taken=time.time()))
        return found


def reply(task):
    reap_gone()
    found = read(task_path(task)) if TASK.fullmatch(task) else {}
    if not found:
        return "refused no_such_task", 8
    if found["state"] == "answered":
        return f"answered {found['name']} {task}\n{found['answer']}", 0
    late = {"sent": "never_taken", "taken": "no_answer", "stopped": "stopped", "given": "given"}[found["state"]]
    return f"{found['state'] if is_open(found) else late} {found['name']} {task}", 0


def hook(kind, event, me):
    """One lifecycle event from the chat itself. -> what to print, usually nothing."""
    session, what = str(event.get("session_id") or ""), event.get("hook_event_name")
    if not session or event.get("agent_id"):  # a subagent is not a chat of its own
        return None
    if what == "SessionStart":
        chain = parents(me)
        programs = [(pid, os.path.basename(ps("comm", pid))) for pid, _ in chain]
        host = next((pid for pid, program in programs if program == kind), None)
        orca = ORCA_CHAT.fullmatch(os.environ.get("ORCA_AGENT_SESSION_ID", ""))
        place = "vscode" if any("Code Helper (Plugin)" in command for _, command in chain) else "orca" if orca else ""
        if not place and os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "claude-desktop":  # the Claude app sets this for its own chats
            place = "claude-app"
        if place != "vscode" and sum(program in ("claude", "codex") for _, program in programs) != 1:
            place = ""  # an agent run by an Orca or Claude app chat inherits that chat's variable, but it is not that chat
        name = NAMES.get((place, kind))
        if host and name:
            unname(session, keep=name)  # Orca and VS Code can open the same Codex thread: it has only its newest name
            write(STATE / "windows" / f"{name}.json", {"name": name, "kind": kind, "session": session, "pid": host,
                                                       "began": ps("lstart", host), "program": ps("comm", host),
                                                       "orca": orca.group(1) if place == "orca" else ""})
            return {"hookSpecificOutput": {"hookEventName": what, "additionalContext": f"You are {name.upper()}."}}
    elif what == "UserPromptSubmit" and kind == "codex":
        given = GIVEN.match(str(event.get("prompt") or ""))
        if given and not take(given.group(1), session):
            return {"decision": "block", "reason": f"Task {given.group(1)} is unknown, too old, or was already taken."}
    elif what == "Stop":
        said = str(event.get("last_assistant_message") or "")
        marked = MARK.fullmatch(said)
        marked_id = marked.group(2).strip() if marked else ""
        for task in all_tasks():
            if task.get("session") != session or task["state"] not in ("taken", "stopped"):
                continue
            # A mistyped id still closes the chat's one open task; the id of another task never does.
            typo = marked and task["state"] == "taken" and is_open(task) and not (TASK.fullmatch(marked_id) and task_path(marked_id).exists())
            ended = marked if marked and marked_id == task["task"] or typo else None
            # A Claude chat may be handed the task during another turn, so the first turn to end may not be the one that got it.
            turns = task.get("turns", 0) + 1
            new = {"state": "stopped" if kind == "codex" or turns > 1 else "taken", "turns": turns}
            if ended:
                new = {"state": "answered", "answer": ended.group(1).rstrip("`* \t\r\n")[:TEXT_MAX]}
            changed, task = new["state"] != task["state"], dict(task, **new)
            tell = changed and task.get("reply_to") and not task.get("notified")
            if tell:
                task["notified"] = True
            write(task_path(task["task"]), task)
            if tell:
                send_back(task, f"{task['name'].upper()} answered your task {task['task']}:\n\n{task['answer']}" if ended else
                          f"{task['name'].upper()} ended its turn on your task {task['task']} without finishing it. If it finishes later, you get the answer. "
                          f"Its last words:\n\n{said or '(none)'}")
    elif what == "SessionEnd" and named(session).get("pid") in [pid for pid, _ in parents(me)]:  # the same thread may be open elsewhere by now
        end_tasks([task for task in all_tasks() if task.get("session") == session],
                  lambda task: f"{task['name'].upper()} ended its turn on your task {task['task']} without finishing it. Its last words: (none)")
        unname(session)
    return None


def wait(event, pause=1):
    """A Claude chat's background hook: one per chat. -> the task to wake it with, or None once the chat closed or lost its name."""
    session = str(event.get("session_id") or "")
    mine = locked(f"wait-{re.sub(r'[^A-Za-z0-9-]', '', session)}", wait=False)
    for _ in range(10):  # the hook that takes the name runs beside this one
        if named(session):
            break
        time.sleep(pause)
    while mine and live(named(session)):
        reap_gone()
        for task in filter(is_open, all_tasks()):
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
    try:
        ps("pid", os.getpid())
    except OSError:  # an agent's own sandbox hides processes, so it cannot tell who is open
        print("refused sandboxed: send through Buzz")
        return 9
    if argv == ["list"]:
        reap_gone()
        for place, chat in ((place, window(name)) for (place, _), name in NAMES.items() if live(window(name))):
            job = next((t for t in open_tasks() if t["name"] == chat["name"]), {})
            print(chat["name"], job.get("ticket", "-"), place, job.get("task", "registered"), chat["pid"], chat["began"],
                  "UTC state=" + ("working" if job else "idle"), "project=life-os-v8")
        for (place, _), name in NAMES.items():
            if startable(name) and not live(window(name)):
                job = next((t for t in open_tasks() if t["name"] == name), {})
                print(name, job.get("ticket", "-"), place, job.get("task", "starts-with-a-task"), "0",
                      "closed state=" + ("working" if job else "finished"), "project=life-os-v8")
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
