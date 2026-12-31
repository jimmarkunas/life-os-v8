"""What the LinkedIn connections export says of a person the graph already holds: the job title and the day they connected.

V7 makes the people records without these two facts. The source list names the export with Use `people`: a CSV in Jim's Personal
Drive, read by the refresh job with the Drive login it already has, whole or not at all. Use `people` shuts the file for
brain_search and brain_read, as it also holds email addresses and profile links; only the columns of COLUMNS are taken from it.
A record of this source has no name: it only adds to a person of V7's area, and graph.py never shows it alone, so nobody V7
leaves out comes back. When two rows could be one person, or one row two people, nobody of them gets anything."""

import csv
import io
import re
import urllib.parse
from datetime import datetime

from brain import career
from brain.contract import AREA_V7

SOURCE, MAX_BYTES = "linkedin:export", 8_000_000
COLUMNS = ("first name", "last name", "company", "position", "connected on")
_CLOSED = re.compile(r"https?:|www\.|\.com/|\bTGP\b", re.IGNORECASE)


def _file(readers, ident):
    """-> (every byte of the file, its last day of change). `readers.drive` is not used: it cuts a long file."""
    from lifeos.platform import drive_text, google_read

    google, url = readers._client(), f"{google_read.DRIVE}/{urllib.parse.quote(ident, safe='')}"
    meta = google._get("personal", "drive", f"{url}?fields=name,mimeType,modifiedTime,size")
    if drive_text.barred(meta["name"]) or meta["mimeType"] != "text/csv":
        raise ValueError("FILE_NOT_ALLOWED")
    data = google._get("personal", "drive", f"{url}?alt=media", raw=True, limit=MAX_BYTES, binary=True)
    if len(data) != int(meta["size"]):
        raise ValueError("FILE_CUT")
    return bytes(data), meta["modifiedTime"][:10]


def _day(text):
    try:
        return datetime.strptime(text.strip(), "%d %b %Y").date().isoformat()
    except ValueError:
        return ""


def export(readers, table):
    """-> ([(name, title, company, day connected)], the file's day), or None when the list names no export."""
    refs = [r["ref"].strip("` ") for r in table if r["use"] == "people"]
    if not refs:
        return None
    if len(refs) > 1 or not refs[0].startswith("drive:"):
        raise ValueError("ONE_FILE_ONLY")
    data, day = _file(readers, refs[0].removeprefix("drive:"))
    lines = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    head = next(h for h in ([c.strip().lower() for c in cells] for cells in lines) if set(COLUMNS) <= set(h))  # a note comes first
    first, last, company, title, connected = (head.index(c) for c in COLUMNS)
    rows = [cells for cells in lines if any(c.strip() for c in cells)]
    if any(len(cells) != len(head) for cells in rows):
        raise ValueError("FILE_SHAPE")
    return [(f"{r[first]} {r[last]}", r[title], r[company], _day(r[connected])) for r in rows], day


def _name(text):
    return career._norm("".join(ch for ch in str(text or "") if ch.isprintable() or ch.isspace()))  # as V7 cleans a name


def _title(title, company):
    """ "Head of Boats at Made Up Ltd": a person may have links to earlier employers too, so the title names its own."""
    title, company = career._ok(title), career._ok(company)
    text = f"{title} at {company}" if title and company else title
    return "" if _CLOSED.search(text) else text


def held(driver, v7):
    return names(driver._run(v7.gw.READ_AREA_NODES, {"ns": AREA_V7}))


def names(rows):
    """{name or other name: ids} of the people V7's area shows in Personal."""
    out = {}
    for row in rows:
        p = row["p"]
        if (p.get("kind"), p.get("ws")) == ("Person", "Personal") and not p.get("suppressed"):
            for name in (p.get("name"), *str(p.get("alias") or "").split(";")):
                if _name(name):
                    out.setdefault(_name(name), set()).add(p["id"])
    return out


def records(rows, day, v7, known, notes):
    """-> {id: record}. `known` is held(), or None in a dry run without the graph: then each name counts as held."""
    meant = {}  # id -> [(how many people the row could be, its facts)]
    for name, title, company, connected in rows:
        if not (name := _name(name)):
            notes["linkedin:no_name"] += 1
            continue
        ids = {"Personal/Person:" + v7.key("person", name)} if known is None else known.get(name, ())
        notes["linkedin:not_in_graph"] += not ids
        facts = {k: v for k, v in (("job_title", _title(title, company)), ("connected_on", connected)) if v}
        for rid in ids:
            meant.setdefault(rid, []).append((len(ids), facts))
    out = {}
    for rid, found in meant.items():
        if len(found) > 1 or found[0][0] > 1:
            notes["linkedin:people_not_clear"] += 1
        elif facts := found[0][1]:
            out[rid] = {"kind": "Person", "ws": "Personal", "key": rid.split(":", 1)[1], "source": SOURCE, "source_version": day, **facts}
    return out
