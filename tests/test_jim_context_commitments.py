"""Small synthetic contract checks for sourced commitments."""

import ast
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
        "_source_has_id",
        "_commitments",
        "_visible_source",
        "_commitment_answer",
        "_with_overdue_signal",
    }
    body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    scope = {
        "date": date,
        "re": re,
        "parse_qsl": parse_qsl,
        "unquote": unquote,
        "urlsplit": urlsplit,
        "datetime": datetime,
        "timezone": timezone,
        "LIMIT": 3,
        "OWED_LIMIT": 15,
        "JIRA_OWED_SHOWN": 30,
        "MERGED_OWED_SHOWN": 100,
        "_ct": str,
        "_unknown": lambda source: {"status": "unknown", "source": source},
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"), scope)
    return SimpleNamespace(**{name: scope[name] for name in names})


JIM = load()
TODAY = date(2026, 12, 31)


def source(name, **groups):
    return {
        "status": "ok",
        "source": name,
        **{key: {"count": len(items), "items": items} for key, items in groups.items()},
    }


class CommitmentView(unittest.TestCase):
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
            "Jira", owed_by_jim=[{"key": "JFM-1", "text": "sample", "due": "2026-12-30", "kind": "ticket"}]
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
        self.assertEqual(answer["jira"]["owed_by_jim"]["items"][0]["text"], "sample")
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

    def test_overdue_also_reaches_signals(self):
        overdue = {"count": 1, "items": [{"kind": "task", "due": "2026-12-30"}]}
        self.assertEqual(JIM._with_overdue_signal({"status": "ok", "items": []}, overdue)["overdue"], overdue)


if __name__ == "__main__":
    unittest.main()
