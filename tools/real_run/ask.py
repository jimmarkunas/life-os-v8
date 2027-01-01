"""Ask numbered questions of one private, unswitched release folder. This process has no login, no network and no expected words: reader.py reads for
it and counts, lock.py judges. What it writes is only what the release answered."""

import email.message
import io
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
import urllib.response
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CALLER = "claude"
WITHHELD = {"TGP"}


# The same words as lock.py keeps: this file runs beside the release under test without it. A test holds the two to one list.
UNREAD = ("embedding", "memory", "v8 index", "notion sections", "v8 records", "checked records", "source states")
MARKS = {"are stale": "stale rows", "refresh state unknown": "refresh state", "rows of the source list": "source list", "the last index pass": "index pass",
         "a part of the graph": "graph", "the evidence of this answer": "evidence"}
NAMES = frozenset((  # the brain's answer states and fixed codes, and the classes of error a call raises
    "ok", "empty", "partial", "NOT_ALLOWED", "BAD_QUERY", "UNKNOWN_KIND", "UNKNOWN_FIELD", "UNKNOWN_LINK", "UNKNOWN_REF", "TOO_DEEP",
    "SOURCE_UNAVAILABLE", "TIMEOUT", "NOT_LOADED", "Refused", "BrainError", "TimeoutError", "ConnectionError", "OSError", "URLError", "HTTPError",
    "RuntimeError", "ValueError", "TypeError", "KeyError", "IndexError", "AttributeError", "AssertionError", "JSONDecodeError", "OperationalError",
    "DatabaseError", "ImportError", "ModuleNotFoundError", "FileNotFoundError", "PermissionError", "MemoryError", "RecursionError", "not ended"))
REFS = ("jira", "notion", "drive", "gmail", "calendar", "granola", "github", "memory", "history")
WORKSPACES = ("Personal", "Bytalos", "TGP")
STOPS = ("the brain did not start", "the index was not read", "scope_wrong")
SAID = None  # where our own lines go once the release's prints go nowhere


def token(value):
    """A status or the name of an error from NAMES. The release under test writes it and holds the private data, so no other word is kept."""
    return value if isinstance(value, str) and value in NAMES else "other"


def unread(name):
    name = str(name)
    scheme, colon, _ = name.partition(":")
    marked = [word for mark, word in MARKS.items() if mark in name]
    return name if name in UNREAD else marked[0] if marked else f"a {scheme} ref" if colon and scheme in REFS else "other"


def say(**line):
    print(json.dumps(line), file=SAID, flush=True)


def through(path):
    """urlopen, by way of reader.py."""
    def urlopen(request, data=None, timeout=20, **_):
        if isinstance(request, str):
            request = urllib.request.Request(request, data)
        body = request.data or b""
        asked = {"method": request.get_method(), "url": request.full_url, "headers": dict(request.header_items()), "timeout": timeout, "size": len(body)}
        with socket.socket(socket.AF_UNIX) as line:
            line.settimeout(timeout + 5)
            line.connect(path)
            line.sendall(json.dumps(asked).encode() + b"\n" + body)
            with line.makefile("rb") as reply:
                said = json.loads(reply.readline() or b'{"code": 0, "headers": {}, "size": 0}')
                got = reply.read(said["size"])
        headers = email.message.Message()
        for name, value in said["headers"].items():
            headers[name] = value
        if not said["code"]:
            raise urllib.error.URLError("unreachable")
        if said["code"] >= 400:
            raise urllib.error.HTTPError(request.full_url, said["code"], "", headers, io.BytesIO(got))
        return urllib.response.addinfourl(io.BytesIO(got), headers, request.full_url, said["code"])
    return urlopen


def one(call, q):
    started = time.monotonic()
    try:
        answer = call(q["tool"], {**q["args"], "_client": CALLER})
        status = str(answer.get("status", "ok"))
    except Exception as error:  # noqa: BLE001  an error can carry private source text
        answer, status = {"error": type(error).__name__}, str(getattr(error, "reason", type(error).__name__))
    rows = answer.get("rows", answer.get("passages"))
    lost = answer.get("could_not_read") or (answer.get("check") or {}).get("could_not_read") or []
    names = lost.get("first", []) if isinstance(lost, dict) else lost
    say(id=q["id"], seconds=round(time.monotonic() - started, 2), status=token(status),
        results=len(rows) if isinstance(rows, list) else int("error" not in answer),
        unread=[unread(name) for name in names][:10] if isinstance(names, list) else ["other"])
    return {"id": q["id"], "answer": answer, "seconds": round(time.monotonic() - started, 2), "status": status}


def ask(call, questions):
    """Each question twice: all at once, then alone. One of the feature check (`once`) only alone."""
    with ThreadPoolExecutor(len(questions)) as pool:
        together = list(pool.map(lambda q: one(call, q), [q for q in questions if not q.get("once")]))
    return together + [one(call, q) for q in questions]


def main(line, questions, out):
    urllib.request.urlopen = through(line)  # before the release is loaded: its clients take it as their default
    from lifeos.platform import brain_host

    host = brain_host.Host
    own = host.scope
    host.scope = lambda self, caller: own(self, caller) - WITHHELD
    host.after_index = lambda self: None  # the quarterly goals job never runs here
    brain_host.wire(dict(os.environ))
    state, deadline = brain_host.STATE, time.monotonic() + 400
    brain = getattr(state.get("server"), "STATE", {})  # brain/server.py keeps its own: `warm` and `index` are there, not in the gateway's
    if "warm" not in brain or not brain["warm"].wait(400):
        raise SystemExit("the brain did not start")
    while "index" not in brain and time.monotonic() < deadline:  # the first pass took 168 s on the server
        time.sleep(0.5)
    read = (brain.get("index") or {}).get("status", "not ended")
    say(index_pass=token(read))
    if read not in ("ok", "partial"):
        raise SystemExit("the index was not read")
    scope = sorted(state["host"].scope(CALLER))
    if not scope or WITHHELD & set(scope):
        raise SystemExit("scope_wrong")
    say(caller=CALLER, workspaces=[w for w in WORKSPACES if w in scope])
    answers = ask(lambda op, args: brain_host.run(op, args, state), json.loads(Path(questions).read_text()))
    with open(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(answers, file, ensure_ascii=False)


if __name__ == "__main__":
    # The release holds the private data and prints what it likes, and the journal can be read without root: only `say` is heard.
    SAID = os.fdopen(os.dup(1), "w")
    nowhere = os.open(os.devnull, os.O_WRONLY)
    os.dup2(nowhere, 1)
    os.dup2(nowhere, 2)
    code = 1
    try:
        main(*sys.argv[1:4])
        code = 0
    except SystemExit as stop:
        say(stopped=stop.code if stop.code in STOPS else "other")
    except BaseException as error:  # noqa: BLE001 - a traceback can carry private text
        say(stopped=token(type(error).__name__))
    os._exit(code)  # the index thread is left where it is; its copy is deleted by the outer run
