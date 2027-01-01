"""The real-data lock: the one step on Oracle that switches the gateway or the refresh to another release folder. Run as root.

  lock.py check <folder that runs> <new folder> [gateway|refresh]   # only says what `switch` would decide
  lock.py switch gateway|refresh <new folder>                       # in place of ln; the restart stays with the release steps

It compares two folders, never commits. When no file of brain/, and no file that the brain uses, differs, nothing more is asked. Otherwise the
last run of run.sh on the new folder must have passed, and its record here must say so. For the refresh, which no run starts, the record of the
gateway folder with the same brain counts; another changed file that its brain uses is refused. The folder that ran before is always let back.

HOME belongs to root alone: questions.json is the agreed private set, records/ what run.sh wrote, before-*.json the way back. A question is
{"id", "tool", "args", "expect": [words], "forbid": [words], "page": ref}; the page is where its answer stands, and a TGP page is refused.
Limits: whoever is root can move the link by hand or write a record, and the names of starter and authors are what the starter says they are."""

import ast
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE, HOME = Path(__file__).resolve().parent, Path("/var/lib/lifeos-release-lock")
LINKS = {"gateway": Path("/opt/lifeos-buzz-mcp/current"), "refresh": Path("/opt/lifeos-graph-refresh/current")}
TOOLS = ("brain_map", "brain_find", "brain_search", "brain_read")
SOURCES = ("index", "graph", "memories")
LEAST = 8  # questions


def refuse(why):
    raise SystemExit(f"refused: {why}")


def roots(path):
    """This path, when only root can change it."""
    about = os.lstat(path)
    if about.st_uid != 0 or stat.S_ISLNK(about.st_mode) or about.st_mode & 0o022:
        refuse(f"{path} can be changed by others than root")
    return path


def files(folder):
    """{path: sha256} of a release folder, without what Python itself adds when it runs."""
    found = {}
    for path in sorted(Path(folder).rglob("*")):
        name = path.relative_to(folder)
        if path.is_symlink():
            refuse(f"{name} is a link")
        if path.is_file() and "__pycache__" not in name.parts:
            found[name.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found or refuse(f"{folder} holds no release")


def whole(sums):
    return hashlib.sha256(json.dumps(sums, sort_keys=True).encode()).hexdigest()


def brain(sums):
    return {name: one for name, one in sums.items() if name.startswith("vendor/brain/")}


def used(folder, sums):
    """What the brain uses: all of vendor/, each module that it or its host imports, also inside a function, and each other file that one of these names."""
    todo, seen, texts = [n for n in sums if n.startswith("vendor/brain/") or n == "lifeos/platform/brain_host.py"], set(), []
    while todo:
        if (name := todo.pop()) in seen or name not in sums:
            continue
        seen.add(name)
        if not name.endswith(".py"):
            continue
        todo += [f"{folder_of}/__init__.py" for folder_of in Path(name).parents]  # Python runs these first
        texts.append((Path(folder) / name).read_text(encoding="utf-8"))
        for node in ast.walk(ast.parse(texts[-1])):
            stem = f"{node.module or ''}." if isinstance(node, ast.ImportFrom) else ""
            if stem and node.level:
                stem = ".".join([*Path(name).parts[:-node.level], stem.strip(".")]).strip(".") + "."
            for module in [stem, *(stem + one.name for one in node.names)] if isinstance(node, (ast.Import, ast.ImportFrom)) else []:
                path = module.strip(".").replace(".", "/")
                todo += [f"{path}.py", f"{path}/__init__.py"]
    text = "\n".join(texts)
    return seen | {n for n in sums if n.startswith("vendor/") or not n.endswith(".py") and Path(n).name in text}


def changed(now, new):
    """The files of the brain, or used by it, that are not the same in both folders."""
    was, will = files(now), files(new)
    return sorted(name for name in used(now, was) | used(new, will) if was.get(name) != will.get(name))


def own():
    """sha256 of the lock itself: a record counts only for the lock that it was made with."""
    return whole({name: hashlib.sha256((HERE / name).read_bytes()).hexdigest() for name in ("lock.py", "run.sh", "ask.py")})


def unproven(record, agreed):
    """Why this record does not prove its folder, or ""."""
    results = record["results"]
    if record["lock"] != own():
        return "the lock changed since that run"
    if record["set"] != agreed:
        return "that run did not ask the agreed questions"
    if len(results) < LEAST or record["count"] != len(results):
        return f"that run answered {len(results)} of at least {LEAST} questions"
    if bad := [str(n) for n, result in enumerate(results, 1) if result != "PASS"]:
        return f"question {', '.join(bad)} did not pass in the last run"
    if empty := [name for name in SOURCES if not record["rows"].get(name, 0) > 0]:
        return f"that run read nothing from: {', '.join(empty)}"
    return "the starter of that run is an author" if same(record["starter"], record["authors"]) else ""


def same(starter, authors):
    def plain(name):
        return re.sub(r"[^a-z0-9]", "", name.casefold())
    return not plain(starter) or not authors or not all(map(plain, authors)) or plain(starter) in map(plain, authors)


def decide(place, now, new):
    """-> why this switch is allowed, or a refusal."""
    why = proof(place, now, new)
    return why if not any(Path(new).rglob("__pycache__")) else refuse("the new folder holds __pycache__, which no run has looked at: delete it there")


def proof(place, now, new):
    if not (other := changed(now, new)):
        return "no file of the brain, or used by it, differs"
    sums = files(new)
    if place == "refresh" and (rest := [name for name in other if not name.startswith("vendor/brain/")]):
        refuse(f"no run on real data covers this file of the refresh: {', '.join(rest[:5])}")
    what = f"{len(other)} files of the brain, or used by it, differ ({', '.join(other[:5])})"
    try:
        records = [json.loads(roots(path).read_text()) for path in roots(HOME / "records").iterdir()]
        agreed = hashlib.sha256(roots(HOME / "questions.json").read_bytes()).hexdigest()
    except (OSError, ValueError):
        refuse(f"{what}, and the records of real runs cannot be read")
    key, want = ("folder", whole(sums)) if place == "gateway" else ("brain", whole(brain(sums)))
    if not (fitting := [one for one in records if one[key] == want]):
        refuse(f"{what}, and no run on real data is recorded for exactly this {key}")
    if why := unproven(max(fitting, key=lambda one: one["ended"]), agreed):
        refuse(f"{what}, and {why}")
    return f"{what}, and the last run on real data passed"


def keep(path, what):
    """Write it whole or not at all."""
    new = Path(f"{path}.new")
    new.write_text(json.dumps(what, sort_keys=True))
    os.replace(new, path)


def switch(place, new):
    link = LINKS[place]
    now, new, before = link.resolve(strict=True), Path(new).resolve(strict=True), roots(HOME) / f"before-{place}.json"
    if new.parent != link.parent / "releases":
        refuse(f"{new} is not in {link.parent}/releases")
    for path in [new, *new.rglob("*")]:
        roots(path)
    way_back = before.exists() and json.loads(roots(before).read_text()) == {"folder": str(new), "sha256": whole(files(new))}
    why = "this folder ran before" if way_back else decide(place, now, new)
    if now != new:
        keep(before, {"folder": str(now), "sha256": whole(files(now))})
        temporary = link.with_name("current.new")
        temporary.unlink(missing_ok=True)
        temporary.symlink_to(Path("releases") / new.name)
        os.replace(temporary, link)
    print(f"switched {place} from {now.name} to {new.name}: {why}")


def questions(text, index):
    """The agreed set, or a refusal: enough questions, each with a word that only an answer can hold, and none about a page that is out of bounds."""
    asked = json.loads(text)
    if len(asked) < LEAST or len({q["id"] for q in asked}) != len(asked):
        refuse(f"the set needs at least {LEAST} questions, each with its own id")
    for n, q in enumerate(asked, 1):
        words, said = q.get("expect") or [], json.dumps(q["args"], ensure_ascii=False).casefold()
        if q["tool"] not in TOOLS or not words or not all(isinstance(w, str) and w.strip() for w in [*words, *q.get("forbid", [])]):
            refuse(f"question {n} needs one of the four tools and at least one expected word")
        if any(word.casefold() in said for word in words):
            refuse(f"question {n} says its own expected word")
        filed = {ws for (ws,) in index.execute("SELECT ws FROM doc WHERE ref = ?1 UNION SELECT ws FROM passage WHERE ref = ?1", (q.get("page"),))}
        if not filed or "TGP" in filed:
            refuse(f"the page of question {n} is {'filed as TGP' if filed else 'not in the index'}, so the question does not belong in the set")
    return asked


def prepare(run, code, starter, *authors):
    """Before a run: look at the set and the index copy, give the run its questions without the answers, and let no older record of this folder stand."""
    if same(starter, authors):
        refuse("name who starts this run and who wrote the change; the starter is no author")
    text, sums = roots(HOME / "questions.json").read_bytes(), files(code)
    with contextlib.closing(sqlite3.connect(f"file:{run}/state/brain/text.sqlite?mode=ro", uri=True)) as index:
        asked = questions(text, index)
    record = {"folder": whole(sums), "brain": whole(brain(sums)), "lock": own(), "set": hashlib.sha256(text).hexdigest(), "count": len(asked),
              "starter": starter, "authors": authors}
    (roots(HOME / "records") / f"{record['folder']}.json").unlink(missing_ok=True)
    keep(f"{run}/record.json", record)
    keep(f"{run}/asked.json", [{key: q[key] for key in ("id", "tool", "args")} for q in asked])


def passed(question, answers):
    """Asked at once with the others and alone: each time every expected word is there and no forbidden one. `partial` alone is no failure."""
    texts = [json.dumps(one["answer"], ensure_ascii=False).casefold() for one in answers if one["id"] == question["id"]]
    return len(texts) == 2 and all(all(w.casefold() in text for w in question["expect"]) and not any(w.casefold() in text for w in question.get("forbid", []))
                                   for text in texts)


def record(run, code):
    """After a run: judge its answers here, outside the code that gave them, and keep numbers only."""
    kept, said = json.loads(Path(run, "record.json").read_text()), json.loads(Path(run, "out", "answers.json").read_text())
    text = roots(HOME / "questions.json").read_bytes()
    if kept["set"] != hashlib.sha256(text).hexdigest() or kept["folder"] != whole(files(code)):
        refuse("the questions or the folder changed during the run")
    kept["results"] = ["PASS" if passed(q, said["answers"]) else "FAIL" for q in json.loads(text)]
    with contextlib.closing(sqlite3.connect(f"file:{run}/state/brain/text.sqlite?mode=ro", uri=True)) as index:
        rows = index.execute("SELECT count(*) FROM passage WHERE ws <> 'TGP'").fetchone()[0]  # as the new brain left it
    kept["rows"] = {"index": rows, **{name: int(said["rows"][name]) for name in ("graph", "memories")}}
    kept["ended"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    keep(HOME / "records" / f"{kept['folder']}.json", kept)
    print(json.dumps({"results": kept["results"], "rows": kept["rows"], "proves": unproven(kept, kept["set"]) or "yes"}))


if __name__ == "__main__":
    job, rest = (sys.argv[1:2] or [""])[0], sys.argv[2:]
    if job == "check" and len(rest) in (2, 3):
        print("allowed:", decide(rest[2] if rest[2:] else "gateway", *rest[:2]))
    elif job in ("switch", "prepare", "record") and len(rest) >= 2:
        {"switch": switch, "prepare": prepare, "record": record}[job](*rest)
    else:
        raise SystemExit(__doc__)
