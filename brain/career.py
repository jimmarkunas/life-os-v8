"""Jim's career tables as graph rows (Personal workspace only). load.py writes the rows.

rows(readers, table) -> (records, links, failed). `table` is the source list as refresh() has read it (dicts with ref, what,
workspace, use); `readers` are the Host's raw readers (notion(path) is the Notion API, drive(id) gives {title, edited, text},
a sheet one row a line as DRIVE_ROWS). Only Personal rows with Use load are read, a page's row with the pages below it.
`failed` are the refs not read or cut off by a limit; load.py keeps the career rows it did not try.

Facts (Experience, Company, Skill, Outcome) come only from tables with named columns, never from prose. A page or file with text
makes one Evidence record (its ref and title); it supports a fact only where the exact employer or skill name (3 letters or more)
stands in its text as a whole phrase. Two rows are one Experience when company and role agree and program and dates agree or one
side leaves them empty; the Career Evidence table (Employer, Status, On resume) wins a field, then the list's order. Ids are V7's.
A value is skipped when it holds an actual amount of money, address, phone number, email or identity number.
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
    r"[$£€¥]\s?\d|\b\d[\d,.]*\s?(?:thousand|million|billion|k|m|bn)?\s?(?:usd|gbp|eur|dollars?|pounds?|euros?)\b|\b(?:usd|gbp|eur)\s?\d"
    r"|\b(?:\d{1,3}(?:,\d{3})+|\d{5,}|\d+(?:\.\d+)?\s?k)\s+(?:a|per)\s+(?:year|annum|month|week)\b"  # a pay rate
    r"|\S+@\S+\.\S+"  # email
    r"|\b[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}\b|\b\d{5}-\d{4}\b"  # postcode
    r"|\b\d{3}-\d{2}-\d{4}\b|\b[A-Z]{2}\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]\b|\b\d{9,}\b"  # identity numbers
    r"|\b(?:passport|ssn|nino|brp|national insurance)\b\W{0,4}(?:no\.?|number|#)?\W{0,3}(?=[A-Z0-9]*\d)[A-Z0-9]{6,}",
    re.IGNORECASE,
)
_STREET = re.compile(  # an address: a street line, or "City, ST 12345"
    r"\b\d{1,5}\s+(?:[A-Z][a-z]+\s){1,3}(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Drive|Dr|Boulevard|Blvd|Court|Ct|Way)\b"
    r"|\b[A-Z][A-Za-z.]+(?:\s[A-Z][A-Za-z.]+)*,\s?[A-Z]{2}\s\d{5}(?:-\d{4})?\b"
)
_PHONE = re.compile(r"\+?\d[\d\s().-]{7,}\d")


def _ok(value, dates=False):
    """The value in one line, or "" when it holds an actual amount of money, address, phone number, email or identity number.
    A dates value is never read as a phone number."""
    text = " ".join(str(value or "").split())
    phone = not dates and any(sum(c.isdigit() for c in m) >= 9 for m in _PHONE.findall(text))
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
        cells = [c.strip() for c in re.split(r"\s\|(?=\s|$)", m["cells"])]  # an empty cell stays empty
        sheet = sheets.setdefault(m["tab"], {"head": None, "rows": []})
        if m["row"] is None:
            sheet["head"] = cells
        elif sheet["head"]:
            sheet["rows"].append(dict(zip(sheet["head"], cells, strict=False)))
    return {"title": doc.get("title"), "edited": doc.get("edited"), "text": "\n".join(lines),
            "tables": [{"rows": s["rows"]} for s in sheets.values() if s["rows"]]}  # fmt: skip


def _documents(readers, table):
    """-> (documents, refs not read or cut off by a limit). A page's load row always includes the pages below it."""
    mine = [r for r in table if r["workspace"].strip().lower() == "personal" and r["use"].strip().lower() == "load"]
    queue = [(r["ref"].strip("` "), 0) for r in mine]
    docs, seen, failed = [], set(), []
    while queue:
        ref, depth = queue.pop(0)
        kind, _, ident = ref.partition(":")
        if ref in seen or kind not in SOURCE_KINDS:
            continue
        seen.add(ref)
        if len(docs) >= MAX_DOCS or depth > MAX_DEPTH:
            failed.append(ref)  # cut off by a limit: load.py keeps its last rows
            continue
        try:
            doc = (_read_notion if kind == "notion" else _read_drive)(readers, ident)
        except Exception:  # noqa: BLE001  never a value in the error: the ref only
            failed.append(ref)
            continue
        day = str(doc.get("edited") or "")[:10]
        docs.append({"ref": ref, "title": _ok(doc.get("title")), "text": str(doc.get("text") or ""),
                     "tables": doc.get("tables") or [], "day": day if re.fullmatch(r"\d{4}-\d\d-\d\d", day) else readers.today()})  # fmt: skip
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


def _facts(doc, table, n):
    """The jobs and skills a table states, by its column headings. Career Evidence (Employer, Status, On resume) comes first."""
    rows = [_columns(r) for r in table.get("rows") or []]
    career = {"employer", "status", "on_resume"} <= set().union(*rows) if rows else False
    for c in rows:
        if career and (_norm(c.get("status")) != "reviewed" or _norm(c.get("on_resume")) == "no"):
            continue
        proof = _ok(c.get("proof"))
        if _ok(c.get("employer")):
            outcome = _ok(c.get("outcome"))
            yield {"t": "job", "doc": doc, "rank": 0 if career else n + 1, "employer": _ok(c["employer"]), "role": _ok(c.get("role")),
                   "program": _ok(c.get("program")), "dates": _ok(c.get("dates"), dates=True), "scale": _ok(c.get("scale")),
                   "outcomes": [outcome] if outcome else [], "skills": _list(c.get("skills")), "proof": proof}  # fmt: skip
        else:
            for skill in _list(c.get("skill")):
                yield {"t": "skill", "doc": doc, "rank": n + 1, "skill": skill, "proof": proof}


def _says(text, name):
    """The exact name, 3 letters or more, stands in the text as a whole phrase."""
    return sum(c.isalpha() for c in name) >= 3 and bool(
        re.search(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", text, re.IGNORECASE)
    )


def _same(a, b):
    """The same job: dates and program agree, or one side leaves one empty."""
    return all(
        not x or not y or _norm(x) == _norm(y) for x, y in ((a["program"], b["program"]), (a["dates"], b["dates"]))
    )


def rows(readers, table):
    docs, failed = _documents(readers, table)
    facts = [f for n, doc in enumerate(docs) for t in doc["tables"] for f in _facts(doc, t, n)]
    facts.sort(key=lambda f: f["rank"])  # Career Evidence first, then the list's order
    recs, links, jobs, said = (
        {},
        {},
        {},
        [],
    )  # said: (record id, the name a text must hold, kind) to check against prose

    def node(kind, k, doc, name, **fields):
        rid = f"{WS}/{kind}:{k}"
        recs.setdefault(rid, {
            "kind": kind, "ws": WS, "key": k, "source": doc["ref"], "source_version": doc["day"],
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
        if f["t"] == "skill":
            sid = node("Skill", _key("skill", _term(f["skill"])), doc, f["skill"])
            said.append((sid, f["skill"]))
            if f["proof"]:
                link("SUPPORTED_BY", sid, evidence(doc, f["proof"]), doc)
            continue
        cid = node("Company", _key("co", _term(f["employer"])), doc, f["employer"])
        role = _norm(f["role"])
        eid = next((e for e, g in jobs.get((cid, role), ()) if _same(f, g)), None)
        if eid is None:  # a new job; a later row of the same job only adds to it
            eid = node("Experience", _key("experience", f"{cid}|{role}|{_norm(f['program'])}|{_norm(f['dates'])}"), doc,
                       f["program"] or f["role"], dates=f["dates"], scale=f["scale"])  # fmt: skip
            jobs.setdefault((cid, role), []).append((eid, f))
            link("AT", eid, cid, doc)
            said.append((eid, f["employer"]))
        for field in ("dates", "scale"):  # the stronger source's value stays; an empty one is filled
            if f[field] and field not in recs[eid]:
                recs[eid][field] = f[field]
        link("SUPPORTED_BY", eid, evidence(doc), doc)
        for skill in f["skills"]:
            sid = node("Skill", _key("skill", _term(skill)), doc, skill)
            link("DEMONSTRATES", eid, sid, doc)
            said.append((sid, skill))
        for text in f["outcomes"]:
            oid = node("Outcome", _key("outcome", recs[eid]["key"] + "|" + text), doc, text)
            link("LED_TO", eid, oid, doc)
            link("SUPPORTED_BY", oid, evidence(doc, f["proof"]), doc)
            said.append((oid, f["employer"]))
    for doc in docs:  # prose or a CV: one Evidence record, linked where its text names the employer or skill exactly
        if doc["text"].strip():
            proof = evidence(doc)
            for rid, name in said:
                if _says(doc["text"], name):
                    link("SUPPORTED_BY", rid, proof, doc)
    return list(recs.values()), list(links.values()), failed
