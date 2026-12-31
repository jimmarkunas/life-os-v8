"""Versioned evidence envelope for later assistant-context wiring.

`brain_find` returns graph rows, `brain_search` returns ranked passages, and
`brain_read` returns source text; each lacks a unified, claim-level account of
provenance, contradictions, missing evidence, and relevance. `jim_context`
provides a live profile including goals, but not that claim-level account.

Later integration points are `brain/server.py` (tool dispatch),
`gateway/files/lifeos/platform/brain_host.py` (gateway exposure), and
`gateway/files/lifeos/platform/jim_context.py` (goals and Saturn inputs).
This module reads no sources and makes no claims about evidence quality.
"""

from copy import deepcopy
import datetime
import re


CONTEXT_VERSION = 1
EVIDENCE_FIELDS = frozenset((
    "claim", "source", "revision", "date", "basis", "owner", "conflicts", "missing", "why_it_matters",
))
CONFLICT_FIELDS = frozenset(("field", "value", "source", "date"))
_UNKNOWN = "unknown"


def _text(value, field):
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string; use 'unknown' when unknown")
    return value


def _date(value, field):
    _text(value, field)
    if value == _UNKNOWN:
        return value
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError(f"{field} must be YYYY-MM-DD or 'unknown'")
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{field} must be YYYY-MM-DD or 'unknown'") from None
    return value


def _conflicts(value):
    if not isinstance(value, list):
        raise ValueError("conflicts must be a list")
    result = []
    for conflict in value:
        if not isinstance(conflict, dict) or set(conflict) != CONFLICT_FIELDS:
            raise ValueError("each conflict must have field, value, source, and date")
        _text(conflict["field"], "conflict.field")
        _text(conflict["source"], "conflict.source")
        _date(conflict["date"], "conflict.date")
        result.append(deepcopy(conflict))
    return result


def _evidence(item):
    if not isinstance(item, dict) or set(item) != EVIDENCE_FIELDS:
        raise ValueError("evidence must have exactly the version 1 evidence fields")
    for field in ("claim", "source", "revision", "owner", "why_it_matters"):
        _text(item[field], field)
    _date(item["date"], "date")
    if item["basis"] not in ("confirmed", "inferred", _UNKNOWN):
        raise ValueError("basis must be confirmed, inferred, or 'unknown'")
    if item["basis"] == "confirmed" and any(item[field] == _UNKNOWN for field in ("claim", "source", "revision", "date")):
        raise ValueError("confirmed evidence needs a known claim, source, revision, and date")
    if not isinstance(item["missing"], list) or any(not isinstance(x, str) or not x for x in item["missing"]):
        raise ValueError("missing must be a list of non-empty strings")
    result = deepcopy(item)
    result["conflicts"] = _conflicts(item["conflicts"])
    return result


def unknown_evidence(what):
    """Return an explicit unknown evidence item; callers must not infer a value."""
    _text(what, "what")
    return {
        "claim": _UNKNOWN,
        "source": _UNKNOWN,
        "revision": _UNKNOWN,
        "date": _UNKNOWN,
        "basis": _UNKNOWN,
        "owner": _UNKNOWN,
        "conflicts": [],
        "missing": [f"evidence for {what}"],
        "why_it_matters": _UNKNOWN,
    }


def context(claims, current_goals, saturn):
    """Build the fixed JSON-shaped evidence context, preserving input order."""
    sections = (claims, current_goals, saturn)
    if any(not isinstance(section, (list, tuple)) for section in sections):
        raise ValueError("claims, current_goals, and saturn must be lists")
    if not current_goals or not saturn:
        raise ValueError("current_goals and saturn need evidence or an explicit unknown item")
    return {
        "version": CONTEXT_VERSION,
        "claims": [_evidence(item) for item in claims],
        "current_goals": [_evidence(item) for item in current_goals],
        "saturn": [_evidence(item) for item in saturn],
    }
