"""Keeps the Mac awake while a chat works on a task, and no longer."""

import fcntl
import json
import os
import signal
import subprocess
import time

from connector import store

AWAKE_MAX = 4 * 60 * 60
AWAKE_STOP = 5


def _awake_command(pid):
    try:
        done = subprocess.run(["/bin/ps", "-o", "comm=", "-p", str(pid)], capture_output=True,
                              text=True, timeout=2, check=False)
        return done.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None  # unknown is not the same as gone: never risk a second holder


def _awake_stop(pid):
    if not isinstance(pid, int) or pid < 2:
        return True
    found = _awake_command(pid)
    if found is None:
        return False
    if found != "/usr/bin/caffeinate":
        return True
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    deadline = time.monotonic() + AWAKE_STOP
    while time.monotonic() < deadline:
        found = _awake_command(pid)
        if found is None:
            return False
        if found != "/usr/bin/caffeinate":
            return True
        time.sleep(0.05)
    return False


def _awake_sync(tasks, now=None):
    now = time.time() if now is None else now
    deadlines = {}
    for task in tasks:
        if task.get("state") not in ("taken", "given"):
            continue
        started = task.get("taken", task.get("sent", now))
        if not isinstance(started, (int, float)):
            started = now
        task_id = task.get("task") or str(task.get("pid", "unknown"))
        deadlines[str(task_id)] = started + AWAKE_MAX
    expires = max((deadline for deadline in deadlines.values() if deadline > now), default=0)
    try:
        store.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(store.STATE / "awake.lock", "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                record = json.loads((store.STATE / "awake.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                record = {}
            pid, previous_expiry = record.get("pid"), record.get("expires", 0)
            if not expires:
                if _awake_stop(pid):
                    (store.STATE / "awake.json").unlink(missing_ok=True)
                    return None
                return pid
            if isinstance(pid, int):
                found = _awake_command(pid)
                if found is None:
                    return pid
                if found == "/usr/bin/caffeinate":
                    if isinstance(previous_expiry, (int, float)) and previous_expiry == expires:
                        return pid
                    if not _awake_stop(pid):
                        return pid
            duration = int(expires - now)
            if duration < 1:
                return None
            holder = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-s", "-t", str(duration)],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, start_new_session=True)
            temporary = store.STATE / f".awake.{os.getpid()}"
            with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
                json.dump({"pid": holder.pid, "expires": expires, "tasks": deadlines}, out)
            os.replace(temporary, store.STATE / "awake.json")
            return holder.pid
    except Exception:
        return None
