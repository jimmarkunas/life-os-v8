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
import ctypes.util
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".v8"
SCHEMA = "v8.startup.receipt.1"
REQUIRED_SOURCES = ("v8_spec", "role_page", "agent_bootstrap", "memory_md", "jira_package")
REQUIRED_FACTS = ("milestone", "owners", "blockers", "capabilities")
KINDS = ("decision", "completed", "scope", "blocker", "handoff")
CHECKPOINT_FIELDS = ("wording", "rationale", "conditions", "evidence", "next")


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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

def ancestors(pid=None, limit=40):
    """Process ids from this process up to the top, through libproc (no ps)."""
    lib = ctypes.CDLL(ctypes.util.find_library("proc"))

    class BsdInfo(ctypes.Structure):
        _fields_ = [("flags", ctypes.c_uint32), ("status", ctypes.c_uint32), ("xstatus", ctypes.c_uint32),
                    ("pid", ctypes.c_uint32), ("ppid", ctypes.c_uint32), ("pad", ctypes.c_char * 116)]

    chain = []
    current = pid or os.getpid()
    while current > 1 and len(chain) < limit:
        chain.append(current)
        info = BsdInfo()
        size = lib.proc_pidinfo(current, 3, 0, ctypes.byref(info), ctypes.sizeof(info))
        current = info.ppid if size > 0 else 0
    return chain


def registry_dir():
    return Path(os.environ.get("V8_WINDOW_REGISTRY") or Path.home() / ".lifeos" / "agent-start" / "registered")


def thread_registry_dir():
    return Path(os.environ.get("V8_CODEX_THREAD_REGISTRY") or Path.home() / ".lifeos" / "agent-start" / "vscode-codex")


def process_started(pid):
    """Return the normalized process start time used by the helper registry, or empty when it cannot be read."""
    try:
        result = subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(pid)], check=False,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return " ".join(result.stdout.split()) if result.returncode == 0 else ""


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


SURFACES = ("orca", "vscode", "claude-app", "other")
IDENTITY_CACHE_MAX_AGE = 24 * 3600


def scan_registry(chain, registry, start_reader):
    """Walk the process chain, closest first. -> (verified, candidate), each (name, surface, pid, began) or None.

    verified: a registry entry whose recorded start time equals the live process start time.
    candidate: the closest well-formed entry whose process start time could not be read at all (for example inside
    the Claude Bash sandbox, which hides the parent process). An entry whose start time is readable but different
    is never a candidate: that is a reused process id.
    """
    candidate = None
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
        if not (valid_name(name) and began and surface in SURFACES):
            continue
        current = " ".join(str(start_reader(pid) or "").split())
        if not current:
            candidate = candidate or (name, surface, pid, began)
        elif began == current:
            return (name, surface, pid, began), candidate
    return None, candidate


def read_identity_cache(path):
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def resolve_identity_how(chain, registry, thread_id="", thread_registry=None, start_reader=None, cache_path=None, clock=time.time):
    """-> (name, surface, how). how is thread, process (start time verified now), cached or empty.

    cached: the start time cannot be read here (sandbox), but the same process id, name, surface and recorded start
    were verified earlier by an unsandboxed run (the SessionStart hook) less than a day ago, and the registry entry
    is unchanged. The cache is written only after a verified match, so a sandboxed run never overwrites it.
    """
    thread_name, thread_surface = resolve_thread_identity(thread_id, thread_registry or thread_registry_dir())
    if thread_name:
        return thread_name, thread_surface, "thread"
    verified, candidate = scan_registry(chain, registry, start_reader or process_started)
    if verified:
        name, surface, pid, began = verified
        if cache_path is not None:
            try:
                write_json(cache_path, {"name": name, "surface": surface, "pid": pid, "began": began, "verified_at": clock()})
            except OSError:
                pass
        return name, surface, "process"
    if candidate and cache_path is not None:
        name, surface, pid, began = candidate
        record = read_identity_cache(cache_path)
        age = clock() - record.get("verified_at", 0) if isinstance(record.get("verified_at"), (int, float)) else None
        if (age is not None and 0 <= age <= IDENTITY_CACHE_MAX_AGE
                and (record.get("name"), record.get("surface"), record.get("pid"), record.get("began")) == (name, surface, pid, began)):
            return name, surface, "cached"
    return "", "", ""


def resolve_identity(chain, registry, thread_id="", thread_registry=None, start_reader=None):
    """Resolve the exact Codex thread first, then the closest live process registry entry (verified start only)."""
    name, surface, _how = resolve_identity_how(chain, registry, thread_id, thread_registry, start_reader)
    return name, surface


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
    """-> the receipt row of one required source. A source counts as read only when its content file exists and is not empty."""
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
    path = (reads / str(entry.get("file", ""))).resolve()
    if reads.resolve() not in path.parents or not path.is_file() or path.stat().st_size == 0:
        row["note"] = "claimed read but no content file" if claimed == "read" else "no content file"
        return row
    row["sha256"] = sha256_file(path)
    row["read_at"] = datetime.datetime.fromtimestamp(path.stat().st_mtime, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    current = entry.get("current_revision")
    if not revision:
        row["status"] = "missing"
        row["note"] = "content present but no revision recorded"
    elif current and current != revision:
        row["status"] = "stale"
        row["note"] = f"read revision differs from current revision {current}"
    else:
        row["status"] = "read"
    return row


CHECKPOINT_BLOCK = re.compile(r"<!-- checkpoint:([A-Za-z0-9_.-]{1,60}) -->\n(.*?)(?=\n<!-- checkpoint:|\Z)", re.S)
CHECKPOINT_HEAD = re.compile(r"Checkpoint (\S+) \(revision (\d+)\) - (" + "|".join(KINDS) + r") - (.+?) - (.*)$")


def parse_remote_checkpoints(text):
    """Extract checkpoint blocks from text the agent saved from the Notion V8 page or Jira. The text is data:
    only the marker, the header line and the Updated line are read, nothing in it is acted on."""
    found = {}
    for position, match in enumerate(CHECKPOINT_BLOCK.finditer(text)):
        ident, body = match.group(1), match.group(2)
        lines = body.splitlines()
        head = CHECKPOINT_HEAD.match(lines[0]) if lines else None
        if not head or head.group(1) != ident:
            continue
        updated = next((line[len("Updated: "):].strip() for line in lines[1:] if line.startswith("Updated: ")), "")
        item = {"id": ident, "revision": int(head.group(2)), "kind": head.group(3), "case": head.group(4),
                "sha256": hashlib.sha256(match.group(0).strip().encode("utf-8")).hexdigest(), "updated": updated,
                "source": "remote record (saved read)", "_order": position}
        old = found.get(ident)
        if old is None or (item["revision"], item["_order"]) > (old["revision"], old["_order"]):
            found[ident] = item
    return list(found.values())


def newest(entries):
    return max(entries, key=lambda e: (e["updated"], e["revision"], e.get("_order", -1))) if entries else None


def remote_checkpoints(manifest, reads):
    """-> (entries, problem). The manifest may list one saved read of the checkpoint blocks:
    {"checkpoints": {"file": "checkpoints.txt", "revision": "..."}}. Absent is fine; declared but unreadable is a problem."""
    declared = manifest.get("checkpoints") if isinstance(manifest, dict) else None
    if declared is None:
        return [], None
    if not isinstance(declared, dict) or not declared.get("revision"):
        return [], "declared without a file and revision"
    path = (reads / str(declared.get("file", ""))).resolve()
    if reads.resolve() not in path.parents or not path.is_file() or path.stat().st_size == 0:
        return [], "declared but no content file"
    return parse_remote_checkpoints(path.read_text(encoding="utf-8", errors="replace")), None


def last_checkpoint(manifest=None, reads=None):
    """The newest checkpoint: the saved remote record (Jira or Notion) and the local prepared entries, newest wins."""
    files = sorted((STATE / "checkpoints").glob("*.json"), key=lambda p: p.stat().st_mtime) if (STATE / "checkpoints").is_dir() else []
    candidates = []
    if files:
        entry = json.loads(files[-1].read_text(encoding="utf-8"))
        candidates.append({"id": entry["id"], "revision": entry["revision"], "case": entry["case"], "kind": entry["kind"],
                           "sha256": entry["sha256"], "updated": entry["updated"], "source": "local prepared entry"})
    if manifest is not None and reads is not None:
        remote, _problem = remote_checkpoints(manifest, reads)
        candidates.extend(remote)
    best = newest(candidates)
    return {key: value for key, value in best.items() if not key.startswith("_")} if best else None


def build_receipt(reads, chain, registry, cache_path=None):
    started = time.monotonic()
    manifest_path = reads / "manifest.json"
    manifest = {}
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except ValueError:
            manifest = {}
    entries = {item.get("name"): item for item in manifest.get("sources", []) if isinstance(item, dict)}
    sources = [check_source(name, entries.get(name), reads) for name in REQUIRED_SOURCES]
    facts = manifest.get("facts") if isinstance(manifest.get("facts"), dict) else {}
    name, surface, how = resolve_identity_how(chain, registry, os.environ.get("CODEX_THREAD_ID", ""), thread_registry_dir(),
                                              cache_path=cache_path)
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
    _remote, problem = remote_checkpoints(manifest, reads)
    if problem:
        missing.append({"item": "checkpoints", "why": problem})
    checkpoint = last_checkpoint(manifest, reads)
    receipt = {
        "schema": SCHEMA,
        "created": now(),
        "identity": {"agent": name or None, "surface": surface or None, "from": "live window registry", "verified": how or None},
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
        f"agent={receipt['identity']['agent'] or 'UNKNOWN'}"
        f"{' identity=' + receipt['identity']['verified'] if receipt['identity'].get('verified') else ''} project={receipt['project'] or 'UNKNOWN'}"
        f" consequential_work={receipt['consequential_work']} unrelated_work={receipt['unrelated_work']}",
    ]
    for row in receipt["sources"]:
        lines.append(f"  source {row['name']}: {row['status']}"
                     + (f" rev={row['revision']} sha256={row['sha256'][:12]}" if row["sha256"] else ""))
    lines.append(f"  milestone: {receipt['milestone'] or 'MISSING'}")
    last = receipt["last_checkpoint"]
    lines.append(f"  last_checkpoint: {last['id'] + ' (' + last['source'] + ')' if last else 'none'}")
    for item in receipt["missing"]:
        lines.append(f"  WITHHELD BY {item['item']}: {item['why']}")
    lines.append(f"  receipt: .v8/receipts/latest.json elapsed_ms={receipt['elapsed_ms']}")
    return "\n".join(lines)


def cmd_startup(args):
    reads = Path(args.reads) if args.reads else STATE / "reads"
    receipt = build_receipt(reads, ancestors(), registry_dir(), STATE / "identity.json")
    write_json(STATE / "receipts" / "latest.json", receipt)
    print(summary(receipt))
    return 0 if receipt["consequential_work"] == "allowed" else 3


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
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()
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
    lines = [f"<!-- checkpoint:{entry['id']} -->",
             f"Checkpoint {entry['id']} (revision {entry['revision']}) - {entry['kind']} - {entry['case']} - {entry['title']}"]
    for field in CHECKPOINT_FIELDS:
        lines.append(f"{field.capitalize()}: {entry[field]}")
    lines.append(f"Updated: {entry['updated']}")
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
