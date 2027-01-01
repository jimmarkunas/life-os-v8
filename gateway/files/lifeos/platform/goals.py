"""Quarterly goals (LOS8-24): a saved list per person and quarter, the score counted from it, and the writers of the
Quarterly Goals & Review block and of one section of each review page. The block keeps V7's look.

A person is a Jira project key. `jira(path, params)` is a GET on /rest/api/3, `notion(method, path, body)` one Notion
call. The record holds task keys and goal names, so it stays in the gateway's own folder and is never logged."""

import hashlib
import json
import os
import re
import threading
import urllib.parse
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
RECORD, SECTIONS = "record.json", "sections.json"
INDEX_TITLE = "V3 quarterly review index"  # the page V7 builds the Quarterly Reviews toggle from
SECTION = "Goals review (filled automatically)"  # the one part of a review page that is ours
REPLACE = re.compile(r"\breplac(e[sd]?|ing|ement)\b", re.I)
KEEP = re.compile(r"(\bnot\b|n't|\bnever\b|\bno\b)[^.;]{0,30}\breplac", re.I)
FIELDS = "summary,parent,status,resolution,resolutiondate,labels,issuetype,created"
# The two lists approved before this code existed. Each is rebuilt once from Jira history, at the moment given.
BEFORE = (("JFM", 2026, 4, "2026-12-29T16:14:00-06:00"), ("JFM", 2027, 1, "2026-12-29T23:59:00-06:00"))
PEOPLE = ("JFM", "MEJ")
OPEN_FROM = (2027, 1)  # the first quarter in which an unfinished project task counts while the quarter runs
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


def project_epics(jira, project):
    """The epics that are not goals. `lane` is set only when the epic carries exactly one lane-<word> label."""
    out = []
    for e in search(jira, f"project = {project} AND issuetype = Epic ORDER BY key ASC", "labels,status"):
        labels = e["fields"].get("labels") or []
        if not any(name.startswith("goals-") for name in labels):
            lanes = [name[5:].lower() for name in labels if name.startswith("lane-")]
            done = is_done(e["fields"].get("status"))
            out.append({"key": e["key"], "lane": lanes[0] if len(lanes) == 1 else None, "done": done})
    return out


def parents_of(jira, project, goals):
    """{goal key: the epics whose tasks count for it}: the quarter epic and the project epics of its lane, which is
    the first word of the goal's name."""
    out = {g["key"]: {g["key"]} for g in goals}
    for epic in project_epics(jira, project) if goals else []:
        goal = next((g for g in goals if epic["lane"] == first_word(g["name"])), None)
        if goal:
            out[goal["key"]].add(epic["key"])
    return out


def tasks_under(jira, parents):
    return {i["key"]: state(i) for i in children(jira, sorted(set().union(*parents.values())))}


def state(issue):
    f = issue.get("fields") or {}
    kind = f.get("issuetype") or {}
    return {
        "parent": (f.get("parent") or {}).get("key"),
        "done": is_done(f.get("status")),
        "resolution": (f.get("resolution") or {}).get("name"),
        "resolved": (f.get("resolutiondate") or "")[:10],
        "labels": f.get("labels") or [],
        "created": f.get("created") or "",
        "task": not kind.get("subtask") and kind.get("name") != "Epic",
        "title": f.get("summary") or "",
    }


def is_done(status):
    return ((status or {}).get("statusCategory") or {}).get("key") == "done"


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


def load(folder, file=RECORD):
    try:
        with open(os.path.join(folder, file), encoding="utf-8") as found:
            return json.load(found)
    except FileNotFoundError:
        return {}  # any other failure stops: a damaged record is never written over


def store(folder, records, file=RECORD):
    os.makedirs(folder, mode=0o700, exist_ok=True)
    temp = os.path.join(folder, file + ".new")
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
        json.dump(records, out)
    os.replace(temp, os.path.join(folder, file))


def name_of(project, year, n):
    return f"{project} {year}-Q{n}"


def save(folder, project, year, n, goals, approved, words, caller="history", replace=False):
    """One list per person and quarter. A replaced list moves under `earlier`; nothing is ever removed."""
    with LOCK:
        records = load(folder)
        key = name_of(project, year, n)
        old = records.get(key)
        if old and not replace:
            raise Refused("list_already_saved")
        records[key] = {"approved": approved, "words": words, "caller": caller, "goals": goals}
        if old:
            records[key]["earlier"] = [*old.pop("earlier", []), old]
        store(folder, records)
        return bool(old)


def quarter_of(value):
    """"Q1 2027" or "2027-Q1" -> (2027, 1)."""
    found = re.fullmatch(r"\s*(?:Q([1-4])\s*(20\d\d)|(20\d\d)[- ]?Q([1-4]))\s*", value, re.I)
    if not found:
        raise Refused("bad_quarter")
    a, year, other_year, b = found.groups()
    return int(year or other_year), int(a or b)


def approve(folder, jira, project, year, n, words, caller, now):
    """A person says a quarter's list is approved: what is under its goals now is saved at once, with his words."""
    if project not in PEOPLE or not words.strip():
        raise Refused("bad_request")
    first, last = bounds(year, n)
    if now.date() > last:
        raise Refused("quarter_over")
    found = epics(jira, project, year, n)
    parents = parents_of(jira, project, found)
    under = tasks_under(jira, parents).items()
    goals = [
        {
            "key": g["key"],
            "name": g["name"],
            "tasks": [k for k, s in under if s["parent"] in parents[g["key"]] and counted(s, first, last)],
        }
        for g in found
    ]
    if not goals:
        raise Refused("no_goals")
    replace = bool(REPLACE.search(words)) and not KEEP.search(words)
    replaced = save(folder, project, year, n, goals, now.isoformat(timespec="minutes"), words.strip(), caller, replace)
    return {
        "goals": [{"name": g["name"], "tasks": len(g["tasks"])} for g in goals],
        "tasks": sum(len(g["tasks"]) for g in goals),
        "replaced": replaced,
    }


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


def live(jira, project, year, n, today):
    """No saved list: count what is under each goal now, as V7 does. Once the quarter is over, an unfinished project
    task belongs to the next one (from OPEN_FROM on)."""
    first, last = bounds(year, n)
    found = epics(jira, project, year, n)
    parents = parents_of(jira, project, found)
    under = tasks_under(jira, parents).values()
    gone = (year, n) >= OPEN_FROM and today > last
    rows = []
    for g in found:
        mine = [
            s
            for s in under
            if s["parent"] in parents[g["key"]]
            and counted(s, first, last)
            and (s["done"] or s["parent"] == g["key"] or not gone)
        ]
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
    deleted one stays in `all` and is counted as dropped. A task not on the list, under the goal or its lane's project
    epics, counts in done and in all once it is finished inside the quarter. From OPEN_FROM on a project task counts in
    one quarter: unfinished in the running one, also off the list, and finished before this quarter not here."""
    first, last = bounds(year, n)
    parents = parents_of(jira, project, record["goals"])
    now = tasks_under(jira, parents)
    later = {e["key"] for step in (1, 2, 3) for e in epics(jira, project, *after(year, n, step))}
    listed = {task for g in record["goals"] for task in g["tasks"]}
    rows = []
    for goal in record["goals"]:
        done, dropped, last_done, still_open, before = 0, 0, None, [], 0
        projects = parents[goal["key"]] - {goal["key"]} if (year, n) >= OPEN_FROM else set()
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
            elif s["done"] and s["parent"] in projects and "" < s["resolved"] < first.isoformat():
                before += 1
            else:
                still_open.append(task)
        added = [
            date.fromisoformat(s["resolved"])
            for key, s in now.items()
            if s and key not in listed and s["parent"] in parents[goal["key"]] and s["task"] and done_in(s, first, last)
        ]
        loose = [
            k for k, s in now.items() if s and k not in listed and s["parent"] in projects and s["task"] and not s["done"]
        ]
        still_open += loose  # shown as carried over also when the quarter is over and they count in the next one
        extra = len(added) + (len(loose) if today <= last else 0)
        done, total = done + len(added), len(goal["tasks"]) - before + extra
        last_done = max([*added, *([last_done] if last_done else [])], default=None)
        status = judge(done, total, last_done, today, first, last)
        rows.append(row(goal["key"], goal["name"], done, total, status, dropped, extra, still_open))
    return rows


def figures(folder, jira, project, year, n, today):
    """A quarter that is over is counted once more, kept, and never changes."""
    record = load(folder).get(name_of(project, year, n))
    if not record:
        return live(jira, project, year, n, today)
    if "final" in record:
        return record["final"]
    rows = score(jira, project, year, n, record, today)
    if today > bounds(year, n)[1]:
        with LOCK:
            records = load(folder)
            records[name_of(project, year, n)].setdefault("final", rows)
            store(folder, records)
    return rows


def unattached(jira, project, year, n, keys):
    """Open tasks under no goal of this quarter or the next, and under no project epic with a lane."""
    keys = set(keys) | {e["key"] for e in epics(jira, project, *after(year, n))}
    keys |= {e["key"] for e in project_epics(jira, project) if e["lane"]}
    found = search(jira, f"project = {project} AND issuetype != Epic AND statusCategory != Done", "parent,issuetype")
    return sum(s["task"] and s["parent"] not in keys for s in map(state, found))


# ---- self-check and the last week's review ----


def self_check(jira, project, year, n):
    found = epics(jira, project, year, n)
    names = [g["name"].lower() for g in found]
    return [
        f"Duplicate goals: {len(names) - len(set(names))}",
        f"Goals without a measure (no description): {sum(not g['described'] for g in found)}",
        f"Open tasks without a goal: {unattached(jira, project, year, n, {g['key'] for g in found})}",
        f"Open project epics with no lane or more than one: "
        f"{sum(not e['done'] and not e['lane'] for e in project_epics(jira, project))}",
    ]


def review(jira, project, year, n, rows, results, saved=None):
    """The text of the review page's section: the self-check, and from the last week on also the results, the
    carry-overs and the next quarter's saved list, or without one a draft."""
    out = []
    if results:
        coming = after(year, n)
        next_goals = saved["goals"] if saved else epics(jira, project, *coming)
        parents = parents_of(jira, project, next_goals)
        under = tasks_under(jira, {**parents_of(jira, project, rows), **parents})
        named = lambda key: f"{key} {under[key]['title']}".strip() if key in under else key
        out += [f"Q{n} {year} results"]
        out += [f"- {r['name']}: {r['done']} / {r['all']}, {r['dropped']} dropped, {r['added']} added" for r in rows]
        out += ["", "Carry-overs"]
        for r in rows:
            out += [f"{r['name']}:"] + ([f"- {named(k)}" for k in r["open"]] or ["- none"])
        at = f"Q{coming[1]} {coming[0]}"
        out += ["", f"{at} list (approved {saved['approved'][:10]})" if saved else f"Draft for {at} (not approved)"]
        for goal in next_goals:
            out += [f"{goal['name']}:"]
            drafted = (k for k, s in under.items() if s["parent"] in parents[goal["key"]] and s["task"] and not s["done"])
            tasks = goal["tasks"] if saved else list(drafted)
            out += [f"- {named(k)}" for k in tasks] or ["- no tasks yet"]
        out += ["" if next_goals else "- no goals yet", ""]
    return "\n".join(out + ["Self-check"] + [f"- {line}" for line in self_check(jira, project, year, n)])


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


def first_word(value):
    return (re.findall(r"\w+", value.lower()) or [""])[0]


def assign(labels, rows, lanes={}):
    """Each table row's goal: by the first word of its name (or of its set lane name), then the rest in order; None
    for a row left without one. Never drops or adds a goal, and never empties the table."""
    if len(rows) > len(labels) or (labels and not rows):
        raise Refused("block_shape")
    left, out = list(rows), [None] * len(labels)
    for i, shown_name in enumerate(labels):
        words = lambda r: {first_word(name) for name in (r["name"], lanes.get(r["key"])) if name}
        match = next((r for r in left if first_word(shown_name) in words(r)), None)
        if match:
            left.remove(match)
            out[i] = match
    return [found or (left.pop(0) if left else None) for found in out]


def blocks(notion, parent):
    out, cursor = [], ""
    while True:
        got = notion("GET", f"/blocks/{parent}/children?page_size=100{cursor}", None)
        out += got["results"]
        if not got.get("has_more"):
            return out
        cursor = f"&start_cursor={got['next_cursor']}"


def link_of(block):
    for p in (block.get(block.get("type")) or {}).get("rich_text") or []:
        mention = ((p.get("mention") or {}).get("page") or {}).get("id")
        url = p.get("href") or ((p.get("text") or {}).get("link") or {}).get("url")
        if url or mention:
            return url or "https://www.notion.so/" + mention.replace("-", "")


def review_index(notion, known=""):
    """[(person, "Qn YYYY", current | upcoming | past, url)] from the one index page; None when it cannot be told.
    `known` is the page's id (a private server setting), read instead of searching; the same proof holds."""
    query = {"query": INDEX_TITLE, "filter": {"property": "object", "value": "page"}, "page_size": 100}
    title = lambda page: "".join(
        p.get("plain_text") or ""
        for prop in (page.get("properties") or {}).values()
        if prop.get("type") == "title"
        for p in prop.get("title") or []
    ).strip()
    try:
        found = [notion("GET", f"/pages/{known}", None)] if known else notion("POST", "/search", query).get("results") or []
    except Exception:  # noqa: BLE001  its text may hold the id
        if not known:
            raise
        return None
    hits = [
        page["id"]
        for page in found
        if title(page) == INDEX_TITLE and not page.get("archived") and not page.get("in_trash")
    ]
    if len(hits) != 1:
        return None
    out = []
    for block in blocks(notion, hits[0]):
        cells = [c.strip() for c in text_of(block).split(" | ")]
        if block["type"] == "bulleted_list_item" and len(cells) == 3 and link_of(block):
            out.append((cells[0], cells[1], cells[2].split(" ")[0], link_of(block)))
    return out


def reviews(index, person):
    """The toggle's lines, ordered and labelled as V7's index.py does it."""

    def order(row):
        quarters = [int(value) for value in re.findall(r"Q([1-4])", row[1])]
        years = re.findall(r"\b(20\d{2})\b", row[1])
        rank = {"current": 0, "upcoming": 1, "past": 2}.get(row[2], 3)
        return rank, -(int(years[-1]) if years else 0), -max(quarters, default=0), row[1].lower()

    mine = sorted((r for r in index if r[0].lower() == person.lower()), key=order)
    return [(q + {"current": " (current)", "upcoming": " (upcoming)"}.get(status, ""), url) for _, q, status, url in mine]


def linked(rich):
    """Text and link of rich text, neighbours with one link joined, so Notion's splitting does not count."""
    out = []
    for content, url, _ in shown(rich):
        url = urllib.parse.unquote(url) if url else url
        if out and out[-1][1] == url:
            out[-1] = (out[-1][0] + content, url)
        else:
            out.append((content, url))
    return out


def person_in(heading):
    found = re.search(r"\u2014 (.+?) \u00b7 Q[1-4]", text_of(heading))
    return found.group(1) if found else ""


def paint(notion, block_id, year, n, rows, note, now, site, index=None, lanes=""):
    """Rewrite the words of one callout in place. Blocks are never made or moved, and the only one removed is a table
    row whose lane has no goal; a block of another shape is refused before the first write. With no review index the toggle is left as it is. A lane keeps the name it shows
    for the same goal; `lanes` ("KEY=name;KEY=name") names a goal's lane over that."""
    lanes = {k.strip(): v.strip() for k, _, v in (p.partition("=") for p in lanes.split(";")) if v.strip()}
    found = blocks(notion, block_id)
    kinds = [b["type"] for b in found]
    if len(found) != 5 or not kinds[0].startswith("heading") or kinds[1:] != ["paragraph", "table", "paragraph", "toggle"]:
        raise Refused("block_shape")
    heading, stamped, table, noted, toggle = found
    lines = blocks(notion, table["id"])
    if not lines or len(lines[0]["table_row"]["cells"]) != 4:
        raise Refused("block_shape")
    body = lines[1:]
    labels = ["".join(shown_text for shown_text, _, _ in shown(r["table_row"]["cells"][0])) for r in body]
    links = reviews(index, person_in(heading)) if index else []
    inner = blocks(notion, toggle["id"]) if links else []
    if links and [b["type"] for b in inner] != ["paragraph"]:
        raise Refused("block_shape")
    title, changed = re.sub(r"Q[1-4] \d{4}", f"Q{n} {year}", text_of(heading)), []
    if title != text_of(heading):
        changed.append((heading, {heading["type"]: {"rich_text": [piece(title)]}}))
    gone = []
    changed.append((stamped, {"paragraph": {"rich_text": [piece(stamp(now), color="gray")]}}))
    for line, shown_name, goal in zip(body, labels, assign(labels, rows, lanes)):
        if not goal:
            gone.append(line)
            continue
        same = first_word(shown_name) == first_word(goal["name"])
        name = lanes.get(goal["key"]) or (shown_name if same else goal["name"])
        cells = [
            [piece(name, f"{site}/browse/{goal['key']}")],
            bar(goal["done"], goal["all"]),
            [piece(f"{goal['done']} / {goal['all']}")],
            [piece(goal["status"], color=COLOR[goal["status"]])],
        ]
        if [shown(c) for c in line["table_row"]["cells"]] != [shown(c) for c in cells]:
            changed.append((line, {"table_row": {"cells": cells}}))
    if text_of(noted) != note:
        changed.append((noted, {"paragraph": {"rich_text": [piece(note)]}}))
    if links:
        parts = []
        for name, url in links:
            parts += ([piece("\n")] if parts else []) + [piece(name, url)]
        if linked(inner[0]["paragraph"].get("rich_text") or []) != linked(parts):
            changed.append((inner[0], {"paragraph": {"rich_text": parts}}))
    for block, body_ in changed:
        notion("PATCH", f"/blocks/{block['id']}", body_)
    for line in gone:
        notion("DELETE", f"/blocks/{line['id']}", None)
    return len(changed) + len(gone)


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


# ---- the review page ----


def write_section(folder, notion, once, page, text):
    """Our one toggle on a review page: added at the end when missing, rewritten only while it still holds what we
    last wrote. -> added | written | same | edited | two_sections"""
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()
    text = text[:200_000]
    body = {"rich_text": [piece(text[i : i + 2000]) for i in range(0, len(text), 2000)]}
    found = [b for b in blocks(notion, page) if b["type"] == "toggle" and text_of(b) == SECTION]
    if len(found) > 1:
        return "two_sections"
    if not found:
        inner = [{"object": "block", "type": "paragraph", "paragraph": body}]
        new = {"object": "block", "type": "toggle", "toggle": {"rich_text": [piece(SECTION)], "children": inner}}
        once("PATCH", f"/blocks/{page}/children", {"children": [new]})
        out = "added"
    else:
        inner = blocks(notion, found[0]["id"])
        if [b["type"] for b in inner] != ["paragraph"] or inner[0].get("has_children"):
            return "edited"
        have = text_of(inner[0])
        if have != text:
            if load(folder, SECTIONS).get(page) != digest(have):
                return "edited"  # someone's words: kept, and nothing is written
            notion("PATCH", f"/blocks/{inner[0]['id']}", {"paragraph": body})
        out = "same" if have == text else "written"
    with LOCK:
        written = load(folder, SECTIONS)
        written[page] = digest(text)
        store(folder, written, SECTIONS)
    return out


def review_pages(folder, jira, notion, once, index, project, person, today):
    """This quarter's review page, and in a quarter's first week also the one that just ended."""
    year, n = quarter(today)
    todo = [(year, n)] + ([after(year, n, -1)] if (today - bounds(year, n)[0]).days < 7 else [])
    out = []
    for y, q in todo:
        url = next((u for who, at, _, u in index if who.lower() == person.lower() and at == f"Q{q} {y}"), "")
        page = re.search(r"[0-9a-f]{32}", url.split("?")[0].replace("-", ""))
        if not page:
            out.append("no_review_page")
            continue
        rows = figures(folder, jira, project, y, q, today)
        saved = load(folder).get(name_of(project, *after(y, q)))
        text = review(jira, project, y, q, rows, (bounds(y, q)[1] - today).days < 7, saved)
        out.append(write_section(folder, notion, once, page.group(), text))
    return " ".join(out)


# ---- the job ----


def publish(folder, jira, notion, fetch, environ, now, people=PEOPLE, once=None):
    """Write each person's block and review section, when switched on and V7 no longer writes the block."""
    if (environ.get("GOALS_BLOCK") or "").strip().lower() != "on":
        return {"block": "off"}
    if v7_still_writes(fetch):
        return {"block": "v7_still_writes"}
    callouts = dict(p.strip().split("=", 1) for p in (environ.get("GOALS_CALLOUTS") or "").split(",") if "=" in p)
    site = (environ.get("JIRA_BASE_URL") or "").strip().rstrip("/")
    if not site or any(project not in callouts for project in people):
        return {"block": "not_configured"}
    today, out = now.date(), {}
    year, n = quarter(today)
    index = review_index(notion, (environ.get("GOALS_INDEX_PAGE") or "").strip())
    names, failed = environ.get("GOALS_LANES") or "", 0
    for project in people:  # one person's refusal or failure never stops the other's
        part = project
        try:
            rows = figures(folder, jira, project, year, n, today)
            note = note_for(unattached(jira, project, year, n, {r["key"] for r in rows}), rows)
            out[part] = paint(notion, callouts[project], year, n, rows, note, now, site, index, names)
            part = f"{project} review"
            person = person_in(blocks(notion, callouts[project])[0])
            out[part] = (
                review_pages(folder, jira, notion, once or notion, index, project, person, today) if index else "no_index"
            )
        except Exception as error:  # noqa: BLE001  a fixed code or the type only: its text may hold a name
            out[part] = str(error) if isinstance(error, Refused) else type(error).__name__
            failed += 1
    return {**out, "block": "written" if not failed else "failed" if failed == len(people) else "partly"}


def tick(folder, jira, notion, fetch, environ, now, once=None):
    """One pass: keep the lists approved earlier, close quarters that are over, and publish. -> fixed codes and counts
    only."""
    today, missed = now.date(), 0
    for project, year, n, cut in BEFORE:
        if name_of(project, year, n) not in load(folder):
            try:
                goals, _ = rebuild(jira, project, year, n, cut)
                if any(g["tasks"] for g in goals):
                    save(folder, project, year, n, goals, cut, "")
            except Exception:  # noqa: BLE001  counted below, tried again on the next pass
                missed += 1
    for key, record in load(folder).items():
        project, at = key.split()
        year, n = int(at[:4]), int(at[-1])
        if "final" not in record and today > bounds(year, n)[1]:
            try:
                figures(folder, jira, project, year, n, today)
            except Exception:  # noqa: BLE001
                missed += 1
    out = publish(folder, jira, notion, fetch, environ, now, once=once)
    return {**out, "not_done": missed} if missed else out
