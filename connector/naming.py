"""Who is who: the names of the chats, which of them are open, and the Claude app's own chats (find, show, new, rename, reset)."""

import json
import os
import re
import subprocess
import time
import urllib.parse
from pathlib import Path

from connector import store, work

APP_NAMES = ("app-cc1", "app-cc2")
APP_FILES = Path.home() / "Library" / "Application Support" / "Claude" / "claude-code-sessions"  # the app's own record of each chat
CLAUDE = Path.home() / ".claude"  # sessions/<pid>.json of each running chat, projects/<folder>/<chat>.jsonl of each transcript
CHAT_ID = re.compile(r"local_[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
CHAT_LINK = "claude://claude.ai/epitaxy/"  # the app's own link to one chat; the app may change it, so `show` proves what happened
FOUND_MAX, FIND_BY, PROMPT_MAX = 20, 12, 5000  # rows of one answer; seconds for reading transcripts; characters of a first message
ACTIVE = 60 * 60  # a turn flag counts this long after the chat's last activity: a turn stopped by hand sends no Stop event


def window_path(name):
    return store.STATE / "windows" / f"{name}.json"


def window(name):
    return store.read(window_path(name))


def chats():
    """Every chat that got a name, open or not."""
    return store.once("chats", lambda: [chat for chat in map(store.read, sorted((store.STATE / "windows").glob("*.json"))) if chat.get("name")])


def spot(name):
    """-> (place, program) of a name."""
    return next((where for where, stem in store.STEMS.items() if name.rstrip("0123456789") == stem), ("", ""))


def number(name):
    return int(name[len(name.rstrip("0123456789")):])


def vs_window(pid):
    """VS Code runs one extension host per window, so that process is the window."""
    return next((host for host, command in store.parents(pid) if "Code Helper (Plugin)" in command), 0)


def pick(place, kind, session, host, folder):
    """The name for a chat that opens now, or "". Call it with the lock held."""
    stem = store.STEMS[place, kind]
    if place == "claude-app":
        held = {chat["name"] for chat in chats() if chat["session"] != session and reserved(chat)}
        return next((name for name in [named(session).get("name"), *APP_NAMES] if name in APP_NAMES and name not in held), "")
    others = {chat["name"]: chat for chat in chats() if chat["session"] != session and live(chat)}
    busy = {task["name"] for task in work.open_tasks(lock=False) if task["session"] != session}
    same = [name for name in others if spot(name)[0] == place]
    if place == "vscode":
        same = [name for name in same if vs_window(others[name]["pid"])]  # a program can outlive its window for a moment
        here = vs_window(host)
        beside = next((name for name in same if vs_window(others[name]["pid"]) == here), "")
        if beside:
            return f"{stem}{number(beside)}"  # the window's number; an older chat of this program there loses the name
    else:
        same = [name for name in same if spot(name) == (place, kind)]
    if place == "orca":
        own = folder.name.removesuffix("-v8")
        if folder.parent == store.ORCA_FOLDERS and spot(own) == (place, kind) and own not in others:
            return own  # the folder that a task opened for this name
        same += [name for name in busy if spot(name) == (place, kind)]
    used, mine = {number(name) for name in same}, named(session).get("name", "")
    if spot(mine) == (place, kind) and number(mine) not in used:
        return mine
    free = next(n for n in range(1, 101) if n not in used)
    return f"{stem}{free}" if free < 100 else ""


def named(session):
    """The window record of the chat that holds a name now, or {}."""
    return next((chat for chat in chats() if session and chat["session"] == session), {})


def reserved(chat):
    """Does this app chat hold its name, open or closed? Until the app says that Jim archived it, or that another chat started it."""
    about = app_record(chat.get("session"))
    return spot(chat.get("name", ""))[0] == "claude-app" and about.get("isArchived") is not True and not starter(chat["session"])


def former(session):
    """Where an app chat that lost its name to Jim's word is kept, so that its open task and the answers it waits for still find it."""
    return store.STATE / "former" / f"{re.sub(r'[^A-Za-z0-9-]', '', session)}.json"


def chat_of(session):
    """The record of this chat, also after it lost its name; {} when there is none."""
    return named(session) or (store.read(former(session)) if session else {})


def record_of(chat):
    return window_path(chat['name']) if chat.get("name") else former(chat.get("session", ""))


def relabel(session, name):
    """The open tasks of an app chat follow its name, so new work for the old name is not held up. Call it with the lock held."""
    for path in store.task_files():
        task = store.read(path)
        if task.get("session") == session and task.get("state") in ("sent", "taken") and not task.get("answer_to") and task["name"] != name:
            store.write(path, dict(task, name=name))


def claim(name, session, said=True):
    """`session` gets this app name, by Jim's word (`said`) or because its chat is archived: that chat steps aside. Call it with the lock held."""
    old = window(name)
    if old and old["session"] != session:
        relabel(old["session"], f"{name}-former")
        store.write(former(old["session"]), dict(old, name="", was=name))  # also when it is closed: it may open again with a task or an answer waiting
    if said:
        (store.STATE / PENDING).unlink(missing_ok=True)  # his newest word counts


def unname(session, keep=""):
    name = named(session).get("name", keep)
    if name != keep:
        window_path(name).unlink(missing_ok=True)


def step_down(session):
    """A helper holds no name. It goes back to the chat of Jim's that had it before, unless the app has archived that chat (its
    process may have ended: it gets a new one when it is next used); without one the name stays free. Call it with the lock held."""
    chat = named(session)
    if not chat:
        return
    name = chat["name"]
    relabel(session, f"{name}-former")
    store.write(former(session), dict(chat, name="", was=name))
    window_path(name).unlink(missing_ok=True)
    before = store.read(store.STATE / "before" / f"{name}.json")
    mine = before.get("session", "")
    about = app_record(mine)
    if about and not about.get("isArchived") and starter(mine) == "" and not named(mine):
        store.write(window_path(name), dict(before, name=name, name_notice=f"You are {name.upper()}.", turn=False))
        former(mine).unlink(missing_ok=True)
        relabel(mine, name)


def used_at(chat):
    """When this chat was last used: the later of its naming and the newest line of its transcript."""
    times = [0]
    for path in (record_of(chat), Path(chat.get("transcript") or "/"), Path(chat.get("log") or "/")):
        try:
            times.append(path.stat().st_mtime if path.is_file() else 0)
        except OSError:
            pass
    return max(times)


def app_records():
    """The Claude app's own record of each of its chats. The app may change these files one day; then every chat counts as opened by Jim."""
    return store.once("app", lambda: [about for about in map(store.read, APP_FILES.glob("*/*/local_*.json")) if about.get("cliSessionId")])


def app_record(session):
    return next((about for about in app_records() if about["cliSessionId"] == session), {})


LAYOUT_FRESH = 600  # seconds a layout reading of the Claude app counts; older, an app chat's place is unknown


def record_layout(text):
    """APP-CC1 reads the app's window layout with its own window tools and hands it here: JSON {"on_screen": [local_... or session ids]}."""
    try:
        seen = json.loads(text)
    except ValueError:
        return "refused bad_layout", 2
    shown = seen.get("on_screen") if isinstance(seen, dict) else None
    if not isinstance(shown, list) or not all(isinstance(one, str) and store.TASK.fullmatch(one) for one in shown) or len(shown) > 20:
        return "refused bad_layout", 2
    ids = {about["sessionId"]: about["cliSessionId"] for about in app_records() if about.get("sessionId")}
    layout = list(dict.fromkeys(ids.get(one, one) for one in shown))
    with store.locked():
        store.write(store.STATE / "layout.json", {"read_at": time.time(), "on_screen": layout})
        swapped = reconcile_app_names()
    return ("layout " + str(len(shown)) + (" swapped APP-CC1 and APP-CC2" if swapped else "")), 0


def app_task_open():
    sessions = {window(name).get("session") for name in APP_NAMES}
    for path in store.task_files():
        task = store.read(path)
        if task.get("state") in ("sent", "taken") and (task.get("session") in sessions or task.get("name") in APP_NAMES) and work.is_open(task):
            return True
    return False


PENDING, REPEAT = "pending_name.json", 300  # a name given while a task is open; seconds in which the same rename again changes nothing


def _give(target, other, wanted):
    """The chat `target` takes the app name `wanted`; the other app chat, if there is one, takes the other. -> the other's id."""
    rest = "app-cc2" if wanted == "app-cc1" else "app-cc1"
    old = target["name"]
    for name, chat, mine in ((wanted, target, True), (rest, other, False)):
        if chat:
            chat.update(name=name, manual_name=mine, name_notice=f"You are {name.upper()}.")
            store.write(window_path(name), chat)
    if not other and old != wanted:
        window_path(old).unlink(missing_ok=True)  # one chat, one record
    last = store.read(store.STATE / "app-cc1-last.json")
    holder = target if wanted == "app-cc1" else other
    if last and holder:
        store.write(store.STATE / "app-cc1-last.json", {**last, "session": holder["session"]})
    return other["session"] if other else ""


def _busy(current):
    """A task is open on an app chat, or one of them is in the middle of a turn: a name changes between turns, never in one."""
    return app_task_open() or any(turning(chat) for chat in current if chat)


def reconcile_app_names():
    """Keep app labels in recorded split-view order. A name Jim gave while a task was open is kept apart from the layout and applies once
    nothing is open or turning; a layout reading older than LAYOUT_FRESH never swaps names."""
    current = [window(name) for name in APP_NAMES]
    if _busy(current):
        return False
    pending = store.read(store.STATE / PENDING)
    if pending:
        target = named(pending.get("session", ""))
        mine = [chat for chat in current if chat and chat["session"] == target.get("session")]
        if mine and live(mine[0]) and pending.get("name") in APP_NAMES and time.time() - pending.get("at", 0) < 86400:
            other = next((chat for chat in current if chat and chat["session"] != mine[0]["session"]), None)
            _give(mine[0], other, pending["name"])
            (store.STATE / PENDING).unlink(missing_ok=True)
            return True
        (store.STATE / PENDING).unlink(missing_ok=True)  # that chat is gone: the wish goes with it
    layout = store.read(store.STATE / "layout.json")
    at = layout.get("read_at")
    if not isinstance(at, (int, float)) or time.time() - at > LAYOUT_FRESH or any(chat.get("manual_name") for chat in current if chat):
        return False
    sessions = {chat.get("session") for chat in current}
    shown = [session for session in layout.get("on_screen", []) if session in sessions and app_place(named(session))[0] != "gone" and starter(session) == ""]
    if len(shown) < 2 or shown[:2] == [chat.get("session") for chat in current]:
        return False
    left, right = (dict(named(session)) for session in shown[:2])
    for name, chat, side in (("app-cc1", left, "left"), ("app-cc2", right, "right")):
        chat.update(name=name, name_notice=f"You are {name.upper()}, the {side} window.")
        store.write(window_path(name), chat)
    last = store.read(store.STATE / "app-cc1-last.json")
    if last:
        store.write(store.STATE / "app-cc1-last.json", {**last, "session": left["session"]})
    return True


def _rename_chat(session, wanted):
    """-> (done | unchanged | pending, the chat, the other chat's id and name when it changed) or (refused word, None, ())."""
    if wanted not in APP_NAMES:
        return "refused bad_name", None, ()
    target = named(session)
    records = [window(name) for name in APP_NAMES]
    if not target or target not in records or starter(session) != "" or not live(target):
        return "refused unknown_app_chat", None, ()
    other = next((chat for chat in records if chat and chat["session"] != session), None)
    if _busy(records):
        store.write(store.STATE / PENDING, {"session": session, "name": wanted, "at": time.time()})  # apart from the layout: no reading rewrites it
        return "pending", target, ()
    if target["name"] == wanted and target.get("manual_name"):
        return "unchanged", target, ()
    rest = "app-cc2" if wanted == "app-cc1" else "app-cc1"
    moved = ((other["session"], rest),) if other and other["name"] != rest else ()
    _give(target, other, wanted)
    (store.STATE / PENDING).unlink(missing_ok=True)
    return "done", target, moved


def name_app_session(session, wanted):
    wanted = wanted.lower()
    with store.locked():
        what, _, _ = _rename_chat(session, wanted)
    return (f"{'name_pending' if what == 'pending' else 'named'} {session} {wanted}", 0) if what in ("pending", "done", "unchanged") else (what, 2 if what.endswith("bad_name") else 3)


def rename_app_chat(agent, wanted, pid=""):
    """The Edge Gateway's agent_rename: `renamed <agent> <new> claude-app <id> <notice>`. The same request again within REPEAT seconds changes nothing."""
    if wanted not in APP_NAMES:
        return "refused not_a_label", 2
    with store.locked():
        before, asked = store.read(store.STATE / "renamed.json"), {"agent": agent, "new": wanted}
        if {k: before.get(k) for k in asked} == asked and time.time() - before.get("at", 0) < REPEAT:  # the same request again: its first answer
            waits = (store.STATE / PENDING).exists() and store.read(store.STATE / PENDING).get("session") == before.get("session")
            if waits or named(before["session"]).get("name") == wanted:
                return f"renamed {agent} {wanted} claude-app {before['session']} {'unconfirmed' if waits else 'unchanged'}", 0
        chat = window(agent)
        if agent not in APP_NAMES or not chat or (pid and str(chat.get("pid")) != pid):
            return "refused unknown_agent", 3
        what, target, moved = _rename_chat(chat["session"], wanted)
        if target is None:
            return "refused rename_failed", 3
        store.write(store.STATE / "renamed.json", {**asked, "session": target["session"], "at": time.time(), "pending": what == "pending"})
        notice = {"pending": "unconfirmed", "done": "notified", "unchanged": "unchanged"}[what]
        return f"renamed {agent} {wanted} claude-app {target['session']} {notice}" + "".join(f" relabeled {one} {name}" for one, name in moved), 0


def context(what, said):
    """A hook's answer that puts these words before the chat."""
    return {"hookSpecificOutput": {"hookEventName": what, "additionalContext": said}}


def name_notice(session, what):
    if what != "UserPromptSubmit":
        return None
    with store.locked():
        chat = named(session)
        said = chat.pop("name_notice", "")
        if said:
            store.write(window_path(chat['name']), chat)
    return context(what, said) if said else None


def app_place(chat):
    """-> (gone | on_screen | hidden | unknown, when the layout was read or ""). A running process alone never means Jim can see the chat."""
    about = app_record(chat.get("session"))
    if not live(chat) or about.get("isArchived") is True:
        return "gone", ""
    layout = store.read(store.STATE / "layout.json")
    at = layout.get("read_at")
    if not isinstance(at, (int, float)) or time.time() - at > LAYOUT_FRESH:
        return "unknown", ""
    when = store.stamp(at)
    return ("on_screen" if chat.get("session") in layout.get("on_screen", []) else "hidden"), when


def ran_with(about):
    """The words that find a chat, in one lower-case text: its agent name, titles, folder, ticket keys and the days it began and was last used."""
    session = about["cliSessionId"]
    days = [time.strftime("%Y-%m-%d", time.localtime(about[key] / 1000)) for key in ("createdAt", "lastActivityAt") if isinstance(about.get(key), (int, float))]
    tickets = [task.get("ticket") for task in store.once("tasks", lambda: [store.read(path) for path in store.task_files()]) if task.get("session") == session]
    branches = [about.get("branch"), *(about.get("writtenBranches") or []), *(about.get("previousTitles") or [])]
    return " ".join(map(str, [named(session).get("name", ""), about.get("title"), about.get("cwd"), *days, *tickets, *branches])).lower()


def spoke(path, words):
    """Do all these words stand in what was said in this transcript? Only yes or no leaves here, never a line of it."""
    try:
        text = path.read_bytes().lower()
    except OSError:
        return False
    left = {word.encode() for word in words}
    if not all(word in text for word in left):
        return False
    for line in text.splitlines():
        if b'"type":"user"' in line or b'"type":"assistant"' in line:
            left = {word for word in left if word not in line}
    return not left


def find_chats(asked):
    """The chats of the Claude app that all these words find, archived ones too, newest first, as JSON. Read live; nothing is kept."""
    words = asked.lower().split()
    with store.snapshot():
        records = sorted((about for about in app_records() if CHAT_ID.fullmatch(str(about.get("sessionId")))),
                         key=lambda about: about.get("lastActivityAt") or 0, reverse=True)
        found, where, late = [about for about in records if all(word in ran_with(about) for word in words)], "records", False
        found.sort(key=lambda about: named(about["cliSessionId"]).get("name") not in words)  # who holds that name now, before titles that mention it
        if not found and words:
            where, until = "transcripts", time.monotonic() + FIND_BY
            paths = {path.stem: path for path in (CLAUDE / "projects").glob("*/*.jsonl")}
            for about in records:
                if late := time.monotonic() > until:
                    break
                if about["cliSessionId"] in paths and spoke(paths[about["cliSessionId"]], words):
                    found.append(about)
        running = {one.get("sessionId") for one in map(store.read, (CLAUDE / "sessions").glob("*.json")) if os.path.basename(store.ps("comm", one.get("pid", 0))) == "claude"}
        rows = [{"agent": named(about["cliSessionId"]).get("name", ""), "id": about["sessionId"], "title": str(about.get("title") or ""),
                 "folder": Path(str(about.get("cwd") or "")).name,
                 "last_activity": time.strftime("%Y-%m-%d %I:%M %p %Z", time.localtime((about.get("lastActivityAt") or 0) / 1000)),
                 "open": about["cliSessionId"] in running or live(named(about["cliSessionId"])), "archived": about.get("isArchived") is True,
                 "helper": bool(starter(about["cliSessionId"])), "link": CHAT_LINK + about["sessionId"]} for about in found[:FOUND_MAX]]
    return json.dumps({"total": len(found), "found_in": where, "complete": not late, "chats": rows})


def open_link(link):
    try:
        return subprocess.run(["/usr/bin/open", link], stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def show_chat(chat):
    """Bring one chat on Jim's screen. `open` succeeds even when the app ignores the link, so only a newer focus time in the app's record is proof."""
    path = next(APP_FILES.glob(f"*/*/{chat}.json"), None) if CHAT_ID.fullmatch(chat) else None
    before = store.read(path) if path else {}
    if before.get("sessionId") != chat:
        return "refused unknown_chat", 3
    if not open_link(CHAT_LINK + chat):
        return "refused open_failed", 7
    for _ in range(16):
        time.sleep(0.5)
        if (store.read(path).get("lastFocusedAt") or 0) > (before.get("lastFocusedAt") or 0):
            return f"shown {chat}", 0
    return f"{'archived' if before.get('isArchived') is True else 'not_confirmed'} {chat}", 0


def new_chat(text):
    """Fill in a new chat: the first line is the folder, the rest the first message. Jim confirms the folder and presses Enter, so it is his own chat."""
    folder, _, words = text.partition("\n")
    base = (Path.home() / "Developer").resolve()
    try:
        where = (base / re.sub(r"^~/Developer(/|$)", "", folder.strip())).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return "refused unknown_folder", 3
    if base not in where.parents or not where.is_dir():
        return "refused unknown_folder", 3
    if not words.strip() or len(words) > PROMPT_MAX:
        return "refused bad_text", 2
    link = "claude://code/new?" + urllib.parse.urlencode({"folder": str(where), "q": words.strip()}, quote_via=urllib.parse.quote)
    return ("waiting_for_jim", 0) if open_link(link) else ("refused open_failed", 7)


RESET = ("App windows reset that Jim asked for. Use only your own window tools (mcp__ccd_window__*), never a mouse or keys. "
         "1. Read the layout with get_window_layout. 2. Wanted: two chats in split view, you (APP-CC1) on the left and APP-CC2 on the right, "
         "each once. If it is already so, change nothing. 3. Otherwise open APP-CC2 ({right}) on the right with open_session_in "
         "(if it has no chat, start one with start_session: it becomes APP-CC2), and take any other chat out of the split. "
         "4. Read the layout again and run: python3 -I ~/.lifeos/bin/v8_agents.py layout, with {{\"on_screen\": [the local_ ids on screen]}} on stdin. "
         "5. End with the layout you read: the left id, the right id and the time of the reading.")


def resume(session, cwd):
    """Open APP-CC1's own chat again in the Claude app: `claude --desktop --resume` refuses to run without a terminal, so it gets a pseudo-terminal."""
    import pty
    lead, follow = pty.openpty()
    try:
        done = subprocess.run(["claude", "--desktop", "--resume", session], cwd=cwd if Path(cwd).is_dir() else Path.home(),
                              stdin=follow, stdout=follow, stderr=follow, timeout=15, check=False)
        return done.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
    finally:
        os.close(lead)
        os.close(follow)


def reset(ticket, task):
    """`app-windows reset`: APP-CC1 open again (resumed when its chat is not running), then given the layout task. Run twice, it changes nothing."""
    chat = window("app-cc1")
    if not live(chat) or app_place(chat)[0] == "gone":
        last = store.read(store.STATE / "app-cc1-last.json")
        if not re.fullmatch(r"[A-Za-z0-9-]{3,80}", str(last.get("session", ""))) or not resume(last["session"], str(last.get("cwd") or "/")):
            return "refused no_app_cc1", 3
        for _ in range(30):  # its SessionStart hook names it APP-CC1 again
            time.sleep(0.5)
            if live(window("app-cc1")):
                break
        else:
            return "refused no_app_cc1", 3
    right = window("app-cc2")
    local = next((about["sessionId"] for about in app_records() if reserved(right) and about["cliSessionId"] == right.get("session")), "no chat yet")
    return work.send("app-cc1", task, ticket, RESET.format(right=local))


def starter(session):
    """Who started this app chat: "" for Jim, the name of the chat that did (or "another chat"), None when the app has no record of it yet."""
    records = {about.get("sessionId"): about for about in app_records()}
    about, by = next((about for about in records.values() if about["cliSessionId"] == session), None), ""
    for _ in range(10 if about else 0):
        parent = about.get("spawnedFrom")
        if not isinstance(parent, dict) or parent.get("userFork"):  # a fork is Jim's own
            break
        about = records.get(parent.get("sessionId"), {})
        chat, by = named(about.get("cliSessionId")), "another chat"
        if live(chat):
            return chat["name"].upper()
    return by if about is not None else None


def no_name(session, by, what):
    """What a nameless app chat is told at its next message, once; a chat that opens, or gets a name (`what` is ""), starts afresh."""
    path = store.STATE / "nameless.json"
    told = {one: at for one, at in store.read(path).items() if time.time() - at < store.KEEP}
    known = told.pop(session, None)
    if what == "UserPromptSubmit":
        told[session] = known or time.time()
    store.write(path, told)
    if known or what != "UserPromptSubmit":
        return None
    how = " The app has not identified who started this chat, so prompt text cannot assign it a name; it stays unnamed until the app records its starter."
    said = "You have no verified agent name now. Do not use one you had before: other chats hold both." + how
    if was := store.read(former(session)).get("was"):
        said = (f"Jim gave the name {was.upper()} to another chat. You have no agent name now, so do not use it. "
                "New work goes to that chat. If you still have an open task, finish it and end with its closing mark." + how)
    if by:
        said = f"You are a helper chat of {by} and have no agent name. Sign with {'' if by == 'another chat' else by + ' '}helper."
    return context(what, said)


def turning(chat):
    """A turn stays live until its Stop hook ends it, or until the chat shows no activity for ACTIVE seconds."""
    return bool(chat.get("turn")) and time.time() - used_at(chat) < ACTIVE


def live(chat):
    """Is the process that hosts this chat still the same one?"""
    return bool(chat) and store.ps("lstart", chat["pid"]) == chat["began"] != ""


def whoami(pids, session=""):
    """The name of the chat that runs one of these processes, or "". One Codex process can hold several chats, so a chat that is given must be the named one."""
    return next((chat["name"] for chat in chats()
                 if live(chat) and str(chat["pid"]) in map(str, pids) and session in ("", chat["session"])), "")
