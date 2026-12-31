import importlib.util
import json
import sys
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock


def memory_module():
    platform = types.ModuleType("lifeos.platform")
    platform.__path__ = []
    memory_filter = types.ModuleType("lifeos.platform.memory_filter")
    memory_filter.patterns = lambda _source: None
    memory_filter.check = lambda _text, _look: None
    memory_filter.second_look = lambda _text: None
    memory_filter.FilterUnavailable = type("FilterUnavailable", (Exception,), {})
    platform.memory_filter = memory_filter
    clock = types.ModuleType("lifeos.platform.clock")
    clock.CT = timezone.utc
    lifeos = types.ModuleType("lifeos")
    lifeos.__path__ = []
    path = Path(__file__).parents[1] / "gateway/files/lifeos/platform/memory_honcho.py"
    spec = importlib.util.spec_from_file_location("d01_07_memory_honcho", path)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {
        "lifeos": lifeos,
        "lifeos.platform": platform,
        "lifeos.platform.memory_filter": memory_filter,
        "lifeos.platform.clock": clock,
    }):
        spec.loader.exec_module(module)
    return module


class FakeHoncho:
    def __init__(self):
        self.writes = []

    def ensure_peer(self, *_args):
        self.writes.append("ensure")

    def create(self, *_args):
        self.writes.append("create")
        return "fixture-id"

    def get(self, _workspace, _cid):
        return {"content": json.dumps({"lifeos_memory": 1, "kind": "fact", "text": "existing fact"})}

    def listing(self, *_args):
        return []

    def delete(self, *_args):
        self.writes.append("delete")


class MemoryOwner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mh = memory_module()

    def run_store(self, text, source):
        client = FakeHoncho()
        result = self.mh.run("memory_store", {
            "workspace": "Personal", "text": text, "source": source, "_client": "fixture"
        }, {"client": client, "now": lambda: datetime(2026, 12, 31, tzinfo=timezone.utc)})
        return client, result

    def run_correct(self, text, source):
        client = FakeHoncho()
        with self.assertRaises(self.mh.MemoryError_) as refused:
            self.mh.run("memory_correct", {
                "workspace": "Personal", "id": "fixture-id", "text": text, "source": source, "_client": "fixture"
            }, {"client": client, "now": lambda: datetime(2026, 12, 31, tzinfo=timezone.utc)})
        return client, refused.exception

    def correct_allowed(self, text, source):
        client = FakeHoncho()
        result = self.mh.run("memory_correct", {
            "workspace": "Personal", "id": "fixture-id", "text": text, "source": source, "_client": "fixture"
        }, {"client": client, "now": lambda: datetime(2026, 12, 31, tzinfo=timezone.utc)})
        return client, result

    def test_wrong_source_prefixes_refuse_store_and_correct_without_writes(self):
        for source, owner, tool in (
            ("jira:project LOS8", "Jira", "Jira"),
            ("todoist:personal", "Todoist", "Todoist"),
            ("calendar:primary", "Google Calendar", "Google Calendar"),
        ):
            for operation in ("store", "correct"):
                with self.subTest(source=source, operation=operation):
                    if operation == "store":
                        client = FakeHoncho()
                        with self.assertRaises(self.mh.MemoryError_) as refused:
                            self.mh.run("memory_store", {
                                "workspace": "Personal", "text": "A plain item", "source": source,
                                "_client": "fixture"
                            }, {"client": client})
                        error = refused.exception
                    else:
                        client, error = self.run_correct("A plain item", source)
                    if "owner" in error.detail:
                        self.assertEqual((error.detail["owner"], error.detail["tool"]), (owner, tool))
                    else:  # the existing Jira/LIFE refusal keeps its exact hint
                        self.assertIn(owner, error.detail["hint"])
                        self.assertIn(tool, error.detail["hint"])
                    self.assertEqual(client.writes, [])

    def test_ticket_state_facts_refuse_with_jira_owner(self):
        for text in (
            "LOS8-33 is blocked.",
            "The due date for JFM-17 is 2027-01-03.",
            "MEJ-4 has status: In Progress.",
            "The assignee for LOS8-33 is unassigned.",
            "Priority for MEJ-4 is high.",
        ):
            for operation in ("store", "correct"):
                with self.subTest(text=text, operation=operation):
                    if operation == "store":
                        client = FakeHoncho()
                        with self.assertRaises(self.mh.MemoryError_) as refused:
                            self.mh.run("memory_store", {
                                "workspace": "Personal", "text": text, "source": "chat", "_client": "fixture"
                            }, {"client": client})
                        error = refused.exception
                    else:
                        client, error = self.run_correct(text, "chat")
                    self.assertEqual((error.detail["owner"], error.detail["tool"]), ("Jira", "Jira"))
                    self.assertEqual(client.writes, [])

    def test_three_ticket_mentions_in_decisions_are_accepted(self):
        decisions = (
            "I prefer to leave LOS8-24 for the second review pass.",
            "Keep LOS8-33 open for review tomorrow.",
            "My rule is to check JFM-17 before assigning the next task.",
        )
        for text in decisions:
            with self.subTest(text=text):
                client, stored = self.run_store(text, "chat")
                self.assertEqual(stored["text"], text)
                self.assertEqual(client.writes, ["ensure", "create"])
                client, corrected = self.correct_allowed(text, "chat")
                self.assertEqual(corrected["text"], text)
                self.assertIn("create", client.writes)

    def test_notion_source_remains_allowed(self):
        client, stored = self.run_store("A made-up rule", "notion:fixture-page")
        self.assertEqual(stored["source"], "notion:fixture-page")
        self.assertEqual(client.writes, ["ensure", "create"])

    def test_existing_life_key_refusal_keeps_its_current_hint(self):
        for operation in ("store", "correct"):
            with self.subTest(operation=operation):
                if operation == "store":
                    client = FakeHoncho()
                    with self.assertRaises(self.mh.MemoryError_) as refused:
                        self.mh.run("memory_store", {
                            "workspace": "Personal", "text": "LIFE-123 is open", "source": "chat", "_client": "fixture"
                        }, {"client": client})
                    error = refused.exception
                else:
                    client, error = self.run_correct("LIFE-123 is open", "chat")
                self.assertEqual(error.detail["hint"],
                                 "Memory never holds a pointer to a Jira ticket: Jira is the canonical record. Say the fact without the ticket key, or leave it in Jira.")
                self.assertEqual(client.writes, [])


if __name__ == "__main__":
    unittest.main()
