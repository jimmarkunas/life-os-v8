"""The Test workspace: the four tools of this release over a few made-up texts, for the chats that prove a ticket.

The gateway's `test_brain` calls ask(). It runs this file in a short process of its own with no environment, so with no
login, no path of the live index or the lookup log, and none of the gateway's memory: a real text cannot be reached from
here, and nothing made up can reach a real answer. A `test_brain` grant is no `brain_find` grant, so Host.scope never
counts it. What this does not prove: the logins, the model behind the vectors, AuraDB, Honcho and the refresh."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
from datetime import date
from pathlib import Path

SECONDS = 20
LIST, TABLE = "a" * 32, "b" * 32  # the made-up source list
LONG, PLAIN, OLD = "madeup-long-non-latin-0001", "madeup-long-english-0001", "madeup-old-task-note-0001"  # every line is numbered, so that a gap shows
_FOREIGN = str.maketrans("0123456789 ", "٠١٢٣٤٥٦٧٨٩\u00a0")  # so that no character of that text is ASCII
FILES = {
    LONG: ("Made-up kite notes, not Latin", "".join(f"Строка {n:04} — воздушный змей летит над морем… " for n in range(1, 601)).translate(_FOREIGN)),
    PLAIN: ("Made-up kite notes, English", "\n".join(f"Line {n:04}: the made-up kite flies over the sea." for n in range(1, 601))),
    OLD: ("Made-up old note on a task", "KITE-1 status: To Do"),  # older than the task's owner record, which says Done
}
TASK = {"id": "Personal/Task:00000000000000aa", "kind": "Task", "ws": "Personal", "key": "00000000000000aa", "ticket": "KITE-1", "name": "Mend the made-up kite"}
RECORDS = {  # area -> the same record: an old copy, and the one that now holds
    "gi4-real-v1": {**TASK, "status": "To Do", "source": "todoist:made-up", "source_version": "2026-01-05"},
    "v8-brain-v1": {**TASK, "status": "Done", "source": "jira:made-up", "source_version": "2026-03-09"},
}
MEMORIES = [
    {"text": "Made-up decision: the kite is blue.", "source": "made up", "day": "2026-03-09", "id": "m2", "status": "in force"},
    {"text": "Made-up decision: the kite is red.", "source": "made up", "day": "2026-01-05", "id": "m1", "status": "replaced"},
]
_ONE = threading.Lock()  # one such process at a time


def ask(args):
    """In the gateway: one call of `tool`, answered by the process below; refused with the same fixed words."""
    from brain.contract import TOOLS, Refused

    if args.get("tool") not in TOOLS:
        raise Refused("BAD_QUERY")
    given = {k: v for k, v in args.items() if k in TOOLS[args["tool"]][1]}
    if any(needed and k not in given for k, (_, needed) in TOOLS[args["tool"]][1].items()):
        raise Refused("BAD_QUERY")
    if not _ONE.acquire(timeout=SECONDS):
        raise Refused("TIMEOUT")
    try:
        command = [sys.executable, "-I", "-B", str(Path(__file__).resolve())]
        with tempfile.TemporaryDirectory() as folder:  # its index of this one call; gone once the process has ended
            done = subprocess.run(command, input=json.dumps([args["tool"], given]).encode(), stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=SECONDS, env={}, cwd=folder, check=True)  # fmt: skip
        answer = json.loads(done.stdout)
    except subprocess.TimeoutExpired:
        raise Refused("TIMEOUT") from None
    except (OSError, ValueError, subprocess.CalledProcessError):
        raise Refused("SOURCE_UNAVAILABLE") from None
    finally:
        _ONE.release()
    if "refused" in answer:
        raise Refused(answer["refused"])
    return {"workspace": "Test", "characters": len(json.dumps(answer)), "answer": answer}


class Host:
    """brain/contract.py's Host over the texts above. In here they count as Personal, the workspace that has a memory."""

    sources_page = LIST

    def __init__(self, folder):
        self.folder = folder
        with sqlite3.connect(self.sections()) as db:  # V7's section file, empty
            db.executescript("CREATE TABLE node (id, kind, parent, out, edited); CREATE TABLE page (id, edited);"
                             "CREATE TABLE passage (id, page, vector); CREATE VIRTUAL TABLE words USING fts5 (title, heading, text)")  # fmt: skip

    def scope(self, caller):
        return frozenset({"Personal"})

    def aura(self, statement, ns, ws="", after="", limit=0):
        if "WsLoad" in statement:
            return [{"ns": area, "load": 1} for area in RECORDS]
        return [{"p": RECORDS[ns]}] if "(n:WsRecord)" in statement and (ws, after) == ("Personal", "") else []

    def embed(self, text, query):
        vector = [0.0] * 768  # by the words alone
        for word in text.casefold().replace(".", " ").replace(":", " ").split():
            vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % 768] += 1.0
        return vector

    def notion(self, path, body=None):
        rich = lambda text: [{"plain_text": text}]
        if path == f"pages/{LIST}":
            return {"id": LIST, "properties": {"t": {"type": "title", "title": rich("V8 brain source list")}}}
        if path.startswith(f"blocks/{LIST}/"):
            return {"results": [{"id": TABLE, "type": "table"}]}
        if path.startswith(f"blocks/{TABLE}/"):
            rows = [("Ref", "What", "Workspace", "Use"), *((f"drive:{ident}", title, "Personal", "text") for ident, (title, _) in FILES.items())]
            return {"results": [{"table_row": {"cells": [rich(cell) for cell in row]}} for row in rows]}
        raise LookupError

    def drive(self, file_id):
        title, text = FILES[file_id]
        return {"title": title, "edited": "2026-01-05" if file_id == OLD else "2026-03-09", "text": text}

    def jira(self, path, params):
        return {"issues": [], "isLast": True}

    def calendar(self, start, end):
        return []

    def memory(self, caller, what):
        return MEMORIES[:1]

    def memory_history(self, caller, what):
        return MEMORIES

    def sections(self):
        return f"{self.folder}/sections.db"

    def state_dir(self):
        return self.folder

    def today(self):
        return date.today().isoformat()


def _main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from brain import contract, server, sources

    sources.SOURCES_MARK = hashlib.sha256(LIST.encode()).hexdigest()[:16]  # in this process only
    op, args = json.load(sys.stdin)
    host = Host(os.getcwd())
    try:
        answer = server.run(op, {**args, "_client": "test"}, {"host": host, "index": server.text.index(host)})
    except contract.Refused as refusal:
        answer = {"refused": refusal.reason}
    print(json.dumps(answer))


if __name__ == "__main__":
    _main()
