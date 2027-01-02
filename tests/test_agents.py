"""The connector's promises: one owner, no duplicates, no false done, nothing old runs. A fake process table; no real chat."""

import json
import os
import re
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import connector_parts  # noqa: E402

agents = connector_parts.Connector()


class Connector(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.table = {"command": "Code Helper (Plugin)", "lstart": "then", "ppid": "1"}
        self.queue = mock.Mock(return_value=mock.Mock(returncode=0))
        env = mock.patch.dict(os.environ)  # the tests may themselves run inside a chat
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ORCA_AGENT_SESSION_ID", None)
        os.environ.pop("CLAUDE_CODE_ENTRYPOINT", None)
        for target, name, value in ((agents, "STATE", Path(folder.name)), (agents, "ORCA_FOLDERS", Path(folder.name) / "orca"), (agents, "APP_FILES", Path(folder.name) / "app"), (agents, "TWICE", 0), (agents.subprocess, "run", self.queue), (agents.subprocess, "Popen", mock.Mock()),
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

    def test_a_refused_call_is_kept_in_fixed_words_told_once_and_never_pushed_on(self):  # APP-CC2's release install, Jan 2
        self.event("SessionStart", "C", "claude")
        self.send("task-1", name="vsc-cc1")
        agents.take("task-1", "C")
        refused = {"tool_name": "Bash", "tool_input": {"command": "install --token s3cret"}, "reason": "[Undermining Oversight] run install --token s3cret",
                   "tool_use_id": "toolu_1"}
        for _ in range(2):
            self.assertIsNone(self.event("PermissionDenied", "C", "claude", **refused))
        said = agents.reply("task-1")[0]
        self.assertTrue(said.startswith("blocked vsc-cc1 task-1\nBLOCKED: auto mode refused a shell command [Undermining Oversight]."), said)
        self.assertNotIn("s3cret", said + "".join(path.read_text() for path in agents.STATE.rglob("*.json") if path.parent.name == "blocked"))
        with mock.patch.object(agents.outside, "edge", return_value=({}, "")) as edge:
            for _ in range(2):
                agents.post("room", "reader")
        self.assertEqual(edge.call_count, 1)
        self.assertNotIn("s3cret", edge.call_args[1]["text"])
        self.assertIsNone(self.event("Stop", "C", "claude", last_assistant_message="the install was refused"))  # no "continue"

    def test_a_stop_sends_a_task_on_twice_in_its_life_and_then_reports_it(self):
        self.event("SessionStart")
        self.send("task-1")
        agents.take("task-1", "A")
        unfinished = lambda: bool(self.event("Stop", last_assistant_message="not yet"))
        records = lambda: [agents.store.read(path) for path in (agents.STATE / "blocked").glob("*.json")]
        self.assertEqual((unfinished(), records()), (True, []))
        self.assertEqual((unfinished(), [(one["posted"], one["over"]) for one in records()]), (False, [(False, False)]))
        with mock.patch.object(agents, "TWICE", 60):  # the task is handed out again, twice: one more "continue", then none
            self.event("UserPromptSubmit", prompt="go on")
            self.assertTrue(records()[0]["over"])  # a new prompt takes back what was not told yet
            for expected in (True, False):
                self.assertTrue(agents.take("task-1", "A"))
                self.assertEqual(unfinished(), expected)
                self.event("UserPromptSubmit", prompt="go on")

    def test_one_owner_no_duplicates_and_done_only_when_the_chat_says_so(self):
        self.event("SessionStart")
        self.assertEqual(self.send("task-1"), "sent vsc-cx1 task-1")
        self.event("Stop", last_assistant_message="[done task-1]")  # it never took the task
        self.assertEqual(self.state("task-1"), "sent")
        self.assertIsNone(self.event("UserPromptSubmit", prompt="(task task-1, LOS8-1) go"))
        with mock.patch.object(agents, "TWICE", 3):  # the user's hook and a repository's own copy run for one prompt
            self.assertIsNone(self.event("UserPromptSubmit", prompt="(task task-1, LOS8-1) go"))
        self.assertEqual(self.send("task-1"), "refused duplicate task-1")
        self.assertEqual(self.send("task-2", "LOS8-2"), "refused busy vsc-cx1 task-1")
        self.event("SessionStart", "C", "claude")
        self.assertEqual(self.send("task-2", name="vsc-cc1"), "sent vsc-cc1 task-2")  # a second chat may work on the same ticket
        agents.task_path("task-2").unlink()
        self.event("Stop", "B", last_assistant_message="[done task-1]")
        self.assertEqual(self.state("task-1"), "taken")
        for said in ("", "about something else", "I cannot write [done task-1] yet, a test fails",
                     "> [done task-1]", "```\n[done task-1]\n```", "`[done task-1]`"):
            self.event("Stop", last_assistant_message=said)
            self.assertEqual(agents.read(agents.task_path("task-1"))["state"], "taken")
        now = agents.time.time()
        with mock.patch.object(agents.time, "time", return_value=now + agents.IDLE), \
             mock.patch.object(agents, "turning", return_value=False), \
             mock.patch.object(agents, "background_running", return_value=False), \
             mock.patch.object(agents, "used_at", return_value=0):
            self.assertEqual(self.state("task-1"), "stopped")
        self.assertEqual(self.send("task-3", name="vsc-cc1"), "sent vsc-cc1 task-3")  # a stopped task holds nothing up
        self.event("Stop", last_assistant_message="It works.\r\n**[done task-1]**\r\n\r\nSources: test fixture")
        self.assertIsNone(self.event("UserPromptSubmit", prompt=f"(task {self.send('task-4', 'LOS8-4').split()[-1]}, LOS8-4) go"))
        self.event("Stop", last_assistant_message="[done task-1]")  # the mark of another task
        now = agents.time.time()
        with mock.patch.object(agents.time, "time", return_value=now + agents.IDLE), \
             mock.patch.object(agents, "turning", return_value=False), \
             mock.patch.object(agents, "background_running", return_value=False), \
             mock.patch.object(agents, "used_at", return_value=0):
            self.assertEqual(self.state("task-4"), "stopped")
        expired = {"task": "task-0", "ticket": "LOS8-9", "name": "vsc-cx1", "session": "old-session", "state": "taken", "sent": 1, "taken": 1}
        agents.write(agents.task_path("task-0"), expired)
        self.send("task-5", "LOS8-5")
        agents.take("task-5", "A")
        self.event("Stop", last_assistant_message="Clean.\n[done task-5]")
        self.assertEqual(agents.reply("task-5")[0], "answered vsc-cx1 task-5\nClean.")
        self.assertEqual(self.state("task-0"), "stopped")
        self.assertEqual(agents.reply("task-1")[0], "answered vsc-cx1 task-1\nIt works.")

    def test_one_final_message_closes_each_task_marked_and_ignores_footer(self):
        self.event("SessionStart")
        self.send("task-1", "LOS8-1")
        agents.take("task-1", "A")
        agents.write(agents.task_path("task-2"), {"task": "task-2", "ticket": "LOS8-2", "name": "vsc-cx1",
                                                     "session": "A", "state": "taken", "sent": agents.time.time(),
                                                     "taken": agents.time.time()})
        self.event("Stop", last_assistant_message=("Result A.\n[done task-1]\nResult B.\n[done task-2]\n\n"
                                                     "Sources: local fixture"))
        self.assertEqual(agents.reply("task-1")[0], "answered vsc-cx1 task-1\nResult A.")
        self.assertEqual(agents.reply("task-2")[0], "answered vsc-cx1 task-2\nResult B.")

    def test_a_mark_behind_the_last_sentence_ends_the_task_and_says_so(self):
        self.event("SessionStart")
        self.send("task-1")
        agents.take("task-1", "A")
        for said in ("I will end with [done task-1]", "> It works. [done task-1]", "It works. `So. [done task-1]", "It works. [done task-1]\nNow the tests."):
            self.event("Stop", last_assistant_message=said)
            self.assertEqual(agents.read(agents.task_path("task-1"))["state"], "taken", said)
        self.event("Stop", last_assistant_message="PASS.\nInstalled `v8_agents.py`; see comment 20288. [done task-1]")  # VSC-CX1, Dec 31
        said = agents.reply("task-1")[0]
        self.assertTrue(said.startswith("answered vsc-cx1 task-1\nPASS.\nInstalled `v8_agents.py`; see comment 20288.\n"), said)
        self.assertIn("not on a line of its own", said)

    def test_an_old_or_repeated_task_never_runs(self):
        self.event("SessionStart")
        self.send("task-1")
        with mock.patch.object(agents.time, "time", return_value=agents.time.time() + agents.TAKE_BY + 1):
            self.assertEqual(self.state("task-1"), "never_taken")
            self.assertIn("reply_state=replied\nat=-\nnever_taken vsc-cx1 task-1", agents.gateway("reply vsc-cx1 task-1", "")[0])
            self.assertEqual(self.event("UserPromptSubmit", prompt="(task task-1, LOS8-1) go")["decision"], "block")
            self.assertEqual(self.send("task-2"), "sent vsc-cx1 task-2")  # and it holds nothing up
            self.assertIsNone(self.event("UserPromptSubmit", prompt="(task task-2, LOS8-1) go"))
            self.assertEqual(self.event("UserPromptSubmit", prompt="(task task-2, LOS8-1) go")["decision"], "block")
        self.assertIsNone(self.event("UserPromptSubmit", prompt="Jim typing by hand"))

    def test_an_unmarked_turn_is_returned_and_asked_once_then_a_real_answer_replaces_it(self):
        self.event("SessionStart")
        self.send("task-1")
        self.event("UserPromptSubmit", prompt="(task task-1, LOS8-1) go")
        first = self.event("Stop", last_assistant_message="partial result")
        self.assertEqual(first["decision"], "block")
        self.assertIn("Continue", first["reason"])
        partial, _ = agents.reply("task-1")
        self.assertEqual(partial.split()[0], "working")
        self.assertIn("Turn ended without the closing mark", partial)
        self.assertEqual(agents.window("vsc-cx1")["turn"], True)
        self.assertIn("\nreply_state=working", agents.gateway("reply vsc-cx1 task-1", "")[0])
        self.assertIn("Turn ended without the closing mark at=", partial)
        self.assertIn("last words:\npartial result", partial)
        self.assertIsNone(self.event("Stop", last_assistant_message="more partial result"))
        self.assertEqual(agents.reply("task-1")[0].split("\n", 1)[1].splitlines()[-1], "more partial result")
        self.event("UserPromptSubmit", prompt="continue")
        self.assertIsNone(self.event("Stop", last_assistant_message="still working"))
        self.assertEqual(agents.reply("task-1")[0].split()[0], "ended")
        self.event("UserPromptSubmit", prompt="finish")
        self.assertIsNone(self.event("Stop", last_assistant_message="complete\n[done task-1]"))
        self.assertEqual(agents.reply("task-1")[0], "answered vsc-cx1 task-1\ncomplete")

    def long_task(self):
        """A Codex chat at work on a task, with its transcript. -> a function: the state `at` seconds later, last written `quiet` before that."""
        log = agents.STATE / "transcript.jsonl"
        log.parent.mkdir(exist_ok=True)
        log.write_text("work")
        self.event("SessionStart", transcript_path=str(log))
        self.send("task-1")
        self.event("UserPromptSubmit", prompt="(task task-1, LOS8-1) go", transcript_path=str(log))
        start = agents.time.time()

        def later(at, quiet=0):
            os.utime(log, (start + at - quiet, start + at - quiet))
            with mock.patch.object(agents.time, "time", return_value=start + at), \
                 mock.patch.object(agents, "background_running", return_value=False):
                return agents.reply("task-1")[0]
        return later

    def test_a_turn_stopped_by_hand_lets_go_after_a_quiet_hour_and_an_active_one_does_not(self):
        later = self.long_task()
        self.assertEqual(later(agents.DONE_BY + 1).split()[0], "taken")  # hours long and still writing
        self.assertEqual(later(agents.DONE_BY + agents.ACTIVE + 1, quiet=agents.ACTIVE + 1).split()[0], "stopped")  # no Stop event came
        self.assertEqual(self.send("task-2"), "sent vsc-cx1 task-2")

    def test_a_taken_task_ends_after_a_day_even_while_the_chat_is_active(self):
        later = self.long_task()
        self.assertEqual(later(agents.TAKEN_MAX - 60).split()[0], "taken")
        said = later(agents.TAKEN_MAX + 1)
        self.assertEqual(said.split()[0], "stopped")
        self.assertIn("stopped after 2 days", said)
        self.assertEqual(self.send("task-2"), "sent vsc-cx1 task-2")

    def test_a_prompt_from_the_user_does_not_get_a_continue_question(self):
        self.event("SessionStart")
        self.send("task-1")
        self.event("UserPromptSubmit", prompt="(task task-1, LOS8-1) do the task")
        self.event("UserPromptSubmit", prompt="Jim's own follow-up")
        self.assertIsNone(self.event("Stop", last_assistant_message="progress from the user's prompt"))

    def test_background_check_ignores_persistent_helpers_but_keeps_command_shells_busy(self):
        helpers = ("100 1 /Applications/CodeHelper\n"
                   "101 100 /usr/local/bin/node /pkg/@modelcontextprotocol/server.js\n"
                   "102 100 /usr/local/bin/npm run mcp-server\n"
                   "103 100 /bin/zsh -l\n")
        with mock.patch.object(agents.subprocess, "run", return_value=mock.Mock(stdout=helpers)):
            self.assertFalse(agents.background_running({"pid": 100}))
        wrapped_helpers = ("100 1 /Applications/CodeHelper\n"
                           "101 100 /bin/zsh -c helper-wrapper\n"
                           "102 101 /usr/local/bin/node /pkg/@modelcontextprotocol/server.js\n")
        with mock.patch.object(agents.subprocess, "run", return_value=mock.Mock(stdout=wrapped_helpers)):
            self.assertFalse(agents.background_running({"pid": 100}))
        connector_helper = "100 1 /Applications/CodeHelper\n101 100 /usr/bin/python3 /pkg/lifeos_concord_stdio.py\n"
        with mock.patch.object(agents.subprocess, "run", return_value=mock.Mock(stdout=connector_helper)):
            self.assertFalse(agents.background_running({"pid": 100}))
        lookalike = "100 1 /Applications/CodeHelper\n101 100 /usr/bin/python3 /pkg/lifeos_concord_stdio.py.backup\n"
        with mock.patch.object(agents.subprocess, "run", return_value=mock.Mock(stdout=lookalike)):
            self.assertTrue(agents.background_running({"pid": 100}))
        active = "100 1 /Applications/CodeHelper\n101 100 /bin/zsh -c pytest\n102 101 /usr/bin/pytest\n"
        with mock.patch.object(agents.subprocess, "run", return_value=mock.Mock(stdout=active)):
            self.assertTrue(agents.background_running({"pid": 100}))

    def test_an_unmarked_turn_does_not_prompt_during_a_background_command_or_in_jims_app_chat(self):
        self.event("SessionStart")
        self.send("task-1")
        self.event("UserPromptSubmit", prompt="(task task-1, LOS8-1) go")
        with mock.patch.object(agents, "background_running", return_value=True):
            self.assertIsNone(self.event("Stop", last_assistant_message="command started"))
        self.assertEqual(agents.reply("task-1")[0].split()[0], "ended")
        self.app_chats()
        self.assertEqual(self.send("task-2", "LOS8-2", "app-cc1"), "sent app-cc1 task-2")
        agents.take("task-2", "one")
        self.event("UserPromptSubmit", "one", "claude", prompt="continue")
        self.assertIsNone(self.event("Stop", "one", "claude", last_assistant_message="partial"))
        self.assertEqual(agents.reply("task-2")[0].split()[0], "ended")

    def test_an_idle_taken_task_is_stopped_with_time_and_releases_its_ticket(self):
        self.event("SessionStart")
        self.send("task-1")
        self.event("UserPromptSubmit", prompt="(task task-1, LOS8-1) go")
        agents.take("task-1", "A")
        now = agents.time.time()
        with mock.patch.object(agents.time, "time", return_value=now + agents.IDLE), \
             mock.patch.object(agents, "turning", return_value=False), \
             mock.patch.object(agents, "background_running", return_value=False), \
             mock.patch.object(agents, "used_at", return_value=0):
            status = agents.reply("task-1")[0]
            self.assertTrue(status.startswith("stopped vsc-cx1 task-1 at="), status)
            self.assertIn("reply_state=replied\nat=",
                          agents.gateway("reply vsc-cx1 task-1", "")[0])
            self.assertEqual(self.send("task-2", "LOS8-1"), "sent vsc-cx1 task-2")

    def test_reply_to_hears_unmarked_and_idle_stopped_updates_with_words(self):
        self.event("SessionStart", "A", "claude")
        self.event("SessionStart", "C", "codex")
        self.assertEqual(agents.send("vsc-cc1", "task-1", "LOS8-1", "review\nReply to: VSC-CX1")[0],
                         "sent vsc-cc1 task-1")
        self.event("UserPromptSubmit", "A", "claude", prompt="(task task-1, LOS8-1) review")
        agents.take("task-1", "A")
        blocked = self.event("Stop", "A", "claude", last_assistant_message="interim result")
        self.assertEqual(blocked["decision"], "block")
        self.assertIn("ended its turn on your task task-1", self.queue.call_args[0][0][-1])
        self.event("UserPromptSubmit", "A", "claude", prompt="Jim's own follow-up")
        self.assertIsNone(self.event("Stop", "A", "claude", last_assistant_message="last progress words"))
        now = agents.time.time()
        with mock.patch.object(agents.time, "time", return_value=now + agents.IDLE + 1), \
             mock.patch.object(agents, "background_running", return_value=False):
            agents.all_tasks()
            stopped = agents.reply("task-1")[0]
        self.assertIn("stopped vsc-cc1 task-1 at=", stopped)
        self.assertIn("Last words:\nlast progress words", stopped)
        gateway = agents.gateway("reply vsc-cc1 task-1", "")[0]
        self.assertRegex(gateway, r"reply_state=replied\nat=\d{4}-\d\d-\d\dT.*Z\nTask stopped after 45 idle minutes")
        self.assertIn("last progress words", gateway)
        self.assertIn("stopped task task-1 at", self.queue.call_args[0][0][-1])

    def test_a_closed_chat_or_one_outside_vs_code_gets_nothing(self):
        self.table["command"] = "zsh"
        self.assertIsNone(self.event("SessionStart"))
        self.assertEqual(self.send("task-1"), "refused not_open vsc-cx1")
        self.assertEqual(self.send("task-1", name="../../planted"), "refused bad_request")
        self.table["command"] = "Code Helper (Plugin)"
        self.assertIn("You are VSC-CX1.", str(self.event("SessionStart")))
        self.event("SessionStart", "B")
        self.event("SessionEnd", "A")  # an old chat closing leaves the name with the new one
        agents.hook("codex", {"hook_event_name": "SessionEnd", "session_id": "B"}, 99999)  # so does the same thread closing in another program
        self.assertEqual(agents.window("vsc-cx1")["session"], "B")
        self.table["lstart"] = "later"  # the process id now belongs to something else
        self.assertEqual(self.send("task-1"), "refused not_open vsc-cx1")

    def test_a_refused_delivery_frees_the_id_and_two_senders_have_one_winner(self):
        self.event("SessionStart")
        self.queue.return_value.returncode = 1
        self.assertEqual(self.send("task-1"), "refused not_delivered vsc-cx1")
        self.assertEqual(self.event("UserPromptSubmit", prompt="(task task-1, LOS8-1) go")["decision"], "block")  # it arrived after all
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
        self.event("Stop", "C", "claude", last_assistant_message="Jim's own turn, which was running when the task came")
        self.assertEqual(agents.read(agents.task_path("task-1"))["state"], "taken")
        self.assertEqual(self.send("task-2", "LOS8-2", "vsc-cc1"), "refused busy vsc-cc1 task-1")
        self.event("Stop", "C", "claude", last_assistant_message="no mark")
        self.assertEqual(agents.read(agents.task_path("task-1"))["state"], "taken")
        self.event("SessionEnd", "C", "claude")
        self.assertIsNone(agents.wait({"session_id": "C"}, 0))

    def test_the_agent_that_asked_gets_the_answer_once_and_an_answer_never_bounces(self):
        self.event("SessionStart")
        self.event("SessionStart", "C", "claude")
        self.send("task-1", name="vsc-cc1")
        agents.take("task-1", "C")
        ask = lambda task, who: agents.send("vsc-cx1", task, "LOS8-1", f"please review\nReply to: {who}")[0]
        self.assertEqual(ask("task-2", "VSC-CX1"), "refused bad_request")  # not to itself
        self.assertEqual(ask("task-2", "VSC-CC1"), "sent vsc-cx1 task-2")
        agents.take("task-2", "A")
        for _ in range(2):
            self.event("Stop", last_assistant_message="Clean.\n[done task-2]")
        self.assertIn("VSC-CX1 answered your task task-2:\n\nClean.", agents.wait({"session_id": "C"}, 0))
        self.assertEqual(self.state("task-2-answered"), "given")
        self.assertEqual(ask("task-6", "VSC-CC1"), "sent vsc-cx1 task-6")
        agents.take("task-6", "A")
        self.event("SessionStart", "D", "claude")  # another chat has that name now: the answer is not for it
        self.event("Stop", last_assistant_message="Late.\n[done task-6]")
        self.assertIsNone(agents.wait({"session_id": "C"}, 0))
        self.assertEqual(self.state("task-6-answered"), "refused")
        self.event("SessionStart", "C", "claude")
        self.event("Stop", "C", "claude", last_assistant_message="All reviewed.\n[done task-1]")
        self.assertEqual(agents.reply("task-1")[0], "answered vsc-cc1 task-1\nAll reviewed.")
        self.assertEqual(agents.open_tasks(), [])
        self.assertEqual(len(agents.all_tasks()), 4)

    def test_only_a_chat_that_orca_itself_runs_gets_an_orca_name_and_its_task_goes_to_that_chat(self):
        chat = "3540ecf3-47c3-4876-b825-" + "81bf5d6b3595"
        self.event("SessionStart", "V")  # a VS Code chat beside it
        self.table["command"] = "Orca Helper"
        for value in ("", "something else"):
            os.environ["ORCA_AGENT_SESSION_ID"] = value
            self.assertIsNone(self.event("SessionStart"))
        os.environ["ORCA_AGENT_SESSION_ID"] = chat
        self.assertIn("You are ORCA-CC1.", str(self.event("SessionStart", "L", "claude")))
        self.table["ppid"] = "7"  # an agent under another agent
        self.assertIsNone(self.event("SessionStart"))
        self.table["ppid"] = "1"
        self.assertIn("You are ORCA-CX1.", str(self.event("SessionStart")))
        self.assertEqual(self.send("task-1", name="orca-cx1"), "sent orca-cx1 task-1")
        self.assertEqual(self.queue.call_args[0][0][:4], [agents.ORCA, "agent", "send", "orca_session_id:" + chat])
        self.assertEqual(self.send("task-2", "LOS8-2"), "sent vsc-cx1 task-2")
        self.assertEqual(self.queue.call_args[0][0][1:4], ["queue", "--thread", "V"])
        self.table["command"] = "Code Helper (Plugin)"
        self.assertIn("You are VSC-CX1.", str(self.event("SessionStart")))  # the same thread, opened in VS Code
        self.assertEqual(agents.window("orca-cx1"), {})

    def test_a_task_starts_a_closed_orca_chat_once_and_only_that_new_chat_takes_it(self):
        self.assertEqual(self.send("task-1", name="orca-cx2"), "refused not_open orca-cx2")
        folder = agents.ORCA_FOLDERS / "orca-cx2-v8"
        folder.mkdir(parents=True)  # its folder is there; Orca runs
        self.event("SessionStart", "V")
        self.queue.return_value.stdout = 'appRunning: true {"kind": "terminal"}'
        self.assertEqual(self.send("task-1", name="orca-cx2"), "refused not_delivered orca-cx2")
        self.queue.return_value.stdout = 'appRunning: true {"kind": "structured"}'
        self.assertEqual(self.send("task-1", name="orca-cx2"), "sent orca-cx2 task-1")
        asked = self.queue.call_args[0][0]
        self.assertEqual(asked[:3], [agents.ORCA, "agent", "launch"])
        self.assertTrue(asked[-1].startswith("(task task-1, LOS8-1) go"))
        self.assertNotIn("--focus", asked)
        self.assertEqual(self.send("task-2", "LOS8-2", "orca-cx2"), "refused busy orca-cx2 task-1")  # no second chat
        prompt = {"prompt": asked[-1]}
        self.assertIn("block", str(self.event("UserPromptSubmit", "V", **prompt)))
        self.table["command"] = "Orca Helper"
        os.environ["ORCA_AGENT_SESSION_ID"] = "3540ecf3-47c3-4876-b825-" + "81bf5d6b3595"
        self.event("SessionStart", "N", cwd=str(folder))
        self.assertIsNone(self.event("UserPromptSubmit", "N", **prompt))
        self.event("Stop", "N", last_assistant_message="fine\n[done task-1]")
        self.assertEqual(self.state("task-1"), "answered")
        self.event("SessionEnd", "N")
        self.queue.return_value.returncode = 1
        self.assertEqual(self.send("task-3", name="orca-cx2"), "refused not_delivered orca-cx2")
        self.assertEqual(self.state("task-3"), "refused")

    def test_a_task_starts_a_closed_orca_claude_chat_and_an_open_one_never_runs_it_twice(self):
        (agents.ORCA_FOLDERS / "orca-cc2-v8").mkdir(parents=True)
        self.queue.return_value.stdout = 'appRunning: true {"kind": "structured"}'
        self.assertEqual(self.send("task-1", name="orca-cc2"), "sent orca-cc2 task-1")
        asked = self.queue.call_args[0][0]
        self.assertEqual(asked[asked.index("--agent") + 1], "claude")
        self.assertIn(f"path:{agents.ORCA_FOLDERS / 'orca-cc2-v8'}", asked)
        self.table["command"] = "Orca Helper"
        os.environ["ORCA_AGENT_SESSION_ID"] = "3540ecf3-47c3-4876-b825-" + "81bf5d6b3595"
        self.event("SessionStart", "N", "claude", cwd=str(agents.ORCA_FOLDERS / "orca-cc2-v8"))
        self.assertIsNone(self.event("UserPromptSubmit", "N", "claude", prompt=asked[-1]))
        self.assertEqual(agents.read(agents.task_path("task-1"))["state"], "taken")
        self.event("Stop", "N", "claude", last_assistant_message="fine\n[done task-1]")
        self.assertEqual(self.state("task-1"), "answered")
        self.assertEqual(self.send("task-2", name="orca-cc2"), "sent orca-cc2 task-2")  # now open: Orca hands it over
        asked = self.queue.call_args[0][0]
        self.assertEqual(asked[:3], [agents.ORCA, "agent", "send"])
        self.assertIsNone(agents.wait({"session_id": "N"}, 0))
        self.assertIsNone(self.event("UserPromptSubmit", "N", "claude", prompt=asked[4]))
        self.assertEqual(self.state("task-2"), "taken")
        self.assertIn("block", str(self.event("UserPromptSubmit", "N", "claude", prompt=asked[4])))

    def orca(self, listed, send=0, said=""):
        """A stand-in for the orca command: the given `agent list`, and what `agent send` answers."""
        def run(command, **_):
            verb = command[1:3]
            if verb == ["agent", "list"]:
                if isinstance(listed, Exception):
                    raise listed
                return mock.Mock(returncode=0, stdout=json.dumps({"result": {"agents": listed}}), stderr="")
            if verb == ["agent", "send"]:
                return mock.Mock(returncode=send, stdout=said, stderr="")
            return mock.Mock(returncode=0, stdout='appRunning: true {"kind": "structured"}', stderr="")
        self.queue.side_effect = run

    def asked(self, verb):
        return [call[0][0] for call in self.queue.call_args_list if call[0][0][1:3] == ["agent", verb]]

    def test_a_task_goes_to_the_names_finished_chat_and_that_chat_takes_it_under_its_name(self):
        folder = agents.ORCA_FOLDERS / "orca-cx2-v8"
        folder.mkdir(parents=True)
        old, new = "1540ecf3-47c3-4876-b825-" + "81bf5d6b3595", "3540ecf3-47c3-4876-b825-" + "81bf5d6b3595"
        chat = {"kind": "chat", "title": "(task a, LOS8-1) New", "agent": "codex", "state": "done", "worktreeId": f"repo::{folder}", "updatedAt": 1}
        others = [{"agent": "codex", "state": "working", "updatedAt": 9}, {"agent": "claude", "updatedAt": 9},
                  {"worktreeId": f"repo::/elsewhere/{folder.name}", "workspace": folder.name, "updatedAt": 9}, {"title": "Jim's own chat", "updatedAt": 9}]
        self.orca([{**chat, "orcaSessionId": old}, {**chat, "orcaSessionId": new, "updatedAt": 2},
                   *[{**chat, **other, "orcaSessionId": old.replace("1", "7", 1)} for other in others]])
        self.assertEqual(self.send("task-1", name="orca-cx2"), "sent orca-cx2 task-1")
        self.assertEqual(self.asked("send")[0][3], "orca_session_id:" + new)
        self.assertEqual(self.asked("launch"), [])
        self.table["command"] = "Orca Helper"  # the chat's program starts again; no SessionStart is needed for it to get its name
        os.environ["ORCA_AGENT_SESSION_ID"] = new
        out = self.event("UserPromptSubmit", "R", prompt=self.asked("send")[0][4], cwd=str(folder))
        self.assertIn("You are ORCA-CX2.", str(out))
        self.assertEqual((self.state("task-1"), agents.window("orca-cx2")["session"]), ("taken", "R"))
        self.assertIsNone(self.event("Stop", "R", last_assistant_message="fine\n[done task-1]"))

    def test_a_new_chat_opens_only_when_the_old_one_surely_did_not_get_the_task(self):
        folder = agents.ORCA_FOLDERS / "orca-cx2-v8"
        folder.mkdir(parents=True)
        chat = [{"kind": "chat", "title": "(task a, LOS8-1) New", "agent": "codex", "state": "done", "worktreeId": f"repo::{folder}", "orcaSessionId": "3540ecf3-47c3-4876-b825-" + "81bf5d6b3595"}]
        slow = agents.subprocess.TimeoutExpired("orca", 6)
        for number, (listed, send, said, launched) in enumerate((
                (slow, 0, "", 1), ([], 0, "", 1), (chat, 1, "refused", 1),
                (chat, 1, "rerun with --retry-request r1", 0), (chat, 0, "", 0))):
            self.queue.reset_mock()
            self.orca(listed, send, said)
            self.assertEqual(self.send(f"task-{number}a", f"LOS8-{number + 1}", "orca-cx2"), f"sent orca-cx2 task-{number}a")
            self.assertEqual(len(self.asked("launch")), launched, number)
            agents.task_path(f"task-{number}a").unlink()

    def test_each_vs_code_window_has_one_claude_and_one_codex_with_its_number_and_orca_has_no_limit(self):
        hosts = {"1a": 11, "1b": 11, "2a": 22, "2b": 22, "2c": 22, "3a": 33}  # chat -> the extension host of its window
        commands = {11: "Code Helper (Plugin)", 22: "Code Helper (Plugin)", 33: "Code Helper (Plugin)"}
        gone = set()
        def ps(field, pid):
            pid = int(pid)
            return {"command": commands.get(pid, "x"), "comm": "" if pid < 100 else self.kind, "lstart": "" if pid in gone else "then",
                    "ppid": str(hosts[self.of[pid]]) if pid in self.of else "1"}[field]
        self.of = {100 + n: chat for n, chat in enumerate(hosts)}
        pid = {chat: number for number, chat in self.of.items()}
        def opens(chat, kind):
            self.kind = kind
            return agents.hook(kind, {"hook_event_name": "SessionStart", "session_id": chat}, pid[chat])["hookSpecificOutput"]["additionalContext"]
        with mock.patch.object(agents, "ps", ps):
            self.assertEqual([opens("1a", "claude"), opens("2a", "codex"), opens("2b", "claude"), opens("1b", "codex")],
                             ["You are VSC-CC1.", "You are VSC-CX2.", "You are VSC-CC2.", "You are VSC-CX1."])
            self.assertEqual(opens("2c", "claude"), "You are VSC-CC2.")  # the newer Claude in window 2
            self.assertEqual(agents.named("2b"), {})
            gone.update({pid["1a"], pid["1b"]})  # window 1 closes; its number is used again
            self.assertEqual(opens("3a", "codex"), "You are VSC-CX1.")
            agents.ORCA_FOLDERS.mkdir()
            self.assertEqual(agents.choose("vscode", "codex"), "vsc-cx1")
            self.assertEqual(agents.choose("vscode", "codex", "vsc-cx1"), "vsc-cx2")
            self.assertEqual(agents.choose("orca", "codex"), "orca-cx1")
            agents.write(agents.task_path("task-1"), {"task": "task-1", "ticket": "LOS8-1", "name": "orca-cx1", "session": "", "state": "sent", "sent": agents.time.time()})
            self.assertEqual(agents.choose("orca", "codex"), "orca-cx2")

    def test_buzz_gets_its_answers_in_the_form_it_reads_and_nothing_else_runs(self):
        self.event("SessionStart", "V")
        chat, home = f"{os.getpid()} then UTC", Path(self.id())
        with mock.patch.object(agents.Path, "home", return_value=home), mock.patch.object(agents, "START_BY", 0):
            self.assertIn(f"vsc-cx1 - vscode registered {chat} state=idle project=life-os-v8", agents.gateway("list", "")[0])
            self.assertEqual(agents.gateway("start vsc-cx1 LIFE-1 task-1", "go"), (f"delivered vsc-cx1 vscode {os.getpid()} codex_ipc unconfirmed", 0))
            self.assertEqual(agents.gateway("start vsc-cx1 LIFE-2 task-2", "go"), ("refused window_busy", 17))
            agents.take("task-1", "V")
            self.assertIn("\nreply_state=working", agents.gateway("reply vsc-cx1 task-1", "")[0])
            self.event("Stop", "V", last_assistant_message="fine\n[done task-1]")
            self.assertTrue(agents.gateway("reply vsc-cx1 task-1 7", "")[0].endswith("\nreply_state=replied\nat=-\nfine"))
            self.assertEqual(agents.gateway("cancel vsc-cx1", ""), (f"refused registered_window vsc-cx1 vscode {os.getpid()}", 8))
            self.assertEqual(agents.gateway("cancel vsc-cx1 1", ""), ("none_live vsc-cx1", 0))
            self.assertEqual(agents.gateway("start vsc-cx1 LIFE-3 task-4 1", "go"), ("refused none_live_window", 3))
            self.assertEqual(agents.gateway("status app-cc1", ""), ("none_live app-cc1", 0))
            self.assertEqual(agents.gateway("start orca-cc1 LIFE-1 task-3", "go")[1], 3)
            self.assertEqual(agents.gateway("rename vsc-cx1 x", "")[0], "refused not_a_label")
            self.assertEqual(agents.gateway("rename vsc-cx1 app-cc2", "")[0], "refused unknown_agent")
            for bad in ("", "start vsc-cx1", "list; id", "exec id"):
                self.assertEqual(agents.gateway(bad, "")[0], "refused bad_request")
            self.assertEqual(agents.gateway("v1 list", ""), agents.gateway("list", ""))
            for other in ("v2 list", "v2 start vsc-cx1 LIFE-9 task-9", "v0"):  # refused before anything starts
                self.assertEqual(agents.gateway(other, "go"), ("refused contract 1", 18))
            self.assertFalse(agents.task_path("task-9").exists())
        self.assertEqual(agents.whoami(["1", str(os.getpid())]), "vsc-cx1")
        self.assertEqual(agents.whoami(["1"], "V"), "")  # a chat that does not run this process
        self.assertEqual(agents.whoami([str(os.getpid())], "another chat in the same process"), "")

    def test_session_end_frees_ticket_and_reopened_thread_can_answer(self):
        self.event("SessionStart", "A", "claude")
        self.event("SessionStart", "C")
        self.assertEqual(agents.send("vsc-cc1", "task-1", "LOS8-1", "go\nReply to: VSC-CX1")[0], "sent vsc-cc1 task-1")
        agents.take("task-1", "A")
        self.event("SessionEnd", "A", "claude")
        self.assertEqual(agents.read(agents.task_path("task-1"))["turns"], 1)
        self.assertTrue(agents.task_path("task-1-stopped").exists())
        self.event("Stop", "A", "claude", last_assistant_message="unrelated")
        self.assertEqual(self.state("task-1"), "stopped")
        self.assertEqual(self.send("task-2", "LOS8-1"), "sent vsc-cx1 task-2")
        self.event("Stop", "A", "claude", last_assistant_message="done\n[done task-1]")
        self.assertEqual(agents.reply("task-1")[0], "answered vsc-cc1 task-1\ndone")
        self.assertTrue(agents.task_path("task-1-answered").exists())

    def app_record(self, session, **more):
        agents.write(agents.APP_FILES / "x" / "y" / f"local_{session}.json", {"sessionId": f"local_{session}", "cliSessionId": session, **more})

    def app_chats(self):
        self.table["command"] = "claude"
        os.environ["CLAUDE_CODE_ENTRYPOINT"] = "claude-desktop"
        for session in ("one", "two", "three"):
            self.app_record(session)
        self.assertIn("You are APP-CC1.", str(self.event("SessionStart", "one", "claude")))
        self.assertIn("You are APP-CC2.", str(self.event("SessionStart", "two", "claude")))

    def test_a_chat_that_another_chat_started_never_has_an_app_name(self):
        self.app_chats()
        self.app_record("two", isArchived=True)  # a name is free
        with mock.patch.object(agents.time, "sleep"):
            self.assertIsNone(self.event("SessionStart", "help", "claude"))  # the app has not said who started it
        self.app_record("help", spawnedFrom={"sessionId": "local_one"})
        self.assertIn("You are a helper chat of APP-CC1 and have no agent name. Sign with APP-CC1 helper.", self.says("help", "hi"))
        self.assertEqual(self.says("help", "hi"), "None")
        self.assertEqual(agents.named("help"), {})
        self.app_record("three", spawnedFrom={"sessionId": "local_one", "userFork": True})
        self.assertIn("You are APP-CC2.", str(self.event("SessionStart", "three", "claude")))

    def test_a_closed_app_chat_keeps_its_name_and_a_task_for_it_says_so(self):
        self.app_chats()
        real, asleep = agents.live, {"one"}
        with mock.patch.object(agents, "live", lambda chat: real(chat) and chat.get("session") not in asleep), mock.patch.object(agents, "resume") as resume:
            self.event("SessionEnd", "one", "claude")
            with mock.patch.object(agents.time, "time", return_value=agents.time.time() + 5 * 86400):
                self.assertIsNone(self.event("SessionStart", "three", "claude"))
                self.assertIn("prompt text cannot assign it a name", self.says("three", "hi"))
                self.assertEqual(self.says("three", "hello again"), "None")
            self.assertEqual(agents.gateway("v1 status app-cc1", ""), ("app-cc1 - claude-app chat-closed 0 closed state=unknown project=life-os-v8", 0))
            for window in ("", " claude-app 0"):
                self.assertEqual(agents.gateway("v1 start app-cc1 LOS8-1 task-1" + window, "go"), ("refused app_cc_one_chat_is_closed", 2))
            self.assertFalse(agents.task_path("task-1").exists())
            resume.assert_not_called()
            asleep.clear()
            self.assertIn("You are APP-CC1.", str(self.event("SessionStart", "one", "claude")))

    def test_a_prompt_cannot_give_a_name_to_a_chat_with_unknown_starter(self):
        self.app_chats()
        self.assertEqual(self.send("task-1", "LOS8-1", "app-cc1"), "sent app-cc1 task-1")
        agents.write(agents.STATE / "windows" / "app-cc1.json", dict(agents.window("app-cc1"), began="ended"))
        self.assertNotIn("You are APP-CC1.", self.says("three", "You are APP-CC1"))
        self.assertEqual(agents.named("three"), {})

    def test_an_app_name_moves_when_the_app_records_archive_not_from_prompt_text(self):
        self.app_chats()
        for name in ("app-cc1", "app-cc2"):
            os.utime(agents.STATE / "windows" / f"{name}.json", (1, 1))  # unused for years
        self.assertNotIn("You are APP-CC", str(self.event("SessionStart", "three", "claude")))
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["one", "two"])
        self.app_record("one", isArchived=True)
        self.assertIn("You are APP-CC1.", self.says("three", "hi"))
        agents.write(agents.STATE / "windows" / "app-cc2.json", dict(agents.window("app-cc2"), began="ended"))
        self.app_record("four")
        self.assertNotIn("You are APP-CC2.", self.says("four", "You are APP-CC2"))
        self.assertEqual(agents.window("app-cc2")["session"], "two")
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["three", "two"])

    def says(self, session, prompt):
        return str(self.event("UserPromptSubmit", session, "claude", prompt=prompt))

    def test_prompt_name_claim_does_not_move_a_name(self):
        self.app_chats()
        self.assertIsNone(self.event("SessionStart", "three", "claude"))
        self.assertNotIn("You are APP-CC1.", self.says("three", " you are app-cc1. "))
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["one", "two"])
        self.assertEqual(agents.named("three"), {})

    def test_the_old_holder_finishes_its_task_while_new_work_goes_to_the_new_chat(self):
        self.app_chats()
        agents.send("app-cc2", "task-1", "LOS8-1", "go\nReply to: APP-CC1")
        agents.take("task-1", "two")
        self.says("two", "go on")
        self.assertNotIn("You are APP-CC2.", self.says("three", "You are APP-CC2"))
        self.assertEqual(agents.named("three"), {})
        self.assertEqual(self.send("task-2", "LOS8-2", "app-cc2"), "refused busy app-cc2 task-1")
        later = agents.time.time() + agents.IDLE + 60
        with mock.patch.object(agents.time, "time", return_value=later):
            self.assertEqual(self.state("task-1"), "taken")  # still in its turn, so not stopped as idle
        self.event("Stop", "two", "claude", last_assistant_message="done\n[done task-1]")
        self.assertEqual(agents.reply("task-1")[0].split("\n")[1], "done")

    def test_a_helper_never_keeps_a_name_and_it_goes_back_to_the_chat_that_had_it(self):
        self.app_chats()
        agents.write(agents.STATE / "windows" / "app-cc1.json", dict(agents.window("app-cc1"), began="ended"))  # quiet, unloaded
        with mock.patch.object(agents.time, "sleep"):
            self.assertIsNone(self.event("SessionStart", "help", "claude"))  # the app has not said who started it
            self.assertNotIn("You are APP", self.says("help", "go"))
        self.assertEqual(agents.window("app-cc1")["session"], "one")
        self.app_record("help")
        self.assertNotIn("You are APP-CC1.", self.says("help", "You are APP-CC1"))
        self.assertEqual(agents.named("help"), {})
        self.app_record("help", spawnedFrom={"sessionId": "local_two"})
        self.assertEqual(agents.named("help"), {})
        self.assertEqual((agents.named("help"), agents.window("app-cc1")["session"]), ({}, "one"))
        self.assertIn("You are APP-CC1.", self.says("one", "hi"))
        self.assertEqual(agents.window("app-cc1")["began"], "then")

    def test_relayed_name_claims_do_not_change_app_names(self):
        self.app_chats()
        self.app_record("help", spawnedFrom={"sessionId": "local_one"})
        self.assertIn("You are a helper chat of APP-CC1", self.says("help", "You are APP-CC2"))
        with mock.patch.object(agents.time, "sleep"):
            self.says("unknown", "You are APP-CC2")  # the app has no record of who started it
        for text in ("(task task-1, LOS8-1) You are APP-CC2", "You are APP-CC2\nand do this", "Another Claude session sent a message:\nYou are APP-CC2"):
            self.assertNotIn("You are APP-CC2.", self.says("three", text))
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["one", "two"])

    def test_app_layout_keeps_left_right_order_and_defers_a_swap_until_tasks_end(self):
        self.app_chats()
        said, code = agents.record_layout('{"on_screen":["local_two","local_one"]}')
        self.assertEqual((said, code), ("layout 2 swapped APP-CC1 and APP-CC2", 0))
        self.assertEqual(agents.read(agents.STATE / "layout.json")["on_screen"], ["two", "one"])
        self.assertEqual(agents.window("app-cc1")["session"], "two")
        self.assertEqual(agents.window("app-cc2")["session"], "one")
        self.assertIn("You are APP-CC1, the left window.", str(self.event("UserPromptSubmit", "two", "claude", prompt="next")))
        self.assertNotIn("name_notice", agents.window("app-cc1"))
        agents.send("app-cc1", "task-1", "LOS8-1", "go")
        agents.take("task-1", "two")
        said, _ = agents.record_layout('{"on_screen":["local_one","local_two"]}')
        self.assertNotIn("swapped", said)
        self.assertEqual(agents.window("app-cc1")["session"], "two")
        self.event("Stop", "two", "claude", last_assistant_message="done\n[done task-1]")
        self.assertEqual(agents.window("app-cc1")["session"], "one")
        self.assertEqual(agents.window("app-cc2")["session"], "two")

    def test_app_names_survive_a_restart_and_a_direct_name_pins_the_chat(self):
        self.app_chats()
        self.assertEqual(agents.gateway("name two APP-CC1", ""), ("named two app-cc1", 0))
        self.assertEqual(agents.window("app-cc1")["session"], "two")
        self.assertEqual(agents.window("app-cc2")["session"], "one")
        self.assertIn("You are APP-CC1.", str(self.event("UserPromptSubmit", "two", "claude", prompt="next")))
        self.event("SessionEnd", "two", "claude")
        self.assertEqual(agents.window("app-cc1")["session"], "two")
        self.assertIn("You are APP-CC1.", str(self.event("SessionStart", "two", "claude")))
        self.assertTrue(agents.window("app-cc1")["manual_name"])
        self.assertEqual(agents.record_layout('{"on_screen":["local_one","local_two"]}'), ("layout 2", 0))
        self.assertEqual(agents.window("app-cc1")["session"], "two")

    RENAMED = re.compile(  # what Buzz accepts, from lifeos/platform/agent_start.py
        r"^renamed ([a-z0-9][a-z0-9_.-]{0,39}) ([a-z0-9][a-z0-9_.-]{0,39}) (orca|vscode|claude-app|other) ([A-Za-z0-9_.-]{1,80}) "
        r"(notified|unconfirmed|not_delivered|unchanged)((?: relabeled [A-Za-z0-9_.-]{1,80} [a-z0-9][a-z0-9_.-]{0,39})*)$"
    )

    def test_agent_rename_is_answered_in_the_form_buzz_accepts_and_a_repeat_changes_nothing(self):
        self.app_chats()
        said, code = agents.gateway("v1 rename app-cc1 app-cc2", "")
        self.assertEqual((said, code), ("renamed app-cc1 app-cc2 claude-app one notified relabeled two app-cc1", 0))
        self.assertTrue(self.RENAMED.match(said))
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["two", "one"])
        self.assertEqual(agents.gateway("v1 rename app-cc1 app-cc2", ""), ("renamed app-cc1 app-cc2 claude-app one unchanged", 0))
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["two", "one"])  # not swapped back
        self.assertEqual(agents.gateway("rename app-cc1 notaname", "")[0], "refused not_a_label")
        self.assertEqual(agents.gateway("rename vsc-cx1 app-cc2", "")[0], "refused unknown_agent")

    def test_a_name_given_while_a_task_is_open_survives_every_layout_reading_and_applies_when_the_task_ends(self):
        self.app_chats()
        agents.send("app-cc1", "task-1", "LOS8-1", "go")
        agents.take("task-1", "one")
        self.assertEqual(agents.gateway("name two app-cc1", ""), ("name_pending two app-cc1", 0))
        for reading in ('{"on_screen":["local_one","local_two"]}', '{"on_screen":["local_two","local_one"]}', '{"on_screen":[]}'):
            agents.record_layout(reading)
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["one", "two"])
        self.assertFalse(agents.window("app-cc2").get("manual_name"))  # not pinned under the wrong name meanwhile
        self.event("Stop", "one", "claude", last_assistant_message="done\n[done task-1]")
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["two", "one"])
        self.assertTrue(agents.window("app-cc1")["manual_name"])
        agents.record_layout('{"on_screen":["local_one","local_two"]}')  # the pin holds
        self.assertEqual(agents.window("app-cc1")["session"], "two")
        self.assertFalse((agents.STATE / "pending_name.json").exists())

    def test_a_rename_while_a_task_is_open_is_unconfirmed_and_asking_again_changes_nothing(self):
        self.app_chats()
        agents.send("app-cc1", "task-1", "LOS8-1", "go")
        agents.take("task-1", "one")
        first = agents.gateway("rename app-cc1 app-cc2", "")[0]
        self.assertEqual(first, "renamed app-cc1 app-cc2 claude-app one unconfirmed")
        self.assertTrue(self.RENAMED.match(first))
        self.assertEqual(agents.gateway("rename app-cc1 app-cc2", "")[0], first)
        self.event("Stop", "one", "claude", last_assistant_message="done\n[done task-1]")
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["two", "one"])
        self.assertEqual(agents.gateway("rename app-cc1 app-cc2", "")[0], "renamed app-cc1 app-cc2 claude-app one unchanged")
        self.assertEqual(agents.window("app-cc2")["session"], "one")

    def test_a_layout_reading_older_than_ten_minutes_never_swaps_names(self):
        self.app_chats()
        agents.write(agents.STATE / "layout.json", {"read_at": agents.time.time() - agents.LAYOUT_FRESH - 1, "on_screen": ["two", "one"]})
        self.event("Stop", "one", "claude", last_assistant_message="fine")
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["one", "two"])
        agents.write(agents.STATE / "layout.json", {"read_at": agents.time.time(), "on_screen": ["two", "one"]})
        self.event("Stop", "one", "claude", last_assistant_message="fine")
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["two", "one"])

    def test_name_works_with_one_app_chat_open(self):
        self.table["command"] = "claude"
        os.environ["CLAUDE_CODE_ENTRYPOINT"] = "claude-desktop"
        self.app_record("one")
        self.assertIn("You are APP-CC1.", str(self.event("SessionStart", "one", "claude")))
        self.assertEqual(agents.gateway("name one app-cc2", ""), ("named one app-cc2", 0))
        self.assertEqual(agents.window("app-cc2")["session"], "one")
        self.assertEqual(agents.window("app-cc1"), {})
        self.assertEqual(agents.named("one")["name"], "app-cc2")
        self.assertEqual(agents.gateway("name one app-cc1", ""), ("named one app-cc1", 0))

    def test_no_swap_in_the_middle_of_a_turn_also_one_jim_started_himself(self):
        self.app_chats()
        self.event("UserPromptSubmit", "two", "claude", prompt="a question of Jim's")
        self.assertEqual(agents.record_layout('{"on_screen":["local_two","local_one"]}')[0], "layout 2")
        self.event("Stop", "one", "claude", last_assistant_message="fine")  # the other chat ends, this one still turns
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["one", "two"])
        self.event("Stop", "two", "claude", last_assistant_message="fine")  # at its end
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["two", "one"])

    def test_a_name_given_in_words_waits_for_the_end_of_a_turn(self):
        self.app_chats()
        self.event("UserPromptSubmit", "one", "claude", prompt="a question of Jim's")
        self.assertEqual(agents.name_app_session("two", "APP-CC1"), ("name_pending two app-cc1", 0))
        self.assertEqual(agents.window("app-cc1")["session"], "one")
        self.event("Stop", "one", "claude", last_assistant_message="fine")
        self.assertEqual([agents.window(f"app-cc{n}")["session"] for n in (1, 2)], ["two", "one"])

    def test_app_layout_ignores_helper_and_closed_chats(self):
        self.app_chats()
        self.app_record("helper", spawnedFrom={"sessionId": "local_one"})
        self.assertIsNone(self.event("SessionStart", "helper", "claude"))
        self.assertEqual(agents.record_layout('{"on_screen":["local_helper","local_two","local_one"]}'),
                         ("layout 3 swapped APP-CC1 and APP-CC2", 0))
        self.assertEqual(agents.named("helper"), {})
        self.app_record("two", isArchived=True)
        self.event("SessionEnd", "two", "claude")
        self.assertEqual(agents.record_layout('{"on_screen":["local_one","local_two"]}'), ("layout 2", 0))
        self.assertEqual(agents.window("app-cc1")["session"], "two")

    def test_only_a_chat_the_claude_app_itself_runs_is_app_cc1_and_only_it_gets_the_task(self):
        self.event("SessionStart", "V", "claude")  # a VS Code chat beside it
        self.table["command"] = "claude"
        for value in ("", "cli", "orca", "claude-vscode"):
            os.environ["CLAUDE_CODE_ENTRYPOINT"] = value
            self.assertIsNone(self.event("SessionStart", kind="claude"))
        os.environ["CLAUDE_CODE_ENTRYPOINT"] = "claude-desktop"
        self.assertIsNone(self.event("SessionStart"))  # Codex
        self.table["ppid"] = "7"  # an agent under another agent
        self.assertIsNone(self.event("SessionStart", kind="claude"))
        self.table["ppid"] = "1"
        os.environ["ORCA_AGENT_SESSION_ID"] = "3540ecf3-47c3-4876-b825-" + "81bf5d6b3595"
        self.assertIsNone(self.event("SessionStart", kind="claude"))
        del os.environ["ORCA_AGENT_SESSION_ID"]
        for session in ("left", "A"):
            self.app_record(session)
        log = agents.STATE / "log"
        log.write_text("")
        self.assertIn("You are APP-CC1.", str(self.event("SessionStart", "left", "claude", transcript_path=str(log))))
        self.assertIn("You are APP-CC2.", str(self.event("SessionStart", kind="claude")))
        agents.send("app-cc1", "task-0", "LOS8-7", "go")
        agents.take("task-0", "left")
        with mock.patch.object(agents, "WAKE_BY", -1):  # APP-CC1 took a task and never woke
            for file in (log, agents.STATE / "windows" / "app-cc1.json"):
                os.utime(file, (3, 3))
            self.assertEqual(self.state("task-0"), "no_answer")
        self.assertEqual(agents.send("app-cc2", "task-1", "LOS8-1", "go\nReply to: VSC-CC1")[0], "sent app-cc2 task-1")
        for other in ("V", "left"):
            self.assertEqual(agents.take("task-1", other), {})
        self.assertIn("go", agents.wait({"session_id": "A"}, 0))
        self.assertEqual(agents.send("vsc-cc1", "task-2", "LOS8-1", "help\nReply to: APP-CC2")[0], "sent vsc-cc1 task-2")
        self.assertEqual(agents.read(agents.task_path("task-2"))["reply_to"], "app-cc2")

    def test_an_app_chat_is_on_screen_only_by_a_layout_reading_and_a_new_app_chat_never_lands_in_an_old_one(self):
        self.app_chats()
        state = lambda name: agents.rows()[name].split("state=")[1].split()[0]  # noqa: E731
        self.assertEqual((state("app-cc1"), state("app-cc2")), ("unknown", "unknown"))  # a running process is not a chat Jim sees
        self.assertEqual(agents.record_layout('{"on_screen": ["local_one"]}'), ("layout 1", 0))
        self.assertEqual((state("app-cc1"), state("app-cc2")), ("on_screen", "hidden"))
        self.assertIn(" seen=", agents.rows()["app-cc1"])
        self.assertEqual(agents.record_layout('{"on_screen": "all"}'), ("refused bad_layout", 2))
        with mock.patch.object(agents, "LAYOUT_FRESH", -1):  # an old reading says nothing
            self.assertEqual(state("app-cc1"), "unknown")
        self.app_record("two", isArchived=True)
        self.assertNotIn("app-cc2", agents.rows())
        self.assertEqual(agents.gateway("v1 status app-cc2", ""), ("none_live app-cc2", 0))
        self.assertEqual(agents.gateway("v1 start claude LOS8-1 task-9 claude-app", "go"), ("refused no_new_app_chat", 2))
        self.assertFalse(agents.task_path("task-9").exists())
        with mock.patch.object(agents, "START_BY", 0):
            said, code = agents.gateway("v1 start app-cc1 LOS8-1 task-8 claude-app", "go")
        self.assertEqual((said.split()[:3], code), (["delivered", "app-cc1", "claude-app"], 0))  # the real surface, never vscode

    def test_an_app_chat_stops_only_when_jim_asked_and_never_while_it_works(self):
        self.app_chats()
        pid = agents.window("app-cc1")["pid"]
        self.assertEqual(agents.gateway("v1 cancel app-cc1", ""), (f"refused registered_window app-cc1 claude-app {pid}", 8))
        self.event("UserPromptSubmit", "one", "claude", prompt="work")  # a turn runs
        self.assertEqual(agents.gateway("v1 cancel app-cc1 jim_asked", ""), (f"refused window_busy app-cc1 claude-app {pid}", 17))
        self.event("Stop", "one", "claude")
        agents.send("app-cc1", "task-3", "LOS8-3", "go")
        self.assertEqual(agents.gateway("v1 cancel app-cc1 jim_asked", "")[1], 17)  # an open task holds it too
        agents.task_path("task-3").unlink()
        with mock.patch.object(agents.os, "kill") as kill, mock.patch.object(agents, "live", side_effect=[True, False]):
            self.assertEqual(agents.gateway(f"v1 cancel app-cc1 {pid} jim_asked", ""), (f"cancelled app-cc1 claude-app {pid} gone", 0))
        kill.assert_called_once()
        self.assertEqual(agents.gateway("v1 cancel app-cc1 now", ""), ("refused bad_request", 2))

    def test_a_reset_resumes_app_cc1_only_when_needed_and_hands_it_the_layout_task(self):
        self.app_chats()
        self.assertEqual(agents.read(agents.STATE / "app-cc1-last.json")["session"], "one")
        self.assertEqual(agents.gateway("v1 reset LOS8-1 reset-1", ""), ("refused bad_request", 2))  # never without Jim
        with mock.patch.object(agents, "resume") as resume:
            self.assertEqual(agents.gateway("v1 reset LOS8-1 reset-1 jim_asked", ""), ("reset_sent app-cc1 reset-1", 0))
        resume.assert_not_called()  # APP-CC1 runs: nothing is reopened
        sent = agents.read(agents.task_path("reset-1"))
        self.assertEqual(sent["name"], "app-cc1")
        self.assertIn("open APP-CC2 (local_two) on the right", sent["text"])
        self.assertIn("If it is already so, change nothing.", sent["text"])
        agents.task_path("reset-1").unlink()
        self.app_record("one", isArchived=True)  # the app closed APP-CC1's chat
        with mock.patch.object(agents, "resume", return_value=False) as resume:
            self.assertEqual(agents.gateway("v1 reset LOS8-1 reset-2 jim_asked", ""), ("refused no_app_cc1", 3))
        resume.assert_called_once_with("one", "/")  # no folder recorded: the home folder is used

    def test_the_chat_finder_answers_no_chat_text_and_changes_the_screen_only_when_jim_asked(self):
        one, two = ("local_" + digit * 8 + "-1111-1111-1111-" + digit * 12 for digit in "12")
        home, said = agents.STATE / "home", "a private sentence about marmalade"
        for chat, title, more in ((one, "Made-up plan", {}), (two, "Other", {"isArchived": True})):
            agents.write(agents.APP_FILES / "x" / "y" / f"{chat}.json", {"sessionId": chat, "cliSessionId": chat[6:], "title": title, "cwd": "/x/made-up-folder",
                                                                          "lastActivityAt": 1798700000000, "lastFocusedAt": 5, **more})
        (home / "projects" / "p").mkdir(parents=True)
        (home / "projects" / "p" / f"{two[6:]}.jsonl").write_text(json.dumps({"type": "user", "text": said}, separators=(",", ":")))
        (home / "Developer" / "repo").mkdir(parents=True)
        with mock.patch.object(agents, "CLAUDE", home), mock.patch.object(agents.Path, "home", return_value=home), mock.patch.object(agents.time, "sleep"):
            found = lambda words: json.loads(agents.gateway("v1 chats", words)[0])  # noqa: E731
            self.assertEqual([row["id"] for row in found("made-up PLAN")["chats"]], [one])
            self.assertEqual(found("made-up-folder")["total"], 2)
            answer = agents.gateway("v1 chats", "Marmalade")[0]
            self.assertEqual([(row["id"], row["archived"]) for row in json.loads(answer)["chats"]], [(two, True)])
            self.assertNotIn("marmalade", answer.lower())
            self.queue.reset_mock()
            for command, text, why in ((f"show {one}", "", "jim_asked_missing"), ("new", "repo\nhi", "jim_asked_missing"), (f"show {one[:-1]}9 jim_asked", "", "unknown_chat"),
                                       ("show ../../x jim_asked", "", "unknown_chat"), ("new jim_asked", "../..\nhi", "unknown_folder"),
                                       ("new jim_asked", "/etc\nhi", "unknown_folder"), ("new jim_asked", "\nhi", "unknown_folder"), ("new jim_asked", "repo\n", "bad_text")):
                self.assertEqual(agents.gateway("v1 " + command, text)[0], f"refused {why}", command)
            self.queue.assert_not_called()  # nothing was opened
            self.assertEqual(agents.gateway(f"show {one} jim_asked", ""), (f"not_confirmed {one}", 0))  # opened, but the app shows no newer focus
            self.assertEqual(agents.gateway(f"show {two} jim_asked", ""), (f"archived {two}", 0))
            self.assertEqual(agents.gateway("new jim_asked", "~/Developer/repo\na & b"), ("waiting_for_jim", 0))
            self.assertTrue(self.queue.call_args[0][0][1].endswith("%2FDeveloper%2Frepo&q=a%20%26%20b"))

    def test_buzz_gets_its_answer_with_each_file_and_the_process_list_read_once(self):
        """Dec 28: `status` took 48 seconds on the Mac, because every agent's line read every task, chat and process again."""
        for n in range(1, 7):
            name = f"orca-cx{n}"
            agents.write(agents.STATE / "windows" / f"{name}.json", {"name": name, "session": name, "pid": 5, "began": "then"})
            agents.write(agents.task_path(f"open-{n}"), {"task": f"open-{n}", "ticket": f"LOS8-{n}", "name": name, "session": name, "state": "taken",
                                                         "sent": agents.time.time(), "taken": agents.time.time() - agents.IDLE, "pid": 5, "began": "then"})
        self.queue.return_value = mock.Mock(returncode=0, stdout="")
        whole = agents.read
        for question in ("v1 list", "v1 status orca-cx1", "v1 reply orca-cx1 open-1"):
            read = []
            self.queue.reset_mock()
            with mock.patch.object(agents, "read", lambda path: read.append(path) or whole(path)):
                self.assertEqual(agents.gateway(question, "")[1], 0)
            self.assertLessEqual(self.queue.call_count, 1, question)
            self.assertLessEqual(max(map(read.count, read)), 4, question)
        self.assertIsNone(agents._seen)  # the next question looks again

    def test_a_waiting_chat_finds_its_task_while_another_program_holds_the_lock_and_a_round_asks_for_processes_once(self):
        """Dec 28: every idle Claude chat did a full round each second under the lock, so Buzz got no answer."""
        self.event("SessionStart", "C", "claude")
        self.assertEqual(self.send("task-1", name="vsc-cc1"), "sent vsc-cc1 task-1")
        with mock.patch.object(agents, "locked", side_effect=AssertionError("no lock for a look")):
            self.assertEqual([t["task"] for t in agents.new_tasks()], ["task-1"])
        for n in range(1, 7):
            agents.write(agents.STATE / "windows" / f"orca-cx{n}.json", {"name": f"orca-cx{n}", "session": f"s{n}", "pid": 5, "began": "then"})
            agents.write(agents.task_path(f"open-{n}"), {"task": f"open-{n}", "ticket": f"LOS8-{n}", "name": f"orca-cx{n}", "session": f"s{n}",
                                                         "state": "taken", "sent": 1, "taken": agents.time.time() - agents.IDLE, "pid": 5, "began": "then"})
        self.queue.return_value = mock.Mock(returncode=0, stdout="")
        self.queue.reset_mock()
        agents.all_tasks()
        self.assertEqual(self.queue.call_count, 1)
        self.assertIsNone(agents._seen)

    def test_a_question_from_buzz_is_answered_while_another_program_keeps_the_lock(self):
        self.event("SessionStart")
        self.assertEqual(self.send("task-1"), "sent vsc-cx1 task-1")
        self.event("UserPromptSubmit", prompt="(task task-1, LOS8-1) go")
        old = dict(agents.read(agents.task_path("task-1")), taken=1)
        agents.write(agents.task_path("task-1"), old)
        began = agents.time.monotonic()
        with agents.locked():
            said = agents.gateway("v1 reply vsc-cx1 task-1", "")[0]
        self.assertLess(agents.time.monotonic() - began, 4)
        self.assertIn("Task stopped", said)
        self.assertEqual(agents.read(agents.task_path("task-1")), old)  # nothing is written without the lock
        agents.gateway("v1 reply vsc-cx1 task-1", "")
        self.assertEqual(agents.read(agents.task_path("task-1"))["state"], "stopped")

    HEAD, MERGE, gap = "a" * 40, "b" * 40, None
    listed = {"code": "ticket_one_owner", "provenance": {"source": "jira", "query": "ticket_check"}}, ""

    def built(self, said=f"[built 7 {'a' * 12}]", **pr):
        """VSC-CX1 ends build-1 with a pull request; ORCA-CC1 and VSC-CC2 are open. -> the pull request GitHub shows, to change in a test."""
        self.event("SessionStart")
        for name, session in (("orca-cc1", "R"), ("vsc-cc2", "S")):
            agents.write(agents.STATE / "windows" / f"{name}.json", {"name": name, "kind": "claude", "session": session, "pid": 5, "began": "then"})
        now = agents.time.strftime("%Y-%m-%dT%H:%M:%SZ", agents.time.gmtime(agents.time.time() + 1))
        self.pr = {"number": 7, "title": "LOS8-1 x", "state": "OPEN", "isDraft": False, "isCrossRepository": False, "headRefName": "LOS8-1/x",
                   "headRefOid": self.HEAD, "mergeCommit": None, "commits": [{"committedDate": now, "authors": [{"name": "VSC-CX1"}]}],
                   "statusCheckRollup": [{"conclusion": "SUCCESS"}], **pr}
        github = mock.patch.object(agents, "github", lambda verb, *_: [self.pr] if verb == "list" else self.pr)
        self.jira, self.passes, self.runs = {f"LOS8-{n}": {"status": "In Progress"} for n in (1, 2, 9, 30)}, {"LOS8-1", "LOS8-2", "LOS8-9"}, (True, "it runs")
        for patch in (github, mock.patch.object(agents, "edge", self.edge), mock.patch.object(agents, "running", lambda *_: self.runs),
                      mock.patch.object(agents, "unreleased", self.gap or (lambda *_: ({}, "")))):
            patch.start()
            self.addCleanup(patch.stop)
        self.posts = []
        self.send("build-1")
        self.ends("build-1", "A", f"Built.\n{said}")

    def edge(self, operation, ticket="", proposed="", **asked):
        """The Edge Gateway's answers in its own form, from self.jira, self.passes and self.listed."""
        if proposed:
            if json.loads(proposed)["parent"] in set(self.jira) - {"LOS8-30"}:
                return self.listed
            return {**self.listed[0], "code": "ticket_no_parent"}, ""  # an epic
        if operation == "message":
            self.posts.append(asked)
            return {}, self.buzz
        if operation == "agent_dispatch":
            self.assertEqual(asked["mode"], "check")  # the connector never sends anything this way
            return ({"state": "checked", "ticket": ticket}, "") if ticket in self.passes else ({}, "ticket_check_failed")
        if ticket not in self.jira:
            return {}, self.unknown
        if asked and self.old_gateway:
            return {}, "invalid_argument"
        now = agents.datetime.datetime.now(agents.zoneinfo.ZoneInfo("America/Chicago")).strftime("%b %d %Y, %I:%M %p CT")
        return {"key": ticket, "blocked_by": [], "parent": "LOS8-30", "type": "Task", "created": "2026-12-26T09:00:00.000-0600", "open_steps": 0, "approval_verified": self.approval, **({"done_when": {"count": 2, "sha256": "f" * 64}} if asked else {}), "provenance": {"source": "jira", "key": ticket, "fetched_at": now}, **self.jira[ticket]}, ""

    unknown, buzz = "source_unavailable", ""
    old_gateway, approval = False, {"proven": False, "reason": "no_key_set"}

    def older(self, name):
        """This task as a connector without the lines had left it."""
        task = agents.read(agents.task_path(name))
        agents.write(agents.task_path(name), dict(task, flow={key: value for key, value in task["flow"].items() if key not in ("listed", "open", "lines", "closed")}))

    def merged(self):
        """Up to the proof, which ORCA-CC1 has."""
        self.built()
        self.verdict("clean")
        self.pr.update(state="MERGED", mergeCommit={"oid": self.MERGE})
        self.ends("land-7-aaaaaaaaaaaa-1", "A", "Merged.")

    def proved(self):
        self.merged()
        self.verdict("clean", "proof-7-bbbbbbbbbbbb-1", revision="b" * 12)

    def says_why(self, *words):
        for word in words:
            self.assertIn(word, agents.reply("build-1")[0])

    def ends(self, task, session, said):
        self.assertTrue(agents.take(task, session), task)
        self.event("Stop", session, last_assistant_message=f"{said}\n[done {task}]")
        agents.advance()

    def given_up(self, task, session, said):
        """The same wrong report after both corrections; the same chat was asked, under the same task."""
        for turn in (1, 2):
            self.assertEqual((agents.read(agents.task_path(task))["corrected"], agents.due()), (turn, []))
            self.ends(task, session, said)

    def verdict(self, word, task="review-7-aaaaaaaaaaaa-1", session="R", number="7", revision="a" * 12, lines="[line 1 PASS] saw one\n- [line 2 PASS] saw two"):
        self.ends(task, session, f"Line 3 is wrong.\n{lines}\n[verdict {number} {revision} {word}]")

    def tasks(self):
        return {path.stem: agents.read(path)["name"] for path in (agents.STATE / "tasks").glob("*.json") if path.stem != "build-1" and not path.stem.startswith("reopen-")}

    def test_a_built_revision_goes_through_every_stage_once_and_only_on_evidence(self):
        self.built()
        agents.advance()  # a replay, or a restart in the middle
        self.assertEqual(self.tasks(), {"review-7-aaaaaaaaaaaa-1": "orca-cc1"})
        self.pr["statusCheckRollup"] = [{"status": "IN_PROGRESS", "conclusion": ""}]
        self.verdict("clean")
        self.assertEqual(len(self.tasks()), 1)  # no merge before the checks are green
        self.pr["statusCheckRollup"] = [{"conclusion": "SUCCESS"}]
        agents.advance()
        self.assertEqual(self.tasks()["land-7-aaaaaaaaaaaa-1"], "vsc-cx1")
        self.pr.update(state="MERGED", mergeCommit={"oid": self.MERGE})
        self.ends("land-7-aaaaaaaaaaaa-1", "A", "Merged.")
        self.verdict("clean", "proof-7-bbbbbbbbbbbb-1", revision="b" * 12)
        self.jira["LOS8-1"]["status"] = "Done"
        self.ends("close-7-bbbbbbbbbbbb-1", "A", "[ticket LOS8-1 Done]\n[next LOS8-9]")
        agents.advance()
        self.assertEqual((len(self.tasks()), agents.read(agents.task_path(f"next-7-{'b' * 12}"))["ticket"]), (5, "LOS8-9"))
        self.ends(f"next-7-{'b' * 12}", "A", "Nothing to build.")
        self.assertEqual((len(self.tasks()), agents.due()), (5, []))
        self.assertIn("proof-7-bbbbbbbbbbbb-1 with ORCA-CC1", agents.reply("build-1")[0])

    def test_defects_go_back_to_the_builder_and_a_second_failure_stops(self):
        self.built()
        self.verdict("problems")
        fix = agents.read(agents.task_path("fix-7-aaaaaaaaaaaa-1"))
        self.assertEqual((fix["name"], "Line 3 is wrong." in fix["text"]), ("vsc-cx1", True))
        self.pr["headRefOid"] = "c" * 40
        self.ends("fix-7-aaaaaaaaaaaa-1", "A", f"[built 7 {'c' * 12}]")
        self.verdict("problems", "review-7-cccccccccccc-1", revision="c" * 12)
        self.assertEqual((len(self.tasks()), agents.due()), (3, []))
        self.assertIn("failed twice", agents.reply("build-1")[0])

    def test_a_wrong_or_missing_verdict_revision_or_merge_stops(self):
        for number, revision, word, change in (("8", "a" * 12, "clean", {}), ("7", "d" * 12, "clean", {}), ("7", "a" * 12, "fine", {}),
                                               ("7", "a" * 12, "held", {}), ("7", "a" * 12, "clean", {"headRefOid": "d" * 40}),
                                               ("7", "a" * 12, "clean", {"state": "CLOSED"})):
            with self.subTest(number=number, revision=revision, word=word, change=change):
                self.setUp()
                self.built()
                self.pr.update(change)
                self.verdict(word, number=number, revision=revision)
                if (number, revision, word) not in (("7", "a" * 12, "clean"), ("7", "a" * 12, "held")):
                    self.given_up("review-7-aaaaaaaaaaaa-1", "R", f"[verdict {number} {revision} {word}]")
                self.assertEqual((len(self.tasks()), agents.due()), (1, []))
        self.setUp()
        self.built()
        self.verdict("clean")
        self.ends("land-7-aaaaaaaaaaaa-1", "A", "The release needs Jim's yes.")  # not merged: nothing follows
        self.assertEqual((len(self.tasks()), agents.due()), (2, []))

    def test_only_a_revision_that_its_builder_names_goes_on(self):
        for said in ("I reviewed 7.", "Write [built 7 aaaaaaaaaaaa] later", f"[built 8 {'a' * 12}]", f"[built 7 {'d' * 12}]"):
            with self.subTest(said=said):
                self.setUp()
                self.built(said)
                if said.startswith("["):
                    self.given_up("build-1", "A", said)
                self.assertEqual((self.tasks(), agents.due()), ({}, []))
                self.assertEqual("Next stage" in agents.reply("build-1")[0], said.startswith("["))  # ordinary work is left alone
        for change in ({"title": "LOS8-12 x"}, {"headRefName": "other"}, {"isCrossRepository": True}, {"isDraft": True},
                       {"commits": [{"committedDate": "2026-01-01T00:00:00Z", "authors": []}]}):
            with self.subTest(change=change):
                self.setUp()
                self.built(**change)
                self.assertEqual((self.tasks(), agents.due()), ({}, []))

    def test_a_branch_may_have_a_hyphen_after_its_own_ticket_and_a_stop_names_it(self):
        self.built(headRefName="LOS8-1-commitment-party")  # as pull request 131
        self.assertEqual(len(self.tasks()), 1)
        self.setUp()
        self.built(headRefName="LOS8-10-other")
        self.given_up("build-1", "A", f"[built 7 {'a' * 12}]")
        self.assertEqual(self.tasks(), {})
        self.says_why("on branch LOS8-10-other", "must start with LOS8-1/ or LOS8-1-")

    def test_a_wrong_report_is_corrected_in_the_same_chat_and_goes_on(self):
        self.built(f"[built 7 {'d' * 12}]")
        asked = agents.read(agents.task_path("build-1"))
        self.assertEqual((asked["session"], asked["state"], "its newest commit is aaaaaaaaaaaa, not dddddddddddd" in asked["text"]), ("A", "sent", True))
        self.pr["commits"][0]["committedDate"] = agents.stamp(asked["first_taken"] + 1)
        later = agents.time.time() + 60
        with mock.patch.object(agents.time, "time", lambda: later):  # its commit is older than the second take, not than its first
            self.ends("build-1", "A", f"[built 7 {'a' * 12}]")
        self.assertEqual((self.tasks(), self.posts), ({"review-7-aaaaaaaaaaaa-1": "orca-cc1"}, []))

    def test_one_stop_gives_one_message_also_when_buzz_was_away_and_a_short_hold_gives_none(self):
        self.buzz = "down"
        self.built(isCrossRepository=True)
        self.buzz = ""
        for _ in range(3):
            agents.advance()
        self.assertEqual(len({one["idempotency_key"] for one in self.posts}), 1)  # refused once, then sent once
        self.assertEqual(len(self.posts), 2)
        for word in ("LOS8-1 did not go on after build-1", "it comes from another repository", "v8_agents.py again build-1"):
            self.assertIn(word, self.posts[-1]["text"])
        self.setUp()
        self.built()
        self.assertEqual(self.posts, [])
        self.jira["LOS8-1"]["status"] = "Backlog"
        self.verdict("clean")
        agents.advance()
        self.assertEqual(self.posts, [])  # held only now
        with mock.patch.object(agents, "HELD", 0):
            agents.advance()
            agents.advance()
        self.assertEqual(["LOS8-1 is Backlog" in one["text"] for one in self.posts], [True])

    def released(self, **more):
        """LOS8-9 is released and nobody has it; LOS8-1 to 30 are in Jira."""
        self.built("Only words.")
        self.unknown = "not_found"
        self.jira["LOS8-9"].update({"status": "Agent Go", **more})
        for _ in range(8):
            agents.advance()
        self.assertEqual([name for name in self.tasks() if "LOS8-9" in name], [])  # whoever released it may still name a builder
        begun = agents.time.time() - agents.SETTLED
        seen = agents.read(agents.STATE / "released.json")
        agents.write(agents.STATE / "released.json", dict(seen, since={n: begun for n in seen["since"]}))
        agents.advance()

    def test_a_released_ticket_without_a_builder_starts_one_once(self):
        self.released()
        for _ in range(3):
            agents.advance()
        self.assertEqual(self.tasks(), {"build-LOS8-9-1": "vsc-cc2"})
        self.ends("build-LOS8-9-1", "S", "All done.")  # no [built] line: the same chat is asked for it
        self.assertIn("[built NUMBER REVISION]", agents.read(agents.task_path("build-LOS8-9-1"))["text"])
        self.ends("build-LOS8-9-1", "S", "[blocked the sample file is missing]")
        agents.advance()
        self.assertEqual(len(self.tasks()), 1)
        self.assertEqual(["VSC-CC2 is blocked: the sample file is missing" in one["text"] for one in self.posts], [True])
        agents.again("build-LOS8-9-1")
        agents.advance()
        self.assertEqual(agents.read(agents.task_path("build-LOS8-9-1"))["state"], "sent")  # back to the same chat

    def test_a_builder_that_never_took_it_or_stopped_is_replaced_once(self):
        self.released()
        with mock.patch.object(agents, "TAKE_BY", -1):
            for _ in range(4):
                agents.advance()
        self.assertEqual((len(self.tasks()), len(set(self.tasks().values()))), (2, 2))
        self.assertEqual(["2 chats did not take LOS8-9" in one["text"] for one in self.posts], [True])
        self.setUp()
        self.released()
        agents.take("build-LOS8-9-1", "S")
        self.event("SessionEnd", "S", "claude")
        agents.write(agents.task_path("build-LOS8-9-1"), dict(agents.read(agents.task_path("build-LOS8-9-1")), state="stopped"))
        agents.advance()
        agents.advance()
        self.assertEqual((len(self.tasks()), len(set(self.tasks().values()))), (2, 2))  # its ticket goes to another chat

    def test_a_released_ticket_that_is_not_ready_or_already_begun_starts_nothing_and_says_why(self):
        for change, why in (({"blocked_by": ["LOS8-2"]}, "waits for LOS8-2"), ({"created": "2026-12-25T12:59:00.000-0600"}, "before the approval check"), ({"type": "Bug"}, "")):
            with self.subTest(change=change):
                self.setUp()
                self.released(**change)
                self.assertEqual(self.tasks(), {})
                self.assertIn(why, agents.read(agents.STATE / "released.json")["why"].get("9", ""))
        self.setUp()
        with mock.patch.object(agents, "github", lambda *_: [{"title": "LOS8-9: x"}]), mock.patch.object(agents, "SETTLED", 0):
            self.assertEqual(agents.launch("LOS8-9", False), "it has an open pull request")

    def reopened(self):
        return [path.stem for path in (agents.STATE / "tasks").glob("reopen-*.json")]

    def test_a_released_ticket_that_changed_or_is_gone_or_past_due_or_done_without_proof_is_told_once(self):
        self.released(due="2000-01-01", text_sha256="1")
        self.assertEqual(sum("was due 2000-01-01" in one["text"] for one in self.posts), 1)
        self.jira["LOS8-9"]["text_sha256"] = "2"
        agents.advance()
        agents.advance()
        self.assertEqual(sum("its text changed" in one["text"] for one in self.posts), 1)
        self.assertIn("changed after it was released", agents.not_ready("LOS8-9", "vsc-cc2"))
        self.jira["LOS8-2"]["status"] = "Done"  # released, and closed by hand
        del self.jira["LOS8-9"]
        agents.advance()
        agents.advance()
        self.assertEqual([name[:13] for name in self.reopened()], ["reopen-LOS8-2"])
        for words in ("LOS8-9 was released and is no longer", "LOS8-2 is Done in Jira without"):
            self.assertEqual(sum(words in one["text"] for one in self.posts), 1, words)

    def test_a_conflict_or_red_or_missing_checks_go_to_the_builder_with_the_reason(self):
        for change, why in (({"mergeable": "CONFLICTING"}, "merge conflict"), ({"statusCheckRollup": [{"conclusion": "FAILURE", "name": "tests"}]}, "checks failed: tests"),
                            ({"statusCheckRollup": [], "updatedAt": "2026-12-31T00:00:00Z"}, "ran no check")):
            with self.subTest(why=why):
                self.setUp()
                self.built()
                self.pr.update(change)
                self.verdict("clean")
                self.assertIn(why, agents.read(agents.task_path("fix-7-aaaaaaaaaaaa-1"))["text"])

    def test_an_old_commit_that_was_only_now_pushed_is_not_missing_its_checks(self):
        old, new = "2026-12-31T00:00:00Z", agents.time.strftime("%Y-%m-%dT%H:%M:%SZ", agents.time.gmtime())
        self.assertEqual(agents.blocker({"statusCheckRollup": [], "commits": [{"committedDate": old}], "updatedAt": new}), "")

    def test_the_gateway_key_may_ask_for_one_look_at_the_delivery_line(self):
        self.assertEqual(agents.gateway("advance", ""), ("advance_started", 0))
        self.assertEqual(agents.subprocess.Popen.call_args.args[0][-1], "advance")

    def test_open_chats_look_again_every_thirty_seconds_and_only_one_of_them(self):
        for _ in range(3):
            agents.recheck()
        self.assertEqual([call.args[0][-1] for call in agents.subprocess.Popen.call_args_list], ["advance"])
        agents.write(agents.STATE / "rechecked.json", {"at": agents.time.time() - agents.ROUND})
        agents.recheck()
        self.assertEqual(agents.subprocess.Popen.call_count, 2)

    def test_a_reviewer_is_independent_and_one_that_never_starts_is_replaced(self):
        self.built(commits=[{"committedDate": "2099-01-01T00:00:00Z", "authors": [{"name": "ORCA-CC1"}]}])
        self.assertEqual(self.tasks(), {"review-7-aaaaaaaaaaaa-1": "vsc-cc2"})  # ORCA-CC1 is on a commit
        self.pr["commits"][0]["authors"] = []
        with mock.patch.object(agents, "TAKE_BY", -1):
            agents.advance()
        self.assertEqual(self.tasks()["review-7-aaaaaaaaaaaa-2"], "orca-cc1")
        with mock.patch.object(agents, "TAKE_BY", -1):
            agents.advance()
        self.assertEqual((len(self.tasks()), agents.due()), (2, []))  # two tries, then it stops and says so
        self.assertIn("did not finish", agents.reply("build-1")[0])

    def test_with_no_free_reviewer_the_task_waits_for_the_next_event_and_the_off_switch_holds_it(self):
        with mock.patch.object(agents, "reviewers", return_value=[]):
            self.built()
        self.assertIn("waiting: no idle independent chat", agents.reply("build-1")[0])
        home = agents.STATE / "home"
        agents.write(home / ".lifeos" / "agent-start" / "DISABLED", {})
        with mock.patch.object(agents.Path, "home", return_value=home):
            agents.advance()
        self.assertEqual(self.tasks(), {})
        agents.advance()
        self.assertEqual(len(self.tasks()), 1)

    def test_off_switch_names_the_hold_and_resumes_the_review_when_removed(self):
        home = agents.STATE / "home"
        disabled = home / ".lifeos" / "agent-start" / "DISABLED"
        disabled.parent.mkdir(parents=True)
        disabled.touch()
        with mock.patch.object(agents.Path, "home", return_value=home):
            self.built()
            self.assertIn("Next stage: held: the off switch is on", agents.reply("build-1")[0])
            self.assertEqual(self.tasks(), {})
            disabled.unlink()
            self.event("Stop", "A")
            agents.advance()  # the hook starts the separate stage runner after it returns
            self.assertEqual(self.tasks(), {"review-7-aaaaaaaaaaaa-1": "orca-cc1"})

    def test_jira_holds_a_stage_that_is_not_released_blocked_unapproved_or_unread_and_only_that_task(self):
        for change, word in (({"status": "Backlog"}, "Backlog in Jira, not released"), ({"key": "LOS8-3"}, "not its Jira record"), ({"blocked_by": ["LOS8-5"]}, "LOS8-5 could not be read"),
                             ({"blocked_by": ["LOS8-2"]}, "waits for LOS8-2, which is In Progress"), (None, "could not be read in Jira (source_unavailable)"), ("no approval", "did not pass"),
                             ({"provenance": {"source": "jira", "key": "LOS8-1", "fetched_at": "Dec 01 2026, 01:00 PM CT"}}, "not a fresh one")):
            with self.subTest(word=word):
                self.setUp()
                with mock.patch.object(agents, "reviewers", return_value=[]):
                    self.built()
                was = self.jira.pop("LOS8-1")
                if change == "no approval":
                    self.passes.remove("LOS8-1")
                if change is not None:
                    self.jira["LOS8-1"] = {**was, **(change if isinstance(change, dict) else {})}
                agents.advance()
                self.says_why("held: ", word)
                self.assertEqual((self.tasks(), len(agents.due())), ({}, 1))
                self.assertEqual(self.send("other-1", "LOS8-2", "vsc-cc2"), "sent vsc-cc2 other-1")  # other work goes on
                self.jira["LOS8-1"] = was
                self.passes.add("LOS8-1")
                agents.advance()
                self.assertIn("review-7-aaaaaaaaaaaa-1", self.tasks())

    def test_a_clean_verdict_passes_only_when_the_revision_runs_before_and_after_the_test(self):
        for runs, word, waits in (((False, "the test target runs another one"), "stopped: the verdict is clean, but", 0), ((None, "HTTP 503"), "held: HTTP 503", 1)):
            with self.subTest(word=word):
                self.setUp()
                self.merged()
                self.runs = runs
                self.verdict("clean", "proof-7-bbbbbbbbbbbb-1", revision="b" * 12)
                self.says_why(word)
                self.assertEqual((len(self.tasks()), len(agents.due())), (3, waits))
        self.setUp()
        with mock.patch.object(agents, "hand", side_effect=agents.hand) as hand:
            self.built()
            self.verdict("clean")
            self.pr.update(state="MERGED", mergeCommit={"oid": self.MERGE})
            self.runs = (False, "not deployed")
            self.ends("land-7-aaaaaaaaaaaa-1", "A", "Merged.")
            self.assertEqual([call.args[2] for call in hand.call_args_list], ["review", "land"])  # no proof of what does not run

    def test_a_clean_verdict_about_an_older_release_is_asked_once_more(self):
        self.merged()
        for task, runs, word in (("proof-7-bbbbbbbbbbbb-1", "release 2", "proof-7-bbbbbbbbbbbb-again-1 with"), ("proof-7-bbbbbbbbbbbb-again-1", "release 3", "it is about release 2, and now release 3")):
            self.runs = (True, runs)
            self.verdict("clean", task, revision="b" * 12)
            self.says_why(word)
        self.assertEqual((len(self.tasks()), agents.due()), (4, []))

    def test_a_ticket_closes_only_when_the_proof_passes_every_line_of_its_list(self):
        listed, close = {"count": 2, "sha256": "f" * 64}, "close-7-bbbbbbbbbbbb-1"
        for lines, now, word in (
                ("[line 1 PASS] saw one\n[line 2 PASS] saw two", listed, ""), ("[line 1 PASS] saw one", listed, "line 2"), ("[line 1 FAIL] saw one\n[line 2 NOT RUN] saw two", listed, "line 1, 2"),
                ("[line 1 PASS] saw one\n[line 2 PASS]", listed, "line 2"), ("[line 1 PASS] saw one\n[line 1 FAIL] saw two\n[line 2 PASS] saw two", listed, "line 1"),
                ("[line 1 PASS] what you  saw and where. PASS needs what you saw\n[line 2 PASS] saw two", listed, "line 1"),
                ("[line 1 PASS] saw one\n[line 2 PASS] saw two", {"count": 2, "sha256": "e" * 64}, "not about the Done when list of LOS8-1 as it is now"),
                ("[line 1 PASS] saw one\n[line 2 PASS] saw two", {"count": 0, "sha256": None, "why": "two_headings"}, "cannot close by itself: it has more than one heading")):
            for status in ("Done", "In Progress"):
                with self.subTest(lines=lines, now=now, status=status), mock.patch.object(agents, "send_back") as told:
                    self.setUp()
                    self.merged()
                    proof = agents.read(agents.task_path("proof-7-bbbbbbbbbbbb-1"))["text"]
                    self.assertIn(f"LOS8-1 has 2 lines under Done when (sha256 {'f' * 64})", proof)
                    self.verdict("clean", "proof-7-bbbbbbbbbbbb-1", revision="b" * 12, lines=lines)
                    self.assertEqual("Leave the ticket open" in agents.read(agents.task_path(close))["text"], "line" in word and "as it is" not in word)
                    self.jira["LOS8-1"].update(status=status, done_when=now)
                    told.reset_mock()
                    self.ends(close, "A", f"[ticket LOS8-1 {status}]\n[next LOS8-9]")
                    self.says_why(word, f"stays open as {status}" if status != "Done" else "does not count" if word else "next-7")
                    self.assertEqual((len(self.tasks()), sum("-stage" in str(call) for call in told.call_args_list)), (5 if status == "Done" and not word else 4, int(bool(word))))

    def test_the_task_itself_holds_no_answer_to_a_line(self):
        self.merged()
        text = agents.read(agents.task_path("proof-7-bbbbbbbbbbbb-1"))["text"]
        self.assertEqual([found for n in range(len(text)) if (found := agents.LINE.match(text, n))], [])

    def test_every_stage_that_an_older_connector_left_goes_on_or_says_why_not(self):
        a, b, c, closed = "a" * 12, "b" * 12, "c" * 12, "LOS8-1 is Done in Jira, not released"
        built, land, first, asked, close, following = f"review-7-{a}-1", f"land-7-{a}-1", f"proof-7-{b}-1", f"proof-7-{b}-lines-1", f"close-7-{b}-1", f"next-7-{b}"
        for at, status, runs, goes_on, then in (  # -> the task that starts, or why none does; for a proof of the lines alone, what follows it
                ("build-1", "In Progress", "1", built, ""), ("build-1", "Done", "1", closed, built), (built, "In Progress", "1", land, ""), (built, "Done", "1", closed, land),
                (f"fix-7-{a}-1", "In Progress", "1", f"review-7-{c}-1", ""), (f"fix-7-{a}-1", "Done", "1", closed, f"review-7-{c}-1"),
                (land, "In Progress", "1", first, ""), (land, "Done", "1", closed, first),
                (first, "In Progress", "1", asked, f"close-7-{b}-lines-1 with"), (first, "In Progress", "2", asked, f"close-7-{b}-lines-1 with"), (first, "Done", "1", asked, "no single next ticket was named"),
                (close, "In Progress", "1", "stays open as In Progress", ""), (close, "Done", "1", asked, following), (close, "Done", "2", asked, following), (following, "Done", "1", "", "")):
            with self.subTest(at=at, status=status, runs=runs):
                self.setUp()
                with mock.patch.object(agents, "reviewers", return_value=[]) if at == "build-1" else agents.nullcontext():
                    self.built()
                steps = {"build-1": lambda: agents.advance(), built: lambda: self.verdict("problems" if at.startswith("fix") else "clean"),
                         f"fix-7-{a}-1": lambda: (self.pr.update(headRefOid="c" * 40), self.ends(f"fix-7-{a}-1", "A", f"[built 7 {c}]")),
                         land: lambda: (self.pr.update(state="MERGED", mergeCommit={"oid": self.MERGE}), self.ends(land, "A", "Merged.")),
                         first: lambda: self.verdict("clean", first, revision=b, lines="" if at == first else "[line 1 PASS] saw one\n[line 2 PASS] saw two"),
                         close: lambda: self.ends(close, "A", f"[ticket LOS8-1 {self.jira['LOS8-1']['status']}]\n[next LOS8-9]"), following: lambda: self.ends(following, "A", "Nothing to build.")}
                self.runs = (True, "it runs 1")
                for name in () if at == "build-1" else (built, f"fix-7-{a}-1") if at.startswith("fix") else (built, land, first, close, following):
                    if name == at:
                        break
                    if name == close:
                        self.jira["LOS8-1"]["status"] = "Done"
                    steps[name]()
                if at not in ("build-1", following):
                    self.older(at)
                before = self.tasks()
                if at != "build-1":
                    agents.advance()  # open: its chat still works on it
                    self.assertEqual(self.tasks(), before)
                self.jira["LOS8-1"]["status"], self.runs = status, (True, f"it runs {runs}")
                steps[at]()
                self.says_why(goes_on)
                if goes_on == closed:  # no work starts on a closed ticket; it goes on when the ticket is open again
                    self.assertEqual(self.tasks(), before)
                    self.jira["LOS8-1"]["status"] = "In Progress"
                    agents.advance()
                    self.assertIn(then, self.tasks())
                elif goes_on == asked:
                    text = agents.read(agents.task_path(asked))["text"]
                    for part in ("already found clean on: it runs 1. ", "Do not test that again" if runs == "1" else "test it there again", "2 lines under Done when"):
                        self.assertIn(part, text)
                    self.verdict("clean", asked, revision=b)
                    self.says_why(then)
                    self.assertEqual(f"close-7-{b}-lines-1" in self.tasks(), status != "Done")
                else:
                    self.assertEqual(len(self.tasks()) - len(before), int(goes_on in self.tasks()) if goes_on else 0)

    def test_an_open_line_of_a_ticket_that_is_done_already_starts_nothing(self):
        self.proved()
        self.older("close-7-bbbbbbbbbbbb-1")
        self.jira["LOS8-1"]["status"] = "Done"
        self.ends("close-7-bbbbbbbbbbbb-1", "A", "[ticket LOS8-1 Done]\n[next LOS8-9]")
        self.verdict("clean", "proof-7-bbbbbbbbbbbb-lines-1", revision="b" * 12, lines="[line 1 PASS] saw one")
        self.says_why("stopped: LOS8-1 is Done in Jira, but that does not count: not proven of its Done when list: line 2")
        self.assertEqual((len(self.tasks()), agents.due()), (5, []))

    def test_a_gateway_that_refuses_the_question_is_waited_for_and_never_a_stop(self):
        self.old_gateway = True
        self.built()
        self.verdict("clean")
        self.pr.update(state="MERGED", mergeCommit={"oid": self.MERGE})
        self.ends("land-7-aaaaaaaaaaaa-1", "A", "Merged.")
        for last, following in (("land-7-aaaaaaaaaaaa-1", "proof-7-bbbbbbbbbbbb-1"), ("proof-7-bbbbbbbbbbbb-1", "close-7-bbbbbbbbbbbb-1"), ("close-7-bbbbbbbbbbbb-1", f"next-7-{'b' * 12}")):
            self.old_gateway = True
            if last.startswith("proof"):
                self.verdict("clean", last, revision="b" * 12)
            elif last.startswith("close"):
                self.jira["LOS8-1"]["status"] = "Done"
                self.ends(last, "A", "[ticket LOS8-1 Done]\n[next LOS8-9]")
            self.says_why("held: the live Edge Gateway cannot read a Done when list yet")
            task = agents.read(agents.task_path(last))
            agents.write(agents.task_path(last), dict(task, last_turn_at=task["last_turn_at"] - 2 * agents.TAKEN_MAX))  # two days later
            agents.advance()
            self.assertNotIn(following, self.tasks())
            self.old_gateway = False
            agents.advance()
            self.assertIn(following, self.tasks())

    def test_a_ticket_without_one_list_is_built_reviewed_merged_and_proven_all_the_same(self):
        self.built()
        self.jira["LOS8-1"]["done_when"] = {"count": 0, "sha256": None, "why": "no_heading"}
        self.verdict("clean", lines="")
        self.pr.update(state="MERGED", mergeCommit={"oid": self.MERGE})
        self.ends("land-7-aaaaaaaaaaaa-1", "A", "Merged.")
        self.assertIn("no lines to answer", agents.read(agents.task_path("proof-7-bbbbbbbbbbbb-1"))["text"])
        self.verdict("clean", "proof-7-bbbbbbbbbbbb-1", revision="b" * 12, lines="")
        self.assertIn("Leave the ticket open and say why on it: LOS8-1 cannot close by itself", agents.read(agents.task_path("close-7-bbbbbbbbbbbb-1"))["text"])

    def test_a_feature_ticket_is_closed_by_nobody_before_its_check_passed_and_goes_on_by_itself_after_it(self):
        self.merged()
        proof, lines, close = (f"{name}-7-{'b' * 12}" for name in ("proof", "proof", "close"))
        agents.task_path(f"{proof}-1").unlink()
        none = {"count": 0, "sha256": None, "why": "no_feature_result"}
        self.jira["LOS8-1"]["done_when"] = none
        land = agents.task_path("land-7-aaaaaaaaaaaa-1")
        agents.write(land, dict(agents.read(land), flow_due=True, flow_next=""))
        agents.advance()
        self.assertIn("no feature check has passed on the live release", agents.read(agents.task_path(f"{proof}-1"))["text"])
        self.verdict("clean", f"{proof}-1", revision="b" * 12, lines="")
        self.says_why("held: LOS8-1 cannot close by itself: it is a feature, and no feature check has passed")
        self.assertFalse([name for name in self.tasks() if name.startswith("close")])
        del self.jira["LOS8-1"]["done_when"]
        agents.advance()
        self.assertIn("2 lines under Done when", agents.read(agents.task_path(f"{lines}-lines-1"))["text"])
        self.verdict("clean", f"{lines}-lines-1", revision="b" * 12)
        self.jira["LOS8-1"].update(status="Done", done_when=none)  # a newer release, without a check of its own
        self.ends(f"{close}-lines-1", "A", "[ticket LOS8-1 Done]\n[next LOS8-9]")
        self.says_why("stopped: LOS8-1 is Done in Jira, but that does not count: LOS8-1 cannot close by itself: it is a feature")

    def test_a_ticket_with_neither_label_is_held_and_nothing_closes_it(self):
        self.merged()
        proof = f"proof-7-{'b' * 12}"
        agents.task_path(f"{proof}-1").unlink()
        self.jira["LOS8-1"]["done_when"] = {"count": 0, "sha256": None, "why": "no_feature_label"}
        land = agents.task_path("land-7-aaaaaaaaaaaa-1")
        agents.write(land, dict(agents.read(land), flow_due=True, flow_next=""))
        agents.advance()
        self.assertIn("neither the label feature nor the label no-feature", agents.read(agents.task_path(f"{proof}-1"))["text"])
        self.verdict("clean", f"{proof}-1", revision="b" * 12, lines="")
        self.says_why("held: LOS8-1 cannot close by itself: it carries neither the label feature nor the label no-feature")
        self.assertFalse([name for name in self.tasks() if name.startswith("close")])
        del self.jira["LOS8-1"]["done_when"]  # a person has added the label
        agents.advance()
        self.assertIn("2 lines under Done when", agents.read(agents.task_path(f"proof-7-{'b' * 12}-lines-1"))["text"])

    def test_a_feature_ticket_that_waits_for_its_check_goes_on_after_two_more_releases(self):
        self.merged()
        proof = f"proof-7-{'b' * 12}"
        agents.task_path(f"{proof}-1").unlink()
        self.jira["LOS8-1"]["done_when"] = {"count": 0, "sha256": None, "why": "no_feature_result"}
        land = agents.task_path("land-7-aaaaaaaaaaaa-1")
        agents.write(land, dict(agents.read(land), flow_due=True, flow_next=""))
        agents.advance()
        self.verdict("clean", f"{proof}-1", revision="b" * 12, lines="")
        self.says_why("held: LOS8-1 cannot close by itself: it is a feature")
        for release in ("it runs 2", "it runs 3"):  # released again while it waits: that is no stop
            self.runs = (True, release)
            agents.advance()
            self.says_why("held: LOS8-1 cannot close by itself: it is a feature")
        del self.jira["LOS8-1"]["done_when"]  # its check has passed on the live release
        agents.advance()
        self.assertIn(f"{proof}-again-1", self.tasks())  # it tests the release that runs now, once: no stop

    def test_only_a_close_that_jira_confirms_starts_the_next_ticket_and_only_a_ready_one(self):
        for status, said, change, word, waits in (
                ("In Progress", "[ticket LOS8-1 Done]\n[next LOS8-9]", {}, "is In Progress in Jira, not Done", 0), ("Done", "Closed.\n[next LOS8-9]", {}, "does not name the status", 0),
                ("Done", "[ticket LOS8-2 Done]\n[next LOS8-9]", {}, "does not name the status", 0), ("In Progress", "[ticket LOS8-1 In Progress]\n[next LOS8-9]", {}, "stays open", 0),
                (None, "[ticket LOS8-1 Done]\n[next LOS8-9]", {}, "could not be read in Jira", 1), ("Done", "[ticket LOS8-1 Done]\n[next LOS8-9]", {"status": "Backlog"}, "LOS8-9 is Backlog", 1),
                ("Done", "[ticket LOS8-1 Done]\n[next LOS8-9]", {"blocked_by": ["LOS8-2"]}, "LOS8-9 waits for LOS8-2", 1),
                ("Done", "[ticket LOS8-1 Done]\n[next LOS8-9]", {"open_steps": 2}, "but 2 of its own steps are open", 1)):
            with self.subTest(status=status, said=said, change=change):
                self.setUp()
                self.proved()
                self.jira["LOS8-1" if "open_steps" in change else "LOS8-9"].update(change)
                self.jira["LOS8-1"]["status"] = status
                if not status:
                    del self.jira["LOS8-1"]
                self.ends("close-7-bbbbbbbbbbbb-1", "A", said)
                if "not" in word and "read" not in word:
                    self.given_up("close-7-bbbbbbbbbbbb-1", "A", said)
                self.says_why(word)
                self.assertEqual((len(self.tasks()), len(agents.due())), (4, waits))

    def test_a_new_ticket_needs_an_approval_proven_to_be_jims_once_a_key_is_set_and_a_running_one_is_not_stopped(self):
        no = lambda reason: {"proven": False, "reason": reason}
        for proof, word in ((no("no_event"), "names no signed approval"), (no("not_his_key"), "not signed with Jim's"), (no("not_exact"), "does not say exactly yes"),
                            (no("other_ticket"), "about another ticket"), (no("withdrawn"), "takes it back"), (no("unreadable"), "could not check it"), (no(["x"]), "could not check it"),
                            (None, "could not check it"), ({"proven": "yes"}, "could not check it"), (no("no_key_set"), ""), ({"proven": True, "reason": None}, "")):  # fmt: skip
            with self.subTest(proof=proof):
                self.setUp()
                self.approval = proof
                self.proved()  # LOS8-1 runs: review, merge, proof and close come all the same
                self.jira["LOS8-1"]["status"] = "Done"
                self.ends("close-7-bbbbbbbbbbbb-1", "A", "[ticket LOS8-1 Done]\n[next LOS8-9]")
                started = f"next-7-{'b' * 12}"
                self.assertEqual(started in self.tasks(), not word)
                self.says_why(f"held: LOS8-1 is Done; the next one did not start: the approval of LOS8-9 is not proven to be Jim's: " if word else f"finished: {started} with", word)
                said = agents.reply("build-1")[0].count("no approval key is set yet")
                self.assertEqual(said, int(proof == no("no_key_set")))  # once, not at every stage
                if word:  # it goes on by itself when the approval is there
                    self.approval = {"proven": True, "reason": None}
                    agents.advance()
                    self.assertIn(started, self.tasks())

    def test_what_runs_is_read_from_the_installed_file_and_the_health_answer(self):
        home, revision, other = agents.STATE / "home", "b" * 40, "c" * 40
        (home / ".lifeos" / "bin").mkdir(parents=True)
        program = home / ".lifeos" / "bin" / "v8_agents.py"
        with zipfile.ZipFile(program, "w") as parts:
            parts.writestr("connector/agents.py", "x\n")
        agents.write(home / ".v8" / "ship.env", {})
        (home / ".v8" / "ship.env").write_text("V8_TEST_HOST=box\n")
        good = "587be6b4c3f93f93c489c0111bba5596147a26cb"  # git's checksum of "x"
        for path, main, answer, want in (  # `main`: what the merge holds
                ("connector/agents.py", {"connector/agents.py": good}, "", True), ("connector/agents.py", {"connector/agents.py": other}, "", False),
                ("connector/agents.py", None, "", None), ("connector/agents.py", {"connector/agents.py": good}, None, None),
                ("connector/new.py", {"connector/new.py": good}, "", False), ("connector/old.py", {"connector/agents.py": good}, "", True),  # taken away by this change
                ("connector/new.txt", {"connector/new.txt": good}, "", False)):
            with self.subTest(path=path, main=main, answer=answer), mock.patch.object(agents.Path, "home", return_value=home), \
                 mock.patch.object(agents, "tree", return_value=main), mock.patch.object(agents, "ran", return_value=answer):
                self.assertIs(agents.running({"files": [{"path": path}], "changedFiles": 1}, revision)[0], want)
        program.write_text("x\n")  # the one file of before the parts
        with mock.patch.object(agents.Path, "home", return_value=home), mock.patch.object(agents, "tree", return_value={"connector/agents.py": good}):
            self.assertIs(agents.running({"files": [{"path": "connector/agents.py"}], "changedFiles": 1}, revision)[0], False)
        def health(code=200, sha=revision):
            return json.dumps({"ok": True, "sha": sha}) + f"\n{code}"
        for path, fields, answer, want in (
                ("docs/x.md", {}, health(), False), ("smoke/app.py", {}, health(), True), ("smoke/app.py", {}, health(503), None),
                ("smoke/app.py", {}, None, None), ("smoke/app.py", {}, health(sha="b" * 12), None), ("smoke/app.py", {"status": "diverged"}, health(sha=other), False),
                ("smoke/app.py", {}, health(sha=other), False), ("smoke/app.py", {"status": "ahead"}, health(sha=other), True),
                ("deploy/new.sh", {}, health(), False), (".codex/config.toml", {}, health(), False)):
            with self.subTest(path=path, fields=fields, answer=answer), mock.patch.object(agents.Path, "home", return_value=home), mock.patch.object(agents, "ORCA_REPO", home), \
                 mock.patch.object(agents, "github_field", lambda _, field: [{"path": path, "sha": "1"}] if field == "tree" else fields.get(field)), \
                 mock.patch.object(agents, "ran", lambda command, *_: f"/x/releases/{revision}\n1" if "hash-object" in command[-1] else answer):
                self.assertIs(agents.running({"files": [{"path": path}], "changedFiles": 1}, revision)[0], want)
        self.assertIsNone(agents.running({"files": [{"path": "smoke/app.py"}], "changedFiles": 2}, revision)[0])

    def test_a_change_is_live_only_where_every_place_that_runs_its_files_holds_their_content(self):
        revision, later = "b" * 40, "c" * 40
        load, todo, fixer = "brain/load.py", "gateway/files/lifeos/platform/todoist_governed.py", "notion/fixer.py"  # as pull requests 154 and 145
        after, before = {load: "new", todo: "new", fixer: "new"}, {load: "old", fixer: "old"}
        now = {"lifeos-buzz-mcp": "new", "lifeos-graph-refresh": "new", "lifeos-notion-fixer": "new"}
        def running(path, live=revision, status="ahead", ran_after=900, **there):
            there = {**now, **{f"lifeos-{name.replace('_', '-')}": value for name, value in there.items()}}
            def server(command):
                place = next(name for name in now if f"/opt/{name}/" in command)
                times = f"\n1000\n{1000 + ran_after}" if "stat -c" in command else ""
                return None if there[place] is None else f"/opt/{place}/releases/x-{live[:7]}" + (f"\n{there[place]}" if "hash-object" in command else "") + times
            def github(where, field):
                return status if field == "status" else [{"path": name, "sha": sum_} for name, sum_ in (before if "%5E1" in where else after).items()]
            with mock.patch.object(agents, "server", server), mock.patch.object(agents, "live_gateway", return_value=(live, "")), \
                 mock.patch.object(agents, "github_field", github), mock.patch.object(agents, "test_target") as target:
                said = agents.running({"files": [{"path": path}, {"path": "tests/x.py"}], "changedFiles": 2}, revision)
                target.assert_not_called()
                return said
        for path, change, want, word in (
                (load, {}, True, "the four-hour refresh, release bbbbbbb"), (load, {"graph_refresh": "old"}, False, "the four-hour refresh runs bbbbbbb, where brain/load.py is as it was before"),
                (load, {"ran_after": 300}, None, "has not run since it was switched"), (load, {"graph_refresh": None}, None, "the four-hour refresh could not be read"),
                (todo, {}, True, "the live Edge Gateway"), (todo, {"live": later}, True, later), (todo, {"live": later, "status": "diverged"}, False, "not known to hold"),
                (todo, {"live": later, "buzz_mcp": "gone"}, False, "is as it was before"),  # taken back by a later commit
                (todo, {"live": later, "buzz_mcp": "newer"}, True, "changed again since, so test that this change still works there: " + todo),
                (fixer, {}, True, "the nightly Notion cleanup"), (fixer, {"notion_fixer": "old"}, False, "as it was before"), ("gateway/base.txt", {"buzz_mcp": "gone"}, True, "the live Edge Gateway")):
            with self.subTest(path=path, change=change):
                there, live = running(path, **change)
                self.assertIs(there, want, live)
                self.assertIn(word, live)
        files = [str(path.relative_to(Path(agents.__file__).parents[1])) for top in ("brain", "gateway", "notion", "deploy", "smoke") for path in (Path(agents.__file__).parents[1] / top).rglob("*") if path.is_file() and "__pycache__" not in path.parts]
        self.assertEqual([name for name in files if not agents.places(name)], [])  # a new file needs its place in RUNS

    def test_the_live_gateway_names_its_release_over_the_bridge(self):
        revision = "b" * 40
        with mock.patch.object(agents, "edge", return_value=({"server": {"release": "c" * 12}}, "")):
            self.assertIn("names no full commit", agents.live_gateway()[1])
        home, answer = agents.STATE / "home", {"result": {"content": [{"text": json.dumps({"ok": True, "data": {"server": {"release": revision}}})}]}}
        agents.write(home / ".claude.json", {"mcpServers": {"lifeos-buzz": {"command": "python3", "args": ["/x/lifeos_mcp_stdio.py"]}}})
        with mock.patch.object(agents.Path, "home", return_value=home), mock.patch.object(agents, "ran", return_value=json.dumps(answer)) as ran:
            self.assertEqual(agents.live_gateway(), (revision, ""))
        self.assertEqual(json.loads(ran.call_args.kwargs["input"])["params"], {"name": "buzz_capabilities", "arguments": {}})
        no = {"ok": False, "contract": "1.0", "error": "invalid_argument", "unexpected": ["done_when"], "allowed": "ticket?, proposed?, workspace?"}  # as release 40c7951 said it
        with mock.patch.object(agents.Path, "home", return_value=home), mock.patch.object(agents, "ran", return_value=json.dumps({"result": {"isError": True, "content": [{"text": json.dumps(no)}]}})):
            self.assertIn("cannot read a Done when list yet", agents.listed_now("LOS8-1")[1])

    def test_a_merged_gateway_change_waits_for_its_release_and_an_early_proof_is_asked_once_more(self):
        first, second, gateway = "proof-7-bbbbbbbbbbbb-1", "proof-7-bbbbbbbbbbbb-again-1", {"files": [{"path": "brain/text.py"}]}
        old, new = ((True, f"the live Edge Gateway, release {n}; the four-hour refresh, release 1") for n in (1, 2))
        self.built(**gateway)
        self.verdict("clean")
        self.pr.update(state="MERGED", mergeCommit={"oid": self.MERGE})
        self.runs = (False, "the live Edge Gateway runs another one")
        self.ends("land-7-aaaaaaaaaaaa-1", "A", "Merged.")
        self.says_why("held: the live Edge Gateway runs another one")
        land = agents.read(agents.task_path("land-7-aaaaaaaaaaaa-1"))
        agents.write(agents.task_path("land-7-aaaaaaaaaaaa-1"), dict(land, last_turn_at=land["last_turn_at"] - 2 * agents.TAKEN_MAX))  # a release two days later
        self.runs = old
        agents.advance()
        self.assertIn(first, self.tasks())
        self.verdict("not live", first, revision="b" * 12)
        self.assertNotIn(second, self.tasks())  # nothing newer runs yet
        self.says_why("held: not live yet")
        self.runs = new
        agents.advance()
        self.assertIn(second, self.tasks())
        self.verdict("not live", second, revision="b" * 12)
        self.assertEqual((len(self.tasks()), agents.due()), (4, []))  # once, never a third time
        self.says_why("stopped: ", "is not live")

        for told, started in (("the test target, HTTP 200 at 1", second), (new[1], "proof-7-bbbbbbbbbbbb-decided-1")):  # as pull requests 143 and 145; a real decision of Jim's
            with self.subTest(told=told):
                self.setUp()
                self.built(**gateway)
                self.verdict("clean")
                self.pr.update(state="MERGED", mergeCommit={"oid": self.MERGE})
                self.runs = (True, told)
                self.ends("land-7-aaaaaaaaaaaa-1", "A", "Merged.")
                with mock.patch.object(agents, "places", return_value={}):  # the older connector did not look at the place
                    self.verdict("held", first, revision="b" * 12)
                self.says_why("stopped: it needs a decision of Jim's")
                self.assertEqual(agents.again("proof-0"), ("refused not_stopped proof-0", 10))
                self.assertEqual(agents.again(first), (f"due {first}", 0))
                self.runs = new
                agents.advance()
                self.assertEqual((started in self.tasks(), len(self.tasks()), len(agents.due())), (True, 4, 1))

    RELEASE, whole = "release-7-bbbbbbbbbbbb-1", staticmethod(agents.unreleased)

    def unreleased(self, changed="gateway/x.grants.json", status="behind", runs=(False, "the live Edge Gateway runs an older one"), new=(), verdict="NONE"):
        """Merged, and the gateway runs a commit of before; `changed`: what main changed since, `new`: what that allows. APP-CC2 is open too."""
        agents.write(agents.STATE / "windows" / "app-cc2.json", {"name": "app-cc2", "kind": "claude", "session": "P", "pid": 5, "began": "then"})
        self.status, self.main, self.gap = status, "SUCCESS", self.whole
        def github(path, field):
            if field == "check_runs":
                return [{"conclusion": self.main}]
            return {"status": self.status, "sha": "c" * 40}.get(field) or [{"path": name, "sha": path[10:12] if name == changed else "1"} for name in ("gateway/x.grants.json", changed)]
        for patch in (mock.patch.object(agents, "github_field", github), mock.patch.object(agents, "on_server", lambda place, _: ("c" * 40, [], "")),
                      mock.patch.object(agents, "widened", lambda *_: new if new is None else list(new)),
                      mock.patch.object(agents, "server", lambda command: verdict if f"verdict /opt/lifeos-buzz-mcp/releases/{self.MERGE}" in command else "")):
            patch.start()
            self.addCleanup(patch.stop)
        self.built(files=[{"path": "gateway/x.grants.json"}])
        self.verdict("clean")
        self.pr.update(state="MERGED", mergeCommit={"oid": self.MERGE})
        self.runs = runs
        self.ends("land-7-aaaaaaaaaaaa-1", "A", "Merged.")

    def test_a_merge_that_needs_it_is_released_once_and_then_proven_by_another_chat(self):
        self.unreleased()
        agents.advance()  # a replay
        self.assertEqual((self.tasks()[self.RELEASE], len(self.tasks())), ("app-cc2", 3))
        self.assertIn(f"Release exactly commit {self.MERGE} (pull request 7, reviewed and merged) to the live Edge Gateway (it runs {'c' * 40}).",
                      agents.read(agents.task_path(self.RELEASE))["text"])
        self.runs = (True, "the live Edge Gateway, release b")
        self.ends(self.RELEASE, "P", "[release 7 bbbbbbbbbbbb live]")
        self.assertEqual(self.tasks()["proof-7-bbbbbbbbbbbb-1"], "orca-cc1")
        self.setUp()
        self.unreleased("gateway/files/x.py", verdict="PASS\n")
        self.assertIn(self.RELEASE, self.tasks())  # the lock's own PASS lets a change of brain/ go
        self.setUp()
        with mock.patch.object(agents, "live", lambda chat: bool(chat) and chat.get("name") != "app-cc2"), mock.patch.object(agents, "startable", lambda _: False):
            self.unreleased()
        self.assertEqual(self.tasks()[self.RELEASE], "vsc-cx1")  # APP-CC2's chat is closed: the builder, never the reviewer

    def test_a_change_of_the_brain_gets_a_real_data_run_and_is_released_only_on_the_locks_pass(self):
        run = "realrun-7-bbbbbbbbbbbb-1"
        for verdict, released in (("PASS", True), ("FAIL", False)):
            with self.subTest(verdict=verdict):
                self.setUp()
                self.unreleased("brain/text.py")
                self.assertEqual(self.tasks()[run], "app-cc2")
                self.assertNotIn(self.RELEASE, self.tasks())
                with mock.patch.object(agents, "server", lambda _: verdict):
                    self.ends(run, "P", "It passed.")  # its words decide nothing
                self.assertEqual(self.RELEASE in self.tasks(), released)

    def test_no_release_starts_while_the_releaser_works_or_any_open_task_speaks_of_one(self):
        for name, text, turns in (("app-cc2", "Read the log.", False), ("orca-cx4", "Roll back the gateway.", False), ("orca-cx4", "Switch the refresh to main.", False), ("", "", True)):
            with self.subTest(name=name, text=text):
                self.setUp()
                with mock.patch.object(agents, "turning", lambda chat: turns and chat.get("name") == "app-cc2"):
                    if name:
                        agents.write(agents.task_path("other-1"), {"task": "other-1", "name": name, "ticket": "LOS8-30", "session": "Z", "text": text,
                                                                   "state": "sent", "sent": agents.time.time()})
                    self.unreleased()
                    self.assertNotIn(self.RELEASE, self.tasks())
                    self.says_why("waiting: other-1 with" if name else "waiting: APP-CC2 is in a turn")
                agents.task_path("other-1").unlink(missing_ok=True)
                agents.advance()
                self.assertEqual(self.tasks()[self.RELEASE], "app-cc2")

    def test_more_access_is_named_and_less_is_not(self):
        row = {"id": "g-1", "actions": ["read"], "expires": "2027-03-31", "revoked": False}
        def more(**change):
            return agents.more({"grants": [row]}, {"grants": [{**row, **change}]})
        for change in ({}, {"revoked": True}, {"expires": "2027-01-31"}, {"actions": []}):
            self.assertEqual(more(**change), [])
        for change, name in (({"id": "g-2"}, "g-2"), ({"actions": ["read", "write"]}, "g-1 actions write"), ({"expires": "2027-04-01"}, "g-1 expires"),
                             ({"expires": None}, "g-1 expires"), ({"credential_ref": "x"}, "g-1 credential_ref")):
            self.assertEqual(more(**change), [f"grants {name}"])
        self.assertEqual(agents.more({"grants": [{**row, "revoked": True}]}, {"grants": [row]}), ["grants g-1 revoked"])
        self.assertEqual(agents.more({"grants": [row]}, {"grants": []}), [])
        self.assertEqual(agents.more({}, {"grants": []}), ["grants"])
        self.assertEqual(agents.more([{"name": "a summary", "kind": "read", "summary": "x"}], [{"name": "a summary", "kind": "publish", "summary": "y"}]), ["a summary kind"])

    def test_what_is_live_already_or_not_covered_or_not_green_starts_no_release(self):
        older = (False, "the live Edge Gateway runs an older one")
        for given, main, why in (({"runs": (True, "it runs")}, "", "proof-7-bbbbbbbbbbbb-1 with"), ({"status": "ahead"}, "", "held: the live Edge Gateway runs an older one"),
                                 ({"status": "diverged"}, "", "does not hold"), ({"new": ["grants g-1"]}, "", "needs Jim's yes, because it also brings grants g-1"),
                                 ({"new": None}, "", "could not be compared"), ({"runs": (None, "could not be read")}, "", "held: could not be read")):
            with self.subTest(given=given):
                self.setUp()
                self.unreleased(**{"runs": older, **given})
                self.assertNotIn(self.RELEASE, self.tasks())
                self.says_why(why)
        for path in ("connector/agents.py", "smoke/app.py", "notion/fixer.py"):
            self.assertIn("releases only", agents.unreleased({"files": [{"path": "brain/text.py"}, {"path": path}]}, self.MERGE)[1])
        self.setUp()
        with mock.patch.object(agents, "checks", side_effect=["green", "pending", "failed", "green"]):  # the pull request's, then main's
            self.unreleased()
            self.says_why("waiting: the checks of main")
            agents.advance()
            self.says_why("held: the checks of main")
            agents.advance()
        self.assertIn(self.RELEASE, self.tasks())

    def test_a_release_that_did_not_go_through_stops_the_line_until_it_is_live(self):
        older = (False, "the live Edge Gateway runs the old one again")
        for said, runs in (("[release 7 bbbbbbbbbbbb failed]", older), ("[release 7 bbbbbbbbbbbb live]", older), ("It is live.", (True, "it runs"))):
            with self.subTest(said=said):
                self.setUp()
                self.unreleased()
                self.runs = runs
                self.ends(self.RELEASE, "P", said)
                if said == "It is live.":
                    self.given_up(self.RELEASE, "P", said)
                self.says_why("stopped: " + ("it has no single [release] line" if said == "It is live." else "the release of bbbbbbbbbbbb did not go through"), runs[1])
                self.assertEqual((len(self.tasks()), agents.due()), (3, []))
                self.assertIn("held: " + self.RELEASE, agents.release_first({"pr": 8}))  # nothing newer follows by itself
                self.status = "ahead"
                self.assertEqual(agents.release_first({"pr": 8}), "")
                self.runs = (True, "it runs")  # repaired by hand
                agents.again(self.RELEASE)
                agents.advance()
                self.assertIn("proof-7-bbbbbbbbbbbb-1", self.tasks())

    def test_two_merges_at_once_are_released_one_after_the_other(self):
        self.unreleased()
        land = agents.read(agents.task_path("land-7-aaaaaaaaaaaa-1"))
        other = dict(self.pr, number=8, title="LOS8-2 y", headRefOid="d" * 40, mergeCommit={"oid": "e" * 40})
        agents.write(agents.task_path("land-8-dddddddddddd-1"), dict(land, task="land-8-dddddddddddd-1", ticket="LOS8-2", flow_due=True, flow_note="", flow_next="",
                                                                    flow=dict(land["flow"], pr=8, head="d" * 40)))
        second, note = "release-8-eeeeeeeeeeee-1", lambda: agents.read(agents.task_path("land-8-dddddddddddd-1"))["flow_note"]
        runs = {7: self.runs, 8: self.runs}
        with mock.patch.object(agents, "github", lambda _, number: other if number == "8" else self.pr), mock.patch.object(agents, "running", lambda pr, _: runs[pr["number"]]):
            agents.advance()
            self.assertEqual(note(), f"waiting: {self.RELEASE} with APP-CC2 comes first")
            runs[7] = None, "the refresh has not run since"
            self.ends(self.RELEASE, "P", "[release 7 bbbbbbbbbbbb live]")
            agents.advance()
            self.assertEqual(note(), f"waiting: what {self.RELEASE} did is not read yet")
            runs[7] = True, "it runs"
            agents.advance()
            agents.advance()
            self.assertEqual(note(), "waiting: proof-7-bbbbbbbbbbbb-1 with ORCA-CC1 comes first")
            self.assertNotIn(second, self.tasks())
            self.verdict("clean", "proof-7-bbbbbbbbbbbb-1", revision="b" * 12)
            self.assertEqual(self.tasks()[second], "app-cc2")

    def test_a_line_that_cannot_be_seen_on_the_running_system_stops_for_a_decision(self):
        self.merged()
        self.verdict("clean", "proof-7-bbbbbbbbbbbb-1", revision="b" * 12, lines="[line 1 PASS] saw one\n[line 2 HELD] no log of it")
        self.says_why("stopped: it needs a decision of Jim's")
        agents.again("proof-7-bbbbbbbbbbbb-1")
        agents.advance()
        self.assertIn("Line 2: no log of it", agents.read(agents.task_path("proof-7-bbbbbbbbbbbb-decided-1"))["text"])

    def test_a_held_verdict_is_asked_once_more_after_again_and_a_second_one_stops(self):
        for stage, revision in (("review", "a" * 12), ("proof", "b" * 12)):
            with self.subTest(stage=stage):
                self.setUp()
                self.built() if stage == "review" else self.merged()
                first, second, count = f"{stage}-7-{revision}-1", f"{stage}-7-{revision}-decided-1", len(self.tasks())
                self.verdict("held", first, revision=revision)
                agents.advance()
                self.assertEqual((len(self.tasks()), agents.due()), (count, []))  # nobody asked for it yet
                self.assertEqual(agents.again(first), (f"due {first}", 0))
                home = agents.STATE / "home"
                agents.write(home / ".lifeos" / "agent-start" / "DISABLED", {})
                with mock.patch.object(agents.Path, "home", return_value=home):
                    agents.advance()
                self.assertEqual(len(self.tasks()), count)
                agents.advance()
                agents.advance()  # a replay
                self.assertEqual((len(self.tasks()), self.tasks()[second] != "vsc-cx1"), (count + 1, True))
                self.assertEqual(agents.again(first), (f"refused not_stopped {first}", 10))
                text, was = agents.read(agents.task_path(second)), agents.read(agents.task_path(first))
                self.assertEqual(("Line 3 is wrong." in text["text"], "saw one" in text["text"], text["flow"]["fails"]), (True, False, 0))
                self.assertIn(f"[verdict 7 {revision} held]", was["answer"])  # the held answer stays
                chat = {"orca-cc1": "R", "vsc-cc2": "S"}[text["name"]]
                self.verdict("held", second, chat, revision=revision)
                self.says_why("stopped: it needs a decision of Jim's")
                agents.again(second)
                agents.advance()
                self.assertEqual((len(self.tasks()), agents.due()), (count + 1, []))
        self.setUp()
        self.merged()
        self.verdict("held", "proof-7-bbbbbbbbbbbb-1", revision="b" * 12)
        agents.again("proof-7-bbbbbbbbbbbb-1")
        agents.advance()
        chat = {"orca-cc1": "R", "vsc-cc2": "S"}[self.tasks()["proof-7-bbbbbbbbbbbb-decided-1"]]
        self.verdict("clean", "proof-7-bbbbbbbbbbbb-decided-1", chat, revision="b" * 12)
        self.assertIn("close-7-bbbbbbbbbbbb-1", self.tasks())

    def test_a_ticket_whose_approval_was_not_really_looked_at_is_held(self):
        good = self.listed[0]
        for listed, word in (({**good, "code": "ticket_no_inventory"}, "ticket_no_inventory"), ({**good, "code": "ticket_no_parent"}, "ticket_no_parent"),
                             ({"code": good["code"]}, "no clear answer"), ({}, "source_unavailable")):
            with self.subTest(word=word):
                self.setUp()
                self.listed = listed, "" if listed else word
                self.built()
                self.says_why("held: ", "approval of LOS8-1 was looked at", word)
                self.assertEqual((self.tasks(), len(agents.due())), ({}, 1))
                self.listed = good, ""
                agents.advance()
                self.assertEqual(len(self.tasks()), 1)  # goes on once the whole list is read

    def test_only_a_task_made_after_the_approval_check_goes_on_from_the_first_stage(self):
        for change, word in (({"type": "Bug"}, "is a Bug"), ({"type": "Sub-task"}, "is a Sub-task"), ({"type": None}, "is a ticket of unknown type"),
                             ({"created": "2026-12-20T09:00:00.000-0600"}, "made before the approval check"),  # moved here since: a new number, its old date
                             ({"created": "2026-12-25T12:59:59.000-0600"}, "made before the approval check"), ({"created": None}, "creation date of LOS8-1 could not be read"),
                             ({"created": "Dec 26"}, "creation date of LOS8-1 could not be read")):
            with self.subTest(change=change):
                self.setUp()
                with mock.patch.object(agents, "reviewers", return_value=[]):
                    self.built()
                self.jira["LOS8-1"].update(change)
                agents.advance()
                self.says_why("held: ", word)
                self.assertEqual((self.tasks(), len(agents.due())), ({}, 1))  # not even the first automatic stage
                self.assertIn(word.replace("LOS8-1", "LOS8-9"), self.next_one(change))
                self.assertEqual(self.send("by-hand-1", "LOS8-2", "vsc-cc2"), "sent vsc-cc2 by-hand-1")  # what the coordinator sends asks nothing of this
        self.assertEqual(self.next_one({"created": "2026-12-25T13:00:00.000-0600"}), "")

    def next_one(self, change):
        with mock.patch.dict(self.jira, {"LOS8-9": {"status": "Agent Go", **change}}):
            return agents.not_ready("LOS8-9", "vsc-cx1")

    def test_the_edge_gateway_is_asked_over_the_configured_bridge_and_a_refusal_is_no_answer(self):
        def says(**said):
            return json.dumps({"result": {"content": [{"text": json.dumps(said)}]}})
        with mock.patch.object(agents.Path, "home", return_value=agents.STATE), mock.patch.object(agents, "ran", return_value=says(ok=True, data={"key": "K"})) as ran:
            agents.write(agents.STATE / ".claude.json", {"mcpServers": {"lifeos-buzz": {"command": "python3", "args": ["/x/lifeos_mcp_stdio.py"]}}})
            self.assertEqual(agents.edge("jira_ticket", ticket="K"), ({"key": "K"}, ""))
            self.assertEqual(ran.call_args.args[0], ["python3", "/x/lifeos_mcp_stdio.py"])
            for answer, why in ((says(ok=False, error="ticket_not_released"), "ticket_not_released"), (None, "did not answer"), ('{"error": {}}', "did not answer")):
                ran.return_value = answer
                self.assertIn(why, agents.edge("jira_ticket", ticket="K")[1])

            ran.return_value = says(ok=True, data={})
            agents.edge("message", text="x")
            sent = json.loads(ran.call_args.kwargs["input"])["params"]
            self.assertEqual((sent["name"], sent["arguments"]["community"]), ("buzz_publish", "buzz-production"))

            # After a restart the gateway wants buzz_capabilities first: it is called, and the one read is repeated, once.
            no, yes, started = says(ok=False, error="startup_required"), says(ok=True, data={"key": "K"}), says(ok=True, data={})
            for answers, want in (([no, started, yes], ({"key": "K"}, "")), ([no, started, no], ({}, "startup_required")), ([no, None], ({}, "startup_required"))):
                ran.reset_mock()
                ran.side_effect = answers
                self.assertEqual(agents.edge("jira_ticket", ticket="K"), want)
                asked = [json.loads(call.kwargs["input"])["params"]["name"] for call in ran.call_args_list]
                self.assertEqual(asked, ["buzz_read", "buzz_capabilities", "buzz_read"][:len(answers)])


class NewReleaseProgram(unittest.TestCase):
    """With real git: the class above puts a stand-in for every program."""

    def test_it_stops_and_nothing_of_it_runs(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo, ran = folder / "repo", folder / "ran"
        (repo / "gateway").mkdir(parents=True)

        def git(*words):
            return agents.subprocess.run(["git", "-C", str(repo), "-c", "user.name=x", "-c", "user.email=x", *words], check=True, capture_output=True, text=True).stdout.strip()
        git("init", "-q")
        git("remote", "add", "origin", str(repo))
        commits, works = [], "ACCESS, own, base, granted = {}, lambda _: {}, lambda _: ('', {}), lambda _, whole: whole\n"
        (repo / "gateway" / "base.txt").write_text("")
        for program in (works, works + f"open({str(ran)!r}, 'w').close()"):
            (repo / "gateway" / "release.py").write_text(program)
            git("add", ".")
            git("commit", "-q", "-m", "x")
            commits.append(git("rev-parse", "HEAD"))
        with mock.patch.object(agents, "ORCA_REPO", repo):
            self.assertEqual((agents.widened(*commits), ran.exists()), (["gateway/release.py"], False))
            self.assertEqual(agents.widened(commits[0], commits[0]), [])  # the program that runs already is run
            self.assertIsNone(agents.widened(commits[0], "c" * 40))  # cannot be compared


if __name__ == "__main__":
    unittest.main()
