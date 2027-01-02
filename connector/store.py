"""What every part of the connector stands on: its state files and their lock, the process table, and one program run with a time limit."""

import fcntl
import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

STATE = Path.home() / ".lifeos" / "v8"
STEMS = {("vscode", "claude"): "vsc-cc", ("vscode", "codex"): "vsc-cx", ("orca", "claude"): "orca-cc", ("orca", "codex"): "orca-cx",
         ("claude-app", "claude"): "app-cc"}
NAME = re.compile("(?:" + "|".join(STEMS.values()) + ")[1-9][0-9]?")
ORCA_FOLDERS = Path.home() / "orca" / "workspaces" / "life-os-v8"  # each chat's own worktree is <name>-v8
ORCA_REPO = Path.home() / "Developer" / "LIFEOS" / "life-os-v8"
TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}")  # a file name: no slash, no leading dot
TICKET = re.compile(r"[A-Z][A-Z0-9]{1,9}-[0-9]{1,6}")
TEXT_MAX = 100_000  # only so that a text still fits on a command line
KEEP = 7 * 86400  # seconds a finished task stays readable
TAKEN_MAX = 2 * 86400  # no taken task holds its chat longer than this
DELIVERED = "LOS8-"  # tickets whose answered tasks go on by themselves; their pull requests are in ORCA_REPO's repository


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


_seen = None


@contextmanager
def snapshot():
    """While one question is answered, each file and process is looked up once: the Edge Gateway waits under five seconds for an answer."""
    global _seen
    before, _seen = _seen, {} if _seen is None else _seen
    try:
        yield
    finally:
        _seen = before


def once(key, look):
    if _seen is None:
        return look()
    if key not in _seen:
        _seen[key] = look()
    return _seen[key]


def ps(field, pid):
    return once(("ps", field, str(pid)), lambda: _ps(field, pid))


def _ps(field, pid):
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


def task_files():
    return sorted((STATE / "tasks").glob("*.json"))


def stamp(at):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def switched_off():
    """Jim's off switch for tasks."""
    return (Path.home() / ".lifeos" / "agent-start" / "DISABLED").exists()


def lock_soon(seconds=0.5):
    """The lock when it comes free within half a second, else None."""
    until = time.monotonic() + seconds
    while not (held := locked(wait=False)) and time.monotonic() < until:
        time.sleep(0.05)
    return held


def ran(command, by, **more):
    """What a program printed, or None when it failed or took longer than `by` seconds."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=by, check=False,
                              env={**os.environ, "PATH": os.environ.get("PATH", "") + ":/opt/homebrew/bin:/usr/local/bin"},
                              **({} if "input" in more else {"stdin": subprocess.DEVNULL}), **more)
        return done.stdout if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def parsed(text):
    try:
        return json.loads(text or "")
    except ValueError:
        return None
