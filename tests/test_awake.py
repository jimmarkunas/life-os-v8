import signal
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from connector import awake


class AwakeHold(unittest.TestCase):
    def test_one_task_linked_hold_is_reused_and_released_after_the_last_task(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(awake, "STATE", Path(folder)), \
                mock.patch.object(awake, "command", return_value="/usr/bin/caffeinate"), \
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
