"""The evidence behind an answer. `context` is the versioned envelope, one item per claim; `account` makes it from what
brain_find, brain_search or brain_read already gave, with a check that names what the answer must not pass over: what was
found and left out, sources that disagree, what is only inferred, and what could not be read.

Nothing is read here, and the question is never looked at. `confirmed` means that the source itself states it on that date,
not that it still holds. What a memory says has the basis "unknown": it is his stored word, not the original."""

from copy import deepcopy
import datetime
import json
import re

from brain.contract import FIELDS, OWNERS


CONTEXT_VERSION = 2
EVIDENCE_FIELDS = frozenset((
    "claim", "source", "revision", "date", "basis", "owner", "conflicts", "missing", "why_it_matters", "superseded_by",
))
CONFLICT_FIELDS = frozenset(("field", "value", "source", "date"))
SUPERSEDED_FIELDS = frozenset(("ref", "date"))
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
        raise ValueError("evidence must have exactly the version 2 evidence fields")
    for field in ("claim", "source", "revision", "owner", "why_it_matters"):
        _text(item[field], field)
    _date(item["date"], "date")
    if item["basis"] not in ("confirmed", "inferred", "superseded", "unverified", _UNKNOWN):
        raise ValueError("basis must be confirmed, inferred, superseded, unverified, or 'unknown'")
    if item["basis"] == "confirmed" and any(item[field] == _UNKNOWN for field in ("claim", "source", "revision", "date")):
        raise ValueError("confirmed evidence needs a known claim, source, revision, and date")
    if not isinstance(item["missing"], list) or any(not isinstance(x, str) or not x for x in item["missing"]):
        raise ValueError("missing must be a list of non-empty strings")
    result = deepcopy(item)
    result["conflicts"] = _conflicts(item["conflicts"])
    if item["superseded_by"] is not None:
        if not isinstance(item["superseded_by"], dict) or set(item["superseded_by"]) != SUPERSEDED_FIELDS:
            raise ValueError("superseded_by must be null or have ref and date")
        _text(item["superseded_by"]["ref"], "superseded_by.ref")
        _date(item["superseded_by"]["date"], "superseded_by.date")
        if item["basis"] != "superseded":
            raise ValueError("superseded_by requires superseded basis")
    elif item["basis"] == "superseded":
        raise ValueError("superseded evidence must name its replacement")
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
        "superseded_by": None,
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


CLAIMS, NAMED, WORDS = 30, 5, 120  # claims listed; things named in each part of the check; characters of one name in it
CHECK_ROOM = 9000  # characters that the check and the empty envelope take at most


def _short(value):
    value = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return value if len(value) <= WORDS else value[: WORDS - 1] + "…"


def _known(value):
    return _short(value) if value else _UNKNOWN


def _on(value):
    try:
        return _date(str(value or "")[:10], "date")
    except ValueError:
        return _UNKNOWN


def _claim(claim, source, revision, basis, owner, why, conflicts=(), missing=()):
    """One item of the envelope. What has no source, revision or date is never `confirmed`, whatever the row says."""
    item = {"claim": _known(claim), "source": _known(source), "revision": _known(revision), "date": _on(revision), "basis": basis,
            "owner": _known(owner), "why_it_matters": why, "missing": list(missing),
            "conflicts": [{**c, "value": _short(c["value"]), "source": _known(c["source"]), "date": _on(c["date"])} for c in conflicts],
            "superseded_by": None}  # fmt: skip
    gaps = [f for f in ("source", "revision", "date") if item[f] == _UNKNOWN]
    return item | {"basis": _UNKNOWN if gaps and basis == "confirmed" else basis, "missing": item["missing"] + gaps}


def _name(row):
    return f"{row.get('kind', 'record')} {_short(row.get('name') or row.get('id') or _UNKNOWN)}"


def _of_rows(rows):
    """-> (claims, conflicts) of the records of brain_find and of each link shown with them, every record once."""
    records, links, differ, todo = [], [], [], [(row, None) for row in rows]
    seen = set()
    while todo:
        row, before = todo.pop(0)
        if before:
            start, via = before
            ends = (start, row) if via["dir"] == "out" else (row, start)
            links.append(_claim(f"{_name(ends[0])} {via['link']} {_name(ends[1])}", via["source"], via["seen_on"],
                                "confirmed" if via["basis"] == "confirmed" else "inferred", via.get("source"), "a link that was asked for"))  # fmt: skip
        todo += [(via["record"], (row, via)) for via in row.get("via", ())]
        if row.get("id") in seen:
            continue
        seen.add(row.get("id"))
        held, fields = row.get("conflicts") or (), [f.removesuffix("[]") for f in FIELDS.get(row.get("kind"), ())]
        guess = [f for f in row if f.endswith("_basis") and row[f] == "guess"]
        missing = [f for f in fields if f not in row] + [f"a source for {f.removesuffix('_basis')}: it is a guess" for f in guess]
        unsure = [f"a source that states its {n} links: they are only inferred" for n in row.get("inferred") or ()]  # hubs
        if any(g.get("basis") != "confirmed" for g in row.get("groups") or ()):  # bridges
            unsure.append("a source that states the links to its groups: at least one is only inferred")
        missing += unsure
        owners = OWNERS.get(row.get("kind"), ())
        owner = next((row.get("source") for prefix in owners if str(row.get("source", "")).startswith(prefix)), _UNKNOWN)
        basis = "inferred" if guess or unsure or row.get("live") is False else ("confirmed" if owner != _UNKNOWN else "unverified")
        records.append(_claim(_name(row), row.get("source"), row.get("source_version"), basis, owner,
                              "a record that was asked for" if before is None else "at the end of a link", held, missing))  # fmt: skip
        for c in held:
            now = {"value": _short(row.get(c["field"], _UNKNOWN)), "source": _known(row.get("source")), "date": _on(row.get("source_version"))}
            then = {"value": _short(c["value"]), "source": _known(c["source"]), "date": _on(c["date"])}
            differ.append({"about": _name(row), "field": _short(c["field"]), "values": [now, then]})
    return records + links, differ


def _of_passage(p):
    """A passage or an original: its claim is what the text itself says."""
    stored = p.get("source") == "memory"
    head = " — ".join(x for x in (p.get("title"), p.get("heading")) if x)
    missing = ["the original behind this memory"] * stored + ["the rest of this section"] * bool(p.get("more"))
    item = _claim(head or p.get("ref"), p.get("ref") or p.get("source"), p.get("edited"),
                  p.get("basis", _UNKNOWN if stored else "unverified"), p.get("owner", _UNKNOWN),
                  p.get("why_it_matters") or (f"near the question in meaning: {p['score']}" if "score" in p else "the original that was opened"),
                  p.get("conflicts", ()), p.get("missing", missing))
    item["superseded_by"] = p.get("superseded_by")
    claims = [item]
    for resolved in p.get("record_claims", ()):
        claim = _claim(f"{resolved.get('kind') or 'record'} {resolved.get('record')}: {resolved.get('field')} = {resolved.get('value')}, in the line: {_short(resolved.get('line') or _UNKNOWN)}",
                       resolved.get("source"), resolved.get("date"), resolved.get("basis", _UNKNOWN),
                       resolved.get("owner"), "a value about this record in the passage")
        claim["superseded_by"] = resolved.get("superseded_by")
        claims.append(claim)
    return claims


def _some(items):
    return {"count": len(items), "first": items[:NAMED]} if items else None


def account(op, given, shown, ref="", failed=(), room=60_000):
    """-> `shown`, the answer of `op` cut to fit, with "check" and "context", in `room` characters of JSON. `given` is the
    answer before the cut, with "beyond": what was found and is not in it. Claims go first when there is no room."""
    answer, field = dict(shown), {"brain_find": "rows", "brain_search": "passages"}.get(op)
    beyond, differ = answer.pop("beyond", []), answer.pop("differ", [])
    slots = {"current_goals": [unknown_evidence("current goals: brain_read goals")], "saturn": [unknown_evidence("Saturn: brain_read saturn")]}
    if op == "brain_read":
        claims = _of_passage(shown)
        failed = [*failed, *(c["ref"] for c in shown.get("children", ()) if c.get("status") == "")]  # a sub-task Jira did not give
        beyond = [{"part": n} for n in range(1, shown["parts"] + 1) if n != shown["part"]]
        slot = {"goals": "current_goals", "saturn": "saturn"}.get(str(ref).strip())
        if slot:
            slots[slot], claims = claims, []
        known = slots[slot] if slot else claims
    else:
        cut = given[field][len(shown[field]):]
        beyond = [{"ref": _short(r.get("ref") or r.get("id") or _UNKNOWN), "name": _short(r.get("title") or r.get("name") or _UNKNOWN),
                   "date": _on(r.get("edited") or r.get("source_version"))} for r in [*cut, *beyond]]  # fmt: skip
        if op == "brain_find":
            claims, differ = _of_rows(shown["rows"])
        else:
            claims = [claim for p in shown["passages"] for claim in _of_passage(p)]
        known = claims
    check = {
        "found_but_left_out": _some(beyond),
        "sources_disagree": _some(differ),
        "inferred_not_confirmed": _some([c["claim"] for c in known if c["basis"] == "inferred"]),
        "could_not_read": _some([*shown.get("could_not_read", ()), *failed]),
        "superseded": ({"count": len(history), "first": history[:NAMED]} if (history := [
            {"ref": _short(h.get("ref") or _UNKNOWN), "date": _on(h.get("date")),
             "superseded_by": h.get("superseded_by") or {"ref": _UNKNOWN, "date": _UNKNOWN}}
            for h in given.get("superseded_history", ())
        ] or [
            {"ref": _short(p.get("ref") or _UNKNOWN), "date": _on(p.get("edited")),
             "superseded_by": p.get("superseded_by") or {"ref": _UNKNOWN, "date": _UNKNOWN}}
            for p in given.get("passages", ()) if p.get("basis") == "superseded"
        ]) else None),
    }
    answer["check"] = {k: v for k, v in check.items() if v}
    size, kept = len(json.dumps(answer | {"context": context([], **slots)})), []
    for claim in claims[:CLAIMS]:
        size += len(json.dumps(claim)) + 2
        if size > room - 100:
            break
        kept.append(claim)
    if len(kept) < len(claims):
        answer["check"]["claims_not_listed"] = len(claims) - len(kept)
    return answer | {"context": context(kept, **slots)}
