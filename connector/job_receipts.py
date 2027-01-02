"""Pure transitions for authenticated receipts on an existing connector task record.

The hook or delivery adapter must authenticate the receipt before calling this
module. This module checks its exact task, recipient and session correlation,
then accepts only the next state. It does not persist records or infer delivery
from a successful send call.
"""

import math
import re


SEQUENCE = ("SENT", "DELIVERED", "ACKNOWLEDGED", "STARTED", "COMPLETED")
TERMINAL = frozenset(("COMPLETED", "FAILED"))
IDENTITY = ("task", "ticket", "recipient", "session")
EVENT_ID = re.compile(r"[A-Za-z0-9._:-]{1,160}")


def state(receipts):
    """The last accepted state, or None before the first receipt."""
    return receipts[-1]["state"] if receipts else None


def _stage_after(previous, received):
    if previous in TERMINAL:
        return False
    if received == "FAILED":
        return previous in SEQUENCE[:-1]
    index = SEQUENCE.index(previous) + 1 if previous in SEQUENCE else 0
    return index < len(SEQUENCE) and received == SEQUENCE[index]


def _matches(receipt, expected):
    return all(receipt.get(key) == expected[key] for key in IDENTITY)


def _valid_history(receipts, expected):
    ids = set()
    previous = None
    previous_at = 0
    for receipt in receipts:
        if (not _valid(receipt, expected) or not _matches(receipt, expected)
                or receipt["event_id"] in ids or receipt["at"] < previous_at
                or not _stage_after(previous, receipt["state"])):
            return False
        ids.add(receipt["event_id"])
        previous = receipt["state"]
        previous_at = receipt["at"]
    return True


def _valid(receipt, expected):
    if not isinstance(receipt, dict) or not isinstance(expected, dict):
        return False
    if any(not isinstance(expected.get(key), str) or not expected[key] for key in IDENTITY):
        return False
    if any(not isinstance(receipt.get(key), str) or not receipt[key] for key in (*IDENTITY, "event_id")):
        return False
    if not EVENT_ID.fullmatch(receipt["event_id"]):
        return False
    at = receipt.get("at")
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at) or at <= 0:
        return False
    return receipt.get("state") in (*SEQUENCE, "FAILED")


def apply(receipts, receipt, *, task, ticket, recipient, session):
    """Return ``(new_receipts, outcome)`` without mutating either input.

    The expected identity is the task's existing correlation data. A repeated
    exact event id is an idempotent duplicate; reuse of an id with different
    content, a wrong identity, or any out-of-order state is rejected unchanged.
    FAILED may terminate any nonterminal stage, while COMPLETED is valid only
    after STARTED.
    """
    expected = {"task": task, "ticket": ticket, "recipient": recipient, "session": session}
    prior = list(receipts) if isinstance(receipts, (list, tuple)) else None
    if prior is None or not _valid_history(prior, expected):
        return list(receipts) if isinstance(receipts, (list, tuple)) else [], "invalid_history"
    if not _valid(receipt, expected):
        return prior, "invalid_receipt"
    if not _matches(receipt, expected):
        return prior, "wrong_identity"

    for old in prior:
        if old["event_id"] == receipt["event_id"]:
            return prior, "duplicate" if old == receipt else "event_id_conflict"
    if (prior and receipt["at"] < prior[-1]["at"]) or not _stage_after(state(prior), receipt["state"]):
        return prior, "out_of_order"
    return [*prior, dict(receipt)], "accepted"
