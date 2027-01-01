"""The live Edge Gateway is released from this repository.

  python3 gateway/release.py build <commit> <out.tgz>    # one whole release at a commit of life-os-v8
  python3 gateway/release.py verify <commit> <dir>       # an installed release against that commit, file by file
  python3 gateway/release.py brain <commit> <dir>        # only vendor/brain, for the four-hour refresh

A release is made of three parts. V8's own files, taken from the commit: brain/*.py as vendor/brain/, and every file below
gateway/files/, which replaces the frozen file of the same path. The rest is the last life-os-v7 version, which never changes
again: base.txt names its commit and the sha256 of each file, and nothing else is accepted. To move a part of the gateway
to V8, write it below gateway/files/ and take its line out of base.txt. Last, the packages of packages.txt: each is one wheel
from PyPI, held to its sha256 and unpacked below vendor/.

The rows of the files in GRANTS (switched on with Jim's yes, or revoked until he gives it) are added to the two access files of every release, so that no release drops them."""

import ast
import datetime
import hashlib
import io
import json
import pathlib
import re
import subprocess
import sys
import tarfile
import os
import stat
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
FROZEN = "https://raw.githubusercontent.com/jimmarkunas/life-os-v7"  # public
OWN = "gateway/files/"
PACKAGES = "gateway/packages.txt"
GRANTS = ("gateway/goals_save.grants.json", "gateway/app_chats.grants.json", "gateway/dcc_briefing.grants.json", "gateway/test_brain.grants.json", "gateway/real_brain.grants.json")
ACCESS = {"lifeos/platform/mcp_access.json": ("tool_purpose", "grants"), "lifeos/platform/capability_catalog.json": ("principals", "capabilities")}
REAL_DATA_DIR = pathlib.Path("/var/lib/lifeos-buzz-mcp/real-data-records")
REAL_DATA_KEYS = {"schema", "commit", "runner_sha256", "source_reads", "questions", "finished_at"}
SOURCE_READS = {"index", "graph", "memories"}
_PATH = re.compile(r"(?!.*\.\.)[A-Za-z0-9_][A-Za-z0-9_./-]*")


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True).stdout


def protected_paths(commit):
    """Whether this commit changes brain code or its gateway inputs relative to its first parent."""
    parents = git("rev-list", "--parents", "-n", "1", commit).decode().split()
    if len(parents) < 2:
        changed = git("ls-tree", "-r", "--name-only", commit).decode().splitlines()
    else:
        changed = git("diff", "--name-only", "--no-renames", parents[1], commit).decode().splitlines()
    return sorted(path for path in changed if path.startswith(("brain/", "gateway/files/", "gateway/packages.txt", "gateway/base.txt")))


def rollback_from(current, target):
    """A target is a rollback only when it is an ancestor of the currently active commit."""
    try:
        subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", target, current], check=True, capture_output=True)
        return True
    except subprocess.CalledProcessError:
        return False


def valid_real_data_record(commit, author, record):
    """Strict version-1 contract. Records contain no question text or personal names."""
    if not isinstance(record, dict) or set(record) != REAL_DATA_KEYS:
        return False
    if type(record["schema"]) is not int or record["schema"] != 1 or record["commit"] != commit:
        return False
    runner = record["runner_sha256"]
    author_id = hashlib.sha256(author.encode("utf-8")).hexdigest()
    if not isinstance(runner, str) or not re.fullmatch(r"[0-9a-f]{64}", runner) or runner == author_id:
        return False
    reads = record["source_reads"]
    if not isinstance(reads, dict) or set(reads) != SOURCE_READS or any(value != "READ" for value in reads.values()):
        return False
    questions = record["questions"]
    if (not isinstance(questions, list) or not questions or
            any(not isinstance(row, dict) or set(row) != {"number", "result"} or
                type(row["number"]) is not int or row["number"] < 1 or row["result"] != "PASS" for row in questions) or
            [row["number"] for row in questions] != list(range(1, len(questions) + 1))):
        return False
    finished = record["finished_at"]
    if not isinstance(finished, str) or re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", finished) is None:
        return False
    try:
        datetime.datetime.strptime(finished, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def require_real_data(commit, record_dir=REAL_DATA_DIR):
    """Fail closed: only the root-owned, non-writable, exact-commit run record is accepted."""
    author = git("show", "-s", "--format=%ae", commit).decode().strip()
    path = pathlib.Path(record_dir) / f"{commit}.json"
    try:
        directory = pathlib.Path(record_dir).lstat()
        if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != 0 or directory.st_mode & 0o022:
            raise SystemExit("real_data_record_untrusted")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise SystemExit("real_data_record_untrusted")
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit("real_data_record_missing")
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise SystemExit("real_data_record_unreadable")
    if not valid_real_data_record(commit, author, record):
        raise SystemExit("real_data_record_invalid")


def guard_commit(commit, current=None):
    """The build and Oracle activation gate; rollbacks and grants-only commits are exempt."""
    paths = protected_paths(commit)
    if not paths:
        return
    if current and rollback_from(current, commit):
        return
    require_real_data(commit)


def base(text):
    """base.txt -> (commit, {release path: sha256}); a line of another form stops the release."""
    lines = [line.split() for line in text.splitlines() if line.strip() and not line.startswith("#")]
    commit, files = lines[0][0], {path: digest for digest, path in lines[1:]}
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or not files:
        raise SystemExit("base_malformed")
    if not all(re.fullmatch(r"[0-9a-f]{64}", digest) and _PATH.fullmatch(path) for path, digest in files.items()):
        raise SystemExit("base_malformed")
    return commit, files


def frozen(commit, path, digest, opener=urllib.request.urlopen):
    """One file of the frozen version, byte for byte, or a stop."""
    source = f"deploy/buzz-mcp/{path.removeprefix('bin/')}" if path.startswith(("bin/", "vendor/")) else path
    with opener(f"{FROZEN}/{commit}/{source}", timeout=30) as reply:
        data = reply.read(5_000_000)
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit("frozen_file_changed")
    return data


def own(commit):
    """{release path: bytes} of what V8 itself brings at this commit."""
    names = git("ls-tree", "-r", "--name-only", commit, "brain/", OWN).decode().splitlines()
    placed = {f"vendor/{n}" if n.startswith("brain/") else n.removeprefix(OWN): n for n in names}
    return {path: git("show", f"{commit}:{name}") for path, name in placed.items()}


def packages(text, opener=urllib.request.urlopen):
    """{release path: bytes} of every wheel that packages.txt names, or a stop."""
    out = {}
    for line in (line.split() for line in text.splitlines() if line.strip() and not line.startswith("#")):
        if len(line) != 2 or not line[1].startswith("https://files.pythonhosted.org/"):
            raise SystemExit("packages_malformed")
        with opener(line[1], timeout=30) as reply:
            data = reply.read(5_000_000)
        if hashlib.sha256(data).hexdigest() != line[0]:
            raise SystemExit("package_changed")
        with zipfile.ZipFile(io.BytesIO(data)) as wheel:
            out.update({f"vendor/{name}": wheel.read(name) for name in wheel.namelist() if not name.endswith("/")})
    if not all(_PATH.fullmatch(path) for path in out):
        raise SystemExit("packages_malformed")
    return out


def unmet(files):
    """The imports of the brain, inside a function too, that {release path: bytes} holds no module for."""
    out = set()
    for path, data in files.items():
        if not (path.startswith("vendor/brain/") and path.endswith(".py")):
            continue
        for node in ast.walk(ast.parse(data)):
            if isinstance(node, ast.Import):
                wanted = [(alias.name, None) for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                wanted = [(node.module, alias.name) for alias in node.names]
            else:
                continue
            for module, name in wanted:
                top = {"lifeos": "", "brain": "vendor/"}.get(module.split(".")[0])
                if top is None:
                    continue
                stem = top + module.replace(".", "/")
                under = f"{stem}/{name}" if name else stem
                if f"{under}.py" not in files and f"{under}/__init__.py" not in files and not (name and f"{stem}.py" in files):
                    out.add(f"{module}.{name}" if name else module)
    return sorted(out)


def granted(commit, whole):
    """The release with the rows of GRANTS in its access files. A commit without one of the files stops it."""
    kept = [json.loads(git("show", f"{commit}:{name}")) for name in GRANTS]
    for path, parts in ACCESS.items():
        document = json.loads(whole[path])
        for rows, part in ((rows, part) for rows in kept for part in parts if part in rows):  # only a file with a new principal names one
            if isinstance(rows[part], dict):
                document[part].update(rows[part])
            else:
                document[part] += rows[part]
        for login in (rows["login"] for rows in kept if "login" in rows):  # a login of its own, with the sha256 of its credential
            if "principals" in document:
                document["principals"].append({"id": login["client"]["id"], "kind": "agent", "workspace": "personal"})
            else:
                document["clients"].append(login["client"])
                document["credentials"].append(login["credential"])
                document["policy"]["agents"][login["client"]["policy_key"]] = login["policy"]
        whole[path] = (json.dumps(document, indent=2) + "\n").encode()
    return whole


def release(commit, opener=urllib.request.urlopen, current=None):
    """{release path: bytes} of the whole gateway at this commit."""
    guard_commit(commit, current=current)
    mine = own(commit)
    if "vendor/brain/server.py" not in mine:
        raise SystemExit("brain_missing")
    old, files = base(git("show", f"{commit}:gateway/base.txt").decode())
    whole = {**{p: frozen(old, p, d, opener) for p, d in files.items() if p not in mine}, **mine}
    if PACKAGES in git("ls-tree", "--name-only", commit, PACKAGES).decode().splitlines():  # an older commit has none
        whole = {**packages(git("show", f"{commit}:{PACKAGES}").decode(), opener), **whole}
    if unmet(whole):
        raise SystemExit("brain_import_missing " + " ".join(unmet(whole)))
    return granted(commit, whole) if ACCESS.keys() <= whole.keys() else whole


def build(commit, out):
    guard_commit(commit)
    with tarfile.open(out, "w:gz") as tar:
        for path, data in sorted(release(commit).items()):
            info = tarfile.TarInfo(path)
            info.size, info.mode, info.mtime = len(data), 0o755 if path.startswith("bin/") else 0o644, 0
            tar.addfile(info, io.BytesIO(data))
            print(f"{hashlib.sha256(data).hexdigest()}  {path}")
    return 0


def verify(commit, directory, want=None, current=None):
    """0 when the directory holds exactly this release, else 1 with each difference named."""
    root, want = pathlib.Path(directory), want or release(commit, current=current)
    found = {p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_symlink() or not p.is_dir()}
    # Verify before the first start: Python's own __pycache__ comes later, and there it counts as extra.
    have = {name: b"" if p.is_symlink() else p.read_bytes() for name, p in found.items()}
    bad = [f"missing {p}" for p in sorted(want.keys() - have.keys())] + [f"extra {p}" for p in sorted(have.keys() - want.keys())]
    bad += [f"differs {p}" for p in sorted(want.keys() & have.keys()) if want[p] != have[p]]
    bad += [f"link {n}" for n, p in found.items() if p.is_symlink()]
    bad += [f"not executable {n}" for n, p in found.items() if n.startswith("bin/") and not p.is_symlink() and not p.stat().st_mode & 0o100]
    print("\n".join([*bad, f"verify: {len(want)} files, {len(bad)} differences"]))
    return 1 if bad else 0


def brain(commit, directory):
    guard_commit(commit)
    for path, data in own(commit).items():
        if path.startswith("vendor/brain/"):
            target = pathlib.Path(directory) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    return 0


def activate(commit, directory, current_link):
    """Verify, gate, atomically switch the Oracle current link, then restart the service."""
    root = pathlib.Path(directory).resolve()
    link = pathlib.Path(current_link)
    if root.name != commit or not root.is_dir() or not link.is_symlink():
        raise SystemExit("activation_target_invalid")
    old = link.resolve()
    current = old.name
    if not re.fullmatch(r"[0-9a-f]{40}", current):
        raise SystemExit("active_release_unknown")
    guard_commit(commit, current=current)
    if verify(commit, root, current=current):
        raise SystemExit("activation_release_invalid")
    temp = link.with_name(f".{link.name}.{os.getpid()}.next")
    try:
        temp.symlink_to(os.path.relpath(root, link.parent))
        os.replace(temp, link)
        subprocess.run(["systemctl", "restart", "lifeos-buzz-mcp"], check=True)
    except (OSError, subprocess.CalledProcessError):
        if temp.is_symlink():
            temp.unlink()
        rollback = link.with_name(f".{link.name}.{os.getpid()}.rollback")
        rollback.symlink_to(os.path.relpath(old, link.parent))
        os.replace(rollback, link)
        subprocess.run(["systemctl", "restart", "lifeos-buzz-mcp"], check=False)
        raise SystemExit("activation_failed_rolled_back")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("build", "verify", "brain", "activate"):
        raise SystemExit(__doc__)
    if len(sys.argv) != (5 if sys.argv[1] == "activate" else 4):
        raise SystemExit(__doc__)
    full = git("rev-parse", "--verify", f"{sys.argv[2]}^{{commit}}").decode().strip()
    if sys.argv[1] == "activate":
        activate(full, sys.argv[3], sys.argv[4])
    else:
        sys.exit({"build": build, "verify": verify, "brain": brain}[sys.argv[1]](full, sys.argv[3]))
