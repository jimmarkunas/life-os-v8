"""gateway/files/.../jira_ticket.py: one GET gives a ticket's type and creation date, and no word of the ticket. Made-up data."""

import importlib.util
import io
import json
import pathlib
import sys
import unittest
from unittest import mock

PATH = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/platform/jira/jira_ticket.py"
OPS_PATH = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/buzz/gateway_ops.py"


def load():
    names = ("lifeos", "lifeos.platform", "lifeos.platform.jira")
    spec = importlib.util.spec_from_file_location("made_up_ticket", PATH)
    ticket = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {name: mock.MagicMock() for name in names}):
        spec.loader.exec_module(ticket)
    return ticket


def load_ops():
    spec = importlib.util.spec_from_file_location("made_up_gateway_ops", OPS_PATH)
    ops = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ops)
    return ops


def text(words):
    return {"type": "text", "text": words}


def heading(words, level=2):
    return {"type": "heading", "attrs": {"level": level}, "content": [text(words)]}


def bullets(*lines):
    return {"type": "bulletList", "content": [{"type": "listItem", "content": [{"type": "paragraph", "content": [text(line)]}]} for line in lines]}


def boxes(*lines, state="TODO"):
    return {"type": "taskList", "content": [{"type": "taskItem", "attrs": {"localId": state, "state": state}, "content": [text(line)]} for line in lines]}


class TicketRecord(unittest.TestCase):
    def test_client_buzz_read_passes_done_when_through_the_gateway_registry_and_keeps_open_steps(self):
        ticket, ops = load(), load_ops()
        frozen = {
            "name": "jira_ticket", "kind": "read", "summary": "frozen ticket read",
            "parameters": {"ticket": {"type": "str", "required": False},
                           "proposed": {"type": "str", "required": False},
                           "workspace": {"type": "str", "required": False}},
        }
        overlay = json.loads(ops.ADDED.read_text())["operations"]
        seen = []

        def read(key, listed=False):
            seen.append((key, listed))
            return {"key": key, "status": "Agent Go", "open_steps": 3,
                    **({"done_when": {"count": 2, "sha256": "fixture-hash"}} if listed else {})}

        def handler(_relay, _community, arguments):
            return ticket.run("jira_ticket", arguments, {"read": read})

        registry = ops.bind_read({"jira_ticket": ("frozen ticket read", {}, handler)},
                                 {"operations": [frozen, *overlay]})
        parameters = registry["jira_ticket"][1]
        client_call = {"name": "buzz_read", "arguments": {
            "operation": "jira_ticket", "arguments": {"ticket": "LOS8-41", "done_when": "yes"}
        }}
        args = client_call["arguments"]["arguments"]
        self.assertFalse(set(args) - set(parameters), "the MCP read schema must accept client arguments")
        result = registry["jira_ticket"][2](None, None, args)
        self.assertEqual(seen, [("LOS8-41", True)])
        self.assertEqual((result["open_steps"], result["done_when"]["count"]), (3, 2))

    def test_only_a_caller_that_asks_gets_the_count_and_hash_of_the_lines_and_never_their_words(self):
        ticket, sent = load(), []

        def ask(*content, **more):
            fields = {"status": {"name": "Agent Go"}, "description": {"type": "doc", "content": list(content)}}

            def opener(request, timeout):
                sent.append(request.full_url.partition("?fields=")[2])
                return io.BytesIO(json.dumps({"key": "LOS8-50", "fields": fields}).encode())

            return ticket.run("jira_ticket", {"ticket": "LOS8-50", **more}, {"read": ticket.reader("https://jira.invalid", "a", "b", opener)})

        listed = (heading("Steps"), boxes("a step"), heading("Done when"), bullets("secret one", "two"), heading("Limits"), bullets("none"))
        self.assertNotIn("done_when", ask(*listed))
        got = ask(*listed, done_when="yes")
        self.assertEqual(sent, [ticket.FIELDS] * 2)
        self.assertEqual((got["done_when"]["count"], {*got["done_when"]}), (2, {"count", "sha256"}))
        self.assertNotIn("secret", str(got))
        with self.assertRaises(ticket.TicketError):
            ask(*listed, done_when="no")

    def test_bullets_and_checkboxes_under_done_when_count_and_steps_do_not(self):
        def read(*content):
            return load().done_when({"type": "doc", "content": list(content)})

        done = heading("Done when")
        one = read(done, boxes("a", "b"))
        self.assertEqual(one["count"], 2)
        self.assertEqual(one, read(done, boxes("a", "b", state="DONE")))  # a tick changes no line
        self.assertEqual(one, read(done, bullets("a", "b"), heading("Next"), bullets("c")))
        self.assertNotEqual(one["sha256"], read(done, boxes("a", "b, less"))["sha256"])
        self.assertEqual(read(done, bullets("a"), heading("More", 3), boxes("b"))["count"], 2)  # a lower heading is still under it
        nested = boxes("a", "b")
        nested["content"].insert(1, boxes("under a"))
        self.assertEqual(read(done, nested)["count"], 2)
        self.assertNotEqual(read(done, nested)["sha256"], one["sha256"])
        words = {"type": "paragraph", "content": [text("Done when: it works")]}
        for why, content in {"no_heading": (heading("Steps"), boxes("a"), words), "no_list": (done, words, heading("Steps"), boxes("a")),
                             "two_headings": (done, bullets("a"), done, bullets("b"))}.items():
            self.assertEqual(read(*content), {"count": 0, "sha256": None, "why": why})
        self.assertEqual(load().done_when(None)["why"], "no_heading")

    def test_type_and_creation_date_come_with_the_one_read_and_no_text(self):
        ticket, sent = load(), []

        def read(**fields):
            body = {"key": "LOS8-50", "fields": {"summary": "private words", "description": "more", "status": {"name": "Agent Go"}, **fields}}

            def opener(request, timeout):
                sent.append((request.get_method(), request.full_url.partition("?fields=")[2]))
                return io.BytesIO(json.dumps(body).encode())

            return ticket.run("jira_ticket", {"ticket": "LOS8-50"}, {"read": ticket.reader("https://jira.invalid", "a", "b", opener)})

        old = "2026-12-20T09:00:00.000-0600"
        got = read(issuetype={"name": "Bug"}, created=old)
        self.assertEqual((got["type"], got["created"]), ("Bug", old))
        self.assertEqual(sent, [("GET", "summary,status,issuelinks,parent,issuetype,created,description,subtasks")])
        self.assertNotIn("private words", str(got))
        self.assertEqual({*got}, {"key", "status", "blocks", "blocked_by", "parent", "type", "created", "open_steps", "provenance"})
        got = read(issuetype=None, created=7)
        self.assertEqual((got["type"], got["created"]), (None, None))  # unreadable is said, never guessed
        self.assertIsNone(got["open_steps"])  # Jira named no sub-tasks at all
        boxes = {"content": [{"type": "taskItem", "attrs": {"state": state}} for state in ("TODO", "DONE")] + [{"type": "text", "text": "[ ] by hand, [x] done"}]}
        subs = [{"fields": {"status": {"statusCategory": {"key": key}}}} for key in ("done", "new")]
        self.assertEqual([read(description=text, subtasks=rows)["open_steps"] for text, rows in ((boxes, subs), (boxes, []), (None, []))], [3, 2, 0])


if __name__ == "__main__":
    unittest.main()
