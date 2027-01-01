import http.client
import importlib.util
import json
import re
import sys
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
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

    def test_searches_at_once_share_a_listing_that_begins_after_them_and_a_revoked_memory_stays_away(self):
        fact = lambda n: {"id": f"m{n}", "content": json.dumps({"lifeos_memory": 1, "kind": "fact", "text": f"kite {n}"})}
        held, client, began, one = [fact(n) for n in range(4)], self.mh.Honcho("http://made.up", "none"), [], threading.Lock()

        def listing(_workspace, *_peer):
            self.assertTrue(one.acquire(blocking=False))
            rows = list(held)
            began.append(time.monotonic())
            time.sleep(0.2)
            one.release()
            return rows

        def search(_n):
            came = time.monotonic()
            found = {m["id"] for m in self.mh.live_texts(client)}
            self.assertTrue(any(b >= came for b in began))
            return found

        client.query, client.listing = lambda *_args: [fact(n) for n in range(4)], listing  # its answer may be old
        client.get = mock.Mock(side_effect=AssertionError)
        with ThreadPoolExecutor(10) as pool:
            started = time.monotonic()
            found = list(pool.map(search, range(10)))
            self.assertLess(time.monotonic() - started, 0.9)  # one after another: 2 seconds
            self.assertEqual(found, [{"m0", "m1", "m2", "m3"}] * 10)
            self.assertLessEqual(len(began), 3)
            running = len(began)
            early = pool.submit(search, 0)
            while len(began) == running:
                time.sleep(0.001)
            held.append({"id": "t", "content": json.dumps({"lifeos_memory": 1, "kind": "tombstone", "of": "m0"})})
            self.assertEqual(search(1), {"m1", "m2", "m3"})  # the listing that runs began before the revoke: not joined
            early.result()
        client.listing = mock.Mock(side_effect=self.mh.MemoryError_("memory_unavailable"))
        for _ in range(2):  # nothing is kept, a failure neither
            with self.assertRaises(self.mh.MemoryError_):
                self.mh.live_texts(client)
        self.assertEqual(client.listing.call_count, 2)

    def test_the_brain_gets_every_current_memory_and_not_those_that_share_the_questions_words(self):
        rows = [{"id": f"m{n}", "content": json.dumps({"lifeos_memory": 1, "kind": "fact", "text": f"made-up kite {n}", "ct": "c"})}
                for n in range(25)]
        rows.append({"id": "t", "content": json.dumps({"lifeos_memory": 1, "kind": "tombstone", "of": "m3"})})
        client = self.mh.Honcho("http://made.up", "none")
        client.listing, client.query = lambda *_a: rows, mock.Mock(side_effect=AssertionError)
        self.assertEqual({m["id"] for m in self.mh.live_texts(client)}, {f"m{n}" for n in range(25)} - {"m3"})

    def ten_lists(self, opener):
        """-> (what each of ten calls at once got, seconds in all) from a store that answers through `opener`."""
        client = self.mh.Honcho("http://made.up", "none", opener)

        def one(_n):
            try:
                return [row["id"] for row in client.shared_listing("personal")]
            except self.mh.MemoryError_ as error:
                return error.reason

        started = time.monotonic()
        with ThreadPoolExecutor(10) as pool:
            return list(pool.map(one, range(10))), time.monotonic() - started

    def test_nobody_waits_longer_than_his_own_limit_for_a_list_that_hangs(self):
        hang, asked = threading.Event(), []
        self.addCleanup(hang.set)

        def opener(_request, timeout):
            asked.append(timeout)
            hang.wait(5)
            raise OSError

        with mock.patch.object(self.mh, "LIST_WAIT", 0.3):
            got, seconds = self.ten_lists(opener)
        self.assertEqual((got, len(asked)), (["memory_unavailable"] * 10, 1))
        self.assertLess(seconds, 1)

    def test_the_briefing_and_a_search_share_one_list_and_neither_waits_for_one_that_hangs(self):
        hang, asked = threading.Event(), []
        self.addCleanup(hang.set)
        env = {"HONCHO_URL": "http://made.up", "HONCHO_MEMORY_TOKEN": "none"}
        brain, briefing = self.mh.client_from_env(env), self.mh.client_from_env(env)  # as brain_host and jim_context make theirs

        def opener(_request, timeout):
            asked.append(timeout)
            hang.wait(5)
            raise OSError

        def codes():
            with self.assertRaises(self.mh.MemoryError_):
                self.mh.live_codes(briefing, re.compile("(x)"))

        def search():
            with self.assertRaises(self.mh.MemoryError_):
                brain.shared_listing("personal")

        brain.opener = briefing.opener = opener
        started = time.monotonic()
        with mock.patch.object(self.mh, "LIST_WAIT", 0.3), ThreadPoolExecutor(2) as pool:
            for one in (pool.submit(codes), pool.submit(search)):
                one.result()
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(len(asked), 1)

    def test_a_list_of_several_pages_is_shared_whole_and_so_is_a_reply_that_was_cut_off(self):
        for cut in (False, True):
            asked = []

            def opener(request, timeout):
                page = int(request.full_url.split("page=")[1].split("&")[0])
                asked.append(page)
                time.sleep(0.05)
                reply = mock.MagicMock()
                reply.__enter__.return_value.read.return_value = json.dumps({"items": [{"id": f"p{page}"}], "pages": 3}).encode()
                if cut and page == 2:
                    reply.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b"{")
                return reply

            got, _ = self.ten_lists(opener)
            self.assertEqual(got, ["memory_unavailable" if cut else ["p1", "p2", "p3"]] * 10)
            pages = [1, 2] if cut else [1, 2, 3]
            self.assertIn(asked, [pages * reads for reads in (1, 2, 3)])  # one after another, and not one for each call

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
