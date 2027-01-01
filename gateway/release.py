"""The live Edge Gateway is released from this repository.

  python3 gateway/release.py build <commit> <out.tgz>    # one whole release at a commit of life-os-v8
  python3 gateway/release.py verify <commit> <dir>       # an installed release against that commit, file by file
  python3 gateway/release.py brain <commit> <dir>        # only vendor/brain, for the four-hour refresh
  python3 gateway/release.py activate <release-dir> <current-link> [service]  # root-only checked Oracle switch

A release is made of three parts. V8's own files, taken from the commit: brain/*.py as vendor/brain/, and every file below
gateway/files/, which replaces the frozen file of the same path. The rest is the last life-os-v7 version, which never changes
again: base.txt names its commit and the sha256 of each file, and nothing else is accepted. To move a part of the gateway
to V8, write it below gateway/files/ and take its line out of base.txt. Last, the packages of packages.txt: each is one wheel
from PyPI, held to its sha256 and unpacked below vendor/.

The rows of the files in GRANTS (switched on with Jim's yes, or revoked until he gives it) are added to the two access files of every release, so that no release drops them. Building is always allowed; activation requires a root-owned real-data run record for protected commits."""

import ast
import datetime
import hashlib
import io
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import tarfile
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
FROZEN = "https://raw.githubusercontent.com/jimmarkunas/life-os-v7"  # public
OWN = "gateway/files/"
PACKAGES = "gateway/packages.txt"
GRANTS = ("gateway/goals_save.grants.json", "gateway/app_chats.grants.json", "gateway/dcc_briefing.grants.json", "gateway/test_brain.grants.json", "gateway/real_brain.grants.json")
ACCESS = {"lifeos/platform/mcp_access.json": ("tool_purpose", "grants"), "lifeos/platform/capability_catalog.json": ("principals", "capabilities")}
REAL_DATA_DIR = pathlib.Path("/var/lib/lifeos-buzz-mcp/real-data-records")
RELEASE_META = ".lifeos-release.json"
REAL_DATA_KEYS = {"schema", "commit", "folder_sha256", "started_by_sha256", "source_reads", "questions", "started_at", "finished_at"}
SOURCE_READS = {"index", "graph", "memories"}
PROTECTED_PREFIXES = ("brain/", "gateway/files/", "gateway/packages.txt", "gateway/base.txt", "gateway/release.py", "tools/real_run/")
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
    return sorted(path for path in changed if path.startswith(PROTECTED_PREFIXES))


def bytes_hash(files, metadata):
    """Stable hash over release paths, bytes and manifest fields, omitting only the hash itself."""
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        if name == RELEASE_META:
            continue
        path = name.encode("utf-8")
        digest.update(len(path).to_bytes(4, "big"))
        digest.update(path)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    manifest_data = {key: value for key, value in metadata.items() if key != "folder_sha256"}
    encoded = json.dumps(manifest_data, sort_keys=True, separators=(",", ":")).encode()
    digest.update(b"\0manifest\0")
    digest.update(len(encoded).to_bytes(8, "big"))
    digest.update(encoded)
    return digest.hexdigest()


def identity_hash(identity):
    canonical = re.sub(r"[^a-z0-9]", "", identity.casefold())
    if not canonical:
        raise SystemExit("release_identity_invalid")
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def folder_hash(directory):
    root = pathlib.Path(directory)
    try:
        metadata = json.loads((root / RELEASE_META).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise SystemExit("release_manifest_unreadable")
    files = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise SystemExit("release_folder_untrusted")
        if path.is_dir():
            continue
        if not path.is_file():
            raise SystemExit("release_folder_untrusted")
        files[path.relative_to(root).as_posix()] = path.read_bytes()
    return bytes_hash(files, metadata)


def valid_real_data_record(manifest, record):
    """Strict run record contract. No question text or personal names are accepted."""
    if not isinstance(record, dict) or set(record) != REAL_DATA_KEYS:
        return False
    if type(record["schema"]) is not int or record["schema"] != 2:
        return False
    if record["commit"] != manifest.get("commit") or record["folder_sha256"] != manifest.get("folder_sha256"):
        return False
    starter = record["started_by_sha256"]
    if not isinstance(starter, str) or not re.fullmatch(r"[0-9a-f]{64}", starter) or starter == manifest.get("author_sha256"):
        return False
    reads = record["source_reads"]
    if (not isinstance(reads, dict) or set(reads) != SOURCE_READS or
            any(not isinstance(value, dict) or set(value) != {"reads", "rows"} or
                type(value["reads"]) is not int or value["reads"] < 1 or
                type(value["rows"]) is not int or value["rows"] < 0 for value in reads.values())):
        return False
    questions = record["questions"]
    if (not isinstance(questions, list) or not questions or
            any(not isinstance(row, dict) or set(row) != {"number", "result"} or
                type(row["number"]) is not int or row["number"] < 1 or row["result"] != "PASS" for row in questions) or
            [row["number"] for row in questions] != list(range(1, len(questions) + 1))):
        return False
    return all(valid_time(record[key]) for key in ("started_at", "finished_at"))


def valid_time(value):
    if not isinstance(value, str) or re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value) is None:
        return False
    try:
        datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
        return True
    except ValueError:
        return False


def manifest(directory):
    path = pathlib.Path(directory) / RELEASE_META
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise SystemExit("release_manifest_untrusted")
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise SystemExit("release_manifest_unreadable")
    expected = {"schema", "commit", "author_sha256", "folder_sha256", "requires_real_data"}
    if (not isinstance(data, dict) or set(data) != expected or type(data.get("schema")) is not int or data["schema"] != 1 or
            not isinstance(data.get("commit"), str) or re.fullmatch(r"[0-9a-f]{40}", data["commit"]) is None or
            not isinstance(data.get("author_sha256"), str) or re.fullmatch(r"[0-9a-f]{64}", data["author_sha256"]) is None or
            not isinstance(data.get("folder_sha256"), str) or re.fullmatch(r"[0-9a-f]{64}", data["folder_sha256"]) is None or
            type(data.get("requires_real_data")) is not bool):
        raise SystemExit("release_manifest_invalid")
    if folder_hash(directory) != data["folder_sha256"]:
        raise SystemExit("release_folder_hash_mismatch")
    return data


def require_real_data(manifest_data, record_dir=REAL_DATA_DIR):
    """Fail closed at Oracle switch: root-owned exact-commit and exact-folder run record."""
    path = pathlib.Path(record_dir) / f"{manifest_data['commit']}.json"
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
    if not valid_real_data_record(manifest_data, record):
        raise SystemExit("real_data_record_invalid")


def guard_switch(manifest_data, directory, link, record_dir=REAL_DATA_DIR):
    """Check a protected release just before switching; the recorded previous folder is the only rollback bypass."""
    if not manifest_data["requires_real_data"]:
        return
    previous = pathlib.Path(str(link) + ".previous")
    if previous.is_symlink() and previous.resolve() == pathlib.Path(directory).resolve():
        return
    require_real_data(manifest_data, record_dir)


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
    mine = own(commit)
    if "vendor/brain/server.py" not in mine:
        raise SystemExit("brain_missing")
    old, files = base(git("show", f"{commit}:gateway/base.txt").decode())
    whole = {**{p: frozen(old, p, d, opener) for p, d in files.items() if p not in mine}, **mine}
    if PACKAGES in git("ls-tree", "--name-only", commit, PACKAGES).decode().splitlines():  # an older commit has none
        whole = {**packages(git("show", f"{commit}:{PACKAGES}").decode(), opener), **whole}
    if unmet(whole):
        raise SystemExit("brain_import_missing " + " ".join(unmet(whole)))
    whole = granted(commit, whole) if ACCESS.keys() <= whole.keys() else whole
    author = git("show", "-s", "--format=%an", commit).decode().strip()
    metadata = {
        "schema": 1,
        "commit": commit,
        "author_sha256": identity_hash(author),
        "requires_real_data": bool(protected_paths(commit)),
    }
    metadata["folder_sha256"] = bytes_hash(whole, metadata)
    whole[RELEASE_META] = (json.dumps(metadata, sort_keys=True, separators=(",", ":")) + "\n").encode()
    return whole


def build(commit, out):
    with tarfile.open(out, "w:gz") as tar:
        for path, data in sorted(release(commit).items()):
            info = tarfile.TarInfo(path)
            info.size, info.mode, info.mtime = len(data), 0o755 if path.startswith("bin/") else 0o644, 0
            tar.addfile(info, io.BytesIO(data))
            print(f"{hashlib.sha256(data).hexdigest()}  {path}")
    return 0


def verify(commit, directory, want=None):
    """0 when the directory holds exactly this release, else 1 with each difference named."""
    root, want = pathlib.Path(directory), want or release(commit)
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
    for path, data in own(commit).items():
        if path.startswith("vendor/brain/"):
            target = pathlib.Path(directory) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    return 0


def activate(directory, current_link, service="lifeos-buzz-mcp"):
    """Root-only checked switch for a gateway or refresh release folder."""
    if os.geteuid() != 0:
        raise SystemExit("activation_requires_root")
    root = pathlib.Path(directory).resolve()
    link = pathlib.Path(current_link)
    if not root.is_dir() or not link.is_symlink() or service not in {"lifeos-buzz-mcp", "lifeos-graph-refresh.service"}:
        raise SystemExit("activation_target_invalid")
    old = link.resolve()
    data = manifest(root)
    if root.name != data["commit"]:
        raise SystemExit("activation_commit_mismatch")
    previous = pathlib.Path(str(link) + ".previous")
    if previous.exists() and not previous.is_symlink():
        raise SystemExit("activation_previous_invalid")
    had_previous = previous.is_symlink()
    old_previous = previous.resolve() if had_previous else None
    if data["requires_real_data"]:
        guard_switch(data, root, link)
    temp = link.with_name(f".{link.name}.{os.getpid()}.next")
    old_temp = previous.with_name(f".{previous.name}.{os.getpid()}.next")
    try:
        temp.symlink_to(os.path.relpath(root, link.parent))
        old_temp.symlink_to(os.path.relpath(old, previous.parent))
        os.replace(old_temp, previous)
        os.replace(temp, link)
        subprocess.run(["systemctl", "restart", service], check=True)
    except (OSError, subprocess.CalledProcessError):
        if temp.is_symlink():
            temp.unlink()
        if old_temp.is_symlink():
            old_temp.unlink()
        rollback = link.with_name(f".{link.name}.{os.getpid()}.rollback")
        rollback.symlink_to(os.path.relpath(old, link.parent))
        os.replace(rollback, link)
        if had_previous:
            restore_previous = previous.with_name(f".{previous.name}.{os.getpid()}.rollback")
            restore_previous.symlink_to(os.path.relpath(old_previous, previous.parent))
            os.replace(restore_previous, previous)
        elif previous.is_symlink():
            previous.unlink()
        subprocess.run(["systemctl", "restart", service], check=False)
        raise SystemExit("activation_failed_rolled_back")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("build", "verify", "brain", "activate"):
        raise SystemExit(__doc__)
    if len(sys.argv) not in ((4, 5) if sys.argv[1] == "activate" else (4,)):
        raise SystemExit(__doc__)
    if sys.argv[1] == "activate":
        activate(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) == 5 else "lifeos-buzz-mcp")
    else:
        full = git("rev-parse", "--verify", f"{sys.argv[2]}^{{commit}}").decode().strip()
        sys.exit({"build": build, "verify": verify, "brain": brain}[sys.argv[1]](full, sys.argv[3]))
