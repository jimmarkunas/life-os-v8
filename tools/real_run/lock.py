"""The real-data lock: the one step on Oracle that switches the gateway or the refresh to another release folder. Run as root.

  lock.py check <folder that runs> <new folder> [gateway|refresh]   # only says what `switch` would decide
  lock.py staged   # the oldest release folder that waits for a run, or nothing; run.sh asks it inside UNIT until none is left
  lock.py verdict <folder>   # PASS, FAIL or NONE: what VERDICTS says of exactly this folder; anyone may ask, it changes nothing
  lock.py switch gateway|refresh <new folder>   # the whole step: decide, arm the way back, switch, restart, look at the health, undo when it is bad
  lock.py confirm <new folder>                  # the last step of a gateway release: still healthy, Hermes too, so the armed way back is called off
  lock.py back gateway|refresh <folder that runs>   # to the folder before it, without asking for a run; the armed way back does this by itself

It compares two folders, never commits. When no file of brain/, and no file that the brain uses, differs, nothing more is asked. Otherwise the
last run of run.sh on the new folder must have passed within FRESH, and the history here must say so. For the refresh, which no run starts, the run
of the gateway folder with the same brain counts; another changed file that its brain uses is refused. The folder that ran before is always let back.

HOME belongs to root alone: questions.json is the agreed private set, runs.jsonl every run ever started and how it ended (only added to), before-*.json
the way back. A question is {"id", "tool", "args", "expect": [words], "forbid": [words], "page": ref}; the page is where its answer stands, the answer
must name it, and a TGP page is refused.
VERDICTS is all of that which others may read: folder fingerprint, PASS or FAIL, and when the run ended. Only the lock writes it.
A run is started by the server alone: UNIT, which a folder put into releases/ starts. It takes no name from anyone, and only a run inside it is
recorded or counts, so no chat's word says who ran it.
Limits: whoever is root can move the link by hand, write the history or fake that unit.
Every job but `check` and `verdict` works only from a folder that root alone can change, as /opt/lifeos-release-lock."""

import ast
import contextlib
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE, HOME = Path(__file__).resolve().parent, Path("/var/lib/lifeos-release-lock")
VERDICTS = Path("/var/lib/lifeos-release-verdicts.json")  # beside HOME, which only root can open
LINKS = {"gateway": Path("/opt/lifeos-buzz-mcp/current"), "refresh": Path("/opt/lifeos-graph-refresh/current")}
TOOLS = ("brain_map", "brain_find", "brain_search", "brain_read")
SOURCES = ("index", "graph", "memories")
LEAST, FRESH = 8, timedelta(hours=24)  # questions; the age of a run that still counts
TURN = Path("/run/lock/lifeos-buzz-release.lock")  # the one that V7's release steps take too
GATEWAY, HERMES = "lifeos-buzz-mcp", ("hermes-eval-backend", "hermes-eval-buzz")
UNIT = "lifeos-real-run.service"  # deploy/ of life-os-v8
TRIES = 2  # runs on one folder within FRESH: a FAIL is tried once more, not forever
UNTIL = date(2027, 3, 31)  # Jim: "Yes real-data runs", Jan 1 2027 (LOS8-59); after this day the server starts none


def refuse(why):
    raise SystemExit(f"refused: {why}")


def roots(path):
    """This path, when only root can change it."""
    try:
        about = os.lstat(path)
    except OSError:
        refuse(f"{path} is not there, or not for you to read")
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


PARTS = ("lock.py", "run.sh", "ask.py", "reader.py")


def own():
    """sha256 of the lock itself: a record counts only for the lock that it was made with."""
    return whole({name: hashlib.sha256((HERE / name).read_bytes()).hexdigest() for name in PARTS})


def now_utc():
    return datetime.now(timezone.utc)


def unproven(record, agreed):
    """Why this run does not prove its folder, or ""."""
    if record.get("by") != UNIT:
        return "the server itself did not start that run"
    if "ended" not in record:
        return "the last run on it did not end"
    results, began, ended = record["results"], *(datetime.fromisoformat(record[at]) for at in ("began", "ended"))
    if not began <= ended <= now_utc() or now_utc() - ended > FRESH:
        return f"the last run on it ended {record['ended']}, which is not within {FRESH.total_seconds() / 3600:.0f} hours"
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
    return ""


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
        past = history()
        agreed = hashlib.sha256(roots(HOME / "questions.json").read_bytes()).hexdigest()
    except (OSError, ValueError, SystemExit) as error:
        refuse(f"{what}, and the history of real runs cannot be read ({error})")
    key, want = ("folder", whole(sums)) if place == "gateway" else ("brain", whole(brain(sums)))
    if not (fitting := [one for one in past if one[key] == want]):
        refuse(f"{what}, and no run on real data is recorded for exactly this {key}")
    if why := unproven(fitting[-1], agreed):
        refuse(f"{what}, and {why}")
    return f"{what}, and the last run on real data passed"


def history():
    """Every run in the order it was started, with its end when it has one."""
    runs = {}
    for line in roots(HOME / "runs.jsonl").read_text().splitlines():
        one = json.loads(line)
        runs.setdefault(one["run"], {}).update(one)
    return list(runs.values())


def add(line, path=None):
    """One more line of the history, or of another such file; what stands there is never touched."""
    with open(path or roots(HOME / "runs.jsonl"), "a") as file:
        file.write(json.dumps(line, sort_keys=True) + "\n")
        file.flush()
        os.fsync(file.fileno())


def keep(path, what):
    """Write it whole or not at all."""
    new = Path(f"{path}.new")
    new.write_text(json.dumps(what, sort_keys=True))
    os.replace(new, path)


def tell(folder, verdict):
    """Put this folder's verdict where others may read it, or take the old one away when `verdict` is None."""
    said = json.loads(roots(VERDICTS).read_text()) if VERDICTS.exists() else {}
    said.pop(folder, None)
    keep(VERDICTS, said | ({folder: verdict} if verdict else {}))
    os.chmod(VERDICTS, 0o644)  # run.sh's umask would hide it


def verdict(folder):
    """A PASS older than a run may be counts no more."""
    want = whole(files(folder))
    said = json.loads(roots(VERDICTS).read_text()).get(want) if VERDICTS.exists() else None
    fresh = said and timedelta() <= now_utc() - datetime.fromisoformat(said["ended"]) <= FRESH
    print(said["result"] if fresh else "NONE")


def system(*words):
    return subprocess.run(["systemctl", *words], capture_output=True, timeout=120).returncode == 0


def healthy():
    """The gateway runs and refuses a caller without a login."""
    try:
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8787/mcp", b"{}"), timeout=10).close()
    except urllib.error.HTTPError as error:
        return error.code == 401 and system("is-active", "--quiet", GATEWAY)
    except OSError:
        pass
    return False


@contextlib.contextmanager
def turn():
    """One release step at a time."""
    with open(TURN, "a") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


def point(place, folder):
    """Move the link, and have the gateway run from there. -> whether it is healthy."""
    temporary = LINKS[place].with_name("current.new")
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(Path("releases") / folder.name)
    os.replace(temporary, LINKS[place])
    if place == "refresh":  # its timer starts it
        return True
    system("restart", GATEWAY)
    time.sleep(5)
    return healthy()


def guard(new):
    return f"buzz-release-rollback-{new.name}"


def arm(new):
    """In ten minutes the gateway goes back by itself, unless `confirm` came first."""
    subprocess.run(["systemd-run", f"--unit={guard(new)}", "--on-active=10min", "--collect", "/usr/bin/python3", "-I", str(HERE / "lock.py"), "back", "gateway",
                    str(new)], capture_output=True, timeout=60)
    if not system("is-active", "--quiet", f"{guard(new)}.timer"):
        refuse("the way back could not be armed, so nothing was switched")


def switch(place, new):
    link = LINKS[place]
    with turn():
        now, new, before = link.resolve(strict=True), Path(new).resolve(strict=True), roots(HOME) / f"before-{place}.json"
        if new.parent != link.parent / "releases":
            refuse(f"{new} is not in {link.parent}/releases")
        if now == new:
            refuse(f"{new.name} runs already")
        for path in [new, *new.rglob("*")]:
            roots(path)
        held = json.loads(roots(before).read_text()) if before.exists() else None
        why = "this folder ran before" if held == {"folder": str(new), "sha256": whole(files(new))} else decide(place, now, new)
        if place == "gateway":
            arm(new)
        keep(before, {"folder": str(now), "sha256": whole(files(now))})
        if not point(place, new):
            good = point(place, now)
            keep(before, held) if held else before.unlink()
            system("stop", f"{guard(new)}.timer")
            refuse(f"{new.name} was not healthy; {now.name} runs again and is {'healthy' if good else 'NOT healthy either'}")
    print(f"switched {place} from {now.name} to {new.name}: {why}" + "; it goes back in 10 minutes unless confirmed" * (place == "gateway"))


def back(place, runs):
    """From this folder to the one before it. Nothing happens when another one runs by now."""
    with turn():
        now = LINKS[place].resolve(strict=True)
        if now != Path(runs).resolve():
            refuse(f"{now.name} runs, so there is nothing to undo")
        held = json.loads(roots(HOME / f"before-{place}.json").read_text())
        old = Path(held["folder"])
        if old == now or old.parent != LINKS[place].parent / "releases" or held["sha256"] != whole(files(old)):
            refuse("the folder that ran before is not there as it was")
        good = point(place, old)
        if place == "gateway":
            system("restart", *HERMES)
    print(f"back from {now.name} to {old.name}: {'healthy' if good else 'NOT healthy'}")


def confirm(new):
    with turn():
        new = Path(new).resolve(strict=True)
        timer = f"{guard(new)}.timer"
        if LINKS["gateway"].resolve() != new or not healthy() or not all(system("is-active", "--quiet", name) for name in (*HERMES, timer)):
            refuse(f"{new.name} does not run, it or Hermes is not healthy, or its way back is no longer armed; an armed one stays")
        if not system("stop", timer):
            refuse("the way back could not be called off")
    print(f"confirmed {new.name}")


def filed(page, index, sections):
    """The workspaces of a page, as the brain files it: in its own index, or in V7's file of Notion sections."""
    found = {ws for (ws,) in index.execute("SELECT ws FROM doc WHERE ref = ?1 UNION SELECT ws FROM passage WHERE ref = ?1", (page,))}
    if sections and str(page).startswith("notion:"):
        ident = (page.partition(":")[2],)
        if sections.execute("SELECT 1 FROM passage WHERE page = ?", ident).fetchone():
            named = "SELECT 1 FROM words w JOIN passage p ON p.id = w.rowid WHERE words MATCH 'tgp' AND p.page = ?"
            found.add("TGP" if sections.execute(named, ident).fetchone() else "Personal")
    return found


def questions(text, index, sections=None, free=()):
    """The agreed set, or a refusal: enough questions, each with a word that only an answer can hold, and none about a page that is out of bounds.
    `free`: sources that are no page and that no index holds."""
    asked = json.loads(text)
    if len(asked) < LEAST or len({q["id"] for q in asked}) != len(asked):
        refuse(f"the set needs at least {LEAST} questions, each with its own id")
    for n, q in enumerate(asked, 1):
        words, said = q.get("expect") or [], json.dumps(q["args"], ensure_ascii=False).casefold()
        if q["tool"] not in TOOLS or not words or not all(isinstance(w, str) and w.strip() for w in [*words, *q.get("forbid", [])]):
            refuse(f"question {n} needs one of the four tools and at least one expected word")
        if any(word.casefold() in said for word in words):
            refuse(f"question {n} says its own expected word")
        where = {"Personal"} if q.get("page") in free else filed(q.get("page"), index, sections)
        if not where or "TGP" in where:
            refuse(f"the page of question {n} is {'filed as TGP' if where else 'not in the index'}, so the question does not belong in the set")
    return asked


def names(answer, page):
    """Whether a value in this answer is that ref."""
    if isinstance(answer, (dict, list)):
        return any(names(one, page) for one in (answer.values() if isinstance(answer, dict) else answer))
    return answer == page


@contextlib.contextmanager
def copies(run):
    """The run's own copies of the brain's index and of V7's file of Notion sections, each None when it is not there."""
    held = [Path(run, "state", name) for name in ("brain/text.sqlite", "notion-search.db")]
    with contextlib.ExitStack() as stack:
        yield [stack.enter_context(contextlib.closing(sqlite3.connect(f"file:{file}?mode=ro", uri=True))) if file.exists() else None for file in held]


def in_unit():
    """Whether this process runs inside UNIT, by the kernel's own word; systemd refuses a second unit of an installed one's name."""
    try:
        return any(line.rpartition("/")[2] == UNIT for line in Path("/proc/self/cgroup").read_text().splitlines())
    except OSError:
        return False


def staged():
    """Print the oldest release folder that waits for a run: staged since the live one was, without a PASS that still counts, and with fewer than TRIES
    runs begun on it within FRESH. Nothing else is printed, so nothing starts."""
    live = LINKS["gateway"].resolve()
    found = [path for path in live.parent.iterdir() if re.fullmatch(r"[0-9a-f]{40}", path.name) and path.is_dir() and not path.is_symlink()]
    waiting = sorted((path for path in found if path != live and path.stat().st_ctime_ns >= live.stat().st_ctime_ns), key=lambda path: path.stat().st_ctime_ns)
    if not waiting or now_utc().date() > UNTIL:  # the move into releases/ sets that time, so the releases before the live one are left alone
        return
    past, agreed = history(), hashlib.sha256(roots(HOME / "questions.json").read_bytes()).hexdigest()
    for path in waiting:
        try:
            want = whole(files(path))
        except SystemExit:  # a folder that is no release holds up no other one
            continue
        runs = [one for one in past if one.get("by") == UNIT and one["folder"] == want and one["lock"] == own()]
        recent = sum(now_utc() - datetime.fromisoformat(one["began"]) <= FRESH for one in runs)
        if recent < TRIES and (not runs or unproven(runs[-1], agreed)):
            print(path)
            return


def prepare(run, code):
    """Before a run: look at the set and the index copy, give the run its questions without the answers, and write down that it began."""
    if not in_unit():
        refuse(f"only {UNIT} starts a run; put the release folder into releases/")
    text, sums = roots(HOME / "questions.json").read_bytes(), files(code)
    with copies(run) as (index, sections):
        asked = questions(text, index, sections)
        rows = index.execute("SELECT count(*) FROM passage WHERE ws <> 'TGP'").fetchone()[0]  # before the release can touch the copy
    began = now_utc().isoformat()
    record = {"run": f"{began} {os.getpid()}", "began": began, "folder": whole(sums), "brain": whole(brain(sums)), "lock": own(), "index": rows,
              "set": hashlib.sha256(text).hexdigest(), "count": len(asked), "by": UNIT}
    tell(record["folder"], None)  # a run that began takes the place of the one before it
    add(record)
    keep(f"{run}/record.json", record)
    keep(f"{run}/asked.json", [{key: q[key] for key in ("id", "tool", "args")} for q in asked])


def verdict_word(question, one):
    """"ok" for a real answer, `ok` or `partial`, that names its source, holds every expected word and no forbidden one; else one fixed word of why."""
    if not isinstance(one, dict) or "error" in one:
        return "error"
    if one.get("status") not in ("ok", "partial"):
        return "status"
    if not names(one, question["page"]):
        return "empty" if one.get("rows", one.get("passages")) == [] else "source"
    text = json.dumps(one, ensure_ascii=False).casefold()
    if not all(w.casefold() in text for w in question["expect"]):
        return "words"
    return "forbidden" if any(w.casefold() in text for w in question.get("forbid", [])) else "ok"


def right(question, one):
    return verdict_word(question, one) == "ok"


def given(question, answers):
    return [one["answer"] for one in answers if one["id"] == question["id"]]


def passed(question, answers):
    """Asked with others and alone: right each time."""
    said = given(question, answers)
    return len(said) == 2 and all(right(question, one) for one in said)


def record(run, code):
    """After a run: judge its answers here, outside the code that gave them, with the counts of reader.py, and keep numbers only."""
    if not in_unit():
        refuse(f"only {UNIT} judges a run")
    kept, seen = json.loads(Path(run, "record.json").read_text()), json.loads(roots(Path(run, "seen", "rows.json")).read_text())
    with open(os.open(Path(run, "out", "answers.json"), os.O_RDONLY | os.O_NOFOLLOW)) as file:
        answers = json.load(file)
    text = roots(HOME / "questions.json").read_bytes()
    if kept["set"] != hashlib.sha256(text).hexdigest() or kept["folder"] != whole(files(code)):
        refuse("the questions or the folder changed during the run")
    asked = json.loads(text)
    end = {"run": kept["run"], "results": ["PASS" if passed(q, answers) else "FAIL" for q in asked],
           # per failed question, by its number: one fixed word for each time it was asked, first with others and then alone
           "why": {str(n): [verdict_word(q, one) for one in given(q, answers)] for n, q in enumerate(asked, 1) if not passed(q, answers)},
           "rows": {"index": kept["index"], **{name: seen[name] for name in ("graph", "memories")}}, "not_a_read": seen["not_a_read"],
           "ended": now_utc().isoformat()}
    add(end)
    why = unproven(kept | end, kept["set"])
    tell(kept["folder"], {"result": "FAIL" if why else "PASS", "ended": end["ended"]})
    print(json.dumps({key: end[key] for key in ("results", "why", "rows", "not_a_read")} | {"proves": why or "yes"}))


JOBS = {"switch": (switch, 2), "back": (back, 2), "confirm": (confirm, 1), "record": (record, 2), "prepare": (prepare, 2)}
if __name__ == "__main__":
    job, rest = (sys.argv[1:2] or [""])[0], sys.argv[2:]
    if job == "check" and len(rest) in (2, 3):
        print("allowed:", decide(rest[2] if rest[2:] else "gateway", *rest[:2]))
    elif job == "staged" and not rest:
        staged()
    elif job == "verdict" and len(rest) == 1:
        verdict(*rest)
    elif job in JOBS and len(rest) == JOBS[job][1]:
        for path in [HERE, *(HERE / name for name in PARTS), *HERE.parents]:
            roots(path)  # a lock that an agent can edit is none
        JOBS[job][0](*rest)
    else:
        raise SystemExit(__doc__)
