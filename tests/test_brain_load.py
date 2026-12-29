import hashlib
import types
import unittest

from brain import load, sources
from brain.contract import AREA_V8, SOURCES_MARK, SOURCES_TITLE, Refused

PAGE = "a" * 8 + "-0000-0000-0000-" + "b" * 12


def _h(*parts):
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def text(value):
    return [{"plain_text": value}]


def prop(kind, value):
    return {"type": kind, kind: value}


def page(pid, **props):
    return {"id": pid, "properties": props}


TABLE = [
    ["Ref", "What", "Workspace", "Use"],
    ["notiondb:c", "A renamed row", "Personal", "load"],
    ["jira:project BAD", "Bytalos Jira: epics", "TGP", "load"],
    ["notiondb:d", "Bytalos Decision Log", "Bytalos", "load"],
    ["notiondb:m", "Meetings", "TGP", "meta"],
    ["notiondb:z", "Some other table", "TGP", "load"],
    ["notion:x", "Business plan", "Bytalos", "text"],
]
RULES = [
    "Within the Bytalos Jira project, tickets are TGP unless their epic is Bytalos's own product (Alpha OS, Beta OS)."
]


def issue(key, kind="Task", status="To Do", cat="new", parent=None, links=(), due=None, summary=None):
    fields = {"summary": summary or "Do " + key, "status": {"name": status, "statusCategory": {"key": cat}},
              "issuetype": {"name": kind}, "duedate": due, "issuelinks": list(links)}  # fmt: skip
    return {"key": key, "fields": {**fields, **({"parent": {"key": parent}} if parent else {})}}


SCHEMAS = {
    "c": ("Company", "Visa Route", "Search Tier", "Markets", "Active", "Last Checked"),
    "d": ("Decision", "Decision Date", "Category", "Status", "Rationale", "Implications", "Owner"),
    "m": ("Meeting", "Meeting date", "Filed to", "File as", "Status"),
    "z": ("Something", "Else"),
}
sel = lambda v: prop("select", {"name": v} if v else None)
ROWS = {
    "c": [page("1", Company=prop("title", text("Acme Labs")),
                **{"Visa Route": prop("multi_select", [{"name": "Sponsor"}, {"name": "Other / Unknown"}]),
                   "Search Tier": sel("1"), "Markets": prop("multi_select", [{"name": "UK"}, {"name": "DE"}])})],
    "d": [page("d1", Decision=prop("title", text("Pick a vendor")), Category=sel("Ops"), Status=sel("Approved"),
               **{"Decision Date": prop("date", {"start": "2026-12-01"})}),
          page("d2", Decision=prop("title", text("Pick a supplier")), Rationale=prop("rich_text", text("for TGP work"))),
          page("d3", Decision=prop("title", text("Pick a partner")), Category=sel("Client")),
          page("d4", Decision=prop("title", text("Spend $5,000 on tools")))],
    "m": [page("m1", Meeting=prop("title", text("Review")), **{"Filed to": sel("TGP"), "Meeting date": prop("date", {"start": "2026-12-05"})}),
          page("m2", Meeting=prop("title", text("Sync TGP")), **{"File as": sel("Interview")}),
          page("m3", Meeting=prop("title", text("Gone")), Status=sel("Deleted"), **{"Filed to": sel("TGP")}),
          page("m4", Meeting=prop("title", text("Nobody filed it")))],
}  # fmt: skip


class Readers:
    def __init__(self, fail=(), table=TABLE, mark=None):
        self.fail, self.table, self.mark = fail, table, mark

    def today(self):
        return "2026-12-29"

    def notion(self, path, body=None):
        if path == "search":
            return {"results": [page(PAGE, name=prop("title", text(SOURCES_TITLE)))]}
        if path.startswith("blocks/" + PAGE):
            return {
                "results": [
                    {"type": "table", "id": "t"},
                    *[{"type": "paragraph", "paragraph": {"rich_text": text(r)}} for r in RULES],
                ]
            }
        if path.startswith("blocks/t"):
            return {"results": [{"table_row": {"cells": [text(c) for c in row]}} for row in self.table]}
        name = path.split("/")[1]
        if name in self.fail:
            raise OSError("down")
        if not path.endswith("/query"):
            return {"properties": {c: {} for c in SCHEMAS[name]}}
        return {"results": ROWS[name], "has_more": False}

    def jira(self, path, params):
        if "jira" in self.fail:
            raise OSError("down")
        blocks = [{"type": {"name": "Blocks"}, "outwardIssue": {"key": "BAD-11"}}]
        return {"isLast": True, "issues": [
            issue("BAD-1", "Epic", "Active", "indeterminate"), issue("BAD-2", "Epic", "Active", "new", summary="Alpha OS"),
            issue("BAD-3", "Epic", "Retired", "done"), issue("BAD-10", parent="BAD-1", links=blocks, due="2026-12-30"),
            issue("BAD-11", parent="BAD-1"), issue("BAD-12", "Milestone", parent="BAD-2", due="2027-01-05"),
            issue("BAD-13", "Sub-task", parent="BAD-10")]}  # fmt: skip


class Fake:
    """V7's statements as words, and a made-up area that answers them."""

    def __init__(self, nodes=None):
        self.n, self.e, self.log = nodes or {}, {}, []
        self.gw = types.SimpleNamespace(
            record_id=lambda n: f"{n['ws']}/{n['kind']}:{n['key']}",
            link_id=lambda e: f"{e['ws']}/{e['type']}|{e['src']}|{e['dst']}|{e['true_from']}|{e['source']}",
            LOAD_BUMP="bump", READ_AREA_NODES="rn", READ_AREA_LINKS="rl",
            NODE_WRITE={k: "w:" + k for k in ("Company", "Industry", "Project", "Task", "Commitment", "Decision", "Meeting", "Person", "Skill")},
            LINK_WRITE={k: "l:" + k for k in ("IN_INDUSTRY", "PART_OF", "BLOCKS", "ATTENDED")},
            LINK_FIELDS=("ws", "true_from", "true_until", "seen_on", "source", "source_version", "basis", "confidence", "suppressed"),
        )  # fmt: skip
        self.totals = ("tn", "tl")
        self.id_key = lambda kind, ident: _h("id", kind, str(ident))
        self.key = lambda kind, name: _h("key", kind, str(name).lower())
        self.term = lambda t: t

    def _run(self, text_, params):
        self.log.append((text_, params.get("ns")))
        if text_ == "rn":
            return [{"labels": [], "p": {**n, "id": i, "ns": AREA_V8}} for i, n in self.n.items()]
        if text_ == "rl":
            return [{"t": e["type"], "src": e["src"], "dst": e["dst"], "ans": AREA_V8, "bns": AREA_V8,
                     "p": {**{k: v for k, v in e.items() if k not in ("type", "src", "dst")}, "id": i, "ns": AREA_V8}}
                    for i, e in self.e.items()]  # fmt: skip
        if text_ in ("tn", "tl"):
            return [{"c": 10}]
        for row in params.get("rows", ()):
            if text_.startswith("w:"):
                self.n[row["id"]] = row["p"]
            else:
                self.e[row["id"]] = {"type": text_[2:], "src": row["src"], "dst": row["dst"], **row["p"]}
        return []


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.real, sources.SOURCES_MARK = (
            sources.SOURCES_MARK,
            hashlib.sha256(PAGE.replace("-", "").encode()).hexdigest()[:16],
        )
        self.addCleanup(setattr, sources, "SOURCES_MARK", self.real)

    def rows(self, **kw):
        recs, links = load.rows(Readers(**kw), v7=Fake())
        return {f"{r['ws']}/{r['kind']}:{r['key']}": r for r in recs}, links

    def test_source_list_is_proved(self):
        rows, rules = sources.read(Readers())
        self.assertEqual((len(rows), rows[0]["use"], len(rules)), (6, "load", 1))

    def test_unproved_table_refuses(self):
        sources.SOURCES_MARK = SOURCES_MARK  # the real mark: the made-up page does not have it
        for readers in (Readers(), Readers(table=[["Ref"]])):
            with self.assertRaises(Refused) as ctx:
                sources.read(readers)
            self.assertEqual(ctx.exception.reason, "SOURCE_UNAVAILABLE")
        with self.assertRaises(Refused):
            load.rows(Readers(), v7=Fake())
        sources.SOURCES_MARK = self.real

    def test_bad_columns_refuse(self):
        with self.assertRaises(Refused):
            sources.read(Readers(table=[["Ref"]]))

    def test_rows(self):
        recs, links = self.rows()
        by = lambda kind: [r for r in recs.values() if r["kind"] == kind]
        co = by("Company")[0]
        self.assertEqual((co["visa_route"], co["markets"], co["search_tier"]), (["Sponsor"], ["UK", "DE"], "1"))
        self.assertEqual([e for e in links if e["type"] == "IN_INDUSTRY"], [])
        self.assertEqual({r["ticket"]: r["ws"] for r in by("Project")}, {"BAD-1": "TGP", "BAD-2": "Bytalos"})
        self.assertEqual(sorted(r["ticket"] for r in by("Task")), ["BAD-10", "BAD-11", "BAD-13"])
        self.assertEqual([r["ticket"] for r in by("Commitment")], ["BAD-12"])
        self.assertEqual(sorted(e["type"] for e in links if e["source"] == "jira:BAD").count("BLOCKS"), 1)
        self.assertEqual(
            {r["name"]: r["ws"] for r in by("Decision")},
            {"Pick a vendor": "Bytalos", "Pick a supplier": "TGP", "Pick a partner": "TGP"},
        )
        self.assertEqual([r.get("status") for r in by("Decision") if r["name"] == "Pick a vendor"], ["Approved"])
        self.assertEqual({r["name"]: r["ws"] for r in by("Meeting")}, {"Review": "TGP", "Sync TGP": "Personal"})
        self.assertEqual(by("Meeting")[0].get("people"), None)

    def test_checks(self):
        recs, links = self.rows()
        bad = {**next(iter(recs.values())), "secret": "x"}
        with self.assertRaises(ValueError):
            load.check_record(bad)
        with self.assertRaises(ValueError):
            load.check_link({**links[0], "type": "KNOWS"}, recs)

    def test_load_writes_reads_back_and_keeps_failed(self):
        v7 = Fake()
        first = load.load(v7, load._collect(Readers(), v7, "2026-12-29"), v7)
        self.assertEqual((first["held"], first["hidden"]), (["notiondb:z"], 0))
        self.assertEqual(first["failed"], {"notiondb:z": "UNKNOWN_REF"})
        self.assertEqual({ns for _, ns in v7.log if ns}, {AREA_V8})
        again = load.load(v7, load._collect(Readers(), v7, "2026-12-29"), v7)
        self.assertEqual(again["written"], 0)
        held = load.load(v7, load._collect(Readers(fail=("c", "jira")), v7, "2026-12-29"), v7)
        self.assertEqual(held["held"], ["jira:BAD", "notiondb:c", "notiondb:z"])
        self.assertTrue(all(not n["suppressed"] for n in v7.n.values()))
        self.assertNotIn("down", str(held))
        gone = load.load(
            v7, load._collect(Readers(table=TABLE[:2]), v7, "2026-12-29"), v7
        )  # the list dropped three sources
        self.assertGreater(gone["hidden"], 0)
        self.assertTrue(any(n["suppressed"] for n in v7.n.values()))

    def test_namespace_and_caps(self):
        with self.assertRaises(ValueError):
            load._write(Fake(), Fake(), "gi4-real-v1", {}, {})
        old, load.MAX_RECORDS = load.MAX_RECORDS, 3
        try:
            with self.assertRaises(ValueError):
                self.rows()
        finally:
            load.MAX_RECORDS = old

    def test_refresh_counts_and_career_rows(self):
        v7 = Fake()
        career = types.SimpleNamespace(rows=lambda readers: ([], [], ["drive:cv"]))
        counts = load.refresh(Readers(), career, v7=v7)
        self.assertEqual(counts["failed"], {"drive:cv": "SOURCE_UNAVAILABLE", "notiondb:z": "UNKNOWN_REF"})
        self.assertEqual((counts["workspaces"]["TGP"] > 0, counts["meetings_left_out"]), (True, 1))
        self.assertNotIn("load", counts)
        cv = {
            "id": "x",
            "kind": "Skill",
            "ws": "Personal",
            "key": _h("k"),
            "source": "drive:cv",
            "source_version": "unknown",
            "name": "Go",
        }
        mine = types.SimpleNamespace(rows=lambda readers: ([cv], [], []))
        load.load(v7, load._collect(Readers(), v7, "2026-12-29", mine.rows(None)), v7)
        self.assertIn("Personal/Skill:" + cv["key"], v7.n)
        load.load(v7, load._collect(Readers(), v7, "2026-12-29", career.rows(None)), v7)  # cv failed: its row stays
        self.assertFalse(v7.n["Personal/Skill:" + cv["key"]]["suppressed"])


if __name__ == "__main__":
    unittest.main()
