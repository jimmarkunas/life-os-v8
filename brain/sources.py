"""The V8 brain source list: the one Notion table Jim edits. Used by load.py, text.py and career.py.

`read(readers)` finds the page titled SOURCES_TITLE, proves it by SOURCES_MARK (the first 16 characters of the sha256 of
its id without dashes) and returns (rows, rules): the table's rows as {ref, what, workspace, use} and the lines of text
below the table. A table that cannot be read or proved is Refused('SOURCE_UNAVAILABLE'), never an empty list; its
`step` is the fixed word for where it stopped: search, proof, table, columns or rows.

With `readers.sources_page`, else the private server setting BRAIN_SOURCES_PAGE, the page is read by that id instead of
searched for, and proved the same way."""

import hashlib
import os
import re

from brain import reading
from brain.contract import SOURCES_MARK, SOURCES_TITLE, Refused

COLUMNS = ("ref", "what", "workspace", "use")
USES = ("load", "text", "meta", "people", "out")
_TEXT = ("paragraph", "bulleted_list_item", "numbered_list_item", "callout")


def read(readers):
    step = "search"
    try:
        known = getattr(readers, "sources_page", "") or (os.environ.get("BRAIN_SOURCES_PAGE") or "").strip()
        if known:
            found = [readers.notion(f"pages/{known}")]
        else:
            query = {"query": SOURCES_TITLE, "filter": {"property": "object", "value": "page"}, "page_size": 20}
            found = readers.notion("search", query)["results"]
        step = "proof"
        pages = [
            page
            for page in found
            if any(
                p.get("type") == "title" and reading.plain_text(p["title"]).strip() == SOURCES_TITLE for p in page["properties"].values()
            )
            and hashlib.sha256(page["id"].replace("-", "").encode()).hexdigest()[:16] == SOURCES_MARK
            and not page.get("archived")
            and not page.get("in_trash")
        ]
        if len(pages) != 1:
            raise ValueError("page not proved")
        step = "table"
        blocks = reading.children(readers, pages[0]["id"], max_pages=50, require_cursor=False)
        at = next(i for i, b in enumerate(blocks) if b["type"] == "table")
        table = reading.children(readers, blocks[at]["id"], max_pages=50, require_cursor=False)
        cells = [[reading.plain_text(cell).strip() for cell in row["table_row"]["cells"]] for row in table]
        step = "columns"
        if tuple(c.lower() for c in cells[0]) != COLUMNS:
            raise ValueError("columns")
        step = "rows"
        rows = [dict(zip(COLUMNS, row, strict=True)) for row in cells[1:]]
        if not rows or any(r["use"] not in USES or not r["ref"] for r in rows):
            raise ValueError("rows")
        rules = [
            t for t in (reading.plain_text(b[b["type"]].get("rich_text")).strip() for b in blocks[at + 1 :] if b["type"] in _TEXT) if t
        ]
    except Exception:  # noqa: BLE001 - any failure of the reader or the shape is the same fixed answer
        raise Refused("SOURCE_UNAVAILABLE", step=step) from None
    return rows, rules


_TGP = re.compile(r"\bTGP\b", re.IGNORECASE)
_FILED = {"tgp": "TGP", "bytalos": "Bytalos", "personal": "Personal", "interview": "Personal"}


def workspace(filed, *texts, default=None):
    """The workspace of a Decision Log row, a meeting or a Jira ticket: what it is filed as (Interview is Personal), else
    `default`. A row with neither that names TGP is labelled TGP, so that it is not left out. A label, not a wall."""
    said = _FILED.get(str(filed or "").strip().casefold(), default)
    return said or ("TGP" if any(_TGP.search(str(t or "")) for t in (filed, *texts)) else None)
