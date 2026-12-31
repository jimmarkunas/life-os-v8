"""Prove a Jira approval against a signed Buzz event and the server's pinned public key."""

import hashlib
import json
import re
from lifeos.buzz import nip98

PUBLIC_KEY_SETTING = "LIFEOS_APPROVAL_PUBLIC_KEY"
EVENT_ID = re.compile(r"^[0-9a-f]{64}$")
HEX = re.compile(r"^[0-9a-f]+$")
P, N = nip98.P, nip98.N


def event_id(text):
    """One exact Approval event line -> its id, None when absent, or empty on a malformed/duplicate line."""
    lines = [line for line in text.splitlines() if line.strip().startswith("Approval event:")]
    if not lines:
        return None
    if len(lines) != 1:
        return ""
    match = re.fullmatch(r"[ \t]*Approval event:[ \t]*([0-9a-f]{64})[ \t]*", lines[0])
    return match.group(1) if match else ""


def _lift_x(x):
    if x >= P:
        return None
    y2 = (pow(x, 3, P) + 7) % P
    y = pow(y2, (P + 1) // 4, P)
    if pow(y, 2, P) != y2:
        return None
    return x, P - y if y & 1 else y


def _signature(pubkey, message, signature):
    if not isinstance(signature, str) or len(signature) != 128 or not HEX.fullmatch(signature):
        return False
    sig = bytes.fromhex(signature)
    r, s = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
    point = _lift_x(int(pubkey, 16))
    if point is None or r >= P or s >= N:
        return False
    challenge = int.from_bytes(nip98._tagged("BIP0340/challenge", sig[:32], bytes.fromhex(pubkey), bytes.fromhex(message)), "big") % N
    result = nip98._add(nip98._mul(s), nip98._mul(N - challenge, point))
    return result is not None and not (result[1] & 1) and result[0] == r


def _event(event):
    if not isinstance(event, dict):
        return None
    event_id_, pubkey, created, kind, tags, content, sig = (event.get(k) for k in ("id", "pubkey", "created_at", "kind", "tags", "content", "sig"))
    if (not isinstance(event_id_, str) or not EVENT_ID.fullmatch(event_id_) or not isinstance(pubkey, str)
            or not EVENT_ID.fullmatch(pubkey) or not isinstance(created, int) or isinstance(created, bool)
            or created < 0 or kind != 9 or not isinstance(tags, list) or any(not isinstance(row, list) or any(not isinstance(v, str) for v in row) for row in tags)
            or not isinstance(content, str)):
        return None
    try:
        body = json.dumps([0, pubkey, created, kind, tags, content], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (UnicodeError, TypeError, ValueError):
        return None
    if hashlib.sha256(body).hexdigest() != event_id_:
        return None
    return {"id": event_id_, "pubkey": pubkey, "created_at": created, "content": content, "sig": sig}


def _has_ticket(content, ticket):
    return bool(re.search(rf"(?<![A-Z0-9-]){re.escape(ticket)}(?![A-Z0-9-])", content, re.IGNORECASE))


def _only_ticket(content, ticket):
    """An approval must name exactly one Jira-like ticket key, and it must be this ticket."""
    keys = re.findall(r"(?<![A-Z0-9-])[A-Z][A-Z0-9]+-\d+(?![A-Z0-9-])", content, re.IGNORECASE)
    return len(keys) == 1 and keys[0].casefold() == ticket.casefold()


def _yes(content, ticket):
    quoted_or_reported = re.search(r"['\"“”‘’]|\b(?:quote[sd]?|reported|forwarded)\b", content, re.IGNORECASE)
    return (_only_ticket(content, ticket) and not quoted_or_reported
            and re.match(r"^[ \t]*yes\b", content, re.IGNORECASE)
            and not re.search(r"\b(?:no|not|never|withdraw\w*)\b", content, re.IGNORECASE))


def _signed(event, key):
    return event["pubkey"] == key and _signature(event["pubkey"], event["id"], event["sig"])


def _later_withdrawal(relay, key, ticket, approved):
    rows = relay._query("buzz-production", {"kinds": [9], "authors": [key], "since": approved["created_at"], "limit": 1000})
    if not isinstance(rows, list) or len(rows) >= 1000:
        raise ValueError
    for raw in rows:
        event = _event(raw)
        if event is None or event["pubkey"] != key or (event["created_at"], event["id"]) <= (approved["created_at"], approved["id"]):
            continue
        if _signature(key, event["id"], event["sig"]) and _has_ticket(event["content"], ticket) and re.search(r"\bwithdraw\w*\b", event["content"], re.IGNORECASE):
            return True
    return False


def verify(relay, public_key, ticket, event_id_):
    """Return only a fixed proof state and refusal reason; never return event content."""
    if not isinstance(public_key, str) or not public_key.strip():
        return {"proven": False, "reason": "no_key_set"}
    key = public_key.strip().lower()
    if len(key) != 64 or not HEX.fullmatch(key) or int(key, 16) >= P:
        return {"proven": False, "reason": "not_his_key"}
    if event_id_ is None or not isinstance(event_id_, str) or not EVENT_ID.fullmatch(event_id_):
        return {"proven": False, "reason": "no_event"}
    if relay is None:
        return {"proven": False, "reason": "unreadable"}
    try:
        rows = relay._query("buzz-production", {"ids": [event_id_], "kinds": [9], "limit": 2})
        if not isinstance(rows, list):
            raise ValueError
    except Exception:  # noqa: BLE001 - no relay details can become ticket output
        return {"proven": False, "reason": "unreadable"}
    found = {row.get("id"): row for row in rows if isinstance(row, dict) and row.get("id") == event_id_}
    if not found:
        return {"proven": False, "reason": "no_event"}
    event = _event(found[event_id_])
    if event is None:
        return {"proven": False, "reason": "unreadable"}
    if not _signed(event, key):
        return {"proven": False, "reason": "not_his_key"}
    if not _yes(event["content"], ticket):
        return {"proven": False, "reason": "other_ticket"}
    try:
        if _later_withdrawal(relay, key, ticket, event):
            return {"proven": False, "reason": "withdrawn"}
    except Exception:  # noqa: BLE001 - no relay details can become ticket output
        return {"proven": False, "reason": "unreadable"}
    return {"proven": True, "reason": None}
