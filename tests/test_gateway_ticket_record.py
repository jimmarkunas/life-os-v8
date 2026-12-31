"""gateway/files/.../jira_ticket.py: one GET gives a ticket's type and creation date, and no word of the ticket. Made-up data."""

import importlib.util
import io
import json
import pathlib
import sys
import unittest
from unittest import mock

PATH = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/platform/jira/jira_ticket.py"


class TicketRecord(unittest.TestCase):
    def test_type_and_creation_date_come_with_the_one_read_and_no_text(self):
        names = ("lifeos", "lifeos.platform", "lifeos.platform.jira")
        spec = importlib.util.spec_from_file_location("made_up_ticket", PATH)
        ticket = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {name: mock.MagicMock() for name in names}):
            spec.loader.exec_module(ticket)
        sent = []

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
