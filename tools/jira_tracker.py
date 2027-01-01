"""Build a small, title-free delivery tracker from canonical Jira issue records.

The delivery-line adapter supplies Jira rows, the current tracker values, and a
writer for the one existing tracker tab. This module never opens a credential,
stores a copy, or logs issue text. The adapter owns the authorized Jira and
Sheets calls; ``sync`` always replaces the tab with the latest Jira snapshot.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
import re
from typing import Any


HEADERS = ("Ticket", "Status", "Owner", "Dependency", "Proof")
# The tracker's only status words (LOS8-57), and the Jira states that mean one of them under another name.
STATUSES = ("PLANNED", "READY", "IN PROGRESS", "IN REVIEW", "FIXING", "VERIFYING", "PARTIAL", "WAITING", "BLOCKED",
            "YOUR STEP", "DONE")
_ALSO = {"BACKLOG": "PLANNED", "TO DO": "PLANNED", "SELECTED FOR DEVELOPMENT": "READY",
         "AGENT GO": "READY", "VERIFICATION": "VERIFYING"}  # Agent Go: released to be built
_KEY = re.compile(r"^LOS8-([0-9]{1,6})$")
_LINK = re.compile(r"^([A-Z][A-Z0-9]{1,9})-([0-9]{1,7})$")


class TrackerInputError(ValueError):
    """Jira data could not be rendered without guessing."""


def _issue_number(key: str) -> int:
    match = _KEY.fullmatch(key)
    if not match:
        raise TrackerInputError("invalid_jira_record")
    return int(match.group(1))


def _link_order(key: str) -> tuple[str, int]:
    match = _LINK.fullmatch(key)
    if not match:
        raise TrackerInputError("invalid_jira_record")
    return match.group(1), int(match.group(2))


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _dependency(fields: Mapping[str, Any]) -> str:
    blocks: set[str] = set()
    blocked_by: set[str] = set()
    for link in fields.get("issuelinks", ()) or ():
        if not isinstance(link, Mapping):
            raise TrackerInputError("invalid_jira_record")
        kind = link.get("type") or {}
        if not isinstance(kind, Mapping) or _text(kind.get("name")).casefold() != "blocks":
            continue
        outward = link.get("outwardIssue") or {}
        inward = link.get("inwardIssue") or {}
        if not isinstance(outward, Mapping) or not isinstance(inward, Mapping):
            raise TrackerInputError("invalid_jira_record")
        out_key = _text(outward.get("key"))
        in_key = _text(inward.get("key"))
        if out_key:
            if not _LINK.fullmatch(out_key):
                raise TrackerInputError("invalid_jira_record")
            blocks.add(out_key)
        if in_key:
            if not _LINK.fullmatch(in_key):
                raise TrackerInputError("invalid_jira_record")
            blocked_by.add(in_key)
    parts = []
    if blocked_by:
        parts.append("blocked_by=" + ",".join(sorted(blocked_by, key=_link_order)))
    if blocks:
        parts.append("blocks=" + ",".join(sorted(blocks, key=_link_order)))
    return ";".join(parts)


def _proof(key: str, fields: Mapping[str, Any]) -> str:
    """Return only a Jira comment id; never copy comment text into the tab."""
    raw = fields.get("comment") or {}
    if not isinstance(raw, Mapping):
        raise TrackerInputError("invalid_jira_record")
    comments = raw.get("comments") or ()
    if not isinstance(comments, Sequence) or isinstance(comments, (str, bytes)):
        raise TrackerInputError("invalid_jira_record")
    candidates = []
    for comment in comments:
        if not isinstance(comment, Mapping):
            raise TrackerInputError("invalid_jira_record")
        comment_id = _text(str(comment.get("id", "")))
        created = _text(comment.get("created"))
        if comment_id and created:
            candidates.append((created, comment_id))
    if not candidates:
        return f"jira:{key}"
    return f"jira:{key}#comment/{max(candidates)[1]}"


def _status(name: str, proven: bool) -> str:
    """The standard word for a Jira status name; one with no word stops the run. DONE needs a proof comment."""
    word = _ALSO.get(name.upper(), name.upper())
    if word not in STATUSES:
        raise TrackerInputError("unknown_jira_status")
    return "VERIFYING" if word == "DONE" and not proven else word


def build_rows(issues: Iterable[Mapping[str, Any]]) -> list[list[str]]:
    """Render the Jira fields needed by the tab; summaries/descriptions are ignored."""
    rows: dict[str, list[str]] = {}
    for issue in issues:
        if not isinstance(issue, Mapping):
            raise TrackerInputError("invalid_jira_record")
        key = _text(issue.get("key"))
        number = _issue_number(key)
        fields = issue.get("fields")
        if not isinstance(fields, Mapping):
            raise TrackerInputError("invalid_jira_record")
        status = fields.get("status") or {}
        assignee = fields.get("assignee") or {}
        if not isinstance(status, Mapping) or not isinstance(assignee, Mapping):
            raise TrackerInputError("invalid_jira_record")
        status_name = _text(status.get("name"))
        if not status_name:
            raise TrackerInputError("invalid_jira_record")
        owner = _text(assignee.get("displayName")) or _text(assignee.get("name")) or "unassigned"
        if key in rows:
            raise TrackerInputError("duplicate_jira_record")
        proof = _proof(key, fields)
        rows[key] = [key, _status(status_name, "#comment/" in proof), owner, _dependency(fields), proof]
    return [list(HEADERS), *[rows[key] for key in sorted(rows, key=_issue_number)]]


def _clean_sheet_rows(rows: Iterable[Sequence[Any]]) -> list[list[str]]:
    """Normalize connector cell values without exposing them in errors or logs."""
    out = []
    for row in rows:
        if not isinstance(row, Sequence) or isinstance(row, (str, bytes)):
            raise TrackerInputError("invalid_tracker_read")
        out.append([_text(value) for value in row])
    while out and not any(out[-1]):
        out.pop()
    return out


def sync(
    issues: Iterable[Mapping[str, Any]],
    current_rows: Iterable[Sequence[Any]],
    replace_tab: Callable[[list[list[str]]], None],
) -> dict[str, Any]:
    """Replace one tab from Jira and report row drift using counts only.

    The caller must bind ``replace_tab`` to the already-authorized existing
    tracker tab. It must replace the full used range, including clearing old
    trailing rows. This function makes exactly one writer call per run.
    """
    expected = build_rows(issues)
    current = _clean_sheet_rows(current_rows)
    drift_count = 0
    if current:  # an empty tab is initial setup, not a hand edit
        drift_count = sum(left != right for left, right in zip(current, expected))
        drift_count += abs(len(current) - len(expected))
    replace_tab(expected)
    return {
        "tickets": len(expected) - 1,
        "drift_rows": drift_count,
        "rows_written": len(expected),
        "rewritten": current != expected,
    }
