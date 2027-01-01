"""gateway/files/.../todoist_governed.py: a project that does not exist is an error, never an empty list. Made-up data."""

import importlib.util
import io
import json
import pathlib
import unittest
from urllib.parse import parse_qs, urlsplit

PATH = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/platform/todoist_governed.py"


class Projects(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("made_up_todoist", PATH)
        self.todoist = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.todoist)
        self.asked = []

    def tasks(self, **args):
        def opener(request, timeout):
            url = urlsplit(request.full_url)
            self.asked.append(url.path.rpartition("/")[2])
            wanted = parse_qs(url.query).get("project_id", ["full"])[0]
            rows = [{"id": "full"}, {"id": "empty"}] if self.asked[-1] == "projects" else [{"id": "t"}] if wanted == "full" else []
            return io.BytesIO(json.dumps({"results": rows, "next_cursor": None}).encode())

        return self.todoist.run("todoist_tasks", args, {"read_token": "made-up", "opener": opener})

    def test_a_project_that_does_not_exist_is_a_named_error(self):
        with self.assertRaises(self.todoist.GovernedError) as refused:
            self.tasks(project_id="gone")
        self.assertEqual(refused.exception.reason, "project_not_found")

    def test_an_empty_project_is_fine_and_only_an_empty_answer_costs_a_second_call(self):
        self.assertEqual(self.tasks(project_id="empty"), {"tasks": [], "truncated": False})
        self.assertEqual(self.asked, ["tasks", "projects"])
        self.asked.clear()
        self.assertEqual(len(self.tasks(project_id="full")["tasks"]) + len(self.tasks()["tasks"]), 2)
        self.assertEqual(self.asked, ["tasks", "tasks"])

    def test_an_enabled_guard_that_failed_to_start_refuses_writes(self):
        with unittest.mock.patch.object(self.todoist, "_run") as run:
            with self.assertRaises(self.todoist.GovernedError) as refused:
                self.todoist.run("todoist_task_complete", {"task_id": "task-1"}, {"guard_error": "inbox_not_configured"})
        self.assertEqual(refused.exception.reason, "guard_unavailable")
        run.assert_not_called()

    def test_guard_enabled_during_todoist_wiring_is_fail_closed_until_attached(self):
        state = self.todoist.wire({"TODOIST_GUARD": "on"}, {})
        self.assertIsNone(state["guard"])
        self.assertEqual(state["guard_error"], "guard_not_wired")


    def test_a_chat_login_is_checked_as_its_client_and_no_other_name_changes(self):
        seen = []

        class Guard:
            def tick(self):
                pass

            def before(self, client, op, args):
                seen.append(client)
                raise ValueError("stop before any write")

        for name in ("claude", "chatgpt", "mac-claude-code", "muse"):
            with self.assertRaises(ValueError):
                self.todoist.run("todoist_task_complete", {"task_id": "t", "_client": name}, {"guard": Guard()})
        self.assertEqual(seen, ["claude-chat", "chatgpt-chat", "mac-claude-code", "muse"])


if __name__ == "__main__":
    unittest.main()
