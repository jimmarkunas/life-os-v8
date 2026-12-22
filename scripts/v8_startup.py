#!/usr/bin/env python3
"""V8 startup receipt and resumable checkpoint (standard library only, no network, no credentials).

The agent reads Notion, Jira and buzz_capabilities with its own connectors and saves what it read under
.v8/reads/ (see docs/startup-receipt.md). This command only records, hashes and validates that material,
resolves the agent identity from the live window registry, and writes one receipt to .v8/receipts/latest.json.

  v8_startup.py startup [--reads DIR]      write the receipt and print a short summary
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
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".v8"
SCHEMA = "v8.startup.receipt.2"
REQUIRED_SOURCES = ("v8_spec", "role_page", "agent_bootstrap", "memory_md", "jira_package")
REQUIRED_FACTS = ("milestone", "owners", "blockers", "capabilities")
AUTHORITY = {
    "identity": "verified_runtime_record",
    "role": "role_page",
    "policy": "v8_spec",
    "memory": "context_only",
    "local_instruction_files": "non_authoritative",
}
GATE_ACTIONS = ("merge", "deploy", "credential-use", "scope-change", "access-change", "unrelated")
KINDS = ("decision", "completed", "scope", "blocker", "handoff")
CHECKPOINT_FIELDS = ("wording", "rationale", "conditions", "evidence", "next")
# The gate cannot fetch live canon, so a receipt and the saved reads behind it expire.
MAX_AGE_SECONDS = 3600
MAX_SOURCE_AGE_SECONDS = 300
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime(TIME_FORMAT)


def fresh(stamp):
    """True when a UTC stamp is at most MAX_AGE_SECONDS old and not from the future (one minute of skew)."""
    try:
        then = datetime.datetime.strptime(str(stamp), TIME_FORMAT).replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return False
    age = (datetime.datetime.now(datetime.timezone.utc) - then).total_seconds()
    return -60 <= age <= MAX_AGE_SECONDS


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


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


def git_project():
    try:
        url = subprocess.run(["git", "-C", str(ROOT), "remote", "get-url", "origin"], check=True,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True).stdout.strip()
    except (subprocess.CalledProcessError, OSError):
        return ""
    name = url.rstrip("/").rsplit("/", 1)[-1]
    return name[:-4] if name.endswith(".git") else name


# ---- receipt ---------------------------------------------------------------------------------------------

def check_source(name, entry, reads):
    """Return a source row only when its connector revision is current and read recently."""
    row = {"name": name, "status": "missing", "revision": None, "sha256": None, "read_at": None,
           "coverage": "unspecified", "note": ""}
    if not isinstance(entry, dict):
        row["note"] = "not listed in the reads manifest"
        return row
    claimed = entry.get("status", "")
    revision = entry.get("revision")
    row["revision"] = revision
    row["coverage"] = "excerpt" if entry.get("excerpt") is True else "full" if entry.get("excerpt") is False else "unspecified"
    if claimed in ("denied", "unavailable"):
        row["status"] = claimed
        row["note"] = str(entry.get("note", ""))[:200]
        return row
    file_name = entry.get("file")
    if not isinstance(file_name, str) or not file_name:
        row["note"] = "source content path is missing or malformed"
        return row
    path = (reads / file_name).resolve()
    if reads.resolve() not in path.parents or not path.is_file() or path.stat().st_size == 0:
        row["note"] = "claimed read but no content file" if claimed == "read" else "no content file"
        return row
    row["sha256"] = sha256_file(path)
    row["read_at"] = datetime.datetime.fromtimestamp(path.stat().st_mtime, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    current = entry.get("current_revision")
    if not isinstance(revision, str) or not revision.strip():
        row["status"] = "missing"
        row["note"] = "content present but no revision recorded"
    elif not isinstance(current, str) or not current.strip():
        row["status"] = "stale"
        row["note"] = "current server revision is missing; reread this source"
    elif current != revision:
        row["status"] = "stale"
        row["note"] = f"read revision differs from current revision {current}"
    else:
        age = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.datetime.fromtimestamp(path.stat().st_mtime, datetime.timezone.utc)).total_seconds()
        if age < -60 or age > MAX_SOURCE_AGE_SECONDS:
            row["status"] = "stale"
            row["note"] = "source read is not recent; reread this source"
        else:
            row["status"] = "read"
    return row


class CheckpointAmbiguousError(ValueError):
    """Canonical sources disagree about the latest checkpoint for an id."""


def checkpoint_digest(entry):
    body = {field: entry.get(field) for field in ("case", "kind", "title") + CHECKPOINT_FIELDS}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


def canonical_checkpoints(reads):
    """Find checkpoint records embedded in current source reads, never in local prepared state."""
    try:
        manifest = json.loads((reads / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return []
    if not isinstance(manifest, dict) or not isinstance(manifest.get("sources"), list):
        return []
    counts = {}
    for item in manifest["sources"]:
        if isinstance(item, dict) and item.get("name"):
            counts[str(item["name"])] = counts.get(str(item["name"]), 0) + 1
    records = []
    for source in manifest["sources"]:
        if (not isinstance(source, dict) or source.get("name") not in REQUIRED_SOURCES
                or counts.get(str(source.get("name"))) != 1 or source.get("status") != "read"):
            continue
        if check_source(source["name"], source, reads)["status"] != "read":
            continue
        revision = source.get("revision")
        if not isinstance(source.get("file"), str):
            continue
        if (not isinstance(revision, str) or not revision.strip()
                or not isinstance(source.get("current_revision"), str)
                or source["current_revision"] != revision):
            continue
        path = (reads / str(source.get("file", ""))).resolve()
        if reads.resolve() not in path.parents or not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        for line in content.splitlines():
            line = line.rstrip()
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
            if (entry.get("kind") not in KINDS or not isinstance(entry.get("revision"), int)
                    or isinstance(entry.get("revision"), bool) or entry["revision"] < 1):
                continue
            if entry.get("id") != checkpoint_id(entry["case"], entry["kind"], entry["title"]):
                continue
            if not isinstance(entry.get("updated"), str) or not isinstance(entry.get("sha256"), str):
                continue
            try:
                updated = datetime.datetime.fromisoformat(entry["updated"].replace("Z", "+00:00"))
                updated_timestamp = updated.timestamp()
            except (ValueError, OverflowError, OSError):
                continue
            if updated.tzinfo is None or entry["sha256"] != checkpoint_digest(entry):
                continue
            records.append({"id": entry["id"], "revision": entry["revision"], "case": entry["case"],
                            "kind": entry["kind"], "sha256": hashlib.sha256(json.dumps(entry, sort_keys=True).encode("utf-8")).hexdigest(),
                            "updated": entry["updated"], "_updated_timestamp": updated_timestamp, "_entry": entry,
                            "source": {"name": source.get("name"), "revision": revision, "sha256": sha256_file(path)}})
    by_id = {}
    for record in records:
        by_id.setdefault(record["id"], []).append(record)
    selected = []
    for copies in by_id.values():
        highest_revision = max(item["revision"] for item in copies)
        highest = [item for item in copies if item["revision"] == highest_revision]
        if len({json.dumps(item["_entry"], sort_keys=True) for item in highest}) != 1:
            raise CheckpointAmbiguousError("ambiguous canonical checkpoint")
        selected.append(highest[0])
    for item in selected:
        item.pop("_entry", None)
    return sorted(selected, key=lambda item: (item.pop("_updated_timestamp"), item["id"]))


def last_checkpoint(reads):
    """Return the newest checkpoint in current connector-saved source material."""
    records = canonical_checkpoints(reads)
    return records[-1] if records else None


def build_receipt(reads, chain, registry, thread_registry=None, thread_id=None):
    started = time.monotonic()
    manifest_path = reads / "manifest.json"
    manifest = {}
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except ValueError:
            manifest = {}
    if not isinstance(manifest, dict):
        manifest = {}
    manifest_sources = manifest.get("sources")
    if not isinstance(manifest_sources, list):
        manifest_sources = []
    entries = {item["name"]: item for item in manifest_sources
               if isinstance(item, dict) and isinstance(item.get("name"), str)}
    listed = [item["name"] for item in manifest_sources
              if isinstance(item, dict) and isinstance(item.get("name"), str)]
    sources = [check_source(name, entries.get(name), reads) for name in REQUIRED_SOURCES]
    for row in sources:
        if listed.count(row["name"]) > 1:
            row.update(status="missing", note="listed more than once in the reads manifest")
    facts = manifest.get("facts") if isinstance(manifest.get("facts"), dict) else {}
    if thread_id is None:
        thread_id = os.environ.get("CODEX_THREAD_ID", "")
    name, surface = resolve_identity(chain, registry, thread_id,
                                     thread_registry or thread_registry_dir())
    project = git_project()
    missing = []
    if not name:
        missing.append({"item": "identity", "why": "no live window registry entry for this process"})
    if project != "life-os-v8":
        missing.append({"item": "project", "why": "origin is not the V8 repository"})
    for row in sources:
        if row["status"] != "read":
            missing.append({"item": f"source:{row['name']}", "why": row["status"] + (": " + row["note"] if row["note"] else "")})
    for key in REQUIRED_FACTS:
        if not facts.get(key):
            missing.append({"item": f"fact:{key}", "why": "not provided from a read source"})
    try:
        checkpoint = last_checkpoint(reads)
    except CheckpointAmbiguousError:
        checkpoint = None
        missing.append({"item": "checkpoint:ambiguous", "why": "canonical sources contain conflicting copies at one revision"})
    receipt = {
        "schema": SCHEMA,
        "created": now(),
        "identity": {"agent": name or None, "surface": surface or None, "from": "live window registry"},
        "authority": dict(AUTHORITY),
        "project": project or None,
        "sources": sources,
        "milestone": facts.get("milestone"),
        "owners": facts.get("owners"),
        "blockers": facts.get("blockers"),
        "capabilities": facts.get("capabilities"),
        "last_checkpoint": checkpoint,
        "missing": missing,
        "consequential_work": "allowed" if not missing else "withheld",
        "unrelated_work": "allowed",
    }
    receipt["elapsed_ms"] = round((time.monotonic() - started) * 1000, 1)
    return receipt


def summary(receipt):
    lines = [
        f"agent={receipt['identity']['agent'] or 'UNKNOWN'} project={receipt['project'] or 'UNKNOWN'}"
        f" consequential_work={receipt['consequential_work']} unrelated_work={receipt['unrelated_work']}",
    ]
    for row in receipt["sources"]:
        lines.append(f"  source {row['name']}: {row['status']}"
                     + (f" rev={row['revision']} sha256={row['sha256'][:12]}" if row["sha256"] else ""))
    lines.append(f"  milestone: {receipt['milestone'] or 'MISSING'}")
    lines.append(f"  last_checkpoint: {receipt['last_checkpoint']['id'] if receipt['last_checkpoint'] else 'none'}")
    for item in receipt["missing"]:
        lines.append(f"  WITHHELD BY {item['item']}: {item['why']}")
    lines.append(f"  receipt: .v8/receipts/latest.json elapsed_ms={receipt['elapsed_ms']}")
    return "\n".join(lines)


def cmd_startup(args):
    reads = Path(args.reads) if args.reads else STATE / "reads"
    receipt = build_receipt(reads, ancestors(), registry_dir())
    write_json(STATE / "receipts" / "latest.json", receipt)
    print(summary(receipt))
    return 0 if receipt["consequential_work"] == "allowed" else 3


def evaluate_gate(action, reads=None, receipt_path=None):
    """Validate the live agent, project, source revisions, hashes and age without executing or recording an action."""
    if action not in GATE_ACTIONS:
        raise ValueError("unsupported action")
    result = {"action": action, "decision": "allowed", "refresh": [], "receipt_sha256": None}
    if action == "unrelated":
        result["reason"] = "unrelated action is outside the consequential gate"
        return result
    reads = reads or STATE / "reads"
    receipt_path = receipt_path or STATE / "receipts" / "latest.json"
    try:
        raw = receipt_path.read_bytes()
        receipt = json.loads(raw.decode("utf-8"))
        result["receipt_sha256"] = hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError, UnicodeError):
        result.update(decision="blocked", refresh=["receipt"])
        return result
    if not isinstance(receipt, dict):
        result.update(decision="blocked", refresh=["receipt"])
        return result
    refresh = set()
    if receipt.get("schema") != SCHEMA or receipt.get("authority") != AUTHORITY:
        refresh.add("receipt")
    identity = receipt.get("identity") if isinstance(receipt.get("identity"), dict) else {}
    if not identity.get("agent") or not identity.get("surface"):
        refresh.add("identity")
    if receipt.get("project") != "life-os-v8":
        refresh.add("project")
    live = resolve_identity(ancestors(), registry_dir(), os.environ.get("CODEX_THREAD_ID", ""), thread_registry_dir())
    if not all(live) or live != (identity.get("agent"), identity.get("surface")):
        refresh.add("identity")
    if git_project() != receipt.get("project"):
        refresh.add("project")
    if not fresh(receipt.get("created")):
        refresh.add("receipt")
    if receipt.get("consequential_work") != "allowed":
        missing = receipt.get("missing") if isinstance(receipt.get("missing"), list) else []
        for item in missing:
            if isinstance(item, dict) and item.get("item"):
                refresh.add(str(item["item"]))
        if not missing:
            refresh.add("receipt")
    try:
        manifest = json.loads((reads / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result.update(decision="blocked", refresh=["source:manifest"])
        return result
    source_entries = manifest.get("sources") if isinstance(manifest, dict) else None
    if not isinstance(source_entries, list):
        result.update(decision="blocked", refresh=["source:manifest"])
        return result
    by_name = {}
    for entry in source_entries:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        by_name.setdefault(str(entry["name"]), []).append(entry)
    receipt_rows = receipt.get("sources") if isinstance(receipt.get("sources"), list) else []
    old_by_name = {row.get("name"): row for row in receipt_rows if isinstance(row, dict)}
    for name in REQUIRED_SOURCES:
        entries = by_name.get(name, [])
        if len(entries) != 1:
            refresh.add("source:" + name)
            continue
        current = check_source(name, entries[0], reads)
        old = old_by_name.get(name, {})
        if (current["status"] != "read" or old.get("status") != "read" or not fresh(current.get("read_at"))
                or current.get("revision") != old.get("revision")
                or current.get("sha256") != old.get("sha256")
                or current.get("coverage") != old.get("coverage")):
            refresh.add("source:" + name)
    facts = manifest.get("facts") if isinstance(manifest.get("facts"), dict) else {}
    for key in REQUIRED_FACTS:
        if not facts.get(key) or facts.get(key) != receipt.get(key):
            refresh.add("fact:" + key)
    if refresh:
        result.update(decision="blocked", refresh=sorted(refresh))
    return result


def cmd_gate(args):
    result = evaluate_gate(args.action)
    print(f"action={result['action']} decision={result['decision']}")
    if result["receipt_sha256"]:
        print("receipt_sha256=" + result["receipt_sha256"])
    for item in result["refresh"]:
        print("refresh=" + item)
    if result.get("reason"):
        print("reason=" + result["reason"])
    return 0 if result["decision"] == "allowed" else 4


# ---- checkpoint ------------------------------------------------------------------------------------------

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


def cmd_checkpoint(args):
    status, entry = prepare_checkpoint(args)
    print(f"checkpoint {entry['id']} {status} revision={entry['revision']} sha256={entry['sha256'][:12]}")
    print(render_entry(entry))
    return 0


def parser():
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = top.add_subparsers(dest="command", required=True)
    start = sub.add_parser("startup")
    start.add_argument("--reads")
    start.set_defaults(run=cmd_startup)
    gate = sub.add_parser("gate")
    gate.add_argument("--action", required=True, choices=GATE_ACTIONS)
    gate.set_defaults(run=cmd_gate)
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
