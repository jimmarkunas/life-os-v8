"""What a change to a file touches, in two short lists. Reads only; standard library only.

  python3 scripts/impact.py <repository folder> <file> [<file> ...]

Change or check now: the files that import it, the files that run or ship it (workflows, deploy files, release lists, a
stage name of a dispatcher), what a named workflow or script runs, the JSON registries that list it by name, and a module
it is handed to at run time. At most 10, files named together on the command line first. Tests to run: at most 5, tests
that import it directly first. Each line gives its reason; each list says how many more were left out. A registry or a
document is never named for a mere mention, and a test is never named for a long chain of imports before the near ones."""

import argparse
import ast
import pathlib
import re
import sys

FIRST_MAX, TESTS_MAX = 10, 5
SKIP = {".git", ".claude", ".worktrees", "node_modules", "venv", ".venv", "__pycache__", "site-packages", "build", "dist", ".tox"}
SHIP_DIRS = (".github/", "deploy/", "gateway/")  # where a file is run or shipped from
SHIP_SUFFIX = {".yml", ".yaml", ".sh", ".service", ".timer", ".txt", ".toml", ".cfg"}
SHIP_NAMES = {"Dockerfile", "Makefile"}
RUN_SUFFIX = (".yml", ".yaml", ".sh", ".service")
STAGE = re.compile(r'"([\w-]+)"\s*:\s*lazy\(\s*"([\w.]+)"')  # a dispatcher's table: stage name -> module
RUNS = re.compile(r"\bpython[\d.]*(?:[ \t]+-[A-Za-z]+)*[ \t]+-m[ \t]+([\w.]+)(?:[ \t]+([\w-]+))?")


def _files(root):
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if p.is_file() and not SKIP & set(rel.parts):
            yield rel.as_posix()


def _read(root, rel):
    try:
        return (root / rel).read_text(errors="replace")
    except OSError:
        return ""


def _key(rel):
    """The dotted spelling of a Python file's path: a/b/c.py and a/b/c/__init__.py are both a.b.c."""
    parts = rel[:-3].split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _is_test(rel):
    name = rel.rsplit("/", 1)[-1]
    return rel.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


class Repo:
    def __init__(self, root):
        self.root = root
        self.files = list(_files(root))
        self.py = [f for f in self.files if f.endswith(".py")]
        self.by_key = {_key(f): f for f in self.py}
        self.tails = {}  # a trailing part of a dotted name -> files (two parts or more only)
        for key, f in self.by_key.items():
            parts = key.split(".")
            for i in range(1, len(parts) - 1):
                self.tails.setdefault(".".join(parts[i:]), []).append(f)
        self._uses = {}
        self._aliases = {}  # file -> {local name: the module file it stands for}
        self.stages = {}  # (dispatcher module, stage name) -> the module file it runs
        for f in self.py:
            for stage, module in STAGE.findall(_read(root, f)):
                if module in self.by_key:
                    self.stages[_key(f), stage] = self.by_key[module]

    def resolve(self, name, frm):
        """The file a dotted import name means when written in `frm`, or None."""
        if name in self.by_key:
            return self.by_key[name]
        here = frm.rsplit("/", 1)[0].replace("/", ".") if "/" in frm else ""
        if here and here + "." + name in self.by_key:  # a script next to its sibling
            return self.by_key[here + "." + name]
        hit = self.tails.get(name, [])
        return hit[0] if len(hit) == 1 else None

    def uses(self, frm):
        """{file: how many names of it `frm` uses}: what it imports directly. Parsed once."""
        if frm in self._uses:
            return self._uses[frm]
        out, text = {}, _read(self.root, frm)
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            tree = None
        pkg = _key(frm).split(".")
        if not frm.endswith("__init__.py"):
            pkg = pkg[:-1]
        aliases = self._aliases[frm] = {}  # an alias bound by `import a.b as x` or `from a import b` -> the file, to count x.name uses
        for node in ast.walk(tree) if tree else ():
            if isinstance(node, ast.Import):
                for a in node.names:
                    f = self.resolve(a.name, frm)
                    if f and f != frm:
                        out.setdefault(f, 0)
                        if a.asname:
                            aliases[a.asname] = f
            elif isinstance(node, ast.ImportFrom):
                base = (
                    ".".join(pkg[: len(pkg) - node.level + 1] + ([node.module] if node.module else []))
                    if node.level
                    else node.module
                )
                if not base:
                    continue
                f = self.resolve(base, frm)
                for a in node.names:
                    sub = self.resolve(base + "." + a.name, frm)
                    if sub and sub != frm:  # `from pkg import module`
                        out.setdefault(sub, 0)
                        aliases[a.asname or a.name] = sub
                    elif f and f != frm:
                        out[f] = out.get(f, 0) + 1
        for node in ast.walk(tree) if tree else ():
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in aliases:
                f = aliases[node.value.id]
                out[f] = out.get(f, 0) + 1
        self._uses[frm] = out
        return out

    def importers(self, target):
        """{file: names used}: every Python file that imports `target` directly (or names it, for a file that is not Python)."""
        if not target.endswith(".py"):  # a script or data file: a Python file that names its path or file name
            base = target.rsplit("/", 1)[-1]
            needles = [n for n in (target, base) if len(n) >= 8]
            return {f: 1 for f in self.py if any(n in _read(self.root, f) for n in needles)}
        return {f: u[target] for f in self.py if f != target for u in [self.uses(f)] if target in u}

    def shippers(self, target):
        """Files of the workflow, deploy and release folders that name the file, its module or `python -m <module>`."""
        needles = {target, _key(target)} if target.endswith(".py") else {target}
        needles |= {f"{runner} {stage}" for (runner, stage), f in self.stages.items() if f == target}
        out = []
        for f in self.files:
            name = f.rsplit("/", 1)[-1]
            if f == target or not (f.startswith(SHIP_DIRS) or name in SHIP_NAMES):
                continue
            if "." + f.rsplit(".", 1)[-1] in SHIP_SUFFIX or name in SHIP_NAMES:
                text = _read(self.root, f)
                if any(re.search(r"(?<![\w./-])" + re.escape(n) + r"(?![\w/-])", text) for n in needles if n):
                    out.append(f)
        return out

    def runs(self, target):
        """The modules a workflow or script runs, through a stage name too, and the settings notes beside them."""
        if not (target.startswith(SHIP_DIRS) and target.endswith(RUN_SUFFIX)):
            return {}
        out = {}
        for module, word in RUNS.findall(_read(self.root, target)):
            f = self.stages.get((module, word)) or self.resolve(module, target)
            if f:
                out[f] = (2, 0)
        for f in list(out):
            notes = (f.rsplit("/", 1)[0] + "/config.txt") if "/" in f else "config.txt"
            if notes in self.files:
                out[notes] = (2, 1)
        return out

    def registries(self, target):
        """JSON files that list the target: a module as an operation of its own name, a workflow by its file name."""
        name = target.rsplit("/", 1)[-1]
        if target.endswith(".py") and "_" in name[:-3]:  # a one-word name is too common to mean this module
            entry = re.compile(rf'"name"\s*:\s*"{re.escape(name[:-3])}"|"{re.escape(name[:-3])}"\s*:\s*"')
        elif target.startswith(".github/workflows/"):
            entry = re.compile(rf'"{re.escape(name)}(?:::[\w-]+)?"')
        else:
            return []
        return [
            f
            for f in self.files
            if f.endswith(".json") and not f.startswith(("docs/", "tests/")) and entry.search(_read(self.root, f))
        ]

    def handed_to(self, target, frm):
        """Modules that `frm` calls with something of `target` in the arguments: they use it without importing it."""
        aliases = self._aliases.get(frm, {})
        mine = {a for a, f in aliases.items() if f == target}
        if not mine:
            return []
        out = []
        for node in ast.walk(ast.parse(_read(self.root, frm))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                module = aliases.get(node.func.value.id)
                args = [*node.args, *(k.value for k in node.keywords)]
                if module and module != target and any(isinstance(n, ast.Name) and n.id in mine for a in args for n in ast.walk(a)):
                    out.append(module)
        return out


def impact(root, targets):
    """-> {first: [(file, reason)], tests: [(file, reason)], first_left, tests_left}."""
    repo = Repo(pathlib.Path(root).resolve())
    targets = [t for t in dict.fromkeys(targets)]
    missing = [t for t in targets if t not in set(repo.files)]
    if missing:
        raise SystemExit("not a file of the repository: " + ", ".join(missing))
    together = set(targets)
    first = {t: ((0, 0), "named here") for t in targets} if len(targets) > 1 else {}  # file -> (rank, reason)
    direct = {}  # every importer of a target -> [(target, names used)]
    for t in targets:
        for f, n in repo.importers(t).items():
            direct.setdefault(f, []).append((t, n))
        short = t.rsplit("/", 1)[-1]
        for f in repo.shippers(t):
            if f not in first:
                first[f] = ((2, 0), "runs or ships " + short)
        for f, rank in repo.runs(t).items():
            if f not in first:
                first[f] = (rank, ("run by " if f.endswith(".py") else "settings notes of code run by ") + short)
        for f in repo.registries(t):
            if f not in first:
                first[f] = ((2, 0), "registry that lists " + short)
        if t.endswith(".py"):
            for by in [f for f, hits in direct.items() if any(h == t for h, _ in hits) and not _is_test(f)]:
                for f in repo.handed_to(t, by):
                    if f not in first:
                        first[f] = ((3, 0, 0), f"is handed {short} by {by.rsplit('/', 1)[-1]}")
    many = len(targets) > 1
    for f, hits in direct.items():
        if f in together:
            continue
        verb = "imports" if hits[0][0].endswith(".py") else "names"
        names, used = ", ".join(t.rsplit("/", 1)[-1] for t, _ in hits[:3]), sum(n for _, n in hits)
        if _is_test(f):
            if many and len(hits) > 1:  # a test of all the files named here is part of the same change
                first[f] = ((1, -len(hits), -used), f"test that imports {len(hits)} of the files named here")
        elif f not in first or (3, -len(hits), -used) < first[f][0]:
            first[f] = (
                (3, -len(hits), -used),
                f"{verb} {names} directly" + (f" ({used} names used)" if used > 1 else ""),
            )
    shown = sorted(first.items(), key=lambda kv: (kv[1][0], kv[0]))
    tests = {}
    stems = {t.rsplit("/", 1)[-1][:-3] for t in targets if t.endswith(".py")}
    for f, hits in direct.items():
        if _is_test(f) and f not in together:
            stem = f.rsplit("/", 1)[-1][5:-3]
            rank = (-len(hits), 0 if stem in stems else 1, -sum(n for _, n in hits))
            tests[f] = (
                rank,
                ("imports " if hits[0][0].endswith(".py") else "names ")
                + ", ".join(t.rsplit("/", 1)[-1] for t, _ in hits[:3])
                + " directly",
            )
    for f in repo.py:  # a test that imports one of the direct users: a step further away
        if _is_test(f) and f not in tests and f not in together:
            via = [u for u in repo.uses(f) if u in first and not _is_test(u)]
            if via:
                tests[f] = ((1, 1, -len(via)), "imports " + via[0].rsplit("/", 1)[-1] + ", which uses a changed file")
    ordered = sorted(tests.items(), key=lambda kv: (kv[1][0], kv[0]))
    return {
        "first": [(f, v[1]) for f, v in shown[:FIRST_MAX]],
        "first_left": max(0, len(shown) - FIRST_MAX),
        "tests": [(f, v[1]) for f, v in ordered[:TESTS_MAX]],
        "tests_left": max(0, len(ordered) - TESTS_MAX),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(prog="impact", description=__doc__.split("\n", 1)[0])
    ap.add_argument("root", help="repository folder")
    ap.add_argument("files", nargs="+", help="file paths relative to the folder")
    args = ap.parse_args(argv)
    out = impact(args.root, args.files)
    for title, key, left in (("change or check now", "first", "first_left"), ("tests to run", "tests", "tests_left")):
        print(f"{title}:")
        for f, why in out[key]:
            print(f"  {f}: {why}")
        if not out[key]:
            print("  none")
        if out[left]:
            print(f"  ... {out[left]} more left out")
    return 0


if __name__ == "__main__":
    sys.exit(main())
