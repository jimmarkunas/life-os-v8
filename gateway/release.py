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
import hashlib
import io
import json
import pathlib
import re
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
_PATH = re.compile(r"(?!.*\.\.)[A-Za-z0-9_][A-Za-z0-9_./-]*")


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True).stdout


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


def release(commit, opener=urllib.request.urlopen):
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
    return granted(commit, whole) if ACCESS.keys() <= whole.keys() else whole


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


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] not in ("build", "verify", "brain"):
        raise SystemExit(__doc__)
    full = git("rev-parse", "--verify", f"{sys.argv[2]}^{{commit}}").decode().strip()
    sys.exit({"build": build, "verify": verify, "brain": brain}[sys.argv[1]](full, sys.argv[3]))
