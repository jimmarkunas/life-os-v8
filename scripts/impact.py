"""What a change to a file touches, in two short lists. Reads only; standard library only.

  python3 scripts/impact.py <repository folder> <file> [<file> ...]

Change or check now: the files that import it, the files that run or ship it (workflows, deploy files, release lists; also
by a stage name, `python -m runner stage`), the JSON lists that hold an operation it defines or three names of another of its
tables, and the module its functions are handed to. For a workflow: what it runs, the config.txt beside that, and the JSON lists
that hold it. Every such file is listed, files named together on the command line first. Tests to run: at most 5, tests that
import it directly first, and how many more were left out. Each line gives its reason. A registry or a document is never named because it mentions a Python file, and a test is never named for a long
chain of imports before the near ones. A link that leads out of the folder is not read."""

import argparse
import ast
import pathlib
import re
import sys

TESTS_MAX = 5
NOT_SEEN = "files found only by a pattern at run time (glob), names built at run time, stages started from inside Python"
SKIP = {".git", ".claude", ".worktrees", "node_modules", "venv", ".venv", "__pycache__", "site-packages", "build", "dist", ".tox"}
SHIP_DIRS = (".github/", "deploy/", "gateway/")  # where a file is run or shipped from
SHIP_SUFFIX = {".yml", ".yaml", ".sh", ".service", ".timer", ".txt", ".toml", ".cfg"}
SHIP_NAMES = {"Dockerfile", "Makefile"}
RUNS = re.compile(r"(?:-m[ \t]+([\w.]+)|python3?[ \t]+([\w./-]+\.py))(?:[ \t]+([\w-]+))?")  # a module or a file, and a stage


def _files(root):
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if not SKIP & set(rel.parts) and p.is_file() and p.resolve().is_relative_to(root):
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
        self._uses, self._trees, self._names, self._stages = {}, {}, {}, {}

    def tree(self, rel):
        """The parsed file, or None. Parsed once."""
        if rel not in self._trees:
            try:
                self._trees[rel] = ast.parse(_read(self.root, rel))
            except (SyntaxError, ValueError):
                self._trees[rel] = None
        return self._trees[rel]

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
        out, tree, names = {}, self.tree(frm), {}  # names: every imported name -> the file it comes from
        pkg = _key(frm).split(".")
        if not frm.endswith("__init__.py"):
            pkg = pkg[:-1]
        aliases = {}  # an alias bound by `import a.b as x` or `from a import b` -> the file, to count x.name uses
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
                        names[a.asname or a.name] = f
        for node in ast.walk(tree) if tree else ():
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in aliases:
                f = aliases[node.value.id]
                out[f] = out.get(f, 0) + 1
        self._uses[frm], self._names[frm] = out, {**names, **aliases}
        return out

    def importers(self, target):
        """{file: names used}: every Python file that imports `target` directly (or names it, for a file that is not Python)."""
        if not target.endswith(".py"):  # a script or data file: a Python file that names its path or file name
            base = target.rsplit("/", 1)[-1]
            needles = [n for n in (target, base) if len(n) >= 8]
            return {f: 1 for f in self.py if any(n in _read(self.root, f) for n in needles)}
        return {f: u[target] for f in self.py if f != target for u in [self.uses(f)] if target in u}

    def handed(self, target):
        """{file: the file that does it}: modules that are given `target` or a function of it in a call, to use later."""
        out = {}
        for frm in self.importers(target) if target.endswith(".py") else ():
            names = self._names[frm]

            def passed(node, later=False, names=names):
                if isinstance(node, ast.Name):
                    return names.get(node.id) == target
                if isinstance(node, ast.Call) and not later:  # its result is given, not the function
                    return any(passed(n) for n in [*node.args, *node.keywords])
                return any(passed(n, later or isinstance(node, ast.Lambda)) for n in ast.iter_child_nodes(node))

            for node in ast.walk(self.tree(frm)) if not _is_test(frm) else ():
                if isinstance(node, ast.Call):
                    root = node.func.value if isinstance(node.func, ast.Attribute) else node.func
                    to = names.get(root.id) if isinstance(root, ast.Name) else None
                    if to and to not in (target, frm) and any(passed(n) for n in [*node.args, *node.keywords]):
                        out.setdefault(to, frm)
        return out

    def listed(self, target):
        """JSON files that hold an operation of the target's `OPS` table, three names of another of its tables, or the workflow itself."""
        tables = []  # (names, how many of them a file must hold)
        for node in (getattr(self.tree(target), "body", ()) if target.endswith(".py") else ()):
            if isinstance(node, ast.Assign):
                ids = [t.id for t in node.targets if isinstance(t, ast.Name) and t.id.isupper()]
                names = {str(k.value) for k in getattr(node.value, "keys", ()) if isinstance(k, ast.Constant)}
                if ids:
                    tables.append(([n for n in names if len(n) >= 8], 1 if "OPS" in ids else 3))
        if target.startswith(SHIP_DIRS) and target.endswith((".yml", ".yaml")):
            tables = [([target.rsplit("/", 1)[-1]], 1)]
        found = []
        for f in self.files:
            if f.endswith(".json") and not f.startswith("tests/"):
                text = _read(self.root, f)
                if any(sum(bool(re.search(f'"{re.escape(n)}(?:"|::)', text)) for n in names) >= least for names, least in tables):
                    found.append(f)
        return found

    def stages(self, runner):
        """{stage: files} from a table in `runner`: "stage": call("dotted.module") or "stage": function that imports them."""
        if runner not in self._stages:
            tree, out = self.tree(runner), {}
            here = {n.name: n for n in getattr(tree, "body", ()) if isinstance(n, ast.FunctionDef)}
            for node in ast.walk(tree) if tree else ():
                for k, v in zip(node.keys, node.values) if isinstance(node, ast.Dict) else ():
                    files = []
                    if isinstance(v, ast.Call) and v.args and isinstance(v.args[0], ast.Constant):
                        files = [self.by_key.get(v.args[0].value)]
                    elif isinstance(v, ast.Name) and v.id in here:
                        for n in ast.walk(here[v.id]):
                            if isinstance(n, ast.ImportFrom) and not n.level:
                                files += [self.by_key.get(f"{n.module}.{a.name}") or self.by_key.get(n.module) for a in n.names]
                    if isinstance(k, ast.Constant) and any(files):
                        out.setdefault(k.value, [f for f in files if f])
            self._stages[runner] = out
        return self._stages[runner]

    def runs(self, ship):
        """The Python files a workflow or deploy file runs; a known stage stands for the runner that starts it."""
        out = []
        for mod, path, stage in RUNS.findall(_read(self.root, ship)):
            f = self.by_key.get(mod) or (path if path in self.py else None)
            if f:
                out += self.stages(f).get(stage) or [f]
        return list(dict.fromkeys(out))

    def shippers(self, target):
        """Files of the workflow, deploy and release folders that name the file or its module, or run it by a stage name."""
        needles = {target, _key(target)} if target.endswith(".py") else {target}
        out = []
        for f in self.files:
            name = f.rsplit("/", 1)[-1]
            if f == target or not (f.startswith(SHIP_DIRS) or name in SHIP_NAMES):
                continue
            if "." + f.rsplit(".", 1)[-1] in SHIP_SUFFIX or name in SHIP_NAMES:
                text = _read(self.root, f)
                if any(re.search(r"(?<![\w./-])" + re.escape(n) + r"(?![\w/-])", text) for n in needles if n) or target in self.runs(f):
                    out.append(f)
        return out


def impact(root, targets):
    """-> {first: [(file, reason)], tests: [(file, reason)], tests_left}."""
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
        for f in repo.shippers(t):
            if f not in first:
                first[f] = ((2, 0), "runs or ships " + t.rsplit("/", 1)[-1])
        name = t.rsplit("/", 1)[-1]
        if not t.endswith(".py") and t.startswith(SHIP_DIRS):
            for f in repo.runs(t):
                first.setdefault(f, ((2, 1), name + " runs it"))
                notes = f.rpartition("/")[0] + "/config.txt"
                if notes in repo.files:
                    first.setdefault(notes, ((2, 2), "settings of code that " + name + " runs"))
        for f in repo.listed(t):
            first.setdefault(f, ((2, 2), "holds an entry for " + name))
        for f, by in repo.handed(t).items():
            first.setdefault(f, ((2, 3), f"is given {name} by {by.rsplit('/', 1)[-1]}"))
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
        "first": [(f, v[1]) for f, v in shown],
        "tests": [(f, v[1]) for f, v in ordered[:TESTS_MAX]],
        "tests_left": max(0, len(ordered) - TESTS_MAX),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(prog="impact", description=__doc__.split("\n", 1)[0])
    ap.add_argument("root", help="repository folder")
    ap.add_argument("files", nargs="+", help="file paths relative to the folder")
    args = ap.parse_args(argv)
    out = impact(args.root, args.files)
    for title, key in (("change or check now", "first"), ("tests to run", "tests")):
        print(f"{title}:")
        for f, why in out[key]:
            print(f"  {f}: {why}")
        if not out[key]:
            print("  none")
        if key == "tests" and out["tests_left"]:
            print(f"  ... {out['tests_left']} more left out")
    print("Not seen: " + NOT_SEEN)
    return 0


if __name__ == "__main__":
    sys.exit(main())
