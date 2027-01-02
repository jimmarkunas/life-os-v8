"""Tasks: give one to a chat, take it, answer it, and the hooks by which the chats themselves move it."""

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from connector import blocked, naming, store

WAKE_BY = 600  # seconds a Claude chat has to begin a task it took
ORCA = "/usr/local/bin/orca"
ORCA_MODELS = {"codex": "gpt-6-luna", "claude": "claude-sonnet-5-5"}
ORCA_CHAT = re.compile(r"(?:orca_session_id:)?([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})")
GIVEN = re.compile(r"\(task (" + store.TASK.pattern + r"), ")
REPLY_TO = re.compile(r"^Reply to: (" + store.NAME.pattern + r")[ .]*$", re.IGNORECASE | re.MULTILINE)
MARK = re.compile(r"\*{0,2}\[done\b ?([^\]\n]*)\]\*{0,2}")
ROUND = 30  # looks, a second each, of a waiting chat between two rounds that expire tasks; and seconds between two looks at the delivery line, for all chats together
TAKE_BY = 3600  # seconds a chat has to take a task; later it is refused, so a chat opened again tomorrow never runs an old one
TWICE = 3  # seconds in which a second hook for the same prompt is the same delivery
PROOF_AGAIN = 3600  # seconds before a hook that fired writes its proof again
DONE_BY = 24 * 3600  # seconds a taken task holds its chat
IDLE = 45 * 60  # under naming.ACTIVE, so a chat still in its turn is not idle
CONTINUES = 2  # times in a task's whole life that a Stop sends its chat on, whatever restarts in between
AGAIN = 300  # seconds an unfinished or refused task may rest before Buzz hears it: a new prompt in that chat, or its answer, takes the report back
ASKED = 120  # seconds a question may wait for Jim before Buzz hears it
BUILT = re.compile(r"\[built ([0-9]+) ([0-9a-f]{12})[0-9a-f]*\]")


def task_path(task):
    return store.STATE / "tasks" / f"{task}.json"


def is_open(task):
    if task.get("state") == "taken" and time.time() - task.get("taken", 0) >= store.TAKEN_MAX:
        return False
    if (task.get("state") == "taken" and not task.get("answer_to") and task.get("pid")
            and not naming.live(task) and not naming.live(naming.chat_of(task.get("session", "")))):
        return False
    chat = naming.chat_of(task.get("session", "")) if task.get("state") == "taken" else {}
    if chat.get("transcript") and not naming.turning(chat) and time.time() - task.get("taken", 0) > WAKE_BY and naming.used_at(chat) < task.get("taken", 0):
        return False  # the chat never woke for it
    if task.get("state") == "taken" and (naming.turning(chat) or background_running(chat)):
        return True  # active work is not expired before TAKEN_MAX
    age = time.time() - task.get("sent", 0)
    return age < {"sent": task.get("take_by", TAKE_BY), "taken": DONE_BY}.get(task.get("state"), 0)


def background_running(chat, me=0):
    """Only command processes count; persistent model, host and MCP helpers do not."""
    if not chat.get("pid"):
        return False
    try:
        done = store.once("processes", lambda: subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True, timeout=2,
                                                        check=False))
        output = done.stdout if isinstance(done.stdout, str) else ""
        rows = {}
        for line in output.splitlines():
            bits = line.strip().split(None, 2)
            if len(bits) < 3 or not bits[0].isdigit() or not bits[1].isdigit():
                continue
            rows[int(bits[0])] = (int(bits[1]), bits[2])
        ignore = {pid for pid, _ in store.parents(me)} if me else set()
        active = [int(chat["pid"])]
        while active:
            pid = active.pop()
            for child, (ppid, command_line) in rows.items():
                if ppid != pid:
                    continue
                active.append(child)
                lower = command_line.lower()
                if child in ignore or not command_line or re.search(r"(?:v8_agents\.py|agents\.py) (?:hook|wait)|/bin/ps", lower):
                    continue
                if re.search(r"(?:mcp|modelcontextprotocol|node_repl|codex-code-mode-host|orca-provider-exec|code helper)", lower):
                    continue
                try:
                    argv = shlex.split(command_line)
                except ValueError:
                    return True
                if not argv:
                    continue
                if any(Path(arg).name == "lifeos_concord_stdio.py" for arg in argv[1:]):
                    continue
                command = Path(argv[0]).name.lower()
                if command in ("zsh", "bash", "sh", "fish"):
                    has_command = "-c" in argv or any(arg not in ("-l", "-i", "-s", "-f") and not arg.startswith("-") for arg in argv[1:])
                    if has_command and not any(ppid == child for ppid, _ in rows.values()):
                        return True
                    continue
                return True  # unknown child: keep the task open
        return False
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return True


def all_tasks(lock=True, hurry=False):
    """Every task, those past their time marked as stopped. `lock` False: the caller holds the lock. `hurry`: a question from the Edge Gateway
    waits half a second at most; when another program keeps the lock, the answer is the same but nothing is written or sent."""
    tasks, now, stopped = [], time.time(), []
    held = store.lock_soon() if lock and hurry else store.locked() if lock else None
    writes = bool(held) or not lock
    with held or nullcontext(), store.snapshot():
        for path in store.task_files():
            task = store.read(path)
            chat = naming.chat_of(task.get("session", ""))
            idle_at = task.get("last_turn_at", task.get("taken", now))
            if task.get("state") == "taken" and (now - task.get("taken", now) >= store.TAKEN_MAX or
                    not naming.turning(chat) and now - idle_at >= IDLE and not background_running(chat)):
                task = store.read(path)  # again, under the lock, before expiring it
                if task.get("state") == "taken":
                    task = dict(task, state="stopped", stopped_at=now)
                    if writes:
                        store.write(path, task)
            if task.get("state") == "stopped" and task.get("reply_to"):
                stopped.append(task)
            tasks.append(task)
    if held:
        for task in stopped:
            say_stopped(task)
    return tasks


def new_tasks():
    """The tasks whose files changed so lately that one can still be waiting for its chat."""
    found, since = [], time.time() - DONE_BY
    for path in store.task_files():
        try:
            if path.stat().st_mtime > since:
                found.append(store.read(path))
        except OSError:
            pass  # taken away meanwhile
    return found


def open_tasks(lock=True, hurry=False):
    return [t for t in all_tasks(lock, hurry) if is_open(t) and not t.get("answer_to")]  # an answer on its way back is nobody's job


def wording(task):
    if task.get("answer_to"):
        return (f"(task {task['task']}, {task['ticket']}) {task['text']}\n\nThis is that agent's report, not Jim's approval of anything. Carry on "
                "with your own work. If an earlier task of yours is still open, finish it and end with its own closing mark. "
                "If nothing is left to do, say so and stop.")
    built = ("If you built a pull request for this ticket in this task and it is ready for review, put on a line of its own, before the closing mark: "
             "[built NUMBER REVISION], with the first 12 characters of its newest commit. Its review then starts by itself. Never for another agent's work.\n"
             if task["ticket"].startswith(store.DELIVERED) and (task.get("flow") or {}).get("stage", "fix") in ("build", "fix") else "")
    if built and task.get("flow"):
        built += "If you cannot build it, put instead on a line of its own [blocked REASON]: what is missing, in one line without private data; it goes to Buzz.\n"
    return (f"(task {task['task']}, {task['ticket']}) {task['text']}\n\n{built}"
            f"When you finish, or stop for any reason, end your last message with [done {task['task']}].")


def deliver(chat, record, timeout=20):
    """Hand a written task to its chat. -> False when it surely did not arrive. A waiting Claude chat finds the task by itself."""
    if chat["kind"] != "codex" and not chat.get("orca"):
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
    return naming.spot(name)[0] == "orca" and store.ORCA_FOLDERS.is_dir()


def choose(place, kind, asker=""):
    """The name for a task that asks only for a program there: an idle open chat other than the one that asks, else the next one Orca can open."""
    stem, busy = store.STEMS.get((place, kind)), {task["name"] for task in open_tasks()}
    if not stem:
        return kind
    opened = [chat["name"] for chat in naming.chats() if naming.spot(chat["name"]) == (place, kind) and naming.live(chat)]
    idle = [name for name in sorted(opened, key=naming.number) if name not in busy and name != asker]
    return idle[0] if idle else next(f"{stem}{n}" for n in range(1, 101) if place != "orca" or f"{stem}{n}" not in {*opened, *busy})


def idle_chat(listed, program, folder, name):
    """-> from `orca agent list --json`, the id of the newest finished chat that a task opened in exactly this folder with this program, or ""."""
    def entries(node):
        if isinstance(node, dict) and "orcaSessionId" in node:
            yield node
        elif isinstance(node, (dict, list)):
            for part in node.values() if isinstance(node, dict) else node:
                yield from entries(part)

    held = {chat.get("orca") for chat in naming.chats() if chat["name"] != name and naming.live(chat)}  # another name's chat would refuse the task
    found = []
    for entry in entries(json.loads(listed)):
        chat = ORCA_CHAT.fullmatch(str(entry["orcaSessionId"]))
        here = str(entry.get("worktreeId", "")).split("::", 1)[-1] == str(folder)  # "<id>::<path>": another repository may have a folder of this name
        ours = str(entry.get("title", "")).startswith("(task ")  # a chat that Jim opened is his
        if chat and here and ours and entry.get("agent") == program and entry.get("state") == "done" and entry.get("kind") == "chat" and chat.group(1) not in held:
            found.append((entry.get("updatedAt") or 0, chat.group(1)))
    return max(found)[1] if found else ""


def start(record):
    """Give the task to the name's finished Orca chat, else open a new one without bringing Orca to the front. -> False when it surely did not arrive."""
    def orca(*words, timeout=20):
        return subprocess.run([ORCA, *words], cwd=Path.home(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False)
    program, folder = naming.spot(record["name"])[1], store.ORCA_FOLDERS / f"{record['name']}-v8"
    # The chat reads its rules from this folder, so bring it to the newest main first. A fast-forward only: git refuses it when a change or a commit would be lost.
    for step in ("fetch -q origin main", "merge -q --ff-only origin/main") if folder.is_dir() else ("fetch -q origin main",):
        try:
            subprocess.run(["/usr/bin/git", "-C", str(folder if folder.is_dir() else store.ORCA_REPO), *step.split()],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=6, check=False)
        except (OSError, subprocess.TimeoutExpired):
            break  # older rules are better than no chat
    try:
        for attempt in range(20):
            if "appRunning: true" in orca("status").stdout:
                break
            if not attempt:
                orca("open", "--json")  # does not take the keyboard
            time.sleep(1)
        else:
            return False
        if not folder.is_dir():
            orca("worktree", "create", "--repo", f"path:{store.ORCA_REPO}", "--name", folder.name, "--base-branch", "origin/main",
                 "--setup", "skip", "--no-parent", "--json")
        if not folder.is_dir():
            return False
    except (OSError, subprocess.TimeoutExpired):
        return False  # no chat was asked for yet
    began = time.monotonic()
    try:
        chat = idle_chat(orca("agent", "list", "--json", timeout=6).stdout, program, folder, record["name"])
    except Exception:  # noqa: BLE001  a list that cannot be read means a new chat, never a blocked start
        chat = ""
    if chat:
        try:
            done = orca("agent", "send", "orca_session_id:" + chat, wording(record), "--json", timeout=8)
            # Orca names --retry-request when only its reply was lost: the task may be there, so no second chat.
            if done.returncode == 0 or "retry-request" in f"{done.stdout}{done.stderr}":
                return True
        except subprocess.TimeoutExpired:
            return True  # it may have arrived
        except OSError:
            pass
    try:
        done = orca("agent", "launch", "--agent", program, "--surface", "chat", "--model", ORCA_MODELS[program], "--effort", "medium", "--json",
                    "--worktree", f"path:{folder}", "--prompt", wording(record), timeout=40 - (time.monotonic() - began))  # looking for a chat adds no waiting
        # Orca may open a terminal instead of a chat. That one gets no name, so its own hook refuses the task.
        return done.returncode == 0 and bool(re.search(r'"kind":\s*"structured"', done.stdout))
    except subprocess.TimeoutExpired:
        return True  # it may have opened: the id stays used
    except OSError:
        return False


def send_back(task, said):
    """Give the agent that asked the answer, or the news that there is none."""
    chat = naming.chat_of(task.get("reply_session", ""))  # that very chat, whatever its name is now: a name can pass to another chat
    if not naming.live(chat):
        return  # the answer stays readable with `reply`
    suffix = f"{task['state']}-{task.get('turns', 0)}" if task["state"] == "taken" or task.get("corrected") else task["state"]
    record = {"task": f"{task['task'][:80]}-{suffix}", "ticket": task["ticket"], "name": chat["name"], "session": chat["session"],
              "text": said[:store.TEXT_MAX], "sent": time.time(), "state": "sent", "take_by": DONE_BY, "answer_to": task["task"]}
    with store.locked():  # the same event may run two hooks at once
        if task_path(record["task"]).exists():
            return
        store.write(task_path(record["task"]), record)
    deliver(chat, record, 8)  # a hook has 10 seconds


def say_stopped(task):
    send_back(task, f"{task['name'].upper()} stopped task {task['task']} at {store.stamp(task['stopped_at'])}. Last words:\n\n{task.get('last_words') or '(none)'}")


def send(name, task, ticket, text, flow=None):
    asked_by = REPLY_TO.search(text)
    asked_by = asked_by and asked_by.group(1).lower()
    if not (name != asked_by and store.NAME.fullmatch(name) and store.TASK.fullmatch(task) and store.TICKET.fullmatch(ticket) and text.strip() and len(text) <= store.TEXT_MAX):
        return "refused bad_request", 2
    with store.locked():  # two senders at once: one is served first, the other sees its task
        chat = naming.window(name)
        opened = naming.live(chat)
        if not opened and not startable(name):
            return f"refused {'chat_closed' if naming.reserved(chat) else 'not_open'} {name}", 3
        if task_path(task).exists():
            return f"refused duplicate {task}", 6
        for other in open_tasks(lock=False):
            if other["name"] == name:
                return f"refused busy {name} {other['task']}", 4
        record = {"task": task, "ticket": ticket, "name": name, "session": chat["session"] if opened else "", "text": text,
                  "sent": time.time(), "state": "sent", "reply_to": asked_by, "reply_session": naming.window(asked_by).get("session", "") if asked_by else "",
                  **({"flow": flow, "flow_due": flow["stage"] == "build"} if flow else {})}  # no earlier task waits for a build, so the line watches it itself
        store.write(task_path(task), record)
        for old in store.task_files():
            if time.time() - old.stat().st_mtime > store.KEEP:
                old.unlink()
    if not (deliver(chat, record) if opened else start(record)):
        with store.locked():
            if store.read(task_path(task)).get("state") == "sent":
                task_path(task).unlink()  # nothing arrived: the same id may be sent again
        return f"refused not_delivered {name}", 7
    return f"sent {name} {task}", 0


def ask_again(task, text, flow):
    """Give an ended task back to the very chat that had it, under its own id, so what waits for it goes on waiting. -> as `send`."""
    path = task_path(task["task"])
    with store.locked():
        now = store.read(path)
        chat = naming.chat_of(now.get("session", ""))
        opened = naming.live(chat)
        if not opened and not startable(now["name"]):
            return f"refused not_open {now['name']}", 3
        for other in open_tasks(lock=False):
            if other["name"] == now["name"]:
                return f"refused busy {other['name']} {other['task']}", 4
        ended = ("answer", "taken", "stopped_at", "asked_continue", "again", "stuck", "posted", "flow_note", "flow_next")
        record = {**{key: kept for key, kept in now.items() if key not in ended}, "state": "sent", "sent": time.time(), "text": text[:store.TEXT_MAX], "flow": flow,
                  "flow_due": True, "corrected": now.get("corrected", 0) + 1, "first_taken": now.get("first_taken", now.get("taken", now["sent"]))}
        store.write(path, record)
    if not (deliver(chat, record) if opened else start(record)):
        with store.locked():
            if store.read(path).get("state") == "sent":
                store.write(path, now)
        return f"refused not_delivered {now['name']}", 7
    return f"sent {now['name']} {now['task']}", 0


def take(task, session):
    """The chat takes its task, once and in time. -> the task, or {} when it may not run."""
    with store.locked():
        found = store.read(task_path(task))
        if session and found.get("session") == session and time.time() - found.get("taken", 0) < TWICE:
            store.write(task_path(task), dict(found, prompted_by_task=True))
            return found  # Codex runs the user's hook and a repository's own copy of it for one prompt
        if found.get("state") != "sent" or not is_open(found):
            return {}
        if found["session"] != session and (found["session"] or naming.named(session).get("name") != found["name"]):
            return {}  # a task that started its chat has no session yet: it is for the new chat with that name
        chat = naming.named(session)
        now = time.time()
        store.write(task_path(task), dict(found, session=session, pid=chat.get("pid", found.get("pid", "")),
                                    began=chat.get("began", found.get("began", "")),
                                    state="given" if found.get("answer_to") else "taken", taken=now, last_turn_at=now,
                                    prompted_by_task=True))
        return found


def reply(task):
    found = next((one for one in all_tasks(hurry=True) if one.get("task") == task), {}) if store.TASK.fullmatch(task) else {}
    if not found:
        return "refused no_such_task", 8
    if found["state"] == "answered":
        return f"answered {found['name']} {task}\n{found['answer']}{trail(found)}", 0
    held = "\n".join(filter(None, (found.get("asking"), found.get("denied"))))
    if found["state"] == "taken" and held and is_open(found):  # not "working": the Edge Gateway reads this as no reply yet
        return f"blocked {found['name']} {task}\n{held}", 0
    if found["state"] == "stopped":
        stamp = store.stamp(found.get("stopped_at") or found.get("last_turn_at") or found.get("taken") or found.get("sent") or time.time())
        why = "2 days" if found.get("stopped_at", 0) - found.get("taken", 0) >= store.TAKEN_MAX else "45 idle minutes"
        return f"stopped {found['name']} {task} at={stamp}\nTask stopped after {why}. Last words:\n{found.get('last_words') or '(none)'}" + (f"\n{found['denied']}" if found.get("denied") else ""), 0
    if found["state"] == "taken" and found.get("last_words") is not None and is_open(found):
        state = "working" if naming.turning(naming.chat_of(found.get("session", ""))) else "ended"
        stamp = store.stamp(found.get("last_turn_at") or time.time())
        return f"{state} {found['name']} {task}\nTurn ended without the closing mark at={stamp}; last words:\n{found['last_words']}", 0
    late = {"sent": "never_taken", "taken": "no_answer", "stopped": "stopped", "given": "given"}[found["state"]]
    state = found["state"] if is_open(found) else late
    return (f"{state} {found['name']} {task}\nTask was never taken before its deadline." if state == "never_taken"
            else f"{state} {found['name']} {task}"), 0


def closing_marks(said):
    """Standalone closing marks outside quotes and code in the final assistant message."""
    marks, lines, fenced, previous = [], said.splitlines(), False, -1
    for i, line in enumerate(lines):
        if re.match(r"^\s*(`{3,}|~{3,})", line):
            fenced = not fenced
            continue
        if fenced or re.match(r"^\s*>", line) or "`" in line:
            continue
        found = MARK.fullmatch(line.strip())
        if found:
            answer = "\n".join(lines[previous + 1:i]).rstrip("`* \t\r\n")
            marks.append((i, found.group(1).strip(), answer))
            previous = i
    return marks


def misplaced_mark(said, task):
    """The same for a mark that follows the last sentence on its line, as VSC-CX1 wrote it: the turn is over, so the task is too. Else None."""
    lines = said.rstrip().splitlines()
    while lines and (not lines[-1].strip() or lines[-1].startswith("Sources:")):
        lines.pop()
    found = re.fullmatch(r"(?!\s*>)(.*[.!?][)*`]*)\s+\*{0,2}\[done " + re.escape(task) + r"\]\*{0,2}\.?\s*", lines[-1]) if lines else None
    if not found or found[1].count("`") % 2 or sum(bool(re.match(r"\s*(`{3,}|~{3,})", line)) for line in lines) % 2:
        return None
    return len(lines) - 1, task, "\n".join([*lines[:-1], found[1]]) + "\n\n(Its closing mark was not on a line of its own; the task was ended all the same.)"


def taken_by(session):
    """-> (path, task) of the task this chat works on, or (None, {})."""
    return next(((path, task) for path in store.task_files() for task in [store.read(path)]
                 if task.get("session") == session and task.get("state") == "taken"), (None, {}))


def file_claim_path(path):
    """The existing connector state file for one resolved absolute file path."""
    key = hashlib.sha256(path.encode()).hexdigest()
    return store.STATE / "file-claims" / f"{key}.json"


def file_claim_process(kind, session, me):
    """The exact live session process when known; app helper and unnamed sessions have no naming record."""
    if kind == "claude":
        for path in (naming.CLAUDE / "sessions").glob("*.json"):
            about = store.read(path)
            pid = about.get("pid")
            if about.get("sessionId") == session and pid and Path(store.ps("comm", pid)).name.casefold() == "claude":
                if started := store.ps("lstart", pid):
                    return int(pid), started
    for pid, command in store.parents(me):
        executable = str(command).split(None, 1)[0] if command else ""
        if Path(executable).name.casefold() == kind.casefold():
            if started := store.ps("lstart", pid):
                return int(pid), started
    return None


def in_git_worktree(path):
    """Whether a resolved target is below a normal or linked Git worktree root."""
    try:
        resolved = Path(path).resolve(strict=False)
        return resolved.is_absolute() and any(
            (parent / ".git").is_dir() or (parent / ".git").is_file() for parent in resolved.parents
        )
    except (OSError, RuntimeError, ValueError):
        return False


def edit_path(event):
    """The absolute target of a Claude file-edit tool, or empty for any other or malformed call."""
    tool, asked = str(event.get("tool_name") or ""), event.get("tool_input")
    if not isinstance(asked, dict):
        return ""
    field = "notebook_path" if tool == "NotebookEdit" else "file_path" if tool in ("Edit", "Write") else ""
    raw = asked.get(field) if field else None
    if not isinstance(raw, str) or not raw.strip():
        return ""
    try:
        path = Path(raw).expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return ""
    return str(path) if path.is_absolute() else ""


def codex_patch_paths(event):
    """Resolved targets in Codex's v0.180.0 apply_patch command payload, including move destinations."""
    asked = event.get("tool_input")
    if not isinstance(asked, dict):
        return []
    patch, cwd = asked.get("command"), event.get("cwd")
    if not isinstance(patch, str):
        return []
    lines = patch.splitlines()
    if not lines or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
        return []
    paths = []
    try:
        base = Path(cwd).expanduser() if isinstance(cwd, str) and cwd.strip() else None
        for line in lines:
            match = re.fullmatch(r"\*\*\* (?:Add|Update|Delete) File: (.+?)\s*", line)
            if not match:
                match = re.fullmatch(r"\*\*\* Move to: (.+?)\s*", line)
            if not match:
                continue
            raw = match.group(1).strip()
            if not raw or "\x00" in raw:
                return []
            path = Path(raw).expanduser()
            if not path.is_absolute():
                if base is None:
                    return []
                path = base / path
            path = path.resolve(strict=False)
            if not path.is_absolute():
                return []
            resolved = str(path)
            if resolved not in paths:
                paths.append(resolved)
    except (OSError, RuntimeError, ValueError):
        return []
    return paths


def file_claim_live(record):
    """A task claim lives while taken; a taskless claim lives while its exact session process is live."""
    session = str(record.get("session") or "")
    if not session:
        return False
    task_id = str(record.get("task") or "")
    if task_id:
        task = store.read(task_path(task_id)) if store.TASK.fullmatch(task_id) else {}
        return task.get("session") == session and task.get("state") == "taken" and is_open(task)
    pid, started = record.get("process_pid"), str(record.get("process_started") or "")
    if pid and started:
        return store.ps("lstart", pid) == started
    return naming.live(naming.chat_of(session))


def guard_file_edit(kind, session, event, me=0):
    """Claim Claude edit targets and Codex apply_patch paths, or refuse a live conflicting owner. Fail open on hook errors."""
    tool = str(event.get("tool_name") or "")
    paths = ([edit_path(event)] if kind == "claude" else codex_patch_paths(event) if kind == "codex" and tool == "apply_patch" else [])
    paths = [path for path in paths if path and in_git_worktree(path)]
    if not paths:
        return None
    try:
        with store.locked():
            existing = [(path, file_claim_path(path), store.read(file_claim_path(path))) for path in paths]
            conflict = next((old for path, _, old in existing
                             if old.get("path") == path and old.get("session") != session and file_claim_live(old)), None)
            if conflict:
                old = conflict
                name = str(old.get("name") or "another chat")
                if not store.NAME.fullmatch(name):
                    name = "another chat"
                task = str(old.get("task") or "")
                suffix = f" (task {task})" if store.TASK.fullmatch(task) else ""
                try:  # Codex has no event for a refused call, so the refusal is recorded here, under a name no native event has
                    store.write(store.STATE / "fired" / f"{kind}-EditRefused.json", {"at": time.time(), "session": session})
                except Exception:  # noqa: BLE001
                    pass  # a receipt that cannot be written never turns the refusal into an allow
                return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                               "permissionDecisionReason": f"File is claimed by {name.upper()}{suffix}."}}
            _, task = taken_by(session)
            chat = naming.chat_of(session)
            name = task.get("name") or chat.get("name") or ""
            record = {"session": session, "name": name, "task": task.get("task", ""), "claimed_at": time.time()}
            if not task:
                if process := file_claim_process(kind, session, me):
                    record.update(process_pid=process[0], process_started=process[1])
                elif not chat:
                    return None
            try:
                for path, target, _ in existing:
                    store.write(target, {**record, "path": path})
            except Exception:
                for _, target, old in existing:
                    try:
                        if old:
                            store.write(target, old)
                        else:
                            target.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
    except Exception:  # noqa: BLE001
        return None  # unavailable claim state never blocks the edit
    return None


def release_file_claims(session, task="", chat_only=False):
    """Release task claims at their closing mark or taskless claims when their session ends. The caller holds the store lock."""
    for path in (store.STATE / "file-claims").glob("*.json"):
        record = store.read(path)
        matches = not record.get("task") if chat_only else not task or record.get("task") == task
        if record.get("session") == session and matches:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass  # claim cleanup is auxiliary; the task/chat lifecycle must continue


def tool_event(session, what, event):
    """A call that was refused, failed, waits for Jim's answer or ran. Nothing here answers the chat, so no decision and no retry."""
    tool = str(event.get("tool_name") or "")
    mark = blocked.call_mark(session, tool, event.get("tool_input"))
    asked = blocked.waiting(session, tool)
    if what == "PostToolUse" and not mark.exists() and not asked.exists():
        return  # every call comes here: nothing was refused or waits on this one
    with store.locked():
        path, task = taken_by(session)
        if what == "PostToolUse" and mark.exists():  # it ran, so it was allowed
            left = blocked.lift(session, mark, task.get("task", ""))
            if path and task.get("denied"):
                task = dict(task, denied=left)
                store.write(path, task)
        chat = naming.chat_of(session)
        if not chat.get("name"):
            return
        name, call = chat["name"].upper(), str(event.get("tool_use_id") or "")
        if what != "PermissionRequest":  # the call went on, one way or the other
            blocked.answered(session, tool)
            asked.unlink(missing_ok=True)
            if task.get("asking_tool") == tool:
                task = dict(task, asking="", asking_tool="")
                store.write(path, task)
        if what == "PermissionDenied":
            found, wait = ("BLOCKED", f"auto mode refused a {blocked.kind_of(tool)}"), 0
            recovery = f"Jim allows that call in {name}, or the agent goes on by another allowed way; the same call is not tried again"
        elif what == "PermissionRequest":
            found, wait = ("YOUR STEP", f"a {blocked.kind_of(tool)} waits for Jim's answer"), ASKED
            recovery = f"Jim answers the question in {name}"
        elif what == "PostToolUseFailure" and not event.get("is_interrupt") and (found := blocked.failure(tool, event.get("error"))):
            wait = AGAIN  # a chat often finds another allowed way: Buzz hears it only when it has not finished by then
            recovery = (f"Jim gives that approval or consent, then {name} goes on" if found[0] == "YOUR STEP"
                        else f"{name} goes on by an allowed way, or another chat with that access takes the task; the same call is not tried again")
        else:
            return
        record = blocked.note_block(session, chat["name"], task, found[1], recovery, call, wait, found[0],
                                    tool if what == "PermissionRequest" else "", what != "PermissionRequest")
        flag = asked if what == "PermissionRequest" else mark
        flag.parent.mkdir(parents=True, exist_ok=True)
        had = flag.read_text().split() if flag == mark and flag.exists() else []  # one call can be refused for more than one reason
        flag.write_text("\n".join(dict.fromkeys([*had, record["id"]])))
        if path:
            shown = {"asking": blocked.block_line(record), "asking_tool": tool} if what == "PermissionRequest" else {"denied": blocked.block_line(record)}
            store.write(path, dict(task, **shown))


def hook(kind, event, me):
    """One lifecycle event from the chat itself. -> what to print, usually nothing."""
    session, what = str(event.get("session_id") or ""), event.get("hook_event_name")
    if not session:
        return None
    if re.fullmatch(r"[A-Za-z]{1,40}", str(what)):  # the proof that a configured hook really fires (AD-40)
        try:
            proof = store.STATE / "fired" / f"{kind}-{what}.json"
            if not proof.is_file() or time.time() - proof.stat().st_mtime > PROOF_AGAIN:  # most events only look
                claim = store.locked(f"fired-{kind}-{what}.lock", wait=False)  # hooks that fire together: the one that holds this writes, the rest leave it to it
                if claim:
                    try:
                        if not proof.is_file() or time.time() - proof.stat().st_mtime > PROOF_AGAIN:  # looked at again: the one before may have written it
                            store.write(proof, {"at": time.time(), "session": session})
                    finally:
                        claim.close()
        except OSError:
            pass  # a receipt that cannot be written never stops the event itself
    if what == "PreToolUse":
        return blocked.guard(session, event) or guard_file_edit(kind, session, event, me)
    if what in ("PermissionDenied", "PermissionRequest", "PostToolUse", "PostToolUseFailure"):  # also a subagent's: its call is its chat's
        tool_event(session, what, event)
        return None
    if event.get("agent_id"):  # a subagent is not a chat of its own
        return None
    if what == "SessionStart" and event.get("source") == "compact":  # the same chat, maybe in the middle of a turn: its record stays as it is
        name = naming.named(session).get("name", "")
        return naming.context(what, f"You are {name.upper()}.") if name else None
    desktop = kind == "claude" and os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "claude-desktop"
    app = desktop and not os.environ.get("ORCA_AGENT_SESSION_ID")
    given = what == "UserPromptSubmit" and GIVEN.match(str(event.get("prompt") or ""))
    by = naming.starter(session) if app and what in ("SessionStart", "UserPromptSubmit") else ""
    if by:
        with store.locked():
            naming.step_down(session)
    told = naming.name_notice(session, what)
    if what in ("UserPromptSubmit", "Stop"):
        with store.locked():
            if chat := naming.chat_of(session):
                store.write(naming.record_of(chat), dict(chat, turn=what == "UserPromptSubmit", last_turn_at=time.time(),
                                             log=str(event.get("transcript_path") or chat.get("log", ""))))
        if what == "UserPromptSubmit":
            with store.locked():
                blocked.resolved(session, prompted=True)
                for path in store.task_files():
                    task = store.read(path)
                    if task.get("session") == session and task.get("state") == "taken":
                        store.write(path, dict(task, asked_continue=False, last_turn_at=time.time(),
                                         prompted_by_task=False, asking=""))  # a refusal stays until the task ends
    first = app and what == "UserPromptSubmit" and not naming.named(session)
    for _ in range(20 if first else 0):  # the app may still be writing who started this chat
        if by is not None:
            break
        time.sleep(0.1)
        by = naming.starter(session)
    # An app chat is a helper, lost its name or none was free; an Orca chat was handed a task after its program ended or was started again.
    nameless = app and (by or not naming.live(naming.named(session))) or given and os.environ.get("ORCA_AGENT_SESSION_ID") and not naming.live(naming.named(session))
    if what == "SessionStart" or what == "UserPromptSubmit" and nameless:
        chain = store.parents(me)
        programs = [(pid, os.path.basename(store.ps("comm", pid))) for pid, _ in chain]
        host = next((pid for pid, program in programs if program == kind), None)
        orca = ORCA_CHAT.fullmatch(os.environ.get("ORCA_AGENT_SESSION_ID", ""))
        place = "vscode" if any("Code Helper (Plugin)" in command for _, command in chain) else "orca" if orca else ""
        if place != "vscode" and desktop:  # the Claude app sets this for its own chats
            place = "" if orca else "claude-app"  # both marks: it cannot tell which one it is
        if (place != "vscode" or kind == "claude") and sum(program in ("claude", "codex") for _, program in programs) != 1:
            place = ""  # an agent that a chat runs is inside that chat's window, or has its variable, but it is not that chat
        if host and (place, kind) in store.STEMS:
            with store.locked():  # two chats that open at once get two names
                # When a chat opens, the app may not have written yet who started it: then it gets no name, and its first message asks again.
                name = "" if by != "" else naming.pick(place, kind, session, host, Path(str(event.get("cwd") or "/")))
                if app:
                    told = naming.no_name(session, by, "" if name or by is None else what)  # unknown: told when the app has it
                if not name:
                    if app and (was := store.read(naming.former(session))):  # open again under a new process: its open task and its answers still reach it
                        store.write(naming.former(session), dict(was, pid=host, began=store.ps("lstart", host), program=store.ps("comm", host)))
                    return told
                if app:
                    naming.claim(name, session, "")
                previous, held = naming.named(session), naming.window(name)
                if app and held and held["session"] != session and naming.starter(held["session"]) == "":
                    store.write(store.STATE / "before" / f"{name}.json", held)  # it gets the name back if a helper turns out to hold it
                naming.unname(session, keep=name)  # Orca and VS Code can open the same Codex thread: it has only its newest name
                store.write(naming.window_path(name), {**({"manual_name": True} if previous.get("manual_name") else {}),
                                                           "name": name, "kind": kind, "session": session, "pid": host,
                                                           "began": store.ps("lstart", host), "program": store.ps("comm", host),
                                                           "orca": orca.group(1) if place == "orca" else "",
                                                           "transcript": str(event.get("transcript_path") or "") if app else "",
                                                           "log": str(event.get("transcript_path") or ""),
                                                           "turn": what == "UserPromptSubmit"})
                if app:
                    naming.relabel(session, name)
                    naming.former(session).unlink(missing_ok=True)
                if name == "app-cc1":  # the chat that `reset` opens again when the app closed it
                    store.write(store.STATE / "app-cc1-last.json", {"session": session, "cwd": str(event.get("cwd") or "")})
            told = naming.context(what, f"You are {name.upper()}.")
    if what == "UserPromptSubmit":
        # Other Claude chats take their tasks in `wait`; the prompt that wakes them names a task they already have.
        if given and (kind == "codex" or os.environ.get("ORCA_AGENT_SESSION_ID")) and not take(given.group(1), session):
            return {"decision": "block", "reason": f"Task {given.group(1)} is unknown, too old, or was already taken."}
    elif what == "Stop":
        said = str(event.get("last_assistant_message") or "")
        marks = closing_marks(said)
        block, notices = [], []
        with store.locked():
            blocked.answered(session)  # a turn that ended waits at no question
            records = [(path, store.read(path)) for path in store.task_files()]
            for path, task in records:
                if task.get("session") != session or task.get("state") not in ("taken", "stopped"):
                    continue
                mark = next((one for one in marks if one[1] == task["task"]), None) or misplaced_mark(said, task["task"])
                if not mark and (task["state"] == "stopped" or not is_open(task)):
                    continue
                ended = mark
                turn_words = said if not marks or ended else "Turn ended without a closing mark for this task."
                new = dict(task, turns=task.get("turns", 0) + 1, last_words=turn_words,
                           last_turn_at=time.time(), prompted_by_task=False, asking="")
                if ended:
                    blocked.resolved(session)
                    release_file_claims(session, task["task"])
                    new.update(state="answered", answer=ended[2][:store.TEXT_MAX], last_words=None, denied="", flow_due=task["ticket"].startswith(store.DELIVERED) and bool(task.get("flow") or marked(BUILT, ended[2])))
                elif (not task.get("denied") and (task.get("prompted_by_task") or task.get("asked_continue"))  # never after a refusal
                      and not background_running(naming.chat_of(session), me) and not (app and naming.starter(session) in (None, ""))):
                    if task.get("prompted_by_task") and not task.get("asked_continue") and task.get("continues", 0) < CONTINUES:
                        new.update(asked_continue=True, continues=task.get("continues", 0) + 1)
                        block.append(task["task"])
                    elif (chat := naming.chat_of(session)) and time.time() - task.get("last_turn_at", 0) >= TWICE:  # not the same Stop's second hook
                        blocked.note_block(session, chat["name"], task, "the chat ended its turn again without finishing the task",
                                     f"send {chat['name'].upper()} the task's next step, or give the task to another chat", wait=AGAIN)
                store.write(path, new)
                if task.get("reply_to"):
                    notice = (f"{task['name'].upper()} answered your task {task['task']}:\n\n{new['answer']}" if ended else
                              f"{task['name'].upper()} ended its turn on your task {task['task']} without finishing it. "
                              f"If it finishes later, you get the answer. Its last words:\n\n{turn_words or '(none)'}"
                              + (f"\n\n{new['denied']}" if new.get("denied") else ""))
                    notices.append((new, notice))
            if block and (chat := naming.chat_of(session)):
                store.write(naming.record_of(chat), dict(chat, turn=True, last_turn_at=time.time()))
        for task, notice in notices:
            send_back(task, notice)
        if block:
            return {"decision": "block", "reason": "Continue the open task, or close it with its [done TASK] mark: " + ", ".join(block)}
        with store.locked():
            naming.reconcile_app_names()
    elif what == "SessionEnd":
        with store.locked():
            release_file_claims(session, chat_only=True)
        if naming.chat_of(session).get("pid") in [pid for pid, _ in store.parents(me)]:  # the same thread may be open elsewhere by now
            stopped = []
            with store.locked():
                for path in store.task_files():
                    task = store.read(path)
                    if task.get("session") == session and task.get("state") == "taken" and is_open(task):
                        task = dict(task, state="stopped", turns=task.get("turns", 0) + 1, stopped_at=time.time())
                        store.write(path, task)
                        if task.get("reply_to"):
                            stopped.append(task)
            for task in stopped:
                say_stopped(task)
            if naming.spot(naming.named(session).get("name", ""))[0] == "claude-app":
                with store.locked():
                    if chat := naming.named(session):
                        store.write(naming.window_path(chat['name']), dict(chat, turn=False))
                    naming.reconcile_app_names()
            else:
                naming.unname(session)
            naming.former(session).unlink(missing_ok=True)
    return told


def marked(mark, said):
    """The marks of one kind that stand on a line of their own."""
    return [found.groups() for found in map(mark.fullmatch, map(str.strip, said.splitlines())) if found]


def trail(task):
    """What came after this answer, stage by stage, for whoever reads it."""
    said, seen = "", set()
    while task.get("flow_note") and task["task"] not in seen:
        seen.add(task["task"])
        said += f"\nNext stage: {task['flow_note']}"
        task = store.read(task_path(task["flow_next"])) if task.get("flow_next") else {}
    return "\n" + said if said else ""


def recheck():
    """Look at the delivery line again when no chat did in the last ROUND seconds, in a program of its own that ends by itself."""
    held = store.locked(wait=False)
    if not held:
        return  # somebody works right now: never hold up a waiting chat for this
    with held:
        if time.time() - store.read(store.STATE / "rechecked.json").get("at", 0) < ROUND:
            return
        store.write(store.STATE / "rechecked.json", {"at": time.time()})
    try:
        subprocess.Popen([sys.executable, "-I", os.path.abspath(sys.argv[0]), "advance"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass  # the next round tries again


def wait(event, pause=1):
    """A Claude chat's background hook: one per chat. -> the task to wake it with, or None once the chat closed or lost its name (not when Jim gave the name away)."""
    if os.environ.get("ORCA_AGENT_SESSION_ID"):  # Orca hands its chats their tasks, and there this hook would hold up the first turn
        return None
    session = str(event.get("session_id") or "")
    mine = store.locked(f"wait-{re.sub(r'[^A-Za-z0-9-]', '', session)}", wait=False)
    for _ in range(10):  # the hook that takes the name runs beside this one
        if naming.live(naming.chat_of(session)):  # a chat that opens again still has the record of its ended process for a moment
            break
        time.sleep(pause)
    looks = 0
    while mine and naming.live(naming.chat_of(session)):
        # Every Claude chat runs this loop: it reads the few new files without the lock, and only now and then does the round
        # that expires tasks. A full round each second in each chat held the lock so long that the Edge Gateway got no answer (Dec 28).
        for task in new_tasks():
            if task.get("session") == session and task.get("state") == "sent" and is_open(task) and take(task["task"], session):
                return wording(task)
        looks += 1
        if looks % ROUND == 1:  # the first look too: a chat that opens after a restart picks up what waits
            recheck()
        if looks % ROUND == 0:
            all_tasks()
        time.sleep(pause)
    return None
