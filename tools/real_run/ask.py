"""Runs inside the one-off unit. Asks each question all at once, then one at a time. Full answers go to a private file;
stdout gets only ids, times, statuses, counts and pass/fail, never text from an answer."""

import json
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

CALLER = "claude"
WITHHELD = {"TGP"}  # claude's login holds TGP too; it is taken away here
TOOLS = ("brain_map", "brain_find", "brain_search", "brain_read")
WITHHELD_GRAPH = "https://withheld.invalid"  # .invalid can never be registered


def plain(name):
    """A ref, a source name or a fixed word; anything else, a sentence too, is not shown. A memory ref shows as its kind only."""
    if str(name).startswith(("memory:", "history:")):
        return str(name).split(":")[0] + ":"
    return name if name is None or re.fullmatch(r"[A-Za-z0-9_:/.-]{1,80}|[a-z ]{1,30}", str(name)) else "?"


def one(call, q):
    started = time.monotonic()
    try:
        answer = call(q["tool"], {**q.get("args", {}), "_client": CALLER})
        status = str(answer.get("status", "ok"))
    except Exception as error:  # noqa: BLE001  the kind only: a message can hold private text
        answer, status = {"error": type(error).__name__}, str(getattr(error, "reason", type(error).__name__))
    text = json.dumps(answer, ensure_ascii=False)
    rows = answer.get("rows", answer.get("passages"))
    unread = answer.get("could_not_read") or (answer.get("check") or {}).get("could_not_read") or []
    line = {
        "id": q["id"],
        "s": round(time.monotonic() - started, 2),
        "status": re.sub(r"[^A-Za-z0-9_]", "_", status)[:40],
        "results": len(rows) if isinstance(rows, list) else int("error" not in answer),
        "could_not_read": unread.get("count", 0) if isinstance(unread, dict) else len(unread),
    }
    if unread:  # names of sources and refs only
        line["unread"] = [plain(name) for name in (unread.get("first", []) if isinstance(unread, dict) else unread)][:10]
    for key, want in (("expect", True), ("forbid", False)):
        if q.get(key):
            held = sum((word.casefold() in text.casefold()) for word in q[key])
            line[key] = f"{held}/{len(q[key])} " + ("PASS" if held == (len(q[key]) if want else 0) else "FAIL")
    if q.get("find") and isinstance(rows, list):  # the place of one named ref among the results; 0 when it is not there
        line["at"] = next((n for n, r in enumerate(rows, 1) if (r.get("ref") or r.get("id")) == q["find"]), 0)
    if any(str(line.get(key, "")).endswith("FAIL") for key in ("expect", "forbid")) and isinstance(rows, list):
        line["order"] = [[plain(r.get("ref") or r.get("id")), plain(r.get("basis")), plain((r.get("older_than") or {}).get("ref"))] for r in rows[:10]]
    return line, answer


def noted(result, note):
    line, answer = result
    return {**line, **note()}, answer


def warm(server, seconds=240):
    """Waits until the graph and the memory vectors are held, as the release itself marks it; else nothing is asked."""
    started = time.monotonic()
    if not server.STATE["warm"].wait(seconds):
        raise SystemExit("not_warm")
    return {"warm_s": round(time.monotonic() - started, 1), "index_pass_done": server.STATE.get("index") is not None}


def stages(server, host):
    """The stage times in ms of the last call, from the lookup log of this run's private folder."""
    server._WAITING.join()
    try:
        last = json.loads((Path(host.state_dir()) / server.LOG).read_text().splitlines()[-1])
    except (OSError, ValueError, IndexError):
        return {}
    return {"stages_ms": {re.sub(r"[^A-Za-z0-9 _-]", "_", k)[:40]: int(v) for k, v in last.get("stages", {}).items()}}


def page(server, host, ref):
    """Where the copy files one ref: its workspace, whether this run hides it, and how much of it is held. Counts only."""
    text, ident = server.text, ref.partition(":")[2]
    try:
        space = text._where(host, ref)[0]
    except Exception:  # noqa: BLE001  unknown to the index, or shut
        space = "unknown"
    held = {}
    for key, path, query, value in (
        ("sections", host.sections(), "SELECT count(*), count(vector) FROM passage WHERE page = ?", ident),
        ("sections_naming_tgp", host.sections(), "SELECT count(*) FROM words w JOIN passage p ON p.id = w.rowid WHERE words MATCH 'tgp' AND p.page = ?", ident),
        ("own_passages", os.path.join(host.state_dir(), "text.sqlite"), "SELECT count(*) FROM passage WHERE ref = ?", ref),
    ):
        try:
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
                found = db.execute(query, (value,)).fetchone()
            held[key] = list(found) if key == "sections" else found[0]
        except sqlite3.Error:
            held[key] = "unread"
    if held["sections_naming_tgp"] not in (0, "unread"):
        space = "TGP"
    return {"workspace": plain(space), "hidden": space in WITHHELD, **held}


def ask(call, questions, note=lambda: {}):
    """-> (summary lines, full answers)."""
    for q in questions:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,12}", str(q.get("id", ""))) or q.get("tool") not in TOOLS:
            raise SystemExit("question_malformed")
    together, results = threading.Barrier(len(questions)), {}

    def at_once(n, q):
        together.wait()
        results[n] = one(call, q)

    threads = [threading.Thread(target=at_once, args=(n, q)) for n, q in enumerate(questions)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    got = [("at_once", results[n]) for n in range(len(questions))] + [("alone", noted(one(call, q), note)) for q in questions]
    return [{"run": run, **line} for run, (line, _) in got], [{"run": run, "id": line["id"], "answer": a} for run, (line, a) in got]


def main(out):
    from lifeos.platform import brain_host

    held = Path(os.environ["CREDENTIALS_DIRECTORY"])
    environ = dict(os.environ) | {f.name.upper(): f.read_text().strip() for f in held.iterdir() if f.name != "questions"}
    own = brain_host.Host.scope
    brain_host.Host.scope = lambda self, caller: own(self, caller) - WITHHELD
    brain_host.Host.after_index = lambda self: None  # the goals job never runs here
    if environ.get("NEO4J_AURA_FREE_URI") == WITHHELD_GRAPH:  # the gateway takes only a Neo4j address, so it is put in here
        brain_host.graph_aura.endpoint = lambda uri: f"{WITHHELD_GRAPH}/db/withheld/query/v2"
    brain_host.wire(environ)
    state = brain_host.STATE
    if state.get("server") is None:
        raise SystemExit("brain_did_not_start")
    scope = sorted(state["host"].scope(CALLER))
    if not scope or WITHHELD & set(scope):
        raise SystemExit("scope_wrong")
    print(json.dumps({"caller": CALLER, "workspaces": scope}))
    server, host = state["server"], state["host"]
    print(json.dumps(warm(server)))
    questions = json.loads((held / "questions").read_text())
    lines, answers = ask(lambda op, args: brain_host.run(op, args, state), questions, lambda: stages(server, host))
    for q in questions:
        if q.get("find"):
            print(json.dumps({"id": q["id"], "page": page(server, host, q["find"])}))
    with open(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(answers, f, ensure_ascii=False)
    for line in lines:
        print(json.dumps(line))


if __name__ == "__main__":
    import sys

    main(sys.argv[1])
    sys.stdout.flush()
    os._exit(0)  # the index thread is left where it is; its copy is deleted next
