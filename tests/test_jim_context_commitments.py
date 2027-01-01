"""Small synthetic contract checks for sourced commitments."""

import ast
import hashlib
import re
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, unquote, urlsplit


def load():
    path = Path(__file__).parents[1] / "gateway/files/lifeos/platform/jim_context.py"
    tree = ast.parse(path.read_text())
    names = {
        "_followup",
        "_followup_item",
        "_thread_party",
        "_task_party",
        "_todoist",
        "_source_has_id",
        "_commitments",
        "_visible_source",
        "_commitment_answer",
        "_with_overdue_signal",
        "_briefing_input",
        "wire",
        "_last_good",
        "_jira_owed",
        "_projects",
    }
    values = {"LABELS", "DIRECTIONS", "LISTS", "NOTE", "_NAME", "_OWES", "_STEP_OWNER", "_NOBODY", "PARTY_NOTE"}
    body = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in names
        or isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in values
    ]
    wired = {}

    def signal_wire(environ, answers, brain_host=None):
        wired.update(environ=environ, brain_host=brain_host, answers=answers)
        return "signals"

    scope = {
        "date": date,
        "hashlib": hashlib,
        "re": re,
        "parse_qsl": parse_qsl,
        "unquote": unquote,
        "urlsplit": urlsplit,
        "datetime": datetime,
        "timezone": timezone,
        "LIMIT": 3,
        "OWED_LIMIT": 15,
        "JIRA_OWED_SHOWN": 30,
        "JIRA_OWED_READ": 100,
        "OWED_PROJECTS": ("JFM",),
        "MERGED_OWED_SHOWN": 100,
        "TITLE_CHARS": 120,
        "graph_proactive": SimpleNamespace(late_signals=lambda rows, seen, today: rows,
                                            FEEDBACK=object(), wire=signal_wire),
        "followup_threads": SimpleNamespace(switched_on=lambda _environ: False),
        "memory_honcho": SimpleNamespace(client_from_env=lambda _environ: None, live_codes=lambda *_args: set()),
        "configured_id": lambda _name, _environ: "",
        "read_people_table": lambda _since, _environ: [],
        "CT": timezone.utc,
        "_held_back": lambda text: "secret" in str(text),
        "_ct": str,
        "_unknown": lambda source: {"status": "unknown", "source": source},
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"), scope)
    return SimpleNamespace(**{name: scope[name] for name in names}, wired=wired)


JIM = load()
TODAY = date(2026, 12, 31)


def source(name, **groups):
    return {
        "status": "ok",
        "source": name,
        **{key: {"count": len(items), "items": items} for key, items in groups.items()},
    }


class CommitmentView(unittest.TestCase):
    def test_jim_context_passes_its_brain_host_to_the_signal_reader(self):
        host = object()
        state = {"host": host}
        environ = {"GRAPH_PROACTIVE": "on"}
        JIM.wire(environ, state, {})
        self.assertEqual(JIM.wired["brain_host"], host)
        self.assertEqual(state["signals"], "signals")

    def test_full_count_then_cut_keeps_legacy_sections(self):
        threads = [
            {
                "id": f"thread-{i}",
                "direction": "owed_by_jim",
                "next_move": "wait",
                "checkpoint_due": None,
                "person_basis": "unknown",
                "source_refs": [],
            }
            for i in range(4)
        ]
        followup = JIM._followup(
            {"followup": lambda: {"threads": threads}},
            datetime(2026, 12, 31, tzinfo=timezone.utc),
        )
        jira = source(
            "Jira", own_work=[{"key": "JFM-1", "text": "sample", "due": "2026-12-30", "kind": "ticket"}]
        )
        todoist = source(
            "Todoist", owed_by_jim=[{"task_id": "task-0", "text": "sample", "due": None}], owed_to_jim=[]
        )
        answer = JIM._commitment_answer(todoist, followup, jira, TODAY)
        self.assertTrue({"todoist", "followup", "jira", "merged", "overdue"} <= set(answer))
        self.assertEqual(
            (answer["followup"]["owed_by_jim"]["count"], len(answer["followup"]["owed_by_jim"]["items"])),
            (4, 3),
        )
        self.assertTrue(answer["followup"]["truncated"])
        old = answer["followup"]["owed_by_jim"]["items"][0]
        self.assertTrue({"id", "next_move", "checkpoint_due"} <= set(old))
        self.assertEqual(answer["todoist"]["owed_by_jim"]["items"][0]["text"], "sample")
        self.assertEqual(answer["jira"]["own_work"]["items"][0]["text"], "sample")
        self.assertEqual(old["date_basis"], "unknown")
        self.assertEqual(answer["overdue"]["items"][0]["kind"], "ticket")

    def test_join_keeps_both_dates_and_uses_thread_date_if_task_has_none(self):
        tasks = source(
            "Todoist",
            owed_by_jim=[
                {"task_id": "task-1", "text": "sample", "due": "2026-12-30", "source": ["Todoist"]},
                {"task_id": "task-2", "text": "sample", "due": None, "source": ["Todoist"]},
            ],
            owed_to_jim=[],
        )
        threads = source(
            "Followup",
            owed_by_jim=[
                {
                    "thread_id": "thread-1",
                    "due": "2026-12-29",
                    "date_basis": "source",
                    "kind": "promise",
                    "source": ["Followup threads"],
                    "source_refs": ["https://todoist.example/task/title-task-1"],
                    "party": {"name": "unknown", "basis": "unknown"},
                },
                {
                    "thread_id": "thread-2",
                    "due": "2026-12-28",
                    "date_basis": "guess",
                    "kind": "promise",
                    "source": ["Followup threads"],
                    "source_refs": ["https://todoist.example/task/title-task-2"],
                    "party": {"name": "unknown", "basis": "unknown"},
                },
            ],
            owed_to_jim=[],
        )
        items = JIM._commitment_answer(tasks, threads, None, TODAY)["merged"]["owed_by_jim"]["items"]
        by_id = {item["task_id"]: item for item in items}
        self.assertEqual((by_id["task-1"]["due"], by_id["task-1"]["checkpoint_due"]), ("2026-12-30", "2026-12-29"))
        self.assertEqual((by_id["task-1"]["due_source"], by_id["task-1"]["checkpoint_due_source"]), ("Todoist", "Followup threads"))
        self.assertEqual((by_id["task-2"]["due"], by_id["task-2"]["date_basis"]), ("2026-12-28", "guess"))
        self.assertEqual((by_id["task-2"]["due_source"], by_id["task-2"]["checkpoint_due_source"]), ("Followup threads", "Followup threads"))

    def test_thread_only_date_is_attributed_to_followup_threads(self):
        tasks = source("Todoist", owed_by_jim=[{"task_id": "thread-only", "text": "sample", "due": None}], owed_to_jim=[])
        threads = source("Followup", owed_by_jim=[{
            "thread_id": "thread-only-id", "due": "2026-12-30", "date_basis": "source",
            "source": ["Followup threads"], "source_refs": ["https://todoist.example/task/title-thread-only"],
            "party": {"name": "unknown", "basis": "unknown"},
        }], owed_to_jim=[])
        answer = JIM._commitment_answer(tasks, threads, None, TODAY)
        item = answer["merged"]["owed_by_jim"]["items"][0]
        overdue = answer["overdue"]["items"][0]
        self.assertEqual(item["due_source"], "Followup threads")
        self.assertEqual(overdue["date_source"], ["Followup threads"])

    def test_task_only_date_is_attributed_to_todoist(self):
        tasks = source("Todoist", owed_by_jim=[{"task_id": "task-only", "due": "2026-12-30", "source": ["Todoist"]}], owed_to_jim=[])
        answer = JIM._commitment_answer(tasks, source("Followup", owed_by_jim=[], owed_to_jim=[]), None, TODAY)
        item = answer["merged"]["owed_by_jim"]["items"][0]
        overdue = answer["overdue"]["items"][0]
        self.assertEqual(item["due_source"], "Todoist")
        self.assertEqual(overdue["date_source"], ["Todoist"])

    def test_earlier_thread_date_drives_overdue_for_joined_future_task(self):
        tasks = source(
            "Todoist",
            owed_by_jim=[{"task_id": "task-3", "due": "2027-01-10", "date_basis": "source", "source": ["Todoist"]}],
            owed_to_jim=[],
        )
        threads = source(
            "Followup",
            owed_by_jim=[
                {
                    "thread_id": "thread-3",
                    "due": "2026-12-30",
                    "date_basis": "guess",
                    "source": ["Followup threads"],
                    "source_refs": ["https://todoist.example/task/title-task-3"],
                    "party": {"name": "unknown", "basis": "unknown"},
                }
            ],
            owed_to_jim=[],
        )
        answer = JIM._commitment_answer(tasks, threads, None, TODAY)
        item = answer["merged"]["owed_by_jim"]["items"][0]
        overdue = answer["overdue"]["items"][0]
        self.assertEqual((item["due"], item["checkpoint_due"]), ("2027-01-10", "2026-12-30"))
        self.assertEqual(item["thread_date_basis"], "guess")
        self.assertEqual((answer["overdue"]["count"], overdue["due"]), (1, "2026-12-30"))
        self.assertEqual((overdue["date_source"], overdue["date_basis"]), (["Followup threads"], "guess"))

    def test_slug_join_uses_only_an_exact_last_path_id(self):
        self.assertTrue(JIM._source_has_id(["https://todoist.example/task/title-42"], "42"))
        self.assertFalse(JIM._source_has_id(["https://todoist.example/task/title-420"], "42"))
        self.assertFalse(JIM._source_has_id(["https://todoist.example/task/42/other"], "42"))
        self.assertFalse(JIM._source_has_id(["https://todoist.example/task?project_id=42"], "42"))

    def test_a_party_is_source_only_where_the_source_states_it(self):
        task = lambda n, label, title, words: {"id": f"t{n}", "labels": [label], "content": title, "description": words}
        rows = [
            task(1, "owed-by-jim", "Email Pat Sample: plan", "Jim owes Pat an email. Update it first."),
            task(2, "owed-to-jim", "Review of the plan", "Due soon. Alex owes Jim a review."),
            task(3, "owed-by-jim", "Email Pat Sample: plan", "Met Pat Sample."),  # a name, but no statement
            task(4, "owed-by-jim", "Plan", "Pat owes Jim a plan."),  # the other direction than its label
            task(5, "owed-by-jim", "Plan", "Jim owes Pat a plan. Jim owes Alex a plan."),
            task(6, "owed-to-jim", "Plan", "Nobody owes Jim a plan."),
            task(7, "owed-by-jim", "Plan", "Jim owes Pat a secret plan."),  # words that the exclusion rules hold back
        ]
        note, link = "https://notes.granola.ai/d/made-up", "https://todoist.example/task/"
        thread = lambda n, owner, words, ref, person: {
            "id": f"th{n}", "direction": "owed_by_jim" if owner == "jim" else "owed_to_jim", "owner": owner, "words": words,
            "person": person, "person_basis": "guess", "source_refs": [ref], "next_move": "wait", "checkpoint_due": None,
        }  # fmt: skip
        threads = [
            thread(1, "external", "Pat: draft the plan", note, "Pat"),
            thread(2, "jim", "Send the plan to Pat", note, "Pat"),
            thread(3, "external", "Pat: draft the plan", "https://elsewhere.example/1", "Pat"),
            thread(4, "jim", "Email Pat Sample", link + "t1", "Email Pat"),  # joined: what the task states stays
        ]
        now = datetime(2026, 12, 31, tzinfo=timezone.utc)
        tasks = JIM._todoist({"todoist": lambda: {"tasks": rows}}, now)
        followup = JIM._followup({"followup": lambda: {"threads": threads}}, now)
        ticket = {"key": "JFM-1", "text": "Send the plan to Pat", "party": {"name": "unknown", "basis": "unknown"}}
        merged = JIM._commitment_answer(tasks, followup, source("Jira", own_work=[ticket]), TODAY)["merged"]
        party = {
            item.get("task_id") or item.get("key") or item.get("thread_id"): (item["party"]["name"], item["party"]["basis"])
            for direction in ("owed_by_jim", "owed_to_jim", "own_work")
            for item in merged[direction]["items"]
        }
        unknown = ("unknown", "unknown")
        self.assertEqual(party, {
            "t1": ("Pat Sample", "source"), "t2": ("Alex", "source"), "th1": ("Pat", "source"),
            "th2": ("Pat", "guess"), "th3": ("Pat", "guess"),
            **dict.fromkeys(("t3", "t4", "t5", "t6", "t7", "JFM-1"), unknown),
        })  # fmt: skip
        self.assertEqual(merged["owed_by_jim"]["party_basis"], {"source": 1, "guess": 1, "unknown": 4})
        self.assertIn("ticket", merged["party_note"])

    def test_a_ticket_is_own_work_until_a_source_says_who_is_owed_and_is_shown_once(self):
        ticket = lambda n: {"key": f"JFM-{n}", "text": "sample", "due": "2026-12-30", "source": ["Jira"]}
        thread = lambda n, name, basis: {
            "thread_id": f"th{n}", "due": None, "kind": "promise", "source": ["Followup threads"],
            "source_refs": [f"https://jira.example/browse/JFM-{n}"], "party": {"name": name, "basis": basis},
        }  # fmt: skip
        threads = source("Followup", owed_by_jim=[thread(2, "Pat", "source"), thread(3, "Pat", "guess")], owed_to_jim=[thread(4, "unknown", "unknown")])
        answer = JIM._commitment_answer(source("Todoist", owed_by_jim=[], owed_to_jim=[]), threads, source("Jira", own_work=[ticket(n) for n in (1, 2, 3, 4)]), TODAY)
        keys = {name: [i.get("key") for i in answer["merged"][name]["items"]] for name in ("owed_by_jim", "owed_to_jim", "own_work")}
        self.assertEqual(keys, {"owed_by_jim": ["JFM-2"], "owed_to_jim": ["JFM-4"], "own_work": ["JFM-1", "JFM-3"]})
        self.assertEqual((answer["overdue"]["count"], [i["key"] for i in answer["overdue"]["items"]]), (4, ["JFM-2", "JFM-4", "JFM-1"]))

    def test_overdue_also_reaches_signals(self):
        overdue = {"count": 1, "items": [{"kind": "task", "due": "2026-12-30"}]}
        self.assertEqual(JIM._with_overdue_signal({"status": "ok", "items": []}, overdue)["overdue"], overdue)

    def test_a_down_source_is_named_and_its_thread_waits(self):
        thread = lambda ident, ref: {"thread_id": ident, "due": "2026-12-20", "kind": "promise", "source_refs": [ref]}  # fmt: skip
        threads = source("Followup", owed_by_jim=[thread("a", "https://app.todoist.com/app/task/x-t1"), thread("b", "https://mail.example/b")], owed_to_jim=[])  # fmt: skip
        down = {"status": "unknown", "source": "Todoist (labels)"}
        late = JIM._commitment_answer(down, threads, None, TODAY)["late"]
        rows, named = JIM._briefing_input(late, {"Todoist": down, "Followup threads": threads, "Jira": None}, TODAY)
        self.assertEqual(([row["thread_id"] for row in rows if not row["waits"]], named), (["b"], ["Todoist (labels)"]))
        ticket = {"kind": "ticket", "item": {}}
        self.assertTrue(JIM._briefing_input([ticket], {"Followup threads": down}, TODAY)[0][0]["waits"])

    def test_a_failed_read_keeps_the_last_good_rows_as_stale(self):
        def down(_limit):
            raise OSError("not read")

        row = {"key": "JFM-1", "summary": "Fly the kite", "due": "2026-12-01"}
        state = {"jira": lambda _limit: [row], "jira_owed": lambda _limit: [row], "last_good": {}}
        JIM._projects(state, "first"), JIM._jira_owed(state, "first")
        state.update(jira=down, jira_owed=down)
        projects, owed = JIM._projects(state, "later"), JIM._jira_owed(state, "later")
        self.assertEqual([(p["status"], p["fetched_ct"]) for p in (projects, owed)], [("stale", "first")] * 2)
        self.assertEqual((projects["projects"][0]["key"], owed["own_work"]["count"]), ("JFM-1", 1))
        self.assertTrue(JIM._briefing_input([{"kind": "ticket", "item": {}}], {"Jira": owed}, TODAY)[1])
        self.assertEqual(JIM._projects({"jira": down}, "later")["status"], "unknown")  # nothing was ever read


if __name__ == "__main__":
    unittest.main()
