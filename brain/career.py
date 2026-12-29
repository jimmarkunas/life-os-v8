"""Jim's resumes, CVs and matrices as graph rows (Personal workspace only). load.py writes the rows.

rows(readers) -> (records, links, failed). `readers` are the Host's raw readers (notion(path) is the Notion API, drive(id) gives
{title, edited, text}, a sheet one row a line as DRIVE_ROWS); the source list is sources.read(readers): ref, what, workspace, use.
Only Personal rows with Use load are read, a page's row with the pages below it. `failed` are refs not read: load.py keeps their rows.
Only what a source states (no inferred skill); every record and link keeps its source ref and date; ids are V7's. One job is one
Experience (same company and role, when either side names no program); the Career Evidence table wins, then the list's order, and
the other version adds only a SUPPORTED_BY link to its Evidence. A value is skipped only if it holds an actual amount of money,
address, phone number, email or identity number.
"""

import hashlib
import re

from brain.contract import DRIVE_ROWS

WS, SOURCE_KINDS, MAX_DOCS, MAX_DEPTH, MAX_TEXT = "Personal", ("notion", "drive"), 200, 3, 300
_SUFFIX = re.compile(r"\s+(?:incorporated|inc|limited|ltd|corporation|corp|company|co|gmbh|l\s*l\s*c|l\s*l\s*p|l\s*p|p\s*l\s*c|p\s*l\s*l\s*c)$")  # fmt: skip


def _norm(text):
    words = re.sub(r"[^a-z0-9]+", " ", str(text or "").lower())
    words = re.sub(r"^the\s+", "", " ".join(words.split()))
    while (stripped := _SUFFIX.sub("", words).strip()) != words:
        words = stripped
    return words


def _key(kind, text):
    return hashlib.sha256(f"life-os-graph|{kind}|{_norm(text)}".encode()).hexdigest()[:16]


def _id_key(kind, ident):
    return hashlib.sha256(f"life-os-graph|{kind}|{str(ident).replace('-', '').lower()}".encode()).hexdigest()[:16]


def _term(text):
    return str(text or "").replace("+", " plus ").replace("#", " sharp ")


_NEVER = re.compile(
    r"[$£€¥]\s?\d|\b\d[\d,.]*\s?(?:k|m|bn)?\s?(?:usd|gbp|eur|dollars?|pounds?|euros?)\b|\b(?:usd|gbp|eur)\s?\d"  # an amount
    r"|\S+@\S+\.\S+"  # email
    r"|\b[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}\b|\b\d{5}-\d{4}\b"  # postcode
    r"|\b\d{3}-\d{2}-\d{4}\b|\b[A-Z]{2}\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]\b|\b\d{9,}\b"  # identity numbers
    r"|\b(?:passport|ssn|nino|brp|national insurance)\b\W{0,4}(?:no\.?|number|#)?\W{0,3}(?=[A-Z0-9]*\d)[A-Z0-9]{6,}",
    re.I,
)
_STREET = re.compile(r"\b\d{1,5}\s+(?:[A-Z][a-z]+\s){1,3}(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Drive|Dr|Boulevard|Blvd|Court|Ct|Way)\b")  # fmt: skip
_PHONE = re.compile(r"\+?\d[\d\s().-]{7,}\d")


def _ok(value):
    """The value in one line, or "" when it holds an actual amount of money, address, phone number, email or identity number."""
    text = " ".join(str(value or "").split())
    phone = any(sum(c.isdigit() for c in m) >= 9 for m in _PHONE.findall(text))
    return "" if phone or _NEVER.search(text) or _STREET.search(text) else text[:MAX_TEXT]


def _list(value):
    parts = (_ok(p.strip(" -•*\t")) for p in re.split(r"[,;\n]+|\s\|\s", str(value or "")))
    return [p for p in parts if p.strip("-–—− ") and len(p) <= 60 and len(p.split()) <= 6]


def _plain(rich):
    return "".join(str(t.get("plain_text") or "") for t in rich or [] if isinstance(t, dict))


_PREFIX = {"heading_1": "# ", "heading_2": "## ", "heading_3": "### ", "bulleted_list_item": "- ", "numbered_list_item": "- ", "to_do": "- "}  # fmt: skip


def _children(readers, block_id):
    after = ""
    while True:
        page = readers.notion(f"blocks/{block_id}/children?page_size=100" + (f"&start_cursor={after}" if after else ""))
        yield from page.get("results") or []
        after = page.get("next_cursor") if page.get("has_more") else ""
        if not after:
            return


def _blocks(readers, block_id, out, depth=0):
    """Notion blocks of one page -> out: {"lines": [text], "tables": [...], "children": [child page ids]}."""
    for b in _children(readers, block_id):
        kind = b.get("type")
        text = _plain((b.get(kind) or {}).get("rich_text"))
        if kind == "child_page":
            out["children"].append(b["id"])
        elif kind == "table":
            rows = [[_plain(c) for c in r["table_row"]["cells"]] for r in _children(readers, b["id"])]
            out["tables"] += (
                [{"rows": [dict(zip(rows[0], r, strict=False)) for r in rows[1:]]}] if len(rows) > 1 else []
            )
        elif text:
            out["lines"].append(_PREFIX.get(kind, "") + text)
        if b.get("has_children") and kind not in ("child_page", "table") and depth < 4:
            _blocks(readers, b["id"], out, depth + 1)


def _read_notion(readers, ident):
    meta = readers.notion(f"pages/{ident}")
    props = [p for p in (meta.get("properties") or {}).values() if isinstance(p, dict) and p.get("type") == "title"]
    out = {"lines": [], "tables": [], "children": []}
    _blocks(readers, ident, out)
    return {"title": _plain(props[0].get("title")) if props else "", "edited": meta.get("last_edited_time"),
            "text": "\n".join(out["lines"]), "tables": out["tables"], "children": out["children"]}  # fmt: skip


def _read_drive(readers, ident):
    doc = readers.drive(ident)
    lines, sheets = [], {}
    for line in str(doc.get("text") or "").splitlines():
        if not (m := re.match(DRIVE_ROWS, line)):
            lines.append(line)
            continue
        cells = [c.strip() for c in m["cells"].split(" | ")]
        sheet = sheets.setdefault(m["tab"], {"head": None, "rows": []})
        if m["row"] is None:
            sheet["head"] = cells
        elif sheet["head"]:
            sheet["rows"].append(dict(zip(sheet["head"], cells, strict=False)))
    return {"title": doc.get("title"), "edited": doc.get("edited"), "text": "\n".join(lines),
            "tables": [{"rows": s["rows"]} for s in sheets.values() if s["rows"]]}  # fmt: skip


def _documents(readers, listing):
    """-> (documents, refs that could not be read). A page's load row always includes the pages below it."""
    mine = [r for r in listing if r["workspace"].strip().lower() == "personal" and r["use"].strip().lower() == "load"]
    queue = [(r["ref"].strip("` "), 0) for r in mine]
    docs, seen, failed = [], set(), []
    while queue:
        ref, depth = queue.pop(0)
        kind, _, ident = ref.partition(":")
        if ref in seen or kind not in SOURCE_KINDS:
            continue
        seen.add(ref)
        if len(docs) >= MAX_DOCS or depth > MAX_DEPTH:
            failed.append(ref)  # not read this time: load.py keeps its last rows
            continue
        try:
            doc = (_read_notion if kind == "notion" else _read_drive)(readers, ident)
        except Exception:  # never a value in the error: the ref only
            failed.append(ref)
            continue
        docs.append({
            "ref": ref, "title": _ok(doc.get("title")), "text": str(doc.get("text") or ""), "tables": doc.get("tables") or [],
            "day": day if re.fullmatch(r"\d{4}-\d\d-\d\d", day := str(doc.get("edited") or "")[:10]) else "unknown",
        })  # fmt: skip
        queue += [("notion:" + str(c).removeprefix("notion:"), depth + 1) for c in doc.get("children") or []]
    return docs, failed


_HEADS = {
    "employer": "employer or client|employer|company|client|organization|organisation", "role": "role and level|role|title|job title|position",
    "dates": "dates|period|years", "scale": "scale", "program": "programs delivered|program|project|achievement",
    "outcome": "outcomes|outcome|result|results", "proof": "source links|evidence|link|links|proof",
    "skills": "systems and tools|skills|tools|technologies", "skill": "skill", "status": "status", "on_resume": "on resume",
}  # fmt: skip
_HEAD = {name: field for field, names in _HEADS.items() for name in names.split("|")}


def _columns(row):
    out = {}
    for head, value in row.items():
        field = _HEAD.get(re.sub(r"\(.*?\)", "", str(head)).strip().lower())
        if field and not out.get(field):
            out[field] = str(value or "")
    return out


def _job(doc, rank, employer, role, program, dates, scale, outcomes, skills, proof):
    return {"t": "job", "doc": doc, "rank": rank, "employer": _ok(employer), "role": _ok(role), "program": _ok(program),
            "dates": _ok(dates), "scale": _ok(scale), "outcomes": outcomes, "skills": skills, "proof": proof}  # fmt: skip


def _table_facts(doc, table, n):
    rows = [_columns(r) for r in table.get("rows") or []]
    heads = set().union(*(set(c) for c in rows)) if rows else set()
    career = {"employer", "status", "on_resume"} <= heads  # Career Evidence: V7 takes only reviewed rows on the resume
    for c in rows:
        if career and (_norm(c.get("status")) != "reviewed" or _norm(c.get("on_resume")) == "no"):
            continue
        proof = _ok(c.get("proof"))
        if c.get("employer") and _ok(c["employer"]):
            outcome = _ok(c.get("outcome"))
            yield _job(doc, 0 if career else n + 1, c["employer"], c.get("role"), c.get("program"), c.get("dates"), c.get("scale"),
                       [outcome] if outcome else [], _list(c.get("skills")), proof)  # fmt: skip
        elif c.get("skill"):
            for skill in _list(c["skill"]):
                yield {"t": "claim", "doc": doc, "rank": n + 1, "skill": skill, "proof": proof}


_DATES = r"(?:[A-Za-z]{3,9}\.?\s+)?(?:19|20)\d\d(?:\s*(?:-|–|—|to)\s*(?:present|current|now|(?:[A-Za-z]{3,9}\.?\s+)?(?:19|20)\d\d))?"
_BULLET = re.compile(r"^\s*(?:[-*•▪]|\d+[.)])\s+")
_SKILLS = ("skill", "tools", "technolog", "competenc", "technical")
_JOBS = ("experience", "employment", "work history", "career")


def _entry(header):
    """'Role at Employer (dates)' or 'Role | Employer | dates' -> (role, employer, dates); None when it is not stated."""
    found = re.search(_DATES, header)
    dates = found.group(0) if found else ""
    rest = header.replace(dates, " ") if dates else header
    parts = [p.strip(" ()[]:") for p in re.split(r"\s*[|–—]\s*|\s+at\s+|,\s+|\s+-\s+", rest) if p.strip(" ()[]:")]
    return (parts[0], parts[1], dates) if len(parts) >= 2 else None


def _text_facts(doc, n):
    section, job, depth = "", None, 0
    for raw in doc["text"].splitlines():
        line = raw.strip()
        if not line:
            continue
        bullet = _BULLET.match(line)
        body = line[bullet.end() :].strip() if bullet else line
        level = len(line) - len(line.lstrip("#"))
        title = body.lstrip("# ").rstrip(":").strip()
        low = title.lower()
        named = any(w in low for w in _SKILLS + _JOBS) and len(title) <= 30 and "," not in title
        plain = not bullet and not level and len(line) <= 50 and (line.isupper() or (named and section != "job"))
        if (level and not (section == "job" and level > depth)) or plain:
            section = "skill" if any(w in low for w in _SKILLS) else "job" if any(w in low for w in _JOBS) else ""
            job, depth = None, level
        elif section == "skill":
            for skill in _list(re.sub(r"^[^:]{1,40}:\s*", "", body)):
                yield {"t": "skill", "doc": doc, "rank": n + 1, "skill": skill}
        elif section == "job" and (level or not bullet):
            parsed = _entry(title)
            job = None
            if parsed and _ok(parsed[1]):
                job = _job(doc, n + 1, parsed[1], parsed[0], "", parsed[2], "", [], [], "")
                yield job
        elif section == "job" and job is not None:
            tools = re.match(r"(?:skills|tools|technologies|systems|stack)\s*:\s*(.+)", body, re.I)
            if tools:
                job["skills"] += _list(tools.group(1))
            elif _ok(body):
                job["outcomes"].append(_ok(body))


def rows(readers, listing=None):
    """-> (records, links, failed). `listing` is sources.read(readers), read here when not given."""
    if listing is None:
        from brain import sources  # ORCA-CC1's file, imported here so this one loads without it

        listing = sources.read(readers)
    docs, failed = _documents(readers, listing)
    facts = []
    for n, doc in enumerate(docs):
        for table in doc["tables"]:
            facts += _table_facts(doc, table, n)
        facts += _text_facts(doc, n)
    facts.sort(key=lambda f: f["rank"])  # Career Evidence first, then the source list's order
    recs, links, groups = {}, {}, {}

    def node(kind, k, doc, name, **fields):
        rid = f"{WS}/{kind}:{k}"
        recs.setdefault(rid, {
            "id": rid, "kind": kind, "ws": WS, "key": k, "source": doc["ref"], "source_version": doc["day"],
            **({"name": name} if name else {}), **{a: b for a, b in fields.items() if b},
        })  # fmt: skip
        return rid

    def link(kind, src, dst, doc):
        item = {"type": kind, "src": src, "dst": dst, "ws": WS, "source": doc["ref"], "source_version": doc["day"],
                "seen_on": doc["day"], "true_from": "unknown", "true_until": "unknown", "basis": "confirmed", "confidence": "high"}  # fmt: skip
        links.setdefault(f"{WS}/{kind}|{src}|{dst}|unknown|{doc['ref']}", item)

    def evidence(doc, text=""):
        k = _id_key("evidence", doc["ref"] + ("|" + _norm(text) if text else ""))
        return node("Evidence", k, doc, text or doc["title"], ref=doc["ref"])

    for f in facts:
        doc = f["doc"]
        if f["t"] != "job":  # a skill, or a skill with the evidence a matrix names for it
            sid = node("Skill", _key("skill", _term(f["skill"])), doc, f["skill"])
            if f.get("proof"):
                link("SUPPORTED_BY", sid, evidence(doc, f["proof"]), doc)
            continue
        cid = node("Company", _key("co", _term(f["employer"])), doc, f["employer"])
        role, program = _norm(f["role"]), _norm(f["program"])
        same = [e for p, e in groups.get((cid, role), ()) if not (p and program) or p == program]
        if same:  # the same job, as one side names no program: no new fact, only a link to this evidence
            link("SUPPORTED_BY", same[0], evidence(doc), doc)
            continue
        k = _key("experience", f"{cid}|{role}|{program}")
        eid = node("Experience", k, doc, f["program"] or f["role"], dates=f["dates"], scale=f["scale"])
        groups.setdefault((cid, role), []).append((program, eid))
        link("AT", eid, cid, doc)
        link("SUPPORTED_BY", eid, evidence(doc), doc)
        for skill in f["skills"]:
            sid = node("Skill", _key("skill", _term(skill)), doc, skill)
            link("DEMONSTRATES", eid, sid, doc)
        for text in f["outcomes"]:
            oid = node("Outcome", _key("outcome", k + "|" + text), doc, text)
            link("LED_TO", eid, oid, doc)
            link("SUPPORTED_BY", oid, evidence(doc, f["proof"]) if f["proof"] else evidence(doc), doc)
    return list(recs.values()), list(links.values()), failed
