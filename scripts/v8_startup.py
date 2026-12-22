#!/usr/bin/env python3
"""V8 agent identity and resumable checkpoint (standard library only, no network, no credentials).

  v8_startup.py identity     print the agent name and surface from the live window registry (exit 3 when unknown)
  v8_startup.py checkpoint-last FILE...   newest valid checkpoint found in text the agent read from Notion or Jira
  v8_startup.py checkpoint --case C --kind K --title T --wording W --rationale R
                           --conditions X --evidence E --next N [--id ID]   prepare one checkpoint entry
"""

import argparse
import ctypes
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".v8"
KINDS = ("decision", "completed", "scope", "blocker", "handoff")
CHECKPOINT_FIELDS = ("wording", "rationale", "conditions", "evidence", "next")
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime(TIME_FORMAT)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


# ---- identity: the live window registry, never a tracked file -------------------------------------------

def macos_process_info(pid, sysctl_call=None):
    """Read and validate one 648-byte kern.proc.pid kinfo_proc record."""
    if sysctl_call is None:
        try:
            sysctl_call = ctypes.CDLL(None, use_errno=True).sysctl
        except (AttributeError, OSError):
            return None
    try:
        sysctl_call.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                                ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
        sysctl_call.restype = ctypes.c_int
    except (AttributeError, TypeError):
        pass
    record = ctypes.create_string_buffer(648)
    size = ctypes.c_size_t(648)
    mib = (ctypes.c_int * 4)(1, 14, 1, int(pid))
    try:
        result = sysctl_call(mib, 4, record, ctypes.byref(size), None, 0)
    except (OSError, TypeError, ValueError):
        return None
    if result != 0 or size.value != 648:
        return None
    actual_pid = struct.unpack_from("=i", record.raw, 40)[0]
    if actual_pid != int(pid):
        return None
    start_seconds = struct.unpack_from("=q", record.raw, 0)[0]
    parent_pid = struct.unpack_from("=i", record.raw, 560)[0]
    start = datetime.datetime.fromtimestamp(start_seconds).strftime("%a %b %e %H:%M:%S %Y")
    return {"pid": actual_pid, "start": " ".join(start.split()), "parent": parent_pid}


def linux_process_info(pid):
    """Read parent and start time from Linux procfs."""
    try:
        fields = Path(f"/proc/{int(pid)}/stat").read_text(encoding="ascii").rsplit(")", 1)[1].split()
        parent_pid = int(fields[1])
        start_ticks = int(fields[19])
        boot_seconds = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                            if line.startswith("btime "))
        start_seconds = boot_seconds + start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration, ZeroDivisionError):
        return None
    start = datetime.datetime.fromtimestamp(start_seconds).strftime("%a %b %e %H:%M:%S %Y")
    return {"pid": int(pid), "start": " ".join(start.split()), "parent": parent_pid}


def process_info(pid):
    if sys.platform == "darwin":
        return macos_process_info(pid)
    if sys.platform.startswith("linux"):
        return linux_process_info(pid)
    return None


def proc_parent(pid):
    """Parent process id from the native process table."""
    info = process_info(pid)
    return info["parent"] if info else 0


def ancestors(pid=None, limit=40):
    """Process ids from this process to its ancestors through sysctl or procfs."""
    current = pid or os.getpid()
    chain = []
    while current > 1 and len(chain) < limit:
        chain.append(current)
        current = proc_parent(current)
    return chain


def registry_dir():
    return Path.home() / ".lifeos" / "agent-start" / "registered"


def thread_registry_dir():
    return Path.home() / ".lifeos" / "agent-start" / "vscode-codex"


def process_started(pid):
    """Return the normalized process start time used by the helper registry, or empty when it cannot be read."""
    info = process_info(pid)
    return info["start"] if info else ""


def valid_name(name):
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}", str(name or "")))


def resolve_thread_identity(thread_id, thread_registry):
    """Resolve only the Codex helper record named for this exact live thread id."""
    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", str(thread_id or "")):
        return "", ""
    path = thread_registry / (thread_id + ".json")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", ""
    if not isinstance(record, dict) or record.get("thread") != thread_id:
        return "", ""
    name = record.get("agent", "")
    if not valid_name(name) or not isinstance(record.get("started"), (int, float)):
        return "", ""
    return name, "vscode"


def resolve_identity(chain, registry, thread_id="", thread_registry=None, start_reader=None):
    """Resolve the exact Codex thread first, then the closest live process registry entry."""
    thread_name, thread_surface = resolve_thread_identity(thread_id, thread_registry or thread_registry_dir())
    if thread_name:
        return thread_name, thread_surface
    start_reader = start_reader or process_started
    for pid in chain:
        entry = registry / str(pid)
        try:
            if not entry.is_file():
                continue
            lines = entry.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        name = lines[0].strip() if lines else ""
        began = " ".join(lines[1].split()) if len(lines) > 1 else ""
        surface = lines[2].strip() if len(lines) > 2 else ""
        current = " ".join(str(start_reader(pid) or "").split())
        if valid_name(name) and began and current and began == current and surface in ("orca", "vscode", "claude-app", "other"):
            return name, surface
    return "", ""


def cmd_identity(args):
    thread = os.environ.get("CODEX_THREAD_ID", "")
    for wait in range(21 if thread else 1):  # the Mac names a new Codex chat within 30 seconds
        time.sleep(2 if wait else 0)
        name, surface = resolve_identity(ancestors(), registry_dir(), thread, thread_registry_dir())
        if name:
            break
    print(f"agent={name or 'UNKNOWN'} surface={surface or 'UNKNOWN'}")
    return 0 if name else 3


# ---- checkpoint ------------------------------------------------------------------------------------------

def checkpoint_digest(entry):
    body = {field: entry.get(field) for field in ("case", "kind", "title") + CHECKPOINT_FIELDS}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


def checkpoint_id(case, kind, title):
    key = "|".join(part.strip().lower() for part in (case, kind, title))
    return "ckpt-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def prepare_checkpoint(args, store=None):
    """Create, update or leave one entry. The same id never makes a second entry. -> (status, entry)."""
    store = store or STATE / "checkpoints"
    ident = args.id or checkpoint_id(args.case, args.kind, args.title)
    body = {"case": args.case, "kind": args.kind, "title": args.title}
    body.update({field: getattr(args, field) for field in CHECKPOINT_FIELDS})
    digest = checkpoint_digest(body)
    path = store / f"{ident}.json"
    if path.is_file():
        entry = json.loads(path.read_text(encoding="utf-8"))
        if entry["sha256"] == digest:
            return "unchanged", entry
        entry.update(body, sha256=digest, revision=entry["revision"] + 1, updated=now())
        write_json(path, entry)
        return "updated", entry
    entry = dict(body, id=ident, sha256=digest, revision=1, created=now(), updated=now())
    write_json(path, entry)
    return "created", entry


def render_entry(entry):
    """The block the agent writes into the existing Notion V8 page or Jira. The marker line is how a retry finds and replaces it."""
    payload = dict(entry, schema="v8.checkpoint.1")
    lines = [f"<!-- checkpoint:{entry['id']} -->",
             "<!-- checkpoint-data:" + json.dumps(payload, sort_keys=True, separators=(",", ":")) + " -->",
             f"Checkpoint {entry['id']} (revision {entry['revision']}) - {entry['kind']} - {entry['case']} - {entry['title']}"]
    for field in CHECKPOINT_FIELDS:
        lines.append(f"{field.capitalize()}: {entry[field]}")
    return "\n".join(lines)


class CheckpointAmbiguousError(ValueError):
    """Two copies of one checkpoint id disagree at the same revision."""


def find_checkpoints(texts):
    """Valid checkpoint markers in the given text: highest revision per id; ambiguous copies raise."""
    copies = {}
    for content in texts:
        for line in content.splitlines():
            line = line.strip()
            if len(line) > 32768 or not (line.startswith("<!-- checkpoint-data:") and line.endswith(" -->")):
                continue
            try:
                entry = json.loads(line[len("<!-- checkpoint-data:"):-len(" -->")])
            except ValueError:
                continue
            if not isinstance(entry, dict) or entry.get("schema") != "v8.checkpoint.1":
                continue
            if any(not isinstance(entry.get(field), str) for field in ("case", "title") + CHECKPOINT_FIELDS):
                continue
            revision = entry.get("revision")
            if entry.get("kind") not in KINDS or not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
                continue
            if entry.get("id") != checkpoint_id(entry["case"], entry["kind"], entry["title"]):
                continue
            if not isinstance(entry.get("updated"), str) or not isinstance(entry.get("sha256"), str):
                continue
            try:
                stamp = datetime.datetime.fromisoformat(entry["updated"].replace("Z", "+00:00"))
                stamp_value = stamp.timestamp()
            except (ValueError, OverflowError, OSError):
                continue
            if stamp.tzinfo is None or entry["sha256"] != checkpoint_digest(entry):
                continue
            copies.setdefault(entry["id"], []).append((stamp_value, entry))
    chosen = []
    for items in copies.values():
        top = max(item[1]["revision"] for item in items)
        best = [item for item in items if item[1]["revision"] == top]
        if len({json.dumps(item[1], sort_keys=True) for item in best}) != 1:
            raise CheckpointAmbiguousError("ambiguous checkpoint: conflicting copies at one revision")
        chosen.append(best[0])
    return [entry for _, entry in sorted(chosen, key=lambda item: (item[0], item[1]["id"]))]


def cmd_checkpoint_last(args):
    try:
        found = find_checkpoints(Path(name).read_text(encoding="utf-8", errors="replace") for name in args.files)
    except CheckpointAmbiguousError as error:
        print(str(error), file=sys.stderr)
        return 3
    if not found:
        print("checkpoint none")
        return 0
    last = found[-1]
    print(f"checkpoint {last['id']} revision={last['revision']} case={last['case']} kind={last['kind']} updated={last['updated']}")
    print(f"Next: {last['next']}")
    return 0


def cmd_checkpoint(args):
    status, entry = prepare_checkpoint(args)
    print(f"checkpoint {entry['id']} {status} revision={entry['revision']} sha256={entry['sha256'][:12]}")
    print(render_entry(entry))
    return 0


def parser():
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = top.add_subparsers(dest="command", required=True)
    ident = sub.add_parser("identity")
    ident.set_defaults(run=cmd_identity)
    last = sub.add_parser("checkpoint-last")
    last.add_argument("files", nargs="+")
    last.set_defaults(run=cmd_checkpoint_last)
    check = sub.add_parser("checkpoint")
    check.add_argument("--case", required=True)
    check.add_argument("--kind", required=True, choices=KINDS)
    check.add_argument("--title", required=True)
    for field in CHECKPOINT_FIELDS:
        check.add_argument(f"--{field}", required=True)
    check.add_argument("--id")
    check.set_defaults(run=cmd_checkpoint)
    return top


def main(argv=None):
    args = parser().parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
