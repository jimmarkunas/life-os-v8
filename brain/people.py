"""What the LinkedIn export says of a person the graph already holds: the job title and the day they connected with Jim.

V7's hourly job keeps the export in the network store and makes the people records from it, without these two facts. The store
is read here as V7 reads it, with the login the refresh job already holds, one SELECT. A record of this source has no name:
it only adds to a person of V7's area, and graph.py never shows it alone, so nobody V7 leaves out comes back. Two people who
cannot be told apart by name get nothing. Emails and profile links are never read."""

import os
import re
import threading

from brain import career
from brain.contract import AREA_V7

SOURCE, SECONDS = "linkedin:export", 120  # a store that does not answer in time must not cost the other sources their load
READ = (
    "SELECT p.person_key, p.display_name, p.connected_on, p.last_observed, s.title, s.company_name, "
    "(SELECT COUNT(*) FROM v7_network_batches WHERE status<>'COMPLETE' AND id > "
    "(SELECT COALESCE(MAX(id), 0) FROM v7_network_batches WHERE status='COMPLETE')) "
    "FROM v7_network_people p LEFT JOIN v7_network_positions s ON s.person_id=p.id AND s.position_state='CURRENT' "
    "WHERE p.status='ACTIVE' ORDER BY p.id"
)
_CLOSED = re.compile(r"https?:|www\.|\.com/|\bTGP\b", re.IGNORECASE)


def _connect():
    from lifeos.platform import db
    from lifeos.platform.graph.graph_people_sources import HOSTINGER_NAMES
    from tools.graph_index_sync import load_secrets

    return db.connect({**os.environ, **load_secrets({}, optional=HOSTINGER_NAMES)})


def export(connect=_connect, seconds=SECONDS):
    """-> the rows of READ; raises when the store fails, is late, is empty or holds a half-finished import."""
    got = []

    def read():
        try:
            with connect() as store, store.cursor() as cursor:
                cursor.execute(READ)
                got.extend(cursor.fetchall())
        except Exception:  # noqa: BLE001  its text may hold a value: no rows is the answer
            got.clear()

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(seconds)
    if reader.is_alive() or not got or got[0][6]:
        raise ValueError("SOURCE_UNAVAILABLE")
    return got


def _name(text):
    return career._norm("".join(ch for ch in str(text or "") if ch.isprintable() or ch.isspace()))  # as V7 cleans a name


def _title(title, company):
    """ "Head of Boats at Made Up Ltd": a person may have links to earlier employers too, so the title names its own."""
    title, company = career._ok(title), career._ok(company)
    text = f"{title} at {company}" if title and company else title
    return "" if _CLOSED.search(text) else text


def held(driver, v7):
    """{name or other name: ids} of the people V7's area shows in Personal."""
    out = {}
    for row in driver._run(v7.gw.READ_AREA_NODES, {"ns": AREA_V7}):
        p = row["p"]
        if (p.get("kind"), p.get("ws")) == ("Person", "Personal") and not p.get("suppressed"):
            for name in (p.get("name"), *str(p.get("alias") or "").split(";")):
                if _name(name):
                    out.setdefault(_name(name), set()).add(p["id"])
    return out


def records(rows, v7, known, notes):
    """-> {id: record}. `known` is held(), or None in a dry run without the graph: then each name counts as held."""
    found = {}
    for person, name, connected, seen, title, company, _ in rows:
        name = _name(name)
        ids = {"Personal/Person:" + v7.key("person", name)} if known is None else known.get(name, ())
        if len(ids) != 1:
            notes["linkedin:" + ("name_not_clear" if ids else "not_in_graph")] += 1
            continue
        rec = {"job_title": _title(title, company), "connected_on": str(connected or "")[:10]}
        found.setdefault(next(iter(ids)), {})[person] = (str(seen)[:10], {k: v for k, v in rec.items() if v})
    out = {}
    for rid, people in found.items():
        (seen, facts), *others = people.values()
        if others:
            notes["linkedin:name_not_clear"] += len(people)
        elif facts:
            out[rid] = {"kind": "Person", "ws": "Personal", "key": rid.split(":", 1)[1], "source": SOURCE, "source_version": seen, **facts}
    return out
