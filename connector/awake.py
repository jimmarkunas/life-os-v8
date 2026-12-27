"""Bounded sleep prevention while the Mac connector has active dispatched tasks."""

import fcntl
import json
import os
import signal
import subprocess
import time
from pathlib import Path

STATE = Path.home() / ".lifeos" / "v8"
MAX_SECONDS = 4 * 60 * 60
STOP_TIMEOUT = 5


def command(pid):
    try:
        done = subprocess.run(["/bin/ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True,
                              timeout=2, check=False)
        return done.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _read():
    try:
        found = json.loads((STATE / "awake.json").read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(record):
    temporary = STATE / f".awake.{os.getpid()}"
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
        json.dump(record, out)
    os.replace(temporary, STATE / "awake.json")


def _stop(pid):
    if not isinstance(pid, int) or pid < 2 or command(pid) != "/usr/bin/caffeinate":
        return True
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    deadline = time.monotonic() + STOP_TIMEOUT
    while time.monotonic() < deadline:
        if command(pid) != "/usr/bin/caffeinate":
            return True
        time.sleep(0.05)
    return command(pid) != "/usr/bin/caffeinate"


def sync(tasks, now=None):
    now = time.time() if now is None else now
    active = sorted({task.get("pid") for task in tasks if task.get("state") in ("taken", "given")
                     and isinstance(task.get("pid"), int) and task["pid"] > 1})
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(STATE / "awake.lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = _read()
        pid, target = previous.get("pid"), previous.get("target")
        if not active:
            if not _stop(pid):
                return pid
            (STATE / "awake.json").unlink(missing_ok=True)
            return None
        if previous.get("expired"):
            return None
        started = previous.get("started", now)
        if not isinstance(started, (int, float)) or now - started >= MAX_SECONDS:
            if not _stop(pid):
                return pid
            _write({"expired": True, "started": started if isinstance(started, (int, float)) else now})
            return None
        if isinstance(pid, int) and target in active and command(pid) == "/usr/bin/caffeinate":
            return pid
        if not _stop(pid):
            return pid
        target = active[0]
        try:
            holder = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-s", "-t", str(MAX_SECONDS), "-w", str(target)],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      start_new_session=True)
        except OSError:
            return None
        _write({"pid": holder.pid, "target": target, "started": now})
        return holder.pid
