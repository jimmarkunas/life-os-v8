"""Who owes whom, from Jim's personal follow-up store, where a source states it.

V7's hand load left the open promises without a side. This reads the same store in the refresh job, read only, with the
login that job already has, and brings the side, the date and whether each is still open, under V7's record ids. The words
of a promise are read here to check them and never kept.

The store has no column for the other party. Two cases state it: a next step of a meeting note with a named owner, kept as
"Name Surname: what", and words that begin with "Jim owes Name Surname" or "Name Surname owes Jim", from any source. Only
those give an OWES link, from the one who owes to the promise or from the promise to the one it is owed to, and only when
exactly one person of V7's area has that full name. It is `inferred`, as the person is known by name alone, and carries the
day the store last saw the promise. A name found among other words is a guess: counted, never linked."""

import json
import os
import re
import threading
from datetime import datetime, timezone

from brain import people
from brain.contract import AREA_V7

SOURCE, NOTE = "followup:personal", "https://notes.granola.ai/d/"
WAIT = 100  # seconds for the store: V7's tunnel tries again for minutes, and the whole job is stopped after nine
MAX_AGE, MAX_THREADS = 2 * 3600, 1000  # as V7 reads the store
_FULL = r"([A-Z][A-Za-z'\-]+(?: [A-Z][A-Za-z'\-]+){1,2})"
_STATED = re.compile(rf"^{_FULL}: ")  # a full name, as V7 writes the owner of a step
_SAID = {"jim": re.compile(rf"^Jim owes {_FULL}\b(?! [A-Z]|\s*(?:,|&|/|and\b|or\b)\s*[A-Z])"), "external": re.compile(rf"^{_FULL} owes Jim\b")}
_SIDE = {"jim": "by_jim", "external": "to_jim"}
_SCOPES = "SELECT generated_at, state FROM v7_followup_payload WHERE LEFT(scope_key, 9) = 'personal|'"
_OPEN = (
    "SELECT t.thread_id, COALESCE(o.checkpoint_at, t.checkpoint_at), t.last_accepted, t.owner, t.outcome, "
    "t.checkpoint_basis, o.checkpoint_at, t.source_refs FROM v7_followup_threads t "
    "LEFT JOIN v7_followup_overrides o ON o.thread_id = t.thread_id "
    f"WHERE t.workspace = 'personal' AND t.resolution = 'open' ORDER BY t.thread_id LIMIT {MAX_THREADS + 1}"
)
_CLOSED = "SELECT LEFT(thread_id, 16) FROM v7_followup_threads WHERE workspace = 'personal' AND resolution <> 'open'"


def listed(table):
    """True when the source list switches this source on: its row says Personal and meta."""
    return any((r["ref"].strip("` "), r["workspace"].strip(), r["use"]) == (SOURCE, "Personal", "meta") for r in table)


def reason(error):
    """A fixed word for the counts: V7's store codes, or the class of the error. Never its text."""
    code = str(error).split(":")[0]
    return code if re.fullmatch(r"(?:STORE|FOLLOWUPS)_[A-Z_]{3,40}", code) else type(error).__name__


def _connect():
    from lifeos.platform import db, followup_threads
    from tools import graph_index_sync as job  # of the refresh release only: the gateway holds this file but never runs it

    followup_threads.vendor_driver()
    login = {**job.load_secrets({}, optional=job.graph_people_sources.HOSTINGER_NAMES), **{k: v for k, v in os.environ.items() if v}}
    return db.connect(followup_threads.store_settings(login))


def _read(connect, now):
    """-> (open rows, ids that are not open). Every account must be fresh, as V7 asks: else a promise that is kept by now
    would still count as open."""
    with connect() as connection:
        cursor = connection.cursor()
        cursor.execute(_SCOPES)
        scopes = cursor.fetchall()
        for stamp, state in scopes:
            age = (now - datetime.fromisoformat(stamp).astimezone(timezone.utc)).total_seconds()
            if state not in ("PASS", "DEGRADED") or not -300 <= age <= MAX_AGE:
                raise ValueError("FOLLOWUPS_NOT_FRESH")
        cursor.execute(_OPEN)
        rows = cursor.fetchall()
        cursor.execute(_CLOSED)
        closed = {ident for (ident,) in cursor.fetchall()}
    if not scopes or len(rows) > MAX_THREADS or (not rows and any(state == "DEGRADED" for _, state in scopes)):
        raise ValueError("FOLLOWUPS_INCOMPLETE")
    return rows, closed


def _in_time(work):
    """work(), given up after WAIT seconds."""
    box = []

    def run():
        try:
            box.append((work(), None))
        except BaseException as error:  # noqa: BLE001 - raised again below, in the caller's thread
            box.append((None, error))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(WAIT)
    if not box:
        raise ValueError("FOLLOWUPS_TIMEOUT")
    if box[0][1]:
        raise box[0][1]
    return box[0][0]


def _rules():
    """V7's own judgement: which words leave a row out, whom words seem to name, and how sure a date is."""
    from lifeos.platform import followup_threads
    from lifeos.platform.graph import graph_workspace_exclude as exclude

    left_out = lambda words: bool(exclude.left_out([words]) or exclude.names_bytalos([words]))
    return left_out, followup_threads.person_in, followup_threads.date_basis


def _stated(words, owner, refs):
    """The full name of the other party where the source states it in the promise's own direction, else None. Words that
    name two parties or two promises state none."""
    said = _SAID[owner].match(words) if owner in _SAID and len(re.findall(r"\bowes?\b", words)) == 1 else None
    if not said and owner == "external" and any(r.startswith(NOTE) for r in json.loads(refs)):
        said = _STATED.match(words)
    return said and said[1]


def build(rows_of, driver, connect=None, rules=None, now=None):
    """Fills load.py's `_Build`. Without `driver` (print-only) the graph is not read: each stated name counts as one held
    person, so the links are the most there can be, and closed promises are not known."""
    left_out, person_in, date_basis = rules or _rules()
    found, closed = _in_time(lambda: _read(connect or _connect, now or datetime.now(timezone.utc)))
    area = driver._run(rows_of.v7.gw.READ_AREA_NODES, {"ns": AREA_V7}) if driver else []
    known, notes = people.names(area), rows_of.notes
    for ident, checkpoint, accepted, owner, words, basis, override, refs in found:
        if left_out(words):
            notes["owes:left_out"] += 1
            continue
        due, seen = str(checkpoint or "")[:10], str(accepted or "")[:10]
        mine = rows_of.node("Commitment", "Personal", ident[:16], status="open", due=due, owed=_SIDE.get(owner, "unknown"),
                            due_basis=("guess" if date_basis(basis, override, due) == "guess" else "source") if due else "",
                            source_version=seen or rows_of.day)  # fmt: skip
        stated = _stated(words, owner, refs)
        if not stated:
            notes["owes:guess_not_linked"] += bool(person_in(words))
            continue
        notes["owes:stated"] += 1
        name = people._name(stated)
        ids = known.get(name, ()) if driver else {"Personal/Person:" + rows_of.v7.key("person", name)}
        if len(ids) != 1:
            notes["owes:several_people" if ids else "owes:no_such_person"] += 1
            continue
        # V8's copy of the person has no name and no facts: _merge keeps a fuller row, graph.py drops whom V7 leaves out
        them = rows_of.node("Person", "Personal", next(iter(ids)).split(":", 1)[1])
        ends = (mine, them) if owner == "jim" else (them, mine)
        rows_of.link("OWES", *ends, basis="inferred", version=seen)
    still_open = {ident[:16] for ident, *_ in found}
    for row in area:  # V7's own copy still says open: V8's value wins
        p = row["p"]
        if (p.get("kind"), p.get("ws"), p.get("source")) == ("Commitment", "Personal", SOURCE) and p["key"] not in still_open:
            rows_of.node("Commitment", "Personal", p["key"], status="closed" if p["key"] in closed else "withdrawn")
