"""The release stage: what runs where, what a release would change, and who may start one. It reads; a chat releases."""

import hashlib
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

from connector import naming, outside, store, work

PACKED = "v8_agents.py"  # in ~/.lifeos/bin, as the next two: every connector/*.py in one zip file, made by connector/install-connector
ON_MAC = {"connector/start-agent": "start-agent", "connector/install-connector": "install-connector"}
NOT_RUN = re.compile(r"(?:tests|docs|skills|scripts|\.github)/.*|[^/]+\.md|LICENSE|\.gitignore")  # files that no target runs
LIVE_GATEWAY, REFRESH, CLEANUP, SMOKE = "the live Edge Gateway", "the four-hour refresh", "the nightly Notion cleanup", "the test target"
FOLDERS = {LIVE_GATEWAY: "/opt/lifeos-buzz-mcp/releases/{}", REFRESH: "/opt/lifeos-graph-refresh/current",
           CLEANUP: "/opt/lifeos-notion-fixer/current", SMOKE: "v8-acceptance/app/releases/{}"}  # on the server; {} is the commit that the program itself names
RUNS = (  # a file -> every place that runs it, with its path there; "" when it only goes into the build, so that only the commit can be read
    (r"brain/.+", {LIVE_GATEWAY: r"vendor/\g<0>", REFRESH: r"vendor/\g<0>"}),
    (r"gateway/files/(.+)", {LIVE_GATEWAY: r"\1"}),
    (r"gateway/(?:__init__\.py|release\.py|base\.txt|packages\.txt|\w+\.grants\.json)", {LIVE_GATEWAY: ""}),
    (r"notion/(fixer\.py)|deploy/(notion-fixer\.conf|lifeos-notion-fixer\.service)", {CLEANUP: r"\1\2"}),
    (r"deploy/v8-fixer-install\.sh", {CLEANUP: ""}),
    (r"deploy/(?:lifeos-agent-advance\.(?:service|timer)|LOS8-50-agent-advance\.md)", {SMOKE: ""}),  # source-only until the later Oracle install
    (r"deploy/(?:lifeos-real-run\.(?:path|service)|v8-real-run-install\.sh)", {SMOKE: ""}),  # installed by hand, after Jim's yes
    (r"smoke/.+|deploy/(?:lifeos-v8-test\.service|v8-(?:ship|test-deploy|test-rollback)\.sh)", {SMOKE: r"\g<0>"}))
RELEASER = "app-cc2"  # its fixed job in AGENTS.md; only when its chat is closed, the builder releases
PROVEN_FIRST = ("brain/", "gateway/files/")  # V8's own code there is released only after a passed run on real data (LOS8-44), as the lock itself says
LOCK = "/opt/lifeos-release-lock/lock.py"  # on the server, root's own copy
LOCK_PARTS = ("lock.py", "run.sh", "ask.py", "reader.py")
NO_RECORD = ("its release changes code of V8 (brain/ or gateway/files/), and there is no real-data record: the lock has no PASS of the last 24 hours "
             "for the gateway folder of this commit")
ABOUT_RELEASE = re.compile(r"(?is)(?=.*(?:gateway|refresh))(?=.*(?:releas|deploy|switch|roll(?:ed|ing)? ?back))")
REFRESH_RAN = "/var/lib/lifeos-graph-refresh/brain-sources.json"  # written when the brain's load is done, and only then
REFRESH_MAX = 540  # seconds the refresh's unit gives that load: one that ended later than this after the switch began after it


def running(pr, revision):
    """Read what really runs. -> True and what was read, False and what runs instead, or None and why nothing could be read. Only ever reads."""
    import zipfile  # here, not above: it would slow down every hook
    names = [one["path"] for one in pr.get("files") or []]
    if not names or len(names) != pr.get("changedFiles"):
        return None, "GitHub did not list every changed file"
    names = [name for name in names if not NOT_RUN.fullmatch(name)]
    if not names:
        return False, "nothing in this change runs anywhere, so no running revision can prove it"
    proofs = []
    after = tree(revision)
    if after is None:
        return None, "GitHub could not be read for the changed files"
    for name in (name for name in names if name.startswith("connector/")):
        part = re.fullmatch(r"connector/\w+\.py", name)
        program = PACKED if part else ON_MAC.get(name)
        if not program:
            return False, f"{name} has no known place where it runs"
        path = Path.home() / ".lifeos" / "bin" / program
        try:
            body = whole = path.read_bytes()
            if part:
                with zipfile.ZipFile(path) as parts:
                    body = parts.read(name) if name in parts.namelist() else None
        except OSError:
            return None, f"the installed {program} could not be read"
        except zipfile.BadZipFile:
            return False, f"the installed {program} is from before the connector had parts"
        now = "gone" if body is None else hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest()  # git's own checksum of a file
        if now != after.get(name, "gone"):
            return False, f"the installed {program} is not the one of {revision[:12]}"
        proofs.append(f"{program} on the Mac, sha256 {hashlib.sha256(whole).hexdigest()}")
    if any(proof.startswith(PACKED) for proof in proofs) and store.ran([sys.executable, "-I", str(Path.home() / ".lifeos" / "bin" / PACKED), "list"], 20) is None:
        return None, f"the installed {PACKED} does not answer"
    wanted = {}
    for name in (name for name in names if not name.startswith("connector/")):
        if not places(name):
            return False, f"{name} has no known place where it runs"
        for place, path in places(name).items():
            wanted.setdefault(place, {})[name] = path
    before = tree(f"{revision}%5E1") if wanted else {}  # ^1: main just before the merge
    if before is None:
        return None, "GitHub could not be read for the changed files"
    for place, files in wanted.items():
        files = {name: path for name, path in files.items() if path}
        live, sums, why = on_server(place, list(files.values()))
        if why:
            return None, why
        if live != revision and not all(outside.github_field(f"compare/{pair}", "status") in ("ahead", "identical") for pair in (f"{revision}...{live}", f"{live}...main")):
            return False, f"{place} runs {live}, which is not known to hold {revision[:12]}"
        other = {name: now for name, now in zip(files, sums) if now != after.get(name, "gone")}
        if back := [name for name, now in other.items() if now == before.get(name, "gone")]:
            return False, f"{place} runs {live}, where {', '.join(back)} is as it was before {revision[:12]}"
        proofs.append(f"{place}, release {live}" + (f" (changed again since, so test that this change still works there: {', '.join(other)})" if other else ""))
    return True, "; ".join(dict.fromkeys(proofs))


def standing(place, revision):
    """-> the commit that a place runs, how it stands to this one in GitHub's word (ahead: it holds it and more), and "" or why that is not known."""
    live, _, why = on_server(place, [])
    status = "" if why else outside.github_field(f"compare/{revision}...{live}", "status")
    return live, status, why or ("" if status else "GitHub could not be read")


def unreleased(pr, revision):
    """Where a routine release must still put this merge. -> {place: the commit that runs there now} and "", or {} and why the connector starts none.
    A release brings all that was merged since the last one, so all of it is looked at: what Jim's standing approval leaves out waits for him."""
    targets = {one["path"]: places(one["path"]) for one in pr["files"] if not NOT_RUN.fullmatch(one["path"])}
    if not all(where and set(where) <= {LIVE_GATEWAY, REFRESH} for where in targets.values()):  # a Mac file has no place here
        return {}, "the connector releases only the Edge Gateway and the refresh"
    matches, why = lock_matches(revision)
    if not matches:
        return {}, why
    missing, after, barred, changes_code = {}, tree(revision), [], False
    for place in (place for place in (LIVE_GATEWAY, REFRESH) if any(place in where for where in targets.values())):
        live, status, why = standing(place, revision)
        if why:
            return {}, why
        if status in ("ahead", "identical"):
            continue
        if status != "behind":
            return {}, f"{place} runs {live}, which {revision[:12]} does not hold"
        before = tree(outside.github_field(f"commits/{live}", "sha"))  # the refresh names a short one
        if after is None or before is None:
            return {}, "GitHub could not be read for what the release would change"
        new = widened(live, revision) if place == LIVE_GATEWAY else []
        if new is None:
            barred.append("its release needs Jim's yes, because what it would allow could not be compared with what runs")
        elif new:
            barred.append(f"its release needs Jim's yes, because it also brings {', '.join(new[:8])}" + (f" and {len(new) - 8} more" if new[8:] else ""))
        changes_code |= any(name.startswith(PROVEN_FIRST) and place in places(name) and before.get(name) != after.get(name) for name in {*before, *after})
        missing[place] = live
    if changes_code and not proven(revision):
        barred.append(NO_RECORD)
    return ({}, "; ".join(dict.fromkeys(barred))) if barred else (missing, "")


def proven(revision):
    """Whether the lock's own verdict of the gateway folder of this commit is PASS; anything else, also no answer, is not. That folder's run covers the
    refresh too: it holds the same brain. The lock asks again when it switches."""
    matches, _ = lock_matches(revision)
    if not matches:
        return False
    folder = FOLDERS[LIVE_GATEWAY].format(revision)
    return (server(shlex.join(["python3", "-I", "-B", LOCK, "verdict", folder])) or "").strip() == "PASS"


def lock_matches(revision):
    """Compare the installed real-data lock bundle with the exact candidate in GitHub before assignment or a release effect.

    Only fixed filenames and SHA-256 values cross the SSH boundary. A missing or unreadable component fails closed.
    """
    try:
        subprocess.run(["git", "-C", str(store.ORCA_REPO), "fetch", "-q", "origin", revision], check=True, capture_output=True, timeout=60)
        candidate = {name: hashlib.sha256(subprocess.run(["git", "-C", str(store.ORCA_REPO), "show", f"{revision}:tools/real_run/{name}"],
                                                        check=True, capture_output=True, timeout=30).stdout).hexdigest()
                     for name in LOCK_PARTS}
    except (OSError, subprocess.SubprocessError):
        return False, "the candidate real-data lock bundle could not be read from GitHub"
    paths = [f"{LOCK.rsplit('/', 1)[0]}/{name}" for name in LOCK_PARTS]
    said = server("sha256sum -- " + shlex.join(paths))
    actual = {}
    for line in (said or "").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (/opt/lifeos-release-lock/(?:lock\.py|run\.sh|ask\.py|reader\.py))", line)
        if match:
            actual[match.group(2).rsplit("/", 1)[1]] = match.group(1)
    if set(actual) != set(LOCK_PARTS):
        return False, "the installed real-data lock bundle could not be read completely"
    changed = [name for name in LOCK_PARTS if actual[name] != candidate[name]]
    return (not changed, "" if not changed else "the installed real-data lock differs from the candidate in " + ", ".join(changed))


def live_truth(pr, revision):
    """Current release facts: GitHub merge/main, the lock's exact candidate lifecycle, and artifact readback.

    The lifecycle comes only from the lock's safe event summary, None where that cannot be read; `rejected` is the lock's own verdict.
    """
    main = outside.github_field("git/ref/heads/main", "object")
    main = main.get("sha") if isinstance(main, dict) else None
    if not re.fullmatch(r"[0-9a-f]{40}", str(main or "")):
        main = None
    merged = bool((pr.get("mergeCommit") or {}).get("oid") == revision)
    staged = server(shlex.join(["python3", "-I", "-B", LOCK, "status", FOLDERS[LIVE_GATEWAY].format(revision)]))
    try:
        lifecycle = json.loads(staged or "")
        if lifecycle.get("commit") != revision:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        lifecycle = None
    verdict = (server(shlex.join(["python3", "-I", "-B", LOCK, "verdict", FOLDERS[LIVE_GATEWAY].format(revision)])) or "").strip()
    known = (lambda name: bool(lifecycle.get(name))) if lifecycle else (lambda _: None)
    verified, evidence = running(pr, revision) if merged else (False, "candidate is not merged")
    live, live_why = live_gateway()
    artifact = artifact_manifest(LIVE_GATEWAY, live) if live else None
    return {"revision": revision, "main": main, "divergence": (outside.github_field(f"compare/{revision}...{main}", "status") if main else None),
            "runtime_revision": live or None,
            "runtime_divergence": outside.github_field(f"compare/{live}...{main}", "status") if live and main else None,
            "artifact_manifest": artifact, "runtime_read_error": live_why,
            "merged": merged, "staged": known("staged"), "started": known("started"),
            "rejected": verdict == "FAIL" if verdict in ("PASS", "FAIL", "NONE") else None,
            "released": known("released"), "live_verified": bool(verified) and known("live_verified") if lifecycle else None,
            "evidence": evidence if verified else ""}


def report(pr, revision):
    """`live_truth` in one line, for the task's note and the ticket; "" for a change that neither the gateway nor the refresh runs."""
    if not any({LIVE_GATEWAY, REFRESH} & set(places(one["path"])) for one in pr.get("files") or []):
        return ""
    try:
        got = live_truth(pr, revision)
    except Exception:  # noqa: BLE001  a report never holds up the line
        return f"Release truth of {revision[:12]}: could not be read."
    states = ", ".join(f"{name.replace('_', '-')} {'unknown' if got[name] is None else 'yes' if got[name] else 'no'}"
                       for name in ("merged", "staged", "started", "rejected", "released", "live_verified"))
    live, files = got["runtime_revision"], got["artifact_manifest"]
    runs = f"{live[:12]}, against which main is {got['runtime_divergence'] or 'unknown'}" if live else "unknown"
    read = f"{files['file_count']} files, sha256 {files['sha256'][:12]}" if files else "its files unknown"
    return (f"Release truth of {revision[:12]}: {states}; the live Edge Gateway runs {runs} ({read}); main is {str(got['main'] or 'unknown')[:12]}. "
            "Staged and started are of the gateway folder only.")


def artifact_manifest(place, revision):
    """Actual file paths and SHA-256 values read from one deployed artifact, or None when the manifest is incomplete."""
    if place not in FOLDERS or not re.fullmatch(r"[0-9a-f]{40}", str(revision or "")):
        return None
    folder = FOLDERS[place].format(revision)
    said = server(f"cd {shlex.quote(folder)} && find . -type f ! -path '*/__pycache__/*' -exec sha256sum -- {{}} + | LC_ALL=C sort")
    files = []
    for line in (said or "").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (\./[A-Za-z0-9_./-]+)", line)
        if not match:
            return None
        files.append({"path": match.group(2)[2:], "sha256": match.group(1)})
    if not files:
        return None
    files.sort(key=lambda one: one["path"])
    manifest = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    return {"file_count": len(files), "sha256": hashlib.sha256(manifest).hexdigest(), "files": files}


def widened(live, revision):
    """What a gateway release of `revision` allows that the one of `live` does not, or changes where that cannot be told, by name; None when the two
    cannot be compared. Both are made by the gateway/release.py of the one that runs, without V7's other files: those are compared by their sha256. A
    new release.py is never run here: it stops before that. What V8's own code does with a login's rows is not seen: PROVEN_FIRST stops its changes."""
    def git(*words):
        return subprocess.run(["git", "-C", str(store.ORCA_REPO), *words], check=True, capture_output=True, timeout=60).stdout
    def made(commit):
        maker = {"__name__": "release", "__file__": str(store.ORCA_REPO / "gateway" / "release.py")}
        exec(program, maker)
        mine, (old, v7) = maker["own"](commit), maker["base"](git("show", f"{commit}:gateway/base.txt").decode())
        whole = maker["granted"](commit, {**{path: maker["frozen"](old, path, v7[path]) for path in maker["ACCESS"] if path not in mine}, **mine})
        sums = {**v7, **{path: hashlib.sha256(body).hexdigest() for path, body in mine.items()}}
        return whole, sums, v7.keys() - mine.keys()
    try:
        git("fetch", "-q", "origin")
        other = [name for name in ("gateway/release.py", "gateway/packages.txt", "tools/real_run") if git("ls-tree", live, name) != git("ls-tree", revision, name)]
        if "gateway/release.py" in other:
            return other
        program = git("show", f"{live}:gateway/release.py")
        (was, old, v7), (now, new, newer) = made(live), made(revision)
        rows = more(*({path: json.loads(body) for path, body in whole.items() if path.endswith(".json")} for whole in (was, now)))
    except (Exception, SystemExit):  # whatever stops a release stops this too
        return None
    fixed = v7 | newer | {path for path in {*old, *new} if "credential" in path.lower()}
    return other + sorted(path for path in fixed if old.get(path) != new.get(path)) + rows


def more(before, after, at=""):
    """Where `after` adds to `before` or changes it, by name. Less is no more: a row taken out, one that is revoked now or ends earlier. Nor is a summary."""
    def named(row):
        return str(row.get("id") or row.get("name") or [row.get(key) for key in ("principal", "tool", "action", "alias")]) if isinstance(row, dict) else str(row)
    key = at.rpartition(" ")[2]
    if before == after or key == "revoked" and after is True:
        return []
    if key == "expires" and isinstance(before, str) and isinstance(after, str) and len(before) == len(after) and after < before:
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        return [one for name in sorted({*before, *after} - {"summary"}) for one in (
            more(before[name], after[name], f"{at} {name}".strip()) if name in before and name in after else [f"{at} {name}".strip()])]
    if not (isinstance(before, list) and isinstance(after, list)):
        return [at]
    found = []
    for row in (row for row in after if row not in before):
        same = [one for one in before if named(one) == named(row)]
        found += more(same[0], row, f"{at} {named(row)}") if len(same) == 1 and isinstance(row, dict) else [f"{at} {named(row)}"]
    return found


def release_first(flow):
    """Why no release may start now, or "". One at a time, also when somebody asked for one by hand: nothing starts while the releaser has any task or
    is in a turn, or while any open task speaks of a release. After one that did not go through, nothing
    is released by itself until what it should have brought is live."""
    for one in work.all_tasks():
        its = one.get("flow") or {}
        if one.get("answer_to") or its.get("stage") == "release" and its["pr"] == flow["pr"]:  # its own: `hand` finds it
            continue
        if work.is_open(one) and (one["name"] == RELEASER or its.get("stage") == "release"
                                   or its.get("stage") != "close" and ABOUT_RELEASE.match(f"{one['task']} {one.get('text', '')}")):  # a close task only tells of one
            return f"waiting: {one['task']} with {one['name'].upper()} comes first"
        if its.get("stage") == "release" and one["state"] != "sent" and not one.get("flow_next"):
            if one.get("flow_due"):
                return f"waiting: what {one['task']} did is not read yet"
            if any(standing(place, its["merge"])[1] not in ("ahead", "identical") for place in its["where"]):
                return f"held: {one['task']} did not go through; find the cause first"
    return f"waiting: {RELEASER.upper()} is in a turn" if naming.turning(naming.window(RELEASER)) else ""


def releasers(flow):
    """Who may release this, one chat and no second choice while that one can be asked. Never a chat that judged it."""
    judged = {one["name"] for one in work.all_tasks() if one["task"].startswith((f"review-{flow['pr']}-", f"proof-{flow['pr']}-"))}
    if RELEASER not in judged and (naming.live(naming.window(RELEASER)) or work.startable(RELEASER)):
        return [RELEASER]
    return [name for name in writer(flow) if name not in judged]


def places(name):
    """{each place that runs this file: its path there}, or {} when none is known. The Mac's own files are in ON_MAC."""
    return next(({place: found.expand(path) for place, path in where.items()} for form, where in RUNS if (found := re.fullmatch(form, name))), {})


def tree(commit):
    """{path: git's checksum} of the whole repository at a commit, or None."""
    rows = outside.github_field(f"git/trees/{commit}?recursive=1", "tree")
    return {row["path"]: row["sha"] for row in rows} if rows else None


def on_server(place, paths):
    """What one place runs: its commit, git's checksum of each file there ("gone" when there is none) and "", or why it could not be read."""
    live, why = {LIVE_GATEWAY: live_gateway, SMOKE: test_target}.get(place, lambda: ("", ""))()
    if why:
        return "", [], why
    command = f"cd {FOLDERS[place].format(live)} && pwd -P"
    if paths:
        command += f" && for f in {shlex.join(paths)}; do if test -e \"$f\"; then git hash-object --no-filters \"$f\"; else echo gone; fi; done"
    if place == REFRESH:
        command += f" && stat -c %Y {FOLDERS[place]} {REFRESH_RAN}"  # when it was switched, when it last ended a load
    said = (server(command) or "").split()
    release = re.search(r"[0-9a-f]{7,40}$", said[0]) if len(said) == 1 + len(paths) + 2 * (place == REFRESH) else None
    if not release:
        return "", [], f"{place} could not be read on the server"
    if place == REFRESH and int(said[-1]) < int(said[-2]) + REFRESH_MAX:
        return "", [], f"{place} has not run since it was switched to {release[0]}"
    return live or release[0], said[1:1 + len(paths)], ""


def live_gateway():
    """The commit that the live Edge Gateway says it was released from."""
    said, why = outside.edge("buzz_capabilities")
    live = str((said.get("server") or {}).get("release") or "")
    return (live, "") if re.fullmatch(r"[0-9a-f]{40}", live) else ("", f"{LIVE_GATEWAY}'s release could not be read ({why or 'it names no full commit'})")


def server(command):
    """What one reading command prints on the server, over the login of deploy/v8-ship.sh; None when it failed, "" when no address is set."""
    try:
        host = re.search(r"^V8_TEST_HOST=([A-Za-z0-9][A-Za-z0-9._-]{0,63})$", (store.ORCA_REPO / ".v8" / "ship.env").read_text(encoding="utf-8"), re.MULTILINE)
    except OSError:
        host = None
    return store.ran(["/usr/bin/ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "--", host.group(1), command], 20) if host else ""


def test_target():
    """The revision that the test target says it runs: the health question of deploy/v8-ship.sh and nothing else of it."""
    said = server("curl -s --max-time 5 -w '\\n%{http_code}' http://127.0.0.1:18910/health")
    if said == "":
        return "", "the test target's address is not set on this Mac"
    body, _, code = (said or "").rpartition("\n")
    if code.strip() != "200":
        return "", f"the test target's health answer is {'HTTP ' + code.strip() if code.strip().isdigit() else 'missing'}"
    said = store.parsed(body)
    live = said.get("sha") if isinstance(said, dict) and said.get("ok") is True else ""
    return (live, "") if re.fullmatch(r"[0-9a-f]{40}", str(live)) else ("", "the test target's health answer names no full revision")


def writer(flow):
    """The builder's own chat; when it is closed, its name only if a task can open that chat again. Unfinished work never moves to another."""
    chat = naming.chat_of(flow["session"])
    if naming.live(chat):
        return [chat["name"]] if chat.get("name") else []
    return [flow["builder"]] if work.startable(flow["builder"]) and not naming.live(naming.window(flow["builder"])) else []
