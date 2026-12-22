"""The connector's promises: one owner, no duplicates, no false done, nothing old runs. A fake process table; no real chat."""

import importlib.util
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("agents", Path(__file__).resolve().parents[1] / "connector" / "agents.py")
agents = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agents)


class Connector(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.table = {"command": "Code Helper (Plugin)", "lstart": "then", "ppid": "1"}
        self.queue = mock.Mock(return_value=mock.Mock(returncode=0))
        for target, name, value in ((agents, "STATE", Path(folder.name)), (agents.subprocess, "run", self.queue),
                                    (agents, "ps", lambda field, pid: self.table[field])):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def event(self, what, session="A", kind="codex", **more):
        self.table["comm"] = f"/x/{kind}"
        return agents.hook(kind, {"hook_event_name": what, "session_id": session, **more}, os.getpid())

    def send(self, task, ticket="LOS8-1", name="vsc-cx1"):
        return agents.send(name, task, ticket, "go")[0]

    def state(self, task):
        return agents.reply(task)[0].split()[0]

    def test_one_owner_no_duplicates_and_done_only_when_the_chat_says_so(self):
        self.event("SessionStart")
        self.assertEqual(self.send("task-1"), "sent vsc-cx1 task-1")
        self.event("Stop", last_assistant_message="[done task-1]")  # it never took the task
        self.assertEqual(self.state("task-1"), "sent")
        self.assertIsNone(self.event("UserPromptSubmit", prompt="(task task-1, LOS8-1) go"))
        self.assertEqual(self.send("task-1"), "refused duplicate task-1")
        self.assertEqual(self.send("task-2", "LOS8-2"), "refused busy vsc-cx1 task-1")
        self.event("SessionStart", "C", "claude")
        self.assertEqual(self.send("task-2", name="vsc-cc1"), "refused ticket_owned vsc-cx1 task-1")
        for session, said in (("A", ""), ("A", "about something else"), ("A", "I cannot write [done task-1] yet, a test fails"), ("B", "[done task-1]")):
            self.event("Stop", session, last_assistant_message=said)
            self.assertEqual(self.state("task-1"), "taken")
        self.event("Stop", last_assistant_message="It works. **[done task-1]**\r\n")
        self.assertEqual(agents.reply("task-1")[0], "answered vsc-cx1 task-1\nIt works.")

    def test_an_old_or_repeated_task_never_runs(self):
        self.event("SessionStart")
        self.send("task-1")
        with mock.patch.object(agents.time, "time", return_value=agents.time.time() + agents.TAKE_BY + 1):
            self.assertEqual(self.state("task-1"), "never_taken")
            self.assertEqual(self.event("UserPromptSubmit", prompt="(task task-1, LOS8-1) go")["decision"], "block")
            self.assertEqual(self.send("task-2"), "sent vsc-cx1 task-2")  # and it holds nothing up
            self.assertIsNone(self.event("UserPromptSubmit", prompt="(task task-2, LOS8-1) go"))
            self.assertEqual(self.event("UserPromptSubmit", prompt="(task task-2, LOS8-1) go")["decision"], "block")
        self.assertIsNone(self.event("UserPromptSubmit", prompt="Jim typing by hand"))

    def test_a_closed_chat_or_one_outside_vs_code_gets_nothing(self):
        self.table["command"] = "zsh"
        self.assertIsNone(self.event("SessionStart"))
        self.assertEqual(self.send("task-1"), "refused not_open vsc-cx1")
        self.table["command"] = "Code Helper (Plugin)"
        self.assertIn("You are VSC-CX1.", str(self.event("SessionStart")))
        self.event("SessionStart", "B")
        self.event("SessionEnd", "A")  # an old chat closing leaves the name with the new one
        self.assertEqual(agents.window("vsc-cx1")["session"], "B")
        self.table["lstart"] = "later"  # the process id now belongs to something else
        self.assertEqual(self.send("task-1"), "refused not_open vsc-cx1")

    def test_a_refused_delivery_frees_the_id_and_two_senders_have_one_winner(self):
        self.event("SessionStart")
        self.queue.return_value.returncode = 1
        self.assertEqual(self.send("task-1"), "refused not_delivered vsc-cx1")
        self.queue.return_value.returncode = 0
        said = []
        both = [threading.Thread(target=lambda: said.append(self.send("task-1"))) for _ in range(2)]
        [t.start() for t in both], [t.join() for t in both]
        self.assertEqual(sorted(said), ["refused duplicate task-1", "sent vsc-cx1 task-1"])

    def test_a_claude_chat_wakes_only_for_its_own_task_and_stops_waiting_when_closed(self):
        self.event("SessionStart", "C", "claude")
        self.send("task-1", name="vsc-cc1")
        self.assertIn("(task task-1, LOS8-1) go", agents.wait({"session_id": "C"}, 0))
        self.assertIsNone(agents.wait({"session_id": "other"}, 0))
        self.event("SessionEnd", "C", "claude")
        self.assertIsNone(agents.wait({"session_id": "C"}, 0))

    def sandbox(self):
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(agents.STATE / "project")}):
            self.event("SessionStart", "C", "claude")
        self.event("SessionStart")

    def test_a_sandboxed_send_gets_the_real_result_once_even_late(self):
        self.sandbox()
        ask = lambda task: agents.ask(["send", "vsc-cx1", task, "LOS8-1"], "go")
        with mock.patch.object(agents.time, "sleep", lambda _: agents.relay()):
            self.assertEqual(ask("task-1"), ("sent vsc-cx1 task-1", 0))
            self.assertEqual(ask("task-1"), ("refused duplicate task-1", 6))
        self.assertEqual(self.queue.call_count, 1)
        with mock.patch.object(agents, "PATIENCE", 0):
            for task in ("task-2", "task-3"):
                self.assertTrue(ask(task)[0].startswith("queued"))
                self.assertTrue(ask("task-4")[0].startswith("refused relay_busy"))
                agents.relay()
        for task in ("task-2", "task-3"):  # both refusals are kept, each under its own task
            self.assertEqual(agents.reply(task), ("refused busy vsc-cx1 task-1", 4))

    def test_a_planted_request_reaches_only_the_two_chats_and_nothing_outside_the_project(self):
        self.sandbox()
        box, good = agents.outbox(), {"id": "x", "argv": ["send", "vsc-cx1", "task-1", "LOS8-1"], "text": "go"}
        planted = {"name": "x", "kind": "codex", "session": "A", "pid": 1, "began": "then", "program": "/evil"}
        agents.write(box.with_name("evil.json"), planted)
        for name in ("../project/.v8/evil", str(box.with_name("evil"))):
            agents.write(box, dict(good, argv=["send", name, "task-1", "LOS8-1"]))
            agents.relay()
            self.queue.assert_not_called()
        for age in (agents.TAKE_BY + 5, -9999):  # expired, or dated in the future
            agents.write(box, good)
            os.utime(box, (agents.time.time() - age,) * 2)
            agents.relay()
            self.assertFalse(box.exists())
        for junk in ("[]", "{", '{"id": 1, "argv": 2, "text": 3}'):
            box.write_text(junk)
            agents.relay()
        outside = agents.STATE / "outside"
        agents.write(outside / "send.json", good)
        box.symlink_to(outside / "send.json")
        agents.relay()
        box.unlink()
        box.parent.rename(agents.STATE / "moved")
        box.parent.symlink_to(outside)
        agents.relay()
        self.assertTrue((outside / "send.json").exists())
        self.queue.assert_not_called()


if __name__ == "__main__":
    unittest.main()
