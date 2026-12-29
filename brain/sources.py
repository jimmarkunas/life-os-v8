"""The V8 brain source list: the one Notion table Jim edits. Used by load.py, text.py and career.py.

`read(readers)` finds the page titled SOURCES_TITLE, proves it by SOURCES_MARK (the first 16 characters of the sha256 of
its id without dashes) and returns (rows, rules): the table's rows as {ref, what, workspace, use} and the lines of text
below the table. A table that cannot be read or proved is Refused('SOURCE_UNAVAILABLE'), never an empty list."""

import hashlib
import re

from brain.contract import SOURCES_MARK, SOURCES_TITLE, Refused

COLUMNS = ("ref", "what", "workspace", "use")
USES = ("load", "text", "meta", "people", "out")
_TEXT = ("paragraph", "bulleted_list_item", "numbered_list_item", "callout")


def _plain(rich):
    return "".join(part.get("plain_text", "") for part in rich or ()).strip()


def _children(readers, block_id):
    out, cursor = [], None
    for _ in range(50):
        data = readers.notion(
            f"blocks/{block_id}/children?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
        )
        out += data["results"]
        cursor = data.get("next_cursor")
        if not data.get("has_more") or not cursor:
            return out
    raise ValueError("too many blocks")


def read(readers):
    try:
        found = readers.notion(
            "search", {"query": SOURCES_TITLE, "filter": {"property": "object", "value": "page"}, "page_size": 20}
        )
        pages = [
            page
            for page in found["results"]
            if any(
                p.get("type") == "title" and _plain(p["title"]) == SOURCES_TITLE for p in page["properties"].values()
            )
            and hashlib.sha256(page["id"].replace("-", "").encode()).hexdigest()[:16] == SOURCES_MARK
        ]
        if len(pages) != 1:
            raise ValueError("page not proved")
        blocks = _children(readers, pages[0]["id"])
        at = next(i for i, b in enumerate(blocks) if b["type"] == "table")
        table = _children(readers, blocks[at]["id"])
        cells = [[_plain(cell) for cell in row["table_row"]["cells"]] for row in table]
        if tuple(c.lower() for c in cells[0]) != COLUMNS:
            raise ValueError("columns")
        rows = [dict(zip(COLUMNS, row, strict=True)) for row in cells[1:]]
        if not rows or any(r["use"] not in USES or not r["ref"] for r in rows):
            raise ValueError("rows")
        rules = [
            t for t in (_plain(b[b["type"]].get("rich_text")) for b in blocks[at + 1 :] if b["type"] in _TEXT) if t
        ]
    except Exception:  # noqa: BLE001 - any failure of the reader or the shape is the same fixed answer
        raise Refused("SOURCE_UNAVAILABLE") from None
    return rows, rules


_TGP = re.compile(r"\bTGP\b", re.IGNORECASE)
_FILED = {"tgp": "TGP", "bytalos": "Bytalos", "personal": "Personal", "interview": "Personal"}


def workspace(filed, *texts, default=None):
    """The workspace of a Decision Log row, a meeting or a Jira ticket. Anything that names TGP (the filing or any of the
    `texts`) is TGP, whatever it is filed as. Else the filing says (Interview is Personal). Else `default`, or None."""
    if any(_TGP.search(str(t or "")) for t in (filed, *texts)):
        return "TGP"
    return _FILED.get(str(filed or "").strip().casefold(), default)
