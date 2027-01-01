"""Ask numbered questions of one private, unswitched release folder. It does not know the expected words: lock.py judges, outside this process."""

import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CALLER = "claude"
WITHHELD = {"TGP"}


def plain(name):
    """A ref, source name, or fixed word; never emit free text from a result."""
    if str(name).startswith(("memory:", "history:")):
        return str(name).split(":")[0] + ":"
    return name if name is None or re.fullmatch(r"[A-Za-z0-9_:/.-]{1,80}|[a-z ]{1,30}", str(name)) else "?"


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
    return {"id": q["id"], "answer": answer}


def ask(call, questions):
    """Each question twice: all at once, then alone."""
    with ThreadPoolExecutor(len(questions)) as pool:
        together = list(pool.map(lambda q: one(call, q), questions))
    return together + [one(call, q) for q in questions]


def main(out):
    from lifeos.platform import brain_host

    host, rows = brain_host.Host, {"graph": 0, "memories": 0}

    def counted(name, source):
        real = getattr(host, name)

        def read(*args, **kwargs):
            result = real(*args, **kwargs)
            rows[source] += len(result) if isinstance(result, list) else 0
            return result
        setattr(host, name, read)

    for name, source in (("aura", "graph"), ("memories", "memories"), ("memory", "memories")):
        counted(name, source)
    held = Path(os.environ["CREDENTIALS_DIRECTORY"])
    environ = dict(os.environ) | {file.name.upper(): file.read_text().strip() for file in held.iterdir() if file.name != "questions"}
    own = host.scope
    host.scope = lambda self, caller: own(self, caller) - WITHHELD
    host.after_index = lambda self: None  # the quarterly goals job never runs here
    brain_host.wire(environ)
    state, deadline = brain_host.STATE, time.monotonic() + 400
    if state.get("server") is None or not state["warm"].wait(400):
        raise SystemExit("the brain did not start")
    while "index" not in state and time.monotonic() < deadline:  # the first pass took 168 s on the server
        time.sleep(0.5)
    read = (state.get("index") or {}).get("status", "not ended")
    print(json.dumps({"index_pass": plain(read)}))
    if read not in ("ok", "partial"):
        raise SystemExit("the index was not read")
    scope = sorted(state["host"].scope(CALLER))
    if not scope or WITHHELD & set(scope):
        raise SystemExit("scope_wrong")
    print(json.dumps({"caller": CALLER, "workspaces": scope}))
    answers = ask(lambda op, args: brain_host.run(op, args, state), json.loads((held / "questions").read_text()))
    with open(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump({"answers": answers, "rows": rows}, file, ensure_ascii=False)


if __name__ == "__main__":
    main(sys.argv[1])
    sys.stdout.flush()
    os._exit(0)  # the index thread is left where it is; its copy is deleted by the outer run
