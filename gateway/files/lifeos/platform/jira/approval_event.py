"""Prove a Jira approval against a signed Buzz event and the server's pinned public key.

Jim writes the message in his own Buzz app, which signs it with his key. Two forms, one line each:
`yes: TICKET` approves starting the ticket, nothing else.
`yes: TICKET ACTION TARGET REVISION scope SCOPE WORKSPACE until YYYY-MM-DDTHH:MMZ` approves that one action on that
target at that full 40-character revision, for the ticket scope whose Done when list has the sha256 SCOPE, until that UTC time.
A proof of the second form returns those words and the message's id. This only proves them: before the action, the Mac connector's `spend`
compares every word with it and uses the approval up; tools/real_run/lock.py checks the signed message itself.
A later message of his that names the ticket and is not an approval of it takes all earlier ones back.
"""

from datetime import datetime, timezone
import hashlib
import json
import re
import time
from lifeos.buzz import nip98

PUBLIC_KEY_SETTING = "LIFEOS_APPROVAL_PUBLIC_KEY"
EVENT_ID = re.compile(r"^[0-9a-f]{64}$")
HEX = re.compile(r"^[0-9a-f]+$")
P, N = nip98.P, nip98.N
SCOPED = re.compile(r"[ \t]*yes: (?P<ticket>[A-Z][A-Z0-9]+-\d+) (?P<action>merge|release|install|grant|run) (?P<target>[A-Za-z0-9][A-Za-z0-9._/-]{0,99}) "
                    r"(?P<revision>[0-9a-f]{40}) scope (?P<scope>[0-9a-f]{64}) (?P<workspace>Personal|Bytalos|TGP) "
                    r"until (?P<expires>\d{4}-\d\d-\d\dT\d\d:\d\dZ)[ \t]*", re.IGNORECASE)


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


def _approval_ticket(content):
    """Return the ticket from the sole accepted approval grammar, otherwise None."""
    match = re.fullmatch(r"[ \t]*yes: ([A-Z][A-Z0-9]+-\d+)[ \t]*", content, re.IGNORECASE)
    return match.group(1).upper() if match else None


def _scoped(content):
    """The words of a scoped approval with its end in seconds, or None when it is not exactly that form."""
    match = SCOPED.fullmatch(content)
    if not match:
        return None
    words = match.groupdict()
    try:
        ends = datetime.strptime(words["expires"].upper(), "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None
    words.update({k: words[k].lower() for k in ("action", "revision", "scope")}, ticket=words["ticket"].upper(), expires=words["expires"].upper())
    words["workspace"] = {"personal": "Personal", "bytalos": "Bytalos", "tgp": "TGP"}[words["workspace"].lower()]
    return words, ends


def _takes_back(content, ticket):
    """A message that names the ticket and does not approve it."""
    scoped = _scoped(content)
    approves = scoped[0]["ticket"] if scoped else _approval_ticket(content)
    return approves != ticket.upper() and bool(re.search(rf"(?<![A-Z0-9-]){re.escape(ticket)}(?![A-Z0-9-])", content, re.IGNORECASE))


def _signed(event, key):
    return event["pubkey"] == key and _signature(event["pubkey"], event["id"], event["sig"])


def _later_withdrawal(relay, key, ticket, approved):
    rows = relay._query("buzz-production", {"kinds": [9], "authors": [key], "since": approved["created_at"], "limit": 1000})
    if not isinstance(rows, list) or len(rows) >= 1000:
        raise ValueError
    for raw in rows:
        if not isinstance(raw, dict) or raw.get("pubkey") != key:
            continue
        created = raw.get("created_at")
        if not isinstance(created, int) or isinstance(created, bool) or created < approved["created_at"]:
            continue
        if raw.get("id") == approved["id"]:
            continue
        event = _event(raw)
        if event is None:
            return True
        if event["created_at"] == approved["created_at"]:
            # Same-second ordering is not reliable, even when the event id sorts first.
            if _signature(key, event["id"], event["sig"]) and _takes_back(event["content"], ticket):
                return True
            continue
        if event["created_at"] > approved["created_at"] and _signature(key, event["id"], event["sig"]):
            if _takes_back(event["content"], ticket):
                return True
    return False


def verify(relay, public_key, ticket, event_id_, now=None):
    """Return a fixed proof state and refusal reason, and of a scoped approval its fixed words; never any other event content."""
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
    scoped = _scoped(event["content"])
    approval_ticket = scoped[0]["ticket"] if scoped else _approval_ticket(event["content"])
    if approval_ticket is None:
        return {"proven": False, "reason": "not_exact"}
    if approval_ticket.casefold() != ticket.casefold():
        return {"proven": False, "reason": "other_ticket"}
    if scoped and (time.time() if now is None else now) >= scoped[1]:
        return {"proven": False, "reason": "expired"}
    try:
        if _later_withdrawal(relay, key, ticket, event):
            return {"proven": False, "reason": "withdrawn"}
    except Exception:  # noqa: BLE001 - no relay details can become ticket output
        return {"proven": False, "reason": "unreadable"}
    return {"proven": True, "reason": None, **({"approval": {**{k: v for k, v in scoped[0].items() if k != "ticket"}, "event": event["id"],
                                          "signed": {k: found[event_id_][k] for k in ("id", "pubkey", "created_at", "kind", "tags", "content", "sig")}}} if scoped else {})}
