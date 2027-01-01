"""The feature check: one feature's frozen private questions, asked of the release that is live now. Started as root by `run.sh feature`.

  run.sh feature <ticket of the feature> <who wrote the set> <builder> [<builder> ...]

The set is features/<ticket>.json in /var/lib/lifeos-release-lock, in the form of the questions.json there; an answer that stands in Jim's memories has
the page "memory", and one memory must hold all its expected words. It is frozen by its hash: a changed set is another set, and every record names the
one it asked. Each question is asked once and judged as the lock judges. The record is one more line of RESULTS, which the gateway reads before a feature's ticket may close: names, hashes and numbers only.
Limits: as for the lock, whoever is root can write a record, and the writer and the builders are who the starter says they are."""

import importlib.util
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("real_run_lock", HERE / "lock.py")
lock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lock)
RESULTS = Path("/var/lib/lifeos-feature-results/results.jsonl")  # root writes it, the gateway's user reads it (jira_ticket.py)


def live(code):
    """The release that runs now, when it is this folder."""
    if lock.LINKS["gateway"].resolve() != Path(code).resolve():
        lock.refuse("another release is live than the one that is asked")
    return Path(code).resolve()


def frozen(feature):
    return lock.roots(lock.HOME / "features" / f"{feature}.json").read_bytes()


def hidden(feature):
    """The set's file and its folder, when no one but root can read them: the builder must not have seen the questions."""
    for path in (lock.HOME / "features", lock.HOME / "features" / f"{feature}.json"):
        if os.lstat(lock.roots(path)).st_mode & 0o077:
            lock.refuse(f"{path.name} can be read or entered by others than root, so the builder may have seen the questions")


def distinct(asked):
    """Forty different facts: no two questions ask the same thing, and no two look for the same expected words."""
    said = [json.dumps([q["tool"], q["args"]], sort_keys=True, ensure_ascii=False).casefold() for q in asked]
    found = [tuple(sorted({word.casefold().strip() for word in q["expect"]})) for q in asked]
    if len(set(said)) != len(asked) or len(set(found)) != len(asked):
        lock.refuse("two questions of the set ask the same thing or look for the same words, so they are not distinct facts")


def prepare(run, code, feature, writer, *builders):
    """Before the run: look at the set, and give the run its questions without the answers."""
    if not re.fullmatch(r"LOS8-[0-9]{1,6}", feature):
        lock.refuse("name the feature by its LOS8 ticket")
    if lock.same(writer, builders):
        lock.refuse("name who wrote the set and who built the feature; the writer is no builder")
    hidden(feature)
    text, code = frozen(feature), live(code)
    with lock.copies(run) as (index, sections):
        asked = lock.questions(text, index, sections, free=("memory",))
    distinct(asked)
    lock.keep(f"{run}/record.json", {"feature": feature, "release": code.name, "folder": lock.whole(lock.files(code)), "set": lock.hashlib.sha256(text).hexdigest(),
                                     "writer": writer, "builders": builders})
    lock.keep(f"{run}/asked.json", [{**{key: q[key] for key in ("id", "tool", "args")}, "once": True} for q in asked])


def parts(answer):
    """Each object in an answer, the answer first."""
    if isinstance(answer, dict):
        yield answer
    for one in answer.values() if isinstance(answer, dict) else answer if isinstance(answer, list) else ():
        yield from parts(one)


def right(question, answer):
    """As the lock judges. Most answers bring some memory along, so for the page "memory" one of them must hold the expected words itself."""
    held = [json.dumps(one, ensure_ascii=False).casefold() for one in parts(answer) if one.get("source") == "memory"]
    return lock.right(question, answer) and (question["page"] != "memory" or any(all(word.casefold() in said for word in question["expect"]) for said in held))


def confirmed(answer):
    """Each part of an answer that it calls confirmed and does not itself call replaced, without what it lists as a conflict or as a claim of its own."""
    return [json.dumps({key: said for key, said in one.items() if key not in ("conflicts", "record_claims")}, ensure_ascii=False).casefold()
            for one in parts(answer) if one.get("basis") == "confirmed" and not one.get("superseded_by")]


def wrongly(question, answer):
    """Whether this answer calls a wrong value confirmed: one of the question's forbidden words. A question without any cannot tell, so there a wrong answer
    that calls anything confirmed counts."""
    words = [word.casefold() for word in question.get("forbid", [])]
    return not right(question, answer) and any(not words or any(word in said for word in words) for said in confirmed(answer))


def record(run, code):
    """After the run: judge its answers outside the code that gave them, and add the numbers."""
    kept = json.loads(Path(run, "record.json").read_text())
    with open(os.open(Path(run, "out", "answers.json"), os.O_RDONLY | os.O_NOFOLLOW)) as file:
        answers = {one["id"]: one["answer"] for one in json.load(file)}
    text = frozen(kept["feature"])
    if kept["set"] != lock.hashlib.sha256(text).hexdigest() or kept["folder"] != lock.whole(lock.files(live(code))):
        lock.refuse("the questions or the folder changed during the run")
    asked = json.loads(text)
    line = kept | {"asked": len(asked), "right": sum(right(q, answers.get(q["id"])) for q in asked),
                   "wrongly_confirmed": sum(wrongly(q, answers.get(q["id"])) for q in asked), "at": lock.now_utc().isoformat()}
    if not RESULTS.exists():
        RESULTS.parent.mkdir(exist_ok=True)
        RESULTS.touch()
        RESULTS.parent.chmod(0o755)  # run.sh keeps everything else to root
        RESULTS.chmod(0o644)
    lock.add(line, lock.roots(lock.roots(RESULTS.parent) / RESULTS.name))
    print(json.dumps(line))


if __name__ == "__main__":
    job, rest = (sys.argv[1:2] or [""])[0], sys.argv[2:]
    if not (job == "prepare" and len(rest) >= 5 or job == "record" and len(rest) == 2):
        raise SystemExit(__doc__)
    for path in [HERE, HERE / "feature.py", *(HERE / name for name in lock.PARTS), *HERE.parents]:
        lock.roots(path)
    {"prepare": prepare, "record": record}[job](*rest)
