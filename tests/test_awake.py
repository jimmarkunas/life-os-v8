import signal
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from connector import awake


class AwakeHold(unittest.TestCase):
    def test_holder_handoff_waits_for_old_caffeinate_to_exit(self):
        events = []
        alive = {9001: True}

        def process_command(pid):
            events.append(("check", pid, alive.get(pid, False)))
            return "/usr/bin/caffeinate" if alive.get(pid, False) else ""

        def stop(pid, sig):
            events.append(("stop", pid, sig))
            alive[pid] = False

        def spawn(args, **kwargs):
            events.append(("spawn", args[-1]))
            pid = 9001 if len([event for event in events if event[0] == "spawn"]) == 1 else 9002
            alive[pid] = True
            return mock.Mock(pid=pid)

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(awake, "STATE", Path(folder)), \
                mock.patch.object(awake, "command", side_effect=process_command), \
                mock.patch.object(awake.subprocess, "Popen", side_effect=spawn), \
                mock.patch.object(awake.os, "kill", side_effect=stop):
            self.assertEqual(awake.sync([{"state": "taken", "pid": 4101}], now=20), 9001)
            self.assertEqual(awake.sync([{"state": "taken", "pid": 4102}], now=21), 9002)

        stop_index = next(i for i, event in enumerate(events) if event[0] == "stop")
        replacement_index = next(i for i, event in enumerate(events) if event == ("spawn", "4102"))
        self.assertLess(stop_index, replacement_index)
        self.assertTrue(any(event[0] == "check" and event[1] == 9001 and not event[2]
                            for event in events[stop_index + 1:replacement_index]))

    def test_one_task_linked_hold_is_reused_and_released_after_the_last_task(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(awake, "STATE", Path(folder)), \
                mock.patch.object(awake, "command", side_effect=["/usr/bin/caffeinate", "/usr/bin/caffeinate", ""]), \
                mock.patch.object(awake.subprocess, "Popen", return_value=mock.Mock(pid=9001)) as spawn, \
                mock.patch.object(awake.os, "kill") as stop:
            tasks = [{"state": "taken", "pid": 4101, "taken": 10}]
            self.assertEqual(awake.sync(tasks, now=20), 9001)
            self.assertEqual(awake.sync(tasks + [{"state": "taken", "pid": 4102, "taken": 21}], now=21), 9001)
            self.assertEqual(spawn.call_count, 1)
            self.assertEqual(spawn.call_args.args[0], ["/usr/bin/caffeinate", "-i", "-s", "-t", "14400", "-w", "4101"])

            self.assertIsNone(awake.sync([], now=22))
            stop.assert_called_once_with(9001, signal.SIGTERM)
            self.assertFalse((Path(folder) / "awake.json").exists())


if __name__ == "__main__":
    unittest.main()
