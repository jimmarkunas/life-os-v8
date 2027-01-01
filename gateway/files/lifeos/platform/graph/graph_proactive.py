"""Proactive intelligence (step 58, with step 45): up to three signals Jim did not ask about, each with its evidence.

It works on the records as the workspace graph really stores them (`graph_workspace`): a record is
{kind, ws, key, source, source_version, name, status, due, owed, due_basis, ...} and a link is
{type, src, dst, ws, seen_on, source, basis, confidence, ...}, with ids `<ws>/<Kind>:<key>`. Four signals are worth a minute:
a commitment overdue or due within a week; an open task late or due soon that holds up a project; a goal with a date and no
open task moving it; a person met before who works at a target company with nothing open about it. (A promise made in a
meeting is not among them: no link joins a commitment to a meeting, so no record can state it.) A link or a match that is
only inferred is named as inferred, and the signal is marked so.

Off by default behind one switch (GRAPH_PROACTIVE). `detect` and `brief` work only on the records and links they are given;
`for_caller` gets those through `graph_workspace_read.Reader`, under the caller's own live grants, and is the `signals` part
of `jim_context`: the daily briefing on demand, with the overdue items of `jim_context` (`late_signals`) in the same three
places. Nothing is stored or sent here. An answer of Jim's is one ordinary memory line that holds a code and no content; the
code changes with the evidence, so a signal whose facts changed comes back.

A signal needs a source on its records and links, or it is dropped. A signal Jim dismissed, marked known or incorrect, or
that was shown with the same evidence, is not shown again until the evidence changes. A snoozed one waits for its date.
Analytics (step 57) may add candidates through `hints`; if it gives nothing, or fails, the rest is unchanged."""

import calendar
import functools
import hashlib
import re
import time
from datetime import date, timedelta

from lifeos.platform.gate import mcp_access
from lifeos.platform.graph import graph_index as gi, graph_life_key, graph_workspace as gw, graph_workspace_read as gwr

LIFE, BUILD = ("Personal", "Bytalos", "TGP"), "Build"
MAX_SHOWN, SOON, GOAL_WINDOW, MET = 3, 7, 60, 90
DISPOSITIONS = ("pursue", "dismiss", "snooze", "known", "incorrect")
WEIGHT = {"promise": 5, "risk": 5, "prerequisite": 4, "opportunity": 4, "decision": 3, "connection": 3, "neglected": 2}
EFFORT = {"low": 0, "medium": 1, "high": 2, "unknown": 1}
ESTIMATE = {
    "connection": "low (estimate: one message)",
    "neglected": "low (estimate: one task to write)",
}  # of its next step
NAME_MATCH = "-name-match"  # how the source of a link ends when only the name ties the person to it
TICKETS = 5000  # the JFM numbers a hashed record key is compared with


def enabled(value):
    return (value or "").strip().lower() in ("on", "1", "true", "yes")


GRAPH, ANSWERS = "AuraDB workspace graph", "Honcho memory (Jim's answers to signals)"
# Jim's answer to a signal is one memory line: a word, the code and, for a snooze, its date. Nothing else.
FEEDBACK = re.compile(
    r"^\s*(?:\[decision\]\s*)?(?:Dismissed|Known|Wrong|Pursued|Snoozed(?= briefing signal \S+ until \d))"
    r" briefing signal (sig-[a-p]{10}(?: until \d{4}-\d\d-\d\d)?)\b",
    re.IGNORECASE,
)
HOW = (
    "When Jim answers one, store one line with memory_store (Personal), with no other words: 'Dismissed briefing signal "
    "<code>' (or Known, Wrong, Pursued in place of Dismissed), or 'Snoozed briefing signal <code> until YYYY-MM-DD'."
)


def _day(text):
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


DONE = frozenset(
    {"done", "closed", "resolved", "complete", "completed", "cancelled", "canceled", "won't do", "wont do"}
)
CLIMB = 4  # links up from a task to the project or goal it belongs to


def _scope(allowed):
    """Build is a view of its own: never mixed with the life workspaces."""
    allowed = set(allowed or ())
    return {BUILD} if allowed == {BUILD} else allowed - {BUILD, "TGP"}  # TGP never comes out, whatever is asked


def _brain_rows(host, caller, own):
    """The same merged, permission-checked graph that brain_find reads; no separate V7-area view."""
    from brain import graph as brain_graph

    class ScopedHost:
        def scope(self, asked):
            return ("Personal",) if own else host.scope(asked)

        def aura(self, statement, **params):
            return host.aura(statement, **params)

        def today(self):
            return host.today()

    scoped = ScopedHost()
    scope = brain_graph._scope(scoped, caller)
    graph = brain_graph._graph(scoped, caller, scope)
    links = [
        {"type": key[0], "src": key[1], "dst": key[2], **link}
        for key, link in graph.links.items()
    ]
    return list(graph.records.values()), links, scope, graph.stale


def _resolve_signal_records(host, caller, records, candidates, scope):
    """Apply the brain's shared evidence resolver to the exact graph records behind these signals."""
    if not candidates:
        return set()
    from brain import text as brain_text

    by_id = {str(row.get("id") or f"{row.get('ws')}/{row.get('kind')}:{row.get('key')}"): row for row in records}
    wanted = {ident for signal in candidates for ident in str(signal.get("key") or "").partition(":")[2].split(",") if ident}
    selected = [row for ident, row in by_id.items() if ident in wanted]
    passages = []
    for row in selected:
        source = str(row.get("source") or "unknown")
        key = str(row.get("key") or "")
        ref = brain_text._record_ref(row) or f"record:{row.get('id')}"
        details = [str(row.get("name") or "record"), str(row.get("id") or "")]
        details.extend(f"{field}: {row[field]}" for field in ("status", "due", "quarter", "ticket") if row.get(field) not in (None, ""))
        passages.append({"ref": ref, "source": source.partition(":")[0], "ws": row.get("ws"), "title": row.get("name") or "record",
                         "heading": "current graph record", "text": "\n".join(details), "edited": row.get("source_version") or "",
                         "score": 0, "more": False, "owner_current": True, "record_id": str(row.get("id"))})
    if not passages:
        return set()
    brain_text._truth(host, caller, passages, set(scope), time.monotonic() + brain_text.END, records=selected)
    return {p["record_id"] for p in passages if p.get("basis") not in ("confirmed", "inferred")}


def _seen(item):
    """The day a record or link was last seen: a link says it (`seen_on`), a record says it in its source version."""
    return _day(item.get("seen_on")) or _day(item.get("source_version"))


def _sourced(item):
    return bool(item.get("source")) and _seen(item) is not None


@functools.lru_cache(maxsize=3)
def _tickets(kind):
    """{record key: ticket key}: a record keeps only the hash of its JFM key, which the loader makes with `id_key`."""
    return {graph_life_key.id_key(kind.lower(), f"JFM-{n}"): f"JFM-{n}" for n in range(1, TICKETS + 1)}


def _ref(item):
    """What to look up: the ticket of a Jira record, else a plain word for what it is. A record holds no page link, and its
    own key is never shown."""
    matched = ", matched by name" if item["source"].endswith(NAME_MATCH) else ""
    if item.get("type") == "WORKS_AT":  # who says so and since when, so that a reader can judge it
        name = next(
            (n for lists in gw.G2_LIST.values() for n, labels in lists.items() if item["source"] in labels), None
        )
        return f"employer from the {name or 'source'} of {_seen(item).isoformat()}{matched}"
    if "type" in item:
        return item["type"].replace("_", " ").lower() + " link" + matched
    if item["source"] == "jira:jfm" and item["kind"] in ("Task", "Project", "Goal"):
        return _tickets(item["kind"]).get(item["key"], item["kind"].lower())
    return item["kind"].lower()


def _evidence(*items):
    return [{"source": i["source"], "seen": _seen(i).isoformat(), "ref": _ref(i)} for i in items]


def _signal(
    kind, ids, title, why, items, guess, ws, today, due=None, confirmed=True, next_step="", facts=(), timing=""
):
    """`guess` is how much work this kind usually is, for the score. The signal itself says an estimate of its next step, or
    unknown when it only repeats a dated item: no record states an effort."""
    items = [i for i in items if i]
    key = kind + ":" + ",".join(sorted(ids))
    return {
        "key": key,
        "kind": kind,
        "title": title,
        "why_now": why,
        "evidence": _evidence(*items) if all(_sourced(i) for i in items) else [],
        "facts": list(facts),  # what the signal rests on, as dates and words that do not change with a reload
        "due": due.isoformat() if due else None,
        "timing": f"by {due.isoformat()}" if due else timing,
        "effort": ESTIMATE.get(kind, "unknown"),
        "repeats": kind in ("promise", "risk"),  # an open dated item the daily picture already lists as a commitment
        "workspaces": sorted(ws),
        "confirmed": confirmed,
        "next": next_step,
        "score": WEIGHT[kind]
        + (
            3
            if due and 0 <= (due - today).days <= 7
            else 1
            if due and 0 <= (due - today).days <= 30
            else 1
            if due and -7 <= (due - today).days < 0
            else 0
        )
        + (1 if confirmed else 0)
        - EFFORT[guess],
    }


def _quarter_end(label):
    found = re.fullmatch(r"goals-(20\d\d)-q([1-4])", str(label or ""))
    if not found:
        return None
    year, month = int(found.group(1)), int(found.group(2)) * 3
    return date(year, month, calendar.monthrange(year, month)[1])


def _name(n):
    return str(n.get("name") or n["kind"]).strip()


def _opens(n):
    status = n.get("status")
    if n["kind"] != "Task" or not isinstance(status, str) or not status.strip():
        return False
    normalized = status.strip().casefold()
    return normalized != gw.UNKNOWN.casefold() and normalized not in DONE


def _may_open(n):
    """Not known to be done: "no open task" is only said when every task's status says so."""
    return n["kind"] == "Task" and str(n.get("status") or "").strip().casefold() not in DONE


def detect(nodes, links, allowed, today):
    """Every candidate, before ranking. `nodes` and `links` are the stored records and links of the workspace graph, as the
    loader reads them back. The workspace limit is applied first, to records and links alike; a hidden one is never used."""
    scope = _scope(allowed)
    by_id = {}
    for n in nodes:
        if n.get("ws") in scope and not n.get("suppressed"):
            by_id[n.get("id") or f"{n['ws']}/{n['kind']}:{n['key']}"] = n
    link = [
        k
        for k in links
        if k.get("ws") in scope
        and not k.get("suppressed")
        and k.get("src") in by_id
        and k.get("dst") in by_id
        and by_id[k["src"]]["ws"] == by_id[k["dst"]]["ws"] == k["ws"]
    ]
    out, up, owes, attended, works = [], {}, {}, {}, {}
    for k in link:
        if k["type"] in ("PART_OF", "SUPPORTS") and k.get("basis") == "confirmed":
            up.setdefault(k["src"], []).append(k)
        elif k["type"] == "OWES":
            owes.setdefault(k["src"], []).append(k)
            owes.setdefault(k["dst"], []).append(k)
        elif k["type"] == "ATTENDED" and str(k.get("source")).startswith("granola:"):  # an invite alone is no meeting
            attended.setdefault(k["src"], []).append(k)
        elif k["type"] == "WORKS_AT":
            works.setdefault(k["src"], []).append(k)

    def holds(task_id):
        """The projects and goals an open task belongs to, with the links that say so: [(record id, [links])]."""
        found, seen, edge = [], {task_id}, [(task_id, [])]
        for _ in range(CLIMB):
            step = []
            for here, path in edge:
                for k in up.get(here, ()):
                    there = k["dst"]
                    if there in seen:
                        continue
                    seen.add(there)
                    if by_id[there]["kind"] in ("Project", "Goal"):
                        found.append((there, [*path, k]))
                    step.append((there, [*path, k]))
            edge = step
        return found

    open_tasks = {i: n for i, n in by_id.items() if _opens(n)}
    may_open = {i: n for i, n in by_id.items() if _may_open(n)}
    moved = {}  # project or goal id -> a task that is part of it and is open, or whose status is not known
    for tid in may_open:
        for rid, _path in holds(tid):
            moved.setdefault(rid, tid)
    # 1. a commitment by Jim or to Jim, overdue or due within a week
    for rid, c in by_id.items():
        d = _day(c.get("due"))
        if c["kind"] != "Commitment" or c.get("status") != "open" or c.get("owed") not in ("by_jim", "to_jim") or not d:
            continue
        if (d - today).days > SOON:
            continue
        guess = c.get("due_basis") == "guess"  # nobody wrote the date down: it is said so
        ties = [(k, k["dst" if k["src"] == rid else "src"]) for k in owes.get(rid, ()) if k["basis"] == "inferred"]
        ties = [(k, w) for k, w in ties if by_id[w]["kind"] == "Person"]
        named = f" (the person is inferred from its words: {_name(by_id[ties[0][1]])})" if len(ties) == 1 else ""
        way = "by you" if c["owed"] == "by_jim" else "to you"
        late = f"overdue since {d.isoformat()}" if d < today else f"due {d.isoformat()}"
        out.append(
            _signal(
                "promise",
                [rid],
                f"A commitment {way} is {late}{named}",
                "the date is a guess, not written in the source" if guess else "its date is written in the source",
                [c, *(k for k, _ in ties[:1] if named)],  # the inferred link is evidence too
                "medium",
                {c["ws"]},
                today,
                due=d,
                confirmed=not guess and not named,  # a person added from its words makes the signal inferred
                next_step="Do it, move its date or close it",
                facts=[f"due {d.isoformat()}", c["source"], c["owed"], *([ties[0][1]] if named else [])],
            )
        )
    # 2. an open task late or due soon that holds up a project or a goal
    for tid, t in open_tasks.items():
        d = _day(t.get("due"))
        if not d or (d - today).days > SOON or not holds(tid):
            continue
        rid, path = holds(tid)[0]
        late = f"overdue since {d.isoformat()}" if d < today else f"due {d.isoformat()}"
        out.append(
            _signal(
                "risk",
                [tid, rid],
                f"{_name(t)} is {late} and is part of {_name(by_id[rid])}",
                "an open task of it is late" if d < today else "an open task of it is due soon",
                [t, *path],
                "medium",
                {t["ws"]},
                today,
                due=d,
                next_step=f"Do or move {_name(t)}",
                facts=[f"due {d.isoformat()}", t["source"], str(t.get("status"))],
            )
        )
    # 2b. a goal with a date and no open task moving it
    for rid, g in by_id.items():
        if g["kind"] != "Goal" or str(g.get("status") or "").strip().casefold() in DONE:
            continue
        twin = [
            p
            for p in by_id.values()
            if p["kind"] == "Project" and p["ws"] == g["ws"] and p["source"] == g["source"] and _name(p) == _name(g)
        ]
        d = _quarter_end(g.get("quarter")) or next((_day(p.get("due")) for p in twin if _day(p.get("due"))), None)
        if not d or (d - today).days > GOAL_WINDOW:
            continue
        ids = [rid, *(f"{p['ws']}/Project:{p['key']}" for p in twin)]
        if any(i in moved for i in ids):
            continue
        late = f"its date, {d.isoformat()}, has passed" if d < today else f"its date is {d.isoformat()}"
        out.append(
            _signal(
                "neglected",
                [rid],
                f"No open task moves {_name(g)}",
                f"{late}, and no open task is part of it"
                + (" (its project is matched by the same title: inferred)" if twin else ""),
                [g],
                "low",
                {g["ws"]},
                today,
                due=d,
                confirmed=not twin,
                next_step=f"Make a task for {_name(g)}, move its date or drop it",
                facts=[f"date {d.isoformat()}", g["source"]],
            )
        )
    # 3. a person met before who works at a target company, with no task or commitment about it open
    for cid, co in by_id.items():
        if co["kind"] != "Company" or co.get("source") not in gwr.TARGETS:
            continue
        people = []
        for pid, edges in works.items():
            for w in edges:
                ended = _day(w.get("true_until"))
                if w["dst"] != cid or (ended and ended < today):
                    continue
                met = [(_day(m.get("seen_on")), m) for m in attended.get(pid, ()) if _day(m.get("seen_on"))]
                met = [
                    (d, m) for d, m in met if d <= today
                ]  # the day the attendance link was seen, not the meeting's record
                met = [
                    (d, m)
                    for d, m in met
                    if m.get("basis") == "confirmed"
                    and not str(m.get("source") or "").endswith(NAME_MATCH)
                ]
                if met and w.get("basis") == "confirmed" and not str(w.get("source") or "").endswith(NAME_MATCH):
                    people.append((max(met, key=lambda x: x[0]), by_id[pid], pid, w))
        if not people:
            continue
        word = re.compile(r"\b" + re.escape(_name(co).casefold()) + r"\b")
        staff = {pid for _, _, pid, _ in people} | {
            k["src"] for edges in works.values() for k in edges if k["dst"] == cid
        }
        about = any(word.search(str(t.get("name") or "").casefold()) for t in may_open.values() if t["ws"] == co["ws"])
        about = about or any(  # an open commitment owed to or by someone who works there
            c["kind"] == "Commitment"
            and c.get("status") == "open"
            and any((o["dst"] if o["src"] == cid2 else o["src"]) in staff for o in owes.get(cid2, ()))
            for cid2, c in by_id.items()
        )
        if about:
            continue
        (day, m), person, pid, w = max(people, key=lambda x: x[0][0])
        who, at = _name(person), f"{_name(co)}, a target company"
        by_name = any(k["source"].endswith(NAME_MATCH) for k in (m, w))  # maybe another person of the same name
        out.append(
            _signal(
                "connection",
                [cid],
                f"A contact named {who} works at {at}; you met someone of that name on {day.isoformat()}"
                if by_name
                else f"You met {who} on {day.isoformat()}; they work at {at}",
                "no open task or commitment mentions it",
                [m, w, co],
                "low",
                {co["ws"]},
                today,
                confirmed=not by_name and m.get("basis") == "confirmed" and w.get("basis") == "confirmed",
                next_step=f"Think about writing to {who}",
                timing=f"no deadline; last met {day.isoformat()}",
                facts=[f"met {day.isoformat()}", co["source"], w["source"], pid, m["source"], m["dst"]],
            )
        )
    return [s for s in out if s["evidence"]]  # nothing without a source


def hints(fn, nodes, links, allowed, today):
    """Candidates from analytics (step 57). One call, `fn(nodes, links, allowed, today)`, and one result: a list of signals in
    the shape `_fit` checks, the shape of what `detect` gives. A signal that does not fit is dropped; None, nothing or a failure
    gives nothing."""
    try:
        found = fn(nodes, links, allowed, today) if fn else None
    except Exception:  # analytics must never stop the briefing
        return []
    scope = _scope(allowed)
    return [_filled(s) for s in (found if isinstance(found, list) else []) if _fit(s, scope)]


def _filled(s):
    """A kept hint with what every signal says: its timing, and its effort marked as the estimate it is."""
    effort = s["effort"] if s["effort"] == "unknown" else f"{s['effort']} (estimate)"
    return {**s, "timing": s.get("timing") or (f"by {s['due']}" if s.get("due") else "no deadline"), "effort": effort}


def _fit(s, scope):
    """A hint is kept only if every field is there with its type, a source stands on every evidence item, and only allowed
    workspaces are named."""
    if not isinstance(s, dict):
        return False
    words = ("key", "title", "why_now", "next")
    if not all(isinstance(s.get(w), str) and s[w].strip() for w in words):
        return False
    if s.get("kind") not in WEIGHT or type(s.get("score")) not in (int, float) or s.get("effort") not in EFFORT:
        return False
    if not isinstance(s.get("confirmed"), bool) or not (s.get("due") is None or _day(s["due"])):
        return False
    facts, proof, spaces = s.get("facts"), s.get("evidence"), s.get("workspaces")
    return (
        isinstance(facts, list)
        and all(isinstance(f, str) for f in facts)
        and isinstance(proof, list)
        and bool(proof)
        and all(
            isinstance(e, dict) and isinstance(e.get("source"), str) and e["source"] and _day(e.get("seen"))
            for e in proof
        )
        and isinstance(spaces, list)
        and bool(spaces)
        and set(spaces) <= scope
    )


def _print(signal):
    """What a dismissal is tied to: the facts the signal rests on (dates that do not move with a reload), else its evidence."""
    return hashlib.sha256(repr(signal.get("facts") or signal["evidence"]).encode()).hexdigest()[:12]


def brief(candidates, memory, today, degraded=()):
    """-> (the signals to show, at most three; the new `memory`; the text). `memory` maps key to what Jim answered, or to
    what was shown: {"disp", "print", "until"}. Nothing is shown without a source or twice with the same evidence."""
    memory, shown = dict(memory or {}), []
    for s in sorted(candidates, key=lambda s: (-s["score"], _due_rank(s, today), s["key"])):
        if not s["evidence"] or s["score"] < 3:
            continue
        old = memory.get(s["key"])
        if old and old.get("print") == _print(s):
            until = _day(old.get("until"))
            if old.get("disp") != "snooze" or (until and until > today):
                continue  # dismissed, known, incorrect, pursued or already shown: quiet until the evidence changes
        if len(shown) < MAX_SHOWN:
            shown.append(s)
            memory[s["key"]] = {"disp": "shown", "print": _print(s), "until": None}
    return shown, memory, text(shown, degraded)


def _listed_ticket_keys(projects):
    """The dated JFM tickets already shown in the same `jim_context` answer."""
    return {
        row["key"].strip().upper()
        for row in (projects or ())
        if isinstance(row, dict)
        and isinstance(row.get("key"), str)
        and row["key"].strip()
        and row.get("due")
    }


def _ticket_ref(signal):
    """The Jira ticket a signal is about, if its evidence names one."""
    return next(
        (
            evidence["ref"].strip().upper()
            for evidence in signal.get("evidence", ())
            if isinstance(evidence, dict)
            and evidence.get("source") == "jira:jfm"
            and isinstance(evidence.get("ref"), str)
            and evidence["ref"].strip()
        ),
        None,
    )


def _ticket_record_ids(projects):
    """Opaque graph ids for dated Jira tickets already present in the answer, without a ticket-number ceiling."""
    return {
        f"{kind}:{graph_life_key.id_key(kind.lower(), ticket)}"
        for ticket in _listed_ticket_keys(projects)
        for kind in ("Task", "Project", "Goal")
    }


def _listed(signal, ticket_keys, record_ids):
    if _ticket_ref(signal) in ticket_keys:
        return True
    ids = str(signal.get("key") or "").partition(":")[2].split(",")
    return any(record.rsplit("/", 1)[-1] in record_ids for record in ids)


def _records(row):
    """The ids the graph may hold this same item under: its followup thread, its ticket or its Todoist task."""
    ids = {f"Commitment:{str(row['thread_id'])[:16]}"} if row["thread_id"] else set()
    if row["key"]:
        ids |= {f"{kind}:{graph_life_key.id_key(kind.lower(), row['key'])}" for kind in ("Commitment", "Task")}
    if row["task_id"]:
        ids.add("Task:" + graph_life_key.id_key("task", f"todoist-{row['task_id']}"))
    return ids


def late_signals(rows, seen, today):
    """The overdue items of `jim_context` as signals. `rows` are its overdue rows with their `item`; `seen` says how fresh each
    source is. An answer holds until something material changes: the words, the date, who owes whom, or the other party.
    Each is taken from the item's own source, so an outage of another source does not look like a change; a row that
    `waits` depends on a source that is down and is not shown until that is read again. What Jim owes or is owed is news; his own late ticket only repeats a dated item."""
    found = []
    for row in rows:
        item, due = row["item"], _day(row["due"])
        own = _day(item.get("due"))
        mine = row["direction"] == "own_work"
        ident = row["key"] or row["task_id"] or row["thread_id"]
        party = item.get("party") or {}
        stated = party.get("basis") == "source" and not item.get("party_source")
        who = f" ({party['name']})" if stated else ""
        guess = row["date_basis"] != "source"
        way = {"owed_by_jim": "you owe it", "owed_to_jim": "it is owed to you"}.get(row["direction"], "it is your own ticket")
        ref = row["key"] or next(iter(item.get("source_refs") or ()), None) or f"{row['kind']} {ident}"
        found.append(
            {
                "key": f"late:{ident}",
                "kind": "risk" if mine else "promise",
                "title": f"{item.get('text') or 'A promise'}{who} is overdue since {due.isoformat()}",
                "why_now": way + (", and its date is a guess" if guess else ", and its date is written in the source"),
                "evidence": [{"source": s, "seen": seen.get(s) or "unknown", "ref": ref} for s in row["date_source"]],
                "facts": [
                    f"due {(own if own and own < today else due).isoformat()}",
                    row["direction"],
                    str(item.get("text") or item.get("words_revision") or ""),
                    str(party["name"]) if stated else "",
                ],
                "due": due.isoformat(),
                "timing": f"by {due.isoformat()}",
                "effort": "unknown",
                "repeats": mine,
                "confirmed": not guess,
                "next": "Do it, move its date or close it" if row["direction"] != "owed_to_jim" else "Ask for it or close it",
                "score": WEIGHT["promise"] + (1 if (today - due).days <= SOON else 0) - (1 if guess else 0),
                "ticket": row["key"],
                "waits": bool(row.get("waits")),
                "records": _records(row),
            }
        )
    return found


def quiet(answers, today):
    """The codes that stay away today: every answer without a date, and a snooze until its date."""
    pairs = [a.partition(" until ") for a in answers]
    return {code_ for code_, _, until in pairs if not until or (_day(until) or today) > today}


def pick(candidates, today, projects=(), late=(), gone=()):
    """The signals for the daily picture: first what it does not say yet, nearest due date first. One that only repeats an
    open dated item comes last, at most one, and only into a place that is left. A dated Jira ticket already listed in the
    same `jim_context` answer is omitted, and so is a stored record of an item that `late` holds, also when
    Jim answered that one (`gone` has the codes he answered). Fewer than three, or none, is an answer."""
    projects = [*(projects or ()), *({"key": s["ticket"], "due": s["due"]} for s in late if s["ticket"])]
    listed = _listed_ticket_keys(projects)
    record_ids = _ticket_record_ids(projects).union(*(s["records"] for s in late))
    candidates = [s for s in candidates if not _listed(s, listed, record_ids)]
    candidates = [s for s in [*candidates, *(s for s in late if not s["waits"])] if code(s) not in gone]
    new, _, _ = brief([s for s in candidates if not s.get("repeats")], {}, today)
    again, _, _ = brief([s for s in candidates if s.get("repeats")], {}, today)
    return sorted(new, key=lambda s: _due_rank(s, today)) + again[: min(1, MAX_SHOWN - len(new))]


def _due_rank(signal, today):
    """Upcoming dates win ties, then near overdue dates; stale overdue work falls behind soon work."""
    due = _day(signal.get("due"))
    if due is None:
        return (5, 0)
    delta = (due - today).days
    if 0 <= delta <= SOON:
        return (0, delta)
    if -SOON <= delta < 0:
        return (1, abs(delta))
    if SOON < delta <= 30:
        return (2, delta)
    if delta < -SOON:
        return (3, abs(delta))
    return (4, delta)


def answer(memory, key, disp, today, days=14):
    """Jim's reply to one signal. Returns the new `memory`; `snooze` holds it back `days` days."""
    if disp not in DISPOSITIONS or key not in memory:
        return dict(memory)
    until = (today + timedelta(days=days)).isoformat() if disp == "snooze" else None
    return {**memory, key: {**memory[key], "disp": disp, "until": until}}


def text(shown, degraded=()):
    """The lines for the briefing. A quiet day is empty; a day with sources down says so, so it is not read as quiet."""
    lines = [
        f"{i}. {s['title']} ({'confirmed' if s['confirmed'] else 'inferred'}): {s['why_now']}. "
        f"{'By ' + s['due'] + '. ' if s['due'] else 'Timing: ' + s['timing'] + '. ' if s.get('timing') else ''}Effort {s['effort']}. Next: {s['next']}. "
        "Sources: " + "; ".join(f"{e['source']}, {e['ref']} ({e['seen']})" for e in s["evidence"]) + f". Code {code(s)}"
        for i, s in enumerate(shown, 1)
    ]
    if degraded:
        lines.append("Not checked, so quiet does not mean nothing: " + ", ".join(sorted(degraded)))
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------------ the daily picture


def code(signal):
    """The name of one signal with its present evidence. Letters only, so no filter reads it as a phone or card number."""
    digest = hashlib.sha256((signal["key"] + _print(signal)).encode()).hexdigest()[:10]
    return "sig-" + digest.translate(str.maketrans("0123456789", "ghijklmnop"))


def wire(environ, answers, brain_host=None):
    """-> `signals(client id, today)` for jim_context, or None while the switch is off. `answers()` gives what `FEEDBACK`
    finds in memory: the codes Jim answered. Graph candidates come from brain_find's merged, permission-checked read."""
    if not enabled(environ.get("GRAPH_PROACTIVE")):
        return None
    return lambda client_id, today, **more: for_caller(
        None, answers, client_id, today, brain_host=brain_host, **more
    )


BRIEFING = object()  # stands for the `daily_briefing` operation in place of a client id; no caller can send it


class _Briefing(gwr.Reader):
    """The reader of `daily_briefing`. Its login holds that one grant and none on the graph or memory; the gate has already
    checked it, so what it may read is fixed here: Personal, for the briefing alone."""

    def _scope(self):
        return "daily-briefing", ("Personal",)

    def may(self, tool):
        return tool == "memory_recall"  # only the codes of Jim's answers are read, never a memory


def for_caller(run, answers, client_id, today, access=mcp_access.load, projects=(), late=(), down=(), brain_host=None):
    """The `signals` part for one signed-in caller: at most three items and the same as `text`. It never breaks the pack
    around it: a source that cannot be read (`down`, or the graph) is named and the rest is shown. When Jim's answers cannot
    be read nothing is shown, because a dismissed signal must not come back."""
    own = client_id is BRIEFING
    for facts in ({},) if own else ({"credential": client_id}, {"oauth_client": client_id}):
        reader = (_Briefing if own else gwr.Reader)(run, gw.NS_REAL, "http", facts, want=("Personal", "Bytalos"), access=access)
        try:
            reader._scope()
        except gi.Refused as error:
            if str(error) == "READER_UNKNOWN":
                continue
            break
        except Exception:  # noqa: BLE001  an unreadable grant file is a no
            break
        try:
            if brain_host is None:
                raise gi.Refused("SOURCE_UNAVAILABLE")
            records, links, scope, stale = _brain_rows(brain_host, client_id, own)
            # a row kept from an earlier load is no news: its source is named stale, and nothing is raised from it.
            # Where the state of a source is unknown, its rows stay, and it is named
            candidates = detect(records, links, scope, today)
            uncertain = _resolve_signal_records(brain_host, client_id, records, candidates, scope)
            for signal in candidates:
                ids = set(str(signal.get("key") or "").partition(":")[2].split(","))
                if ids & uncertain:
                    signal["confirmed"] = False
                    signal["why_now"] = f"{signal['why_now']}; a current record owner was not established"
            found = [s for s in candidates if not any(stale.get(e["source"]) for e in s["evidence"])]
            down = [*down, *(f"{source} (stale, last good load {day})" for source, day in sorted(stale.items()) if day)]
            if unknown := [source for source, day in stale.items() if not day]:
                from brain import states

                down.append(f"refresh state unknown for {states.named(unknown)}")
        except Exception:  # noqa: BLE001  never a message or a value
            found, down = [], [*down, GRAPH]
        # a stored commitment or task cannot be matched to an answered item while its own source is down
        unread = {name.split()[0].strip(":").lower() for name in down}
        found = [s for s in found if not s["repeats"] or s["evidence"][0]["source"].partition(":")[0] not in unread]
        try:
            gone = answers() if reader.may("memory_recall") else None
        except Exception:  # noqa: BLE001
            gone = None
        if gone is None:
            return {"status": "unknown", "source": ANSWERS, "not_checked": sorted([*down, ANSWERS]),
                    "text": f"No briefing: {ANSWERS} could not be read."}
        shown = pick(found, today, projects, late, quiet(gone, today))
        fields = ("title", "why_now", "evidence", "due", "timing", "effort", "confirmed", "next")
        items = [{"code": code(s), **{f: s[f] for f in fields}} for s in shown]
        return {
            "status": "partial" if down else "ok",
            "source": GRAPH,
            "items": items,
            "not_checked": sorted(down),
            "text": text(shown, down) or "Nothing new: every source was read.",
            "dismiss": HOW,
        }
    return {"status": "not_allowed", "source": GRAPH}
