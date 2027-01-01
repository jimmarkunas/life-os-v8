"""Ask numbered questions of one private, unswitched release folder. This process has no login, no network and no expected words: reader.py reads for
it and counts, lock.py judges. What it writes is only what the release answered."""

import email.message
import io
import json
import os
import re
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


def plain(name):
    """A ref, source name, or fixed word; never emit free text from a result."""
    if str(name).startswith(("memory:", "history:")):
        return str(name).split(":")[0] + ":"
    return name if name is None or re.fullmatch(r"[A-Za-z0-9_:/.-]{1,80}|[a-z ]{1,30}", str(name)) else "?"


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
    unread = answer.get("could_not_read") or (answer.get("check") or {}).get("could_not_read") or []
    names = unread.get("first", []) if isinstance(unread, dict) else unread
    print(json.dumps({"id": q["id"], "seconds": round(time.monotonic() - started, 2), "status": re.sub(r"[^A-Za-z0-9_]", "_", status)[:40],
                      "results": len(rows) if isinstance(rows, list) else int("error" not in answer), "unread": [plain(name) for name in names][:10]}))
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
    print(json.dumps({"index_pass": plain(read)}))
    if read not in ("ok", "partial"):
        raise SystemExit("the index was not read")
    scope = sorted(state["host"].scope(CALLER))
    if not scope or WITHHELD & set(scope):
        raise SystemExit("scope_wrong")
    print(json.dumps({"caller": CALLER, "workspaces": scope}))
    answers = ask(lambda op, args: brain_host.run(op, args, state), json.loads(Path(questions).read_text()))
    with open(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(answers, file, ensure_ascii=False)


if __name__ == "__main__":
    main(*sys.argv[1:4])
    sys.stdout.flush()
    os._exit(0)  # the index thread is left where it is; its copy is deleted by the outer run
