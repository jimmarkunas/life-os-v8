import hashlib
import http.client
import json
import os
import re
import types
import unittest
from unittest import mock

from brain import load, sources
from brain import text as brain_text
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


def issue(key, kind="Task", status="To Do", cat="new", parent=None, links=(), due=None, summary=None, labels=()):
    fields = {"summary": summary or "Do " + key, "status": {"name": status, "statusCategory": {"key": cat}},
              "issuetype": {"name": kind}, "duedate": due, "issuelinks": list(links), "labels": list(labels)}  # fmt: skip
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
    def __init__(self, fail=(), table=TABLE, mark=None, rules=None):
        self.rules = RULES if rules is None else rules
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
                    *[{"type": "paragraph", "paragraph": {"rich_text": text(r)}} for r in self.rules],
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


class JfmReaders(Readers):
    def __init__(self, issues, uses=("text", "load")):
        table = [*TABLE, *[["jira:project JFM", "Jim's goals and tasks in Jira", "Personal", use] for use in uses]]
        super().__init__(table=table)
        self.jfm_issues, self.jfm_calls = issues, []

    def jira(self, path, params):
        if "project = JFM" in params.get("jql", ""):
            self.jfm_calls.append(params)
            return {"isLast": True, "issues": self.jfm_issues}
        return super().jira(path, params)


class Fake:
    """V7's statements as words, and a made-up area that answers them."""

    def __init__(self, nodes=None):
        self.n, self.e, self.log = nodes or {}, {}, []
        self.gw = types.SimpleNamespace(
            record_id=lambda n: f"{n['ws']}/{n['kind']}:{n['key']}",
            link_id=lambda e: f"{e['ws']}/{e['type']}|{e['src']}|{e['dst']}|{e['true_from']}|{e['source']}",
            LOAD_BUMP="bump", READ_AREA_NODES="rn", READ_AREA_LINKS="rl",
            NODE_WRITE={k: "w:" + k for k in ("Company", "Industry", "Project", "Task", "Goal", "Commitment", "Decision", "Meeting", "Person", "Skill", "Page")},
            LINK_WRITE={k: "l:" + k for k in ("IN_INDUSTRY", "PART_OF", "BLOCKS", "ATTENDED", "DOCUMENTED_IN", "REPLACES", "OWES")},
            LINK_FIELDS=("ws", "true_from", "true_until", "seen_on", "source", "source_version", "basis", "confidence", "suppressed"),
        )  # fmt: skip
        self.totals = ("tn", "tl")
        self.id_key = lambda kind, ident: _h("id", kind, str(ident))
        self.key = lambda kind, name: _h("key", kind, str(name).lower())
        self.term = lambda t: t

        def jfm_reason(issue_row):
            summary = ((issue_row.get("fields") or {}).get("summary") or "")
            if re.search(r"(?<![A-Za-z0-9])bytalos(?![A-Za-z0-9])", summary, re.I):
                return "WORKSPACE_UNCLEAR"
            if re.search(r"(?<![A-Za-z0-9])tgp(?![A-Za-z0-9])", summary, re.I):
                return "TGP_LEFT_OUT"
            return None

        self.jfm_reason = jfm_reason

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


def collect(readers, v7, extra=None):
    return load._collect(readers, v7, "2026-12-29", sources.read(readers), extra)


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

    def test_a_set_page_id_is_read_without_search_and_a_failure_names_its_step(self):
        class Known(Readers):
            sources_page = PAGE

            def notion(self, path, body=None):
                if path == "search":
                    raise OSError("down")
                return page(PAGE, name=prop("title", text(SOURCES_TITLE))) if path == f"pages/{PAGE}" else super().notion(path, body)

        self.assertEqual(len(sources.read(Known())[0]), 6)
        unfound = Readers()
        unfound.notion = lambda path, body=None: {"results": []}
        for readers, step in ((unfound, "proof"), (Known(table=[["Ref"]]), "columns")):
            with self.assertRaises(Refused) as ctx:
                sources.read(readers)
            self.assertEqual((ctx.exception.detail["step"], brain_text.failure(ctx.exception)), (step, step))

    def test_the_setting_is_read_when_the_readers_bring_no_page(self):
        class Plain(Readers):
            def notion(self, path, body=None):
                if path == "search":
                    raise OSError("searched")
                return page(PAGE, name=prop("title", text(SOURCES_TITLE))) if path == f"pages/{PAGE}" else super().notion(path, body)

        with mock.patch.dict(os.environ, {"BRAIN_SOURCES_PAGE": f" {PAGE}\n"}):
            self.assertEqual(len(sources.read(Plain())[0]), 6)

    def test_bad_columns_refuse(self):
        with self.assertRaises(Refused):
            sources.read(Readers(table=[["Ref"]]))

    def test_malformed_rich_text_refuses_the_source_list(self):
        class MalformedRichText(Readers):
            def notion(self, path, body=None):
                data = super().notion(path, body)
                if path.startswith("blocks/t"):
                    data["results"][0]["table_row"]["cells"][0] = [text("Ref")[0], None]
                return data

        with self.assertRaises(Refused) as ctx:
            sources.read(MalformedRichText())
        self.assertEqual(ctx.exception.reason, "SOURCE_UNAVAILABLE")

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
            {"Pick a vendor": "Bytalos", "Pick a supplier": "Bytalos", "Pick a partner": "Bytalos"},
        )
        self.assertEqual([r.get("status") for r in by("Decision") if r["name"] == "Pick a vendor"], ["Approved"])
        self.assertEqual({r["name"]: r["ws"] for r in by("Meeting")}, {"Review": "TGP", "Sync TGP": "Personal"})
        self.assertEqual(by("Meeting")[0].get("people"), None)

    def test_jfm_load_row_keeps_text_use_and_v7_project_goal_task_hierarchy_and_exclusions(self):
        v7 = Fake()
        for uses in (("text", "load"), ("load", "text")):
            readers = JfmReaders([
                issue("JFM-1", "Epic", status="In Progress", cat="indeterminate", due="2027-10-01",
                      summary="Quarter plan", labels=("goals-2027-q1",)),
                issue("JFM-2", parent="JFM-1", status="In Progress", due="2027-10-02", summary="Work item"),
                issue("JFM-3", "Sub-task", parent="JFM-2", status="Done", due="2027-10-03", summary="Small step"),
                issue("JFM-4", parent="JFM-1", summary="Bytalos work item"),
                issue("JFM-5", parent="JFM-1", summary="TGP work item"),
            ], uses=uses)
            done, failed, notes, source_uses = load._collect(
                readers, v7, "2026-12-31", sources.read(readers)
            )
            self.assertEqual(source_uses["jira:project JFM"], "load")
            self.assertEqual(len(readers.jfm_calls), 1)
            self.assertEqual(readers.jfm_calls[0]["jql"], "project = JFM")
            self.assertIn("labels", readers.jfm_calls[0]["fields"])
            self.assertIn("description", readers.jfm_calls[0]["fields"])
            records, links = done["jira:jfm"]
            project_id = f"Personal/Project:{v7.id_key('project', 'JFM-1')}"
            goal_id = f"Personal/Goal:{v7.id_key('goal', 'JFM-1')}"
            task_id = f"Personal/Task:{v7.id_key('task', 'JFM-2')}"
            subtask_id = f"Personal/Task:{v7.id_key('task', 'JFM-3')}"
            self.assertEqual((records[project_id]["name"], records[project_id]["status"], records[project_id]["due"]),
                             ("Quarter plan", "In Progress", "2027-10-01"))
            self.assertEqual((records[goal_id]["name"], records[goal_id]["status"], records[goal_id]["quarter"]),
                             ("Quarter plan", "In Progress", "goals-2027-q1"))
            self.assertEqual((records[task_id]["status"], records[task_id]["due"], records[task_id]["ticket"]),
                             ("In Progress", "2027-10-02", "JFM-2"))
            self.assertEqual((records[subtask_id]["status"], records[subtask_id]["ticket"]), ("Done", "JFM-3"))
            self.assertNotIn("JFM-4", str(records))
            self.assertNotIn("JFM-5", str(records))
            self.assertEqual(notes["jfm_left_out:WORKSPACE_UNCLEAR"], 1)
            self.assertEqual(notes["jfm_left_out:TGP_LEFT_OUT"], 1)
            self.assertEqual({(e["type"], e["src"], e["dst"]) for e in links.values()},
                             {("PART_OF", task_id, project_id), ("PART_OF", task_id, goal_id),
                              ("PART_OF", subtask_id, task_id)})
            self.assertNotIn("jira:jfm", failed)

    def test_jfm_snapshot_withdraws_a_task_missing_after_a_move_without_a_same_source_conflict(self):
        v7 = Fake()
        day = "2026-12-31"
        goal_id = f"Personal/Goal:{v7.id_key('goal', 'JFM-1')}"
        staying_id = f"Personal/Task:{v7.id_key('task', 'JFM-2')}"
        moved_id = f"Personal/Task:{v7.id_key('task', 'JFM-3')}"
        old = {
            goal_id: {"kind": "Goal", "ws": "Personal", "key": v7.id_key("goal", "JFM-1"), "source": "jira:jfm",
                      "source_version": "2026-12-28", "name": "Plan", "quarter": "goals-2027-q1"},
            staying_id: {"kind": "Task", "ws": "Personal", "key": v7.id_key("task", "JFM-2"), "source": "jira:jfm",
                                      "source_version": "2026-12-28", "name": "Old name", "status": "To Do",
                                      "due": "2026-12-30", "ticket": "JFM-2", "suppressed": False},
            moved_id: {"kind": "Task", "ws": "Personal", "key": v7.id_key("task", "JFM-3"), "source": "jira:jfm",
                                    "source_version": "2026-12-28", "name": "Moved away", "status": "To Do",
                                    "ticket": "JFM-3", "suppressed": False},
        }
        v7.n.update(old)
        readers = JfmReaders([
            issue("JFM-1", "Epic", status="In Progress", cat="indeterminate", summary="Plan Q1",
                  labels=("goals-2027-q1",)),
            issue("JFM-2", parent="JFM-1", status="To Do", due="2027-11-08", summary="New name"),
        ])
        collected = load._collect(readers, v7, day, sources.read(readers))
        written = load.load(v7, collected, v7)
        self.assertNotIn("jira:jfm", written["failed"])
        self.assertEqual(v7.n[staying_id]["due"], "2027-11-08")
        self.assertEqual(v7.n[staying_id]["source_version"], day)
        self.assertNotIn("conflicts", v7.n[staying_id])
        self.assertTrue(v7.n[moved_id]["suppressed"])

    def test_checks(self):
        recs, links = self.rows()
        bad = {**next(iter(recs.values())), "secret": "x"}
        with self.assertRaises(ValueError):
            load.check_record(bad)
        with self.assertRaises(ValueError):
            load.check_link({**links[0], "type": "KNOWS"}, recs)

    def test_load_writes_reads_back_and_keeps_failed(self):
        v7 = Fake()
        first = load.load(v7, collect(Readers(), v7), v7)
        self.assertEqual((first["held"], first["hidden"]), (["notiondb:z"], 0))
        self.assertEqual(first["failed"], {"notiondb:z": "UNKNOWN_REF"})
        self.assertEqual({ns for _, ns in v7.log if ns}, {AREA_V8})
        again = load.load(v7, collect(Readers(), v7), v7)
        self.assertEqual(again["written"], 0)
        held = load.load(v7, collect(Readers(fail=("c", "jira")), v7), v7)
        self.assertEqual(held["held"], ["jira:BAD", "notiondb:c", "notiondb:z"])
        self.assertTrue(all(not n["suppressed"] for n in v7.n.values()))
        self.assertNotIn("down", str(held))
        gone = load.load(v7, collect(Readers(table=TABLE[:2]), v7), v7)  # the list dropped three sources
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
        career = types.SimpleNamespace(rows=lambda readers, table, tops=None: ([], [], ["drive:cv"]))
        counts = load.refresh(Readers(), career, v7=v7)
        self.assertEqual(counts["people"], {"job_title": 0, "connected_on": 0})  # the list names no export
        self.assertEqual(counts["failed"], {"drive:cv": "SOURCE_UNAVAILABLE", "notiondb:z": "UNKNOWN_REF"})
        self.assertEqual((counts["workspaces"]["TGP"] > 0, counts["notes"]["meetings_left_out"]), (True, 1))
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
        load.load(v7, collect(Readers(), v7, mine.rows(None)), v7)
        self.assertIn("Personal/Skill:" + cv["key"], v7.n)
        load.load(v7, collect(Readers(), v7, career.rows(None, [])), v7)  # cv failed: its row stays
        self.assertFalse(v7.n["Personal/Skill:" + cv["key"]]["suppressed"])

    def test_money_and_workspace(self):
        for text_ in ("2 million dollars", "USD 500", "five thousand pounds", "$ 5", "300 EUR"):
            self.assertTrue(load._MONEY.search(text_), text_)
        self.assertFalse(load._MONEY.search("Q4 plan for 5 teams"))
        self.assertEqual(sources.workspace("Bytalos", "Notes on TGP"), "Bytalos")  # the filing says, whatever the text names
        self.assertEqual(sources.workspace(None, "Notes on TGP"), "TGP")  # a row nobody filed is kept, not left out
        self.assertEqual(sources.workspace("Interview"), "Personal")
        self.assertEqual(
            (sources.workspace(None, "x"), sources.workspace(None, "x", default="Bytalos")), (None, "Bytalos")
        )

    def test_bad_jira_ref_and_paging(self):
        v7 = Fake()
        table = [*TABLE[:1], ["jira:project bad; DROP", "Jira", "TGP", "load"], ["notiondb:c", "x", "Personal", "load"]]
        self.assertEqual(collect(Readers(table=table), v7)[1], {"jira:project bad; DROP": "UNKNOWN_REF"})

        class Paging(Readers):
            def notion(self, path, body=None):
                data = super().notion(path, body)
                return {**data, "has_more": True} if path.endswith("/query") and "/c/" in path else data

        self.assertEqual(collect(Paging(), v7)[1].get("notiondb:c"), "SOURCE_UNAVAILABLE")

    def test_empty_and_half_keep_earlier_rows(self):
        v7 = Fake()
        load.load(v7, collect(Readers(), v7), v7)
        before = dict(v7.n)

        class Few(Readers):
            def notion(self, path, body=None):
                data = super().notion(path, body)
                if path.endswith("/query") and "/d/" in path:
                    return {**data, "results": data["results"][:1]}  # 1 row of the 3 that were loaded
                return data

        out = load.load(v7, collect(Few(), v7), v7)
        self.assertEqual(out["failed"]["notiondb:d"], "EMPTY_SOURCE")
        self.assertTrue(all(not v7.n[i]["suppressed"] for i in before if v7.n[i]["source"] == "notiondb:d"))

    def test_meta_commitment_and_notes(self):
        v7 = Fake()
        meta = [[*TABLE[0]], *[[*r] for r in TABLE[1:]]]
        meta[4][3] = "meta"  # the meetings row
        recs, links = load.rows(Readers(table=meta), v7=v7)
        self.assertEqual({k for r in recs if r["kind"] == "Meeting" for k in r} - set(load._COMMON), {"name", "day"})
        _, _, notes, _ = collect(Readers(), v7)
        self.assertEqual(notes["meetings_left_out"], 1)
        self.assertEqual(notes["own_rule_missing"], 0)
        part = [e for e in links if e["type"] == "PART_OF" and "/Commitment:" in e["src"]]
        self.assertTrue(all("/Project:" in e["dst"] for e in part))

    def test_fresh_beats_held_and_missing_rule(self):
        v7 = Fake()
        key = v7.id_key("project", "BAD-1")
        old = {"kind": "Project", "ws": "TGP", "key": key, "source": "jira:BAD", "source_version": "2026-12-01",
               "name": "Old", "status": "Stale", "suppressed": False}  # fmt: skip
        fresh = {**old, "name": "New", "status": "New"}
        del fresh["suppressed"]
        rid = f"TGP/Project:{key}"
        records, _ = load._merge({"a": ({rid: fresh}, {})}, ({rid: old}, {}))
        self.assertEqual(records[rid]["name"], "New")
        done, _, notes, _ = collect(Readers(rules=[]), v7)
        self.assertEqual(notes["own_rule_missing"], 1)
        self.assertEqual({r["ws"] for r in done["jira:BAD"][0].values() if r["kind"] == "Project"}, {"TGP"})

    def test_fresh_same_source_replaces_held_row_including_removed_fields(self):
        rid = "Personal/Task:fixture"
        old = {"kind": "Task", "ws": "Personal", "key": "fixture", "source": "jira:project LOS8",
               "source_version": "2026-12-20", "name": "Old", "status": "Blocked", "due": "2026-12-21"}
        fresh = {"kind": "Task", "ws": "Personal", "key": "fixture", "source": "jira:project LOS8",
                 "source_version": "2026-12-31", "name": "Current"}
        records, _ = load._merge({"jira:project LOS8": ({rid: fresh}, {})}, ({rid: old}, {}))
        self.assertEqual(records[rid], fresh)

    def test_same_source_held_replacement_is_independent_of_two_source_order(self):
        rid = "Personal/Task:fixture"
        held = {"kind": "Task", "ws": "Personal", "key": "fixture", "source": "jira:project LOS8",
                "source_version": "2026-12-20", "name": "Old title", "status": "Blocked", "due": "2026-12-21"}
        jira = {"kind": "Task", "ws": "Personal", "key": "fixture", "source": "jira:project LOS8",
                "source_version": "2026-12-31", "status": "To Do"}
        todoist = {**jira, "source": "todoist:personal", "source_version": "2026-12-30", "name": "Fresh title",
                   "status": "Done"}
        for order in ((todoist, jira), (jira, todoist)):
            done = {row["source"]: ({rid: row}, {}) for row in order}
            records, _ = load._merge(done, ({rid: held}, {}))
            self.assertEqual((records[rid].get("due"), records[rid]["name"]), (None, "Fresh title"))
            self.assertEqual([conflict["field"] for conflict in records[rid]["conflicts"]], ["status"])

    def test_conflicts_are_stored_as_json_strings_read_back_and_removed_when_resolved(self):
        rid = "Personal/Task:fixture"
        jira = {"kind": "Task", "ws": "Personal", "key": "fixture", "source": "jira:project LOS8",
                "source_version": "2026-12-20", "status": "To Do"}
        todoist = {**jira, "source": "todoist:personal", "source_version": "2026-12-29", "status": "Done"}
        wanted = [{"field": "status", "value": "Done", "source": "todoist:personal", "date": "2026-12-29"}]
        collected = ({"jira:project LOS8": ({rid: jira}, {}), "todoist:personal": ({rid: todoist}, {})}, {}, {}, {})
        v7 = Fake()

        first = load.load(v7, collected, v7)
        stored = v7.n[rid]["conflicts"]
        self.assertEqual(len(stored), 1)
        self.assertIsInstance(stored[0], str)
        self.assertEqual(list(json.loads(stored[0])), ["field", "value", "source", "date"])
        self.assertEqual(load._area(v7, v7)[0][rid]["conflicts"], wanted)
        writes = sum(text_.startswith("w:") for text_, _ in v7.log)
        self.assertGreater(first["written"], 0)

        again = load.load(v7, collected, v7)
        self.assertEqual((again["written"], sum(text_.startswith("w:") for text_, _ in v7.log)), (0, writes))

        withdrawn = ({"jira:project LOS8": ({rid: jira}, {})}, {}, {}, {})
        load.load(v7, withdrawn, v7)
        self.assertNotIn("conflicts", v7.n[rid])

        load.load(v7, collected, v7)
        resolved = {**todoist, "status": "To Do"}
        clean = ({"jira:project LOS8": ({rid: jira}, {}), "todoist:personal": ({rid: resolved}, {})}, {}, {}, {})
        load.load(v7, clean, v7)
        self.assertNotIn("conflicts", v7.n[rid])

        suppressed = {**todoist, "suppressed": True}
        merged = load.merge_versions(jira, suppressed)
        self.assertNotIn("conflicts", merged)
        self.assertEqual(merged["status"], "To Do")

    def test_owner_wins_in_either_reader_order_and_keeps_the_other_value(self):
        rid = "Personal/Task:fixture"
        jira = {"kind": "Task", "ws": "Personal", "key": "fixture", "source": "jira:project LOS8",
                "source_version": "2026-12-20", "status": "To Do", "due": "2027-01-12"}
        todoist = {**jira, "source": "todoist:personal", "source_version": "2026-12-29", "status": "Done",
                   "due": "2026-12-30"}
        for sources in ((todoist, jira), (jira, todoist)):
            done = {row["source"]: ({rid: row}, {}) for row in sources}
            records, _ = load._merge(done)
            self.assertEqual((records[rid]["source"], records[rid]["source_version"], records[rid]["status"]),
                             ("jira:project LOS8", "2026-12-20", "To Do"))
            self.assertEqual(
                records[rid]["conflicts"],
                [
                    {"field": "status", "value": "Done", "source": "todoist:personal", "date": "2026-12-29"},
                    {"field": "due", "value": "2026-12-30", "source": "todoist:personal", "date": "2026-12-29"},
                ],
            )

    def test_a_read_whose_answer_was_cut_off_is_asked_once_more_and_a_write_never(self):
        v7, cut, asked = Fake(), http.client.IncompleteRead(b"x"), []

        class Driver:
            def __init__(self, *_, **__):
                pass

            def _run(self, text, params):
                asked.append(text)
                if (answer := answers.pop(0)) is cut:
                    raise cut
                return types.SimpleNamespace(data=lambda: answer)

        names = {"lifeos": None, "lifeos.platform": None, "lifeos.platform.graph": None, "lifeos.platform.graph.graph_aura": types.SimpleNamespace(HttpDriver=Driver)}
        with mock.patch.dict("sys.modules", {n: m or types.ModuleType(n) for n, m in names.items()}):
            store = load._store(("uri", "user", "password"), v7)
        answers = [cut, [1]]
        self.assertEqual(store._run("rn", {}), [1])
        for text, tries in (("rn", 2), ("w:Company", 1), ("bump", 1)):
            answers, asked[:] = [cut, cut, [1]], []
            with self.assertRaises(http.client.IncompleteRead):
                store._run(text, {})
            self.assertEqual(asked, [text] * tries)


if __name__ == "__main__":
    unittest.main()
