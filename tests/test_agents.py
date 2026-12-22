"""The connector's promises: one owner, no duplicates, no false done. A fake inbox and process table; no real chat."""

import importlib.util
import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("agents", Path(__file__).resolve().parents[1] / "connector" / "agents.py")
agents = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agents)
VS_CODE = {"comm": "/x/claude", "command": "Code Helper (Plugin)", "lstart": "then", "ppid": "1"}


class Connector(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(folder.cleanup)
        self.home, self.got = Path(folder.name), []
        self.inbox = socket.socket(socket.AF_UNIX)
        self.inbox.bind(str(self.home / "in"))
        self.inbox.listen(5)
        self.addCleanup(self.inbox.close)
        self.table = dict(VS_CODE)
        for name, value in (("STATE", self.home / "v8"), ("ps", lambda field, pid: self.table[field])):
            patch = mock.patch.object(agents, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        (self.home / "transcript").write_text("(task task-1, LOS8-1) go")

    def event(self, what, session="A", **more):
        event = {"hook_event_name": what, "session_id": session, "transcript_path": str(self.home / "transcript"), **more}
        agents.hook("claude", event, {"CLAUDE_CODE_MESSAGING_SOCKET": str(self.home / "in")}, os.getpid())

    def send(self, task, ticket="LOS8-1"):
        return agents.send("vsc-cc1", task, ticket, "go")[0]

    def test_a_task_runs_once_has_one_owner_and_is_done_only_when_its_chat_answers(self):
        self.event("SessionStart")
        self.assertEqual(self.send("task-1"), "sent vsc-cc1 task-1")
        self.assertIn("(task task-1, LOS8-1) go", self.inbox.accept()[0].recv(4096).decode())
        self.assertEqual(self.send("task-1"), "refused duplicate task-1")
        self.assertEqual(self.send("task-2", "LOS8-2"), "refused busy vsc-cc1 task-1")
        self.event("SessionStart", "B")  # a newer chat takes the name
        self.assertEqual(self.send("task-2"), "refused ticket_owned vsc-cc1 task-1")
        self.event("Stop", "B", last_assistant_message="not mine")
        self.assertEqual(agents.reply("task-1")[0], "working vsc-cc1 task-1")
        self.event("Stop", "A", last_assistant_message="done")
        self.assertEqual(agents.reply("task-1")[0], "answered vsc-cc1 task-1\ndone")
        self.event("SessionEnd", "A")
        self.assertEqual(agents.window("vsc-cc1")["session"], "B")  # an old chat closing leaves the name alone

    def test_a_closed_chat_or_one_outside_vs_code_gets_nothing(self):
        self.table["command"] = "zsh"
        self.event("SessionStart")
        self.assertEqual(self.send("task-1"), "refused not_open vsc-cc1")
        self.table.update(VS_CODE)
        self.event("SessionStart")
        self.table["lstart"] = "later"  # the process id now belongs to something else
        self.assertEqual(self.send("task-1"), "refused not_open vsc-cc1")

    def test_a_failed_delivery_frees_the_id_and_two_senders_at_once_have_one_winner(self):
        self.event("SessionStart")
        with mock.patch.object(agents, "deliver", side_effect=OSError):
            self.assertEqual(self.send("task-1"), "refused not_delivered vsc-cc1")
        said = []
        both = [threading.Thread(target=lambda: said.append(self.send("task-1"))) for _ in range(2)]
        [t.start() for t in both], [t.join() for t in both]
        self.assertEqual(sorted(said), ["refused duplicate task-1", "sent vsc-cc1 task-1"])


if __name__ == "__main__":
    unittest.main()
