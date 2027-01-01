"""Run numbered questions against one private, unswitched release folder. Full answers stay in the private run folder."""

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

CALLER = "claude"
WITHHELD = {"TGP"}
TOOLS = ("brain_map", "brain_find", "brain_search", "brain_read")
META = ".lifeos-release.json"


def folder_hash(root, metadata):
    digest = hashlib.sha256()
    for path in sorted(Path(root).rglob("*")):
        if path.is_symlink():
            raise SystemExit("release_folder_untrusted")
        if path.is_dir() or path.relative_to(root).as_posix() == META:
            continue
        if not path.is_file():
            raise SystemExit("release_folder_untrusted")
        name, data = path.relative_to(root).as_posix().encode(), path.read_bytes()
        digest.update(len(name).to_bytes(4, "big"))
        digest.update(name)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    raw = {key: value for key, value in metadata.items() if key != "folder_sha256"}
    encoded = json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()
    digest.update(b"\0manifest\0")
    digest.update(len(encoded).to_bytes(8, "big"))
    digest.update(encoded)
    return digest.hexdigest()


def plain(name):
    """A ref, source name, or fixed word; never emit free text from a result."""
    if str(name).startswith(("memory:", "history:")):
        return str(name).split(":")[0] + ":"
    return name if name is None or re.fullmatch(r"[A-Za-z0-9_:/.-]{1,80}|[a-z ]{1,30}", str(name)) else "?"


def one(call, q):
    started = time.monotonic()
    try:
        answer = call(q["tool"], {**q.get("args", {}), "_client": CALLER})
        status = str(answer.get("status", "ok"))
    except Exception as error:  # noqa: BLE001  an error can carry private source text
        answer, status = {"error": type(error).__name__}, str(getattr(error, "reason", type(error).__name__))
    text = json.dumps(answer, ensure_ascii=False)
    rows = answer.get("rows", answer.get("passages"))
    unread = answer.get("could_not_read") or (answer.get("check") or {}).get("could_not_read") or []
    line = {
        "id": q["id"],
        "seconds": round(time.monotonic() - started, 2),
        "status": re.sub(r"[^A-Za-z0-9_]", "_", status)[:40],
        "results": len(rows) if isinstance(rows, list) else int("error" not in answer),
        "could_not_read": unread.get("count", 0) if isinstance(unread, dict) else len(unread),
    }
    if unread:
        line["unread"] = [plain(name) for name in (unread.get("first", []) if isinstance(unread, dict) else unread)][:10]
    for key, want in (("expect", True), ("forbid", False)):
        if q.get(key):
            held = sum(word.casefold() in text.casefold() for word in q[key])
            line[key] = f"{held}/{len(q[key])} " + ("PASS" if held == (len(q[key]) if want else 0) else "FAIL")
    if any(str(line.get(key, "")).endswith("FAIL") for key in ("expect", "forbid")) and isinstance(rows, list):
        line["order"] = [[plain(row.get("ref") or row.get("id")), plain(row.get("basis")),
                          plain((row.get("older_than") or {}).get("ref"))] for row in rows[:10]]
    return line, answer


def ask(call, questions):
    if not isinstance(questions, list) or not questions or any(not isinstance(q, dict) for q in questions):
        raise SystemExit("question_malformed")
    if len({str(q.get("id")) for q in questions}) != len(questions):
        raise SystemExit("question_malformed")
    for q in questions:
        if (not isinstance(q, dict) or not re.fullmatch(r"[A-Za-z0-9_-]{1,12}", str(q.get("id", ""))) or
                q.get("tool") not in TOOLS or not (q.get("expect") or q.get("forbid")) or
                any(not isinstance(q.get(key, []), list) or any(not isinstance(item, str) for item in q.get(key, []))
                    for key in ("expect", "forbid"))):
            raise SystemExit("question_malformed")
    together, results = threading.Barrier(len(questions)), {}

    def at_once(n, q):
        together.wait()
        results[n] = one(call, q)

    threads = [threading.Thread(target=at_once, args=(n, q)) for n, q in enumerate(questions)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    got = [("at_once", results[n], n) for n in range(len(questions))]
    got += [("alone", one(call, q), n) for n, q in enumerate(questions)]
    lines = [{"run": run, "number": n + 1, **line} for run, (line, _), n in got]
    answers = [{"run": run, "id": line["id"], "answer": answer} for run, (line, answer), _ in got]
    outcomes = []
    for number in range(len(questions)):
        check = [line for line in lines if line["number"] == number + 1]
        passed = len(check) == 2 and all(
            line["status"] in {"ok", "empty"} and line["could_not_read"] == 0 and
            all(str(line.get(key, "")).endswith("PASS") for key in ("expect", "forbid") if questions[number].get(key))
            for line in check
        )
        outcomes.append({"number": number + 1, "result": "PASS" if passed else "FAIL"})
    return lines, answers, outcomes


def main(out, summary_out):
    code = Path("/run/d01-code")
    metadata = json.loads((code / META).read_text(encoding="utf-8"))
    if folder_hash(code, metadata) != metadata.get("folder_sha256"):
        raise SystemExit("release_folder_hash_mismatch")
    from lifeos.platform import brain_host

    source_reads = {name: {"reads": 0, "rows": 0} for name in ("graph", "memories")}
    aura, memories, memory = brain_host.Host.aura, brain_host.Host.memories, brain_host.Host.memory

    def counted_aura(host, *args, **kwargs):
        result = aura(host, *args, **kwargs)
        source_reads["graph"]["reads"] += 1
        source_reads["graph"]["rows"] += len(result) if isinstance(result, list) else 0
        return result

    def counted_memories(host, *args, **kwargs):
        result = memories(host, *args, **kwargs)
        if host._honcho is not None:
            source_reads["memories"]["reads"] += 1
            source_reads["memories"]["rows"] += len(result) if isinstance(result, list) else 0
        return result

    def counted_memory(host, *args, **kwargs):
        result = memory(host, *args, **kwargs)
        caller = args[0] if args else kwargs.get("caller", "")
        if host._honcho is not None and "Personal" in host.scope(caller):
            source_reads["memories"]["reads"] += 1
            source_reads["memories"]["rows"] += len(result) if isinstance(result, list) else 0
        return result

    brain_host.Host.aura = counted_aura
    brain_host.Host.memories = counted_memories
    brain_host.Host.memory = counted_memory
    held = Path(os.environ["CREDENTIALS_DIRECTORY"])
    environ = dict(os.environ) | {file.name.upper(): file.read_text().strip() for file in held.iterdir() if file.name != "questions"}
    own = brain_host.Host.scope
    brain_host.Host.scope = lambda self, caller: own(self, caller) - WITHHELD
    brain_host.Host.after_index = lambda self: None
    brain_host.wire(environ)
    state = brain_host.STATE
    if state.get("server") is None:
        raise SystemExit("brain_did_not_start")
    if not state["warm"].wait(180):
        raise SystemExit("index_warm_timeout")
    deadline = time.monotonic() + 180
    while "index" not in state and time.monotonic() < deadline:
        time.sleep(0.05)
    index_state = state.get("index") or {}
    if index_state.get("status") != "ok":
        raise SystemExit("index_read_failed")
    index = sqlite3.connect(f"file:{brain_host.STATE['host'].state_dir()}/text.sqlite?mode=ro", uri=True, timeout=5)
    index_rows = int(index.execute("SELECT count(*) FROM passage").fetchone()[0])
    index.close()
    source_reads["index"] = {"reads": 1, "rows": index_rows}
    scope = sorted(state["host"].scope(CALLER))
    if not scope or WITHHELD & set(scope):
        raise SystemExit("scope_wrong")
    print(json.dumps({"caller": CALLER, "workspaces": scope}))
    lines, answers, outcomes = ask(lambda op, args: brain_host.run(op, args, state), json.loads((held / "questions").read_text()))
    with open(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(answers, file, ensure_ascii=False)
    summary = {"commit": metadata["commit"], "folder_sha256": metadata["folder_sha256"],
               "source_reads": source_reads, "questions": outcomes}
    with open(os.open(summary_out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(summary, file, sort_keys=True, separators=(",", ":"))
    for line in lines:
        print(json.dumps(line))
    print(json.dumps({"source_reads": source_reads, "question_results": outcomes}))


if __name__ == "__main__":
    import sys

    main(sys.argv[1], sys.argv[2])
    sys.stdout.flush()
    os._exit(0)  # the index thread is left where it is; its copy is deleted by the outer run
