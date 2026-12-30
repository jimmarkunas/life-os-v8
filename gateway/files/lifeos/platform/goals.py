"""Quarterly goals (LOS8-24): a saved list per person and quarter, the score counted from it, and the writer of the
Quarterly Goals & Review block. The block keeps V7's look; only the words in it change.

A person is a Jira project key. `jira(path, params)` is a GET on /rest/api/3, `notion(method, path, body)` one Notion
call. The record holds task keys and goal names, so it stays in the gateway's own folder and is never logged."""

import json
import os
import re
import threading
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
RECORD = "record.json"
FIELDS = "summary,parent,status,resolution,resolutiondate,labels,issuetype,created"
# The two lists approved before this code existed. Each is rebuilt once from Jira history, at the moment given.
BEFORE = (("JFM", 2026, 4, "2026-12-29T16:14:00-06:00"), ("JFM", 2027, 1, "2026-12-29T23:59:00-06:00"))
PEOPLE = ("JFM", "MEJ")
V7_WORKFLOW = "https://raw.githubusercontent.com/jimmarkunas/life-os-v7/main/.github/workflows/v3-pages.yml"
V7_STAGE = "accountability-goals"
STUCK_DAYS, BEHIND = 14, 0.2
COLOR = {"OK": "green", "Done": "green", "At risk": "orange", "Stuck": "red", "No list": "gray"}
LOCK = threading.Lock()


class Refused(Exception):
    """A fixed code, never a name or a title."""


# ---- quarters: each starts on the first Wednesday of Jan, Apr, Jul, Oct ----


def _start(year, n):
    first = date(year, 3 * n - 2, 1)
    return first + timedelta(days=(2 - first.weekday()) % 7)


def after(year, n, steps=1):
    index = year * 4 + n - 1 + steps
    return index // 4, index % 4 + 1


def bounds(year, n):
    return _start(year, n), _start(*after(year, n)) - timedelta(days=1)


def quarter(today):
    year, n = today.year, (today.month - 1) // 3 + 1
    return after(year, n, -1) if today < _start(year, n) else (year, n)


def label(year, n):
    return f"goals-{year}-q{n}"


# ---- Jira ----


def search(jira, jql, fields=FIELDS):
    out, token = [], None
    while True:
        params = {"jql": jql, "fields": fields, "maxResults": 100, **({"nextPageToken": token} if token else {})}
        got = jira("/rest/api/3/search/jql", params)
        out += got.get("issues") or []
        token = got.get("nextPageToken")
        if got.get("isLast") or not token:
            return out


def epics(jira, project, year, n):
    found = search(
        jira,
        f'project = {project} AND issuetype = Epic AND labels = "{label(year, n)}" ORDER BY key ASC',
        "summary,description",
    )
    return [
        {
            "key": e["key"],
            "name": re.sub(r"\s+Q[1-4]\s+\d{4}$", "", e["fields"].get("summary") or "").strip(),
            "described": bool(e["fields"].get("description")),
        }
        for e in found
    ]


def children(jira, keys):
    return search(jira, f"parent in ({', '.join(keys)}) ORDER BY key ASC") if keys else []


def state(issue):
    f = issue.get("fields") or {}
    kind = f.get("issuetype") or {}
    return {
        "parent": (f.get("parent") or {}).get("key"),
        "done": ((f.get("status") or {}).get("statusCategory") or {}).get("key") == "done",
        "resolution": (f.get("resolution") or {}).get("name"),
        "resolved": (f.get("resolutiondate") or "")[:10],
        "labels": f.get("labels") or [],
        "created": f.get("created") or "",
        "task": not kind.get("subtask") and kind.get("name") != "Epic",
    }


def cancelled(s):
    return s["done"] and (s["resolution"] not in (None, "Done") or "superseded" in s["labels"])


def done_in(s, first, last):
    return s["done"] and not cancelled(s) and first.isoformat() <= s["resolved"] <= last.isoformat()


def counted(s, first, last):
    """V7's rule for a task in a list: cancelled work and work done outside the quarter are not in it."""
    return s["task"] and (not s["done"] or done_in(s, first, last))


def when(stamp):
    return datetime.fromisoformat(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", stamp))


def history(jira, key):
    out, start = [], 0
    while True:
        got = jira(f"/rest/api/3/issue/{key}/changelog", {"startAt": start, "maxResults": 100})
        out += got.get("values") or []
        start += len(got.get("values") or [])
        if got.get("isLast", True) or not got.get("values"):
            return out


def as_it_was(issue, changes, cut, done_statuses):
    """The task's state at `cut`: every later change is undone, newest first. None when it did not exist yet."""
    s = state(issue)
    if s["created"] and when(s["created"]) > cut:
        return None
    later = sorted((c for c in changes if when(c["created"]) > cut), key=lambda c: when(c["created"]), reverse=True)
    for change in later:
        for item in change.get("items") or []:
            field = item.get("field")
            if field in ("IssueParentAssociation", "Parent", "Epic Link"):
                s["parent"] = item.get("fromString")
            elif field == "status":
                s["done"] = str(item.get("from")) in done_statuses
            elif field == "resolution":
                s["resolution"] = item.get("fromString")
                earlier = [
                    c["created"][:10]
                    for c in changes
                    if when(c["created"]) <= cut
                    and any(i.get("field") == "resolution" and i.get("toString") for i in c.get("items") or [])
                ]
                s["resolved"] = max(earlier, default="")
            elif field == "labels":
                s["labels"] = (item.get("fromString") or "").split()
    return s


def rebuild(jira, project, year, n, cut_text):
    """The list as it stood at `cut`, from Jira history. -> (goals with their task keys, {goal key: (done, all)} then)."""
    cut, (first, last) = when(cut_text), bounds(year, n)
    goals = epics(jira, project, year, n)
    statuses = jira("/rest/api/3/status", {})
    done_statuses = {str(s["id"]) for s in statuses if (s.get("statusCategory") or {}).get("key") == "done"}
    candidates = {i["key"]: i for i in children(jira, [g["key"] for g in goals])}
    moved = f'project = {project} AND issuetype != Epic AND updated >= "{cut:%Y-%m-%d %H:%M}"'
    candidates.update({i["key"]: i for i in search(jira, moved)})
    members = {g["key"]: [] for g in goals}
    then = {g["key"]: [0, 0] for g in goals}
    for key, issue in sorted(candidates.items()):
        s = as_it_was(issue, history(jira, key), cut, done_statuses)
        if s and s["parent"] in members and counted(s, first, last):
            members[s["parent"]].append(key)
            then[s["parent"]][0] += int(s["done"])
            then[s["parent"]][1] += 1
    return [{"key": g["key"], "name": g["name"], "tasks": members[g["key"]]} for g in goals], then


# ---- the saved record ----


def load(folder):
    try:
        with open(os.path.join(folder, RECORD), encoding="utf-8") as found:
            return json.load(found)
    except FileNotFoundError:
        return {}  # any other failure stops: a damaged record is never written over


def store(folder, records):
    os.makedirs(folder, mode=0o700, exist_ok=True)
    temp = os.path.join(folder, RECORD + ".new")
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
        json.dump(records, out)
    os.replace(temp, os.path.join(folder, RECORD))


def name_of(project, year, n):
    return f"{project} {year}-Q{n}"


def save(folder, project, year, n, goals, approved, words):
    """One list per person and quarter, never replaced."""
    with LOCK:
        records = load(folder)
        key = name_of(project, year, n)
        if key in records:
            raise Refused("list_already_saved")
        records[key] = {"approved": approved, "words": words, "goals": goals}
        store(folder, records)


def approve(folder, jira, project, year, n, words, now):
    """A person says a quarter's list is approved: what is under its goals now is saved at once."""
    if project not in PEOPLE or not words.strip():
        raise Refused("bad_request")
    first, last = bounds(year, n)
    found = epics(jira, project, year, n)
    under = [(i["key"], state(i)) for i in children(jira, [g["key"] for g in found])]
    goals = [
        {
            "key": g["key"],
            "name": g["name"],
            "tasks": [k for k, s in under if s["parent"] == g["key"] and counted(s, first, last)],
        }
        for g in found
    ]
    if not goals:
        raise Refused("no_goals")
    save(folder, project, year, n, goals, now.isoformat(timespec="minutes"), words.strip())
    return {"goals": len(goals), "tasks": sum(len(g["tasks"]) for g in goals)}


# ---- the score ----


def row(key, name, done, total, status, dropped=0, added=0, open_tasks=()):
    return {
        "key": key,
        "name": name,
        "done": done,
        "all": total,
        "status": status,
        "dropped": dropped,
        "added": added,
        "open": list(open_tasks),
    }


def live(jira, project, year, n):
    """No saved list: count what is under each goal now, as V7 does."""
    first, last = bounds(year, n)
    found = epics(jira, project, year, n)
    under = [state(i) for i in children(jira, [g["key"] for g in found])]
    rows = []
    for g in found:
        mine = [s for s in under if s["parent"] == g["key"] and counted(s, first, last)]
        rows.append(row(g["key"], g["name"], sum(s["done"] for s in mine), len(mine), "No list"))
    return rows


def judge(done, total, last_done, today, first, last):
    """Behind: the share done trails the share of the quarter gone by more than BEHIND. Stuck: behind, and nothing
    finished for STUCK_DAYS."""
    if total and done == total:
        return "Done"
    elapsed = min(1.0, max(0.0, (today - first).days / ((last - first).days + 1)))
    if not total or elapsed - done / total <= BEHIND:
        return "OK"
    quiet = (today - (last_done or first)).days > STUCK_DAYS
    return "Stuck" if quiet else "At risk"


def score(jira, project, year, n, record, today):
    """Done / all from the saved list. A task that left for a later quarter's goal is not done here; a cancelled or
    deleted one stays in `all` and is counted as dropped; tasks put under a goal later are counted apart."""
    first, last = bounds(year, n)
    keys = [g["key"] for g in record["goals"]]
    now = {i["key"]: state(i) for i in children(jira, keys)}
    later = {e["key"] for step in (1, 2, 3) for e in epics(jira, project, *after(year, n, step))}
    listed = {task for g in record["goals"] for task in g["tasks"]}
    rows = []
    for goal in record["goals"]:
        done, dropped, last_done, still_open = 0, 0, None, []
        for task in goal["tasks"]:
            if task not in now:
                try:
                    now[task] = state(jira(f"/rest/api/3/issue/{task}", {"fields": FIELDS}))
                except Exception as error:  # noqa: BLE001  only "no such issue" is a fact; anything else stops
                    if getattr(error, "code", None) != 404:
                        raise
                    now[task] = None
            s = now[task]
            if s is None or cancelled(s):
                dropped += 1
            elif done_in(s, first, last) and s["parent"] not in later:
                done += 1
                last_done = max(last_done or first, date.fromisoformat(s["resolved"]))
            else:
                still_open.append(task)
        added = sum(
            1
            for key, s in now.items()
            if s and s["parent"] == goal["key"] and key not in listed and counted(s, first, last)
        )
        status = judge(done, len(goal["tasks"]), last_done, today, first, last)
        rows.append(row(goal["key"], goal["name"], done, len(goal["tasks"]), status, dropped, added, still_open))
    return rows


def figures(folder, jira, project, year, n, today):
    """A quarter that is over is counted once more, kept, and never changes."""
    record = load(folder).get(name_of(project, year, n))
    if not record:
        return live(jira, project, year, n)
    if "final" in record:
        return record["final"]
    rows = score(jira, project, year, n, record, today)
    if today > bounds(year, n)[1]:
        with LOCK:
            records = load(folder)
            records[name_of(project, year, n)].setdefault("final", rows)
            store(folder, records)
    return rows


def unattached(jira, project, keys):
    found = search(jira, f"project = {project} AND issuetype != Epic AND statusCategory != Done", "parent,issuetype")
    return sum(s["task"] and s["parent"] not in keys for s in map(state, found))


# ---- self-check and the last week's review ----


def self_check(jira, project, year, n):
    found = epics(jira, project, year, n)
    names = [g["name"].lower() for g in found]
    return [
        f"Duplicate goals: {len(names) - len(set(names))}",
        f"Goals without a measure (no description): {sum(not g['described'] for g in found)}",
        f"Open tasks without a goal: {unattached(jira, project, {g['key'] for g in found})}",
    ]


def review(jira, project, year, n, rows):
    """Results, carry-overs and a draft for the next quarter, as plain text."""
    coming = after(year, n)
    next_goals = epics(jira, project, *coming)
    under = [(i["key"], state(i)) for i in children(jira, [g["key"] for g in next_goals])]
    out = [f"Q{n} {year} results"]
    out += [f"- {r['name']}: {r['done']} / {r['all']}, {r['dropped']} dropped, {r['added']} added" for r in rows]
    out += ["", "Carry-overs"] + [f"- {r['name']}: {', '.join(r['open']) or 'none'}" for r in rows]
    out += ["", f"Draft for Q{coming[1]} {coming[0]} (not approved)"]
    for goal in next_goals:
        tasks = [k for k, s in under if s["parent"] == goal["key"] and s["task"] and not s["done"]]
        out.append(f"- {goal['name']}: {', '.join(tasks) or 'no tasks yet'}")
    return "\n".join(out + ["", "Self-check"] + [f"- {line}" for line in self_check(jira, project, year, n)])


# ---- the block ----


def text_of(block):
    rich = (block.get(block.get("type")) or {}).get("rich_text") or []
    return "".join(p.get("plain_text") or (p.get("text") or {}).get("content") or "" for p in rich)


def piece(content, url=None, color=None):
    out = {"type": "text", "text": {"content": content, **({"link": {"url": url}} if url else {})}}
    return {**out, "annotations": {"color": color}} if color else out


def shown(rich):
    return [
        (
            (p.get("text") or {}).get("content") or p.get("plain_text") or "",
            ((p.get("text") or {}).get("link") or {}).get("url"),
            (p.get("annotations") or {}).get("color") or "default",
        )
        for p in rich
    ]


def bar(done, total):
    share = done / total if total else 0.0
    filled = min(6, int(share * 6 + 0.5))
    color = "green" if share >= 0.7 else "orange" if share >= 0.3 else "red"
    return ([piece("█" * filled, color=color)] if filled else []) + (
        [piece("█" * (6 - filled), color="gray")] if filled < 6 else []
    )


def stamp(now):
    return f"Last refreshed {now.month}/{now.day} · {now.hour % 12 or 12}:{now:%M} {now:%p} CT"


def assign(labels, rows):
    """Each table row's goal: by the first word of its name, then the rest in order. Never drops or adds a goal."""
    if len(labels) != len(rows):
        raise Refused("block_shape")
    word = lambda value: (re.findall(r"\w+", value.lower()) or [""])[0]
    left, out = list(rows), [None] * len(labels)
    for i, shown_name in enumerate(labels):
        match = next((r for r in left if word(r["name"]) == word(shown_name)), None)
        if match:
            left.remove(match)
            out[i] = match
    return [found or left.pop(0) for found in out]


def paint(notion, block_id, year, n, rows, note, now, site):
    """Rewrite the words of one callout in place. Blocks are never made, moved or removed; a block of another shape is
    refused before the first write. The reviews toggle is left as it is."""

    def kids(parent):
        return notion("GET", f"/blocks/{parent}/children?page_size=100", None)["results"]

    found = kids(block_id)
    kinds = [b["type"] for b in found]
    if len(found) != 5 or not kinds[0].startswith("heading") or kinds[1:] != ["paragraph", "table", "paragraph", "toggle"]:
        raise Refused("block_shape")
    heading, stamped, table, noted, _ = found
    lines = kids(table["id"])
    if not lines or len(lines[0]["table_row"]["cells"]) != 4:
        raise Refused("block_shape")
    body = lines[1:]
    labels = ["".join(shown_text for shown_text, _, _ in shown(r["table_row"]["cells"][0])) for r in body]
    title, changed = re.sub(r"Q[1-4] \d{4}", f"Q{n} {year}", text_of(heading)), []
    if title != text_of(heading):
        changed.append((heading, {heading["type"]: {"rich_text": [piece(title)]}}))
    changed.append((stamped, {"paragraph": {"rich_text": [piece(stamp(now), color="gray")]}}))
    for line, goal in zip(body, assign(labels, rows)):
        cells = [
            [piece(goal["name"], f"{site}/browse/{goal['key']}")],
            bar(goal["done"], goal["all"]),
            [piece(f"{goal['done']} / {goal['all']}")],
            [piece(goal["status"], color=COLOR[goal["status"]])],
        ]
        if [shown(c) for c in line["table_row"]["cells"]] != [shown(c) for c in cells]:
            changed.append((line, {"table_row": {"cells": cells}}))
    if text_of(noted) != note:
        changed.append((noted, {"paragraph": {"rich_text": [piece(note)]}}))
    for block, body_ in changed:
        notion("PATCH", f"/blocks/{block['id']}", body_)
    return len(changed)


def note_for(loose, rows):
    out = f"{loose} open tasks are not under a quarter epic."
    for word, total in (("dropped", sum(r["dropped"] for r in rows)), ("added after approval", sum(r["added"] for r in rows))):
        out += f" {total} {word}." if total else ""
    return out


def v7_still_writes(fetch):
    """True unless V7's published workflow can be read and no longer runs the goals stage."""
    try:
        return V7_STAGE in fetch(V7_WORKFLOW)
    except Exception:  # noqa: BLE001  unknown counts as still writing
        return True


# ---- the job ----


def tick(folder, jira, notion, fetch, environ, now):
    """One pass: keep the lists approved earlier, close quarters that are over, write the last week's review to the
    private folder, and paint the block when it is switched on. -> fixed codes and counts only."""
    today, out = now.date(), {}
    for project, year, n, cut in BEFORE:
        if name_of(project, year, n) not in load(folder):
            goals, _ = rebuild(jira, project, year, n, cut)
            if any(g["tasks"] for g in goals):
                save(folder, project, year, n, goals, cut, "")
    for key, record in load(folder).items():
        project, at = key.split()
        year, n = int(at[:4]), int(at[-1])
        if "final" not in record and today > bounds(year, n)[1]:
            figures(folder, jira, project, year, n, today)
    year, n = quarter(today)
    if (bounds(year, n)[1] - today).days < 7:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        for project in PEOPLE:
            written = review(jira, project, year, n, figures(folder, jira, project, year, n, today))
            path = os.path.join(folder, f"review-{project}-{year}-Q{n}.txt")
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
                file.write(written)
        out["review"] = "saved"
    if (environ.get("GOALS_BLOCK") or "").strip().lower() != "on":
        return {**out, "block": "off"}
    if v7_still_writes(fetch):
        return {**out, "block": "v7_still_writes"}
    callouts = dict(p.strip().split("=", 1) for p in (environ.get("GOALS_CALLOUTS") or "").split(",") if "=" in p)
    site = (environ.get("JIRA_BASE_URL") or "").strip().rstrip("/")
    for project in PEOPLE:
        if project not in callouts or not site:
            return {**out, "block": "not_configured"}
        rows = figures(folder, jira, project, year, n, today)
        note = note_for(unattached(jira, project, {r["key"] for r in rows}), rows)
        out[project] = paint(notion, callouts[project], year, n, rows, note, now, site)
    return {**out, "block": "written"}
