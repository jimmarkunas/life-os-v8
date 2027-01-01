import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parent))
import connector_parts  # noqa: E402

LOADER = importlib.machinery.SourceFileLoader("packer", str(connector_parts.FOLDER / "install-connector"))
packer = importlib.util.module_from_spec(importlib.util.spec_from_loader("packer", LOADER))
LOADER.exec_module(packer)


def installed_copy(folder):
    """The parts, and the one file that the installer makes of them, in a folder with nothing else."""
    folder = Path(folder)
    folder.mkdir(parents=True)
    target = folder / "v8_agents.py"
    target.write_bytes(packer.packed({f"connector/{path.name}": path.read_bytes() for path in connector_parts.FOLDER.glob("*.py")}))
    return connector_parts.Connector(), target


class InstalledAwakeHold(unittest.TestCase):
    def state(self, module, temp):
        patch = mock.patch.object(module, "STATE", Path(temp) / "state")
        patch.start()
        self.addCleanup(patch.stop)

    def test_single_installed_file_runs_from_empty_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            module, target = installed_copy(Path(temp) / "empty-bin")
            del module
            environment = os.environ.copy()
            environment["HOME"] = temp
            result = subprocess.run([sys.executable, "-I", str(target), "list"], capture_output=True,
                                    text=True, env=environment, timeout=10, check=False)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "\n")
            self.assertEqual(result.stderr, "")

    def test_old_holder_exit_is_observed_before_stop_returns(self):
        with tempfile.TemporaryDirectory() as temp:
            module, _ = installed_copy(Path(temp) / "empty-bin")
            events = []
            with mock.patch.object(module, "_awake_command", side_effect=["/usr/bin/caffeinate", "", ""]) as command, \
                    mock.patch.object(module.os, "kill", side_effect=lambda pid, sig: events.append(("term", pid, sig))):
                self.assertTrue(module._awake_stop(9001))
            self.assertEqual(events[0][:2], ("term", 9001))
            self.assertEqual(command.call_count, 2)

    def test_single_installed_file_handles_task_handoff_and_per_task_deadlines(self):
        with tempfile.TemporaryDirectory() as temp:
            module, target = installed_copy(Path(temp) / "empty-bin")
            self.assertFalse(target.with_name("awake.py").exists())
            self.state(module, temp)
            first, replacement = mock.Mock(pid=9001), mock.Mock(pid=9002)
            with mock.patch.object(module.subprocess, "Popen", side_effect=[first, replacement]) as spawn, \
                    mock.patch.object(module, "_awake_command", return_value="/usr/bin/caffeinate"), \
                    mock.patch.object(module, "_awake_stop", return_value=True) as stop:
                one = [{"task": "task-one", "state": "taken", "taken": 1000}]
                self.assertEqual(module._awake_sync(one, now=1000), 9001)
                self.assertEqual(spawn.call_args.args[0], ["/usr/bin/caffeinate", "-i", "-s", "-t", "14400"])

                two = one + [{"task": "task-two", "state": "taken", "taken": 11000}]
                self.assertEqual(module._awake_sync(two, now=12000), 9002)
                self.assertEqual(spawn.call_args.args[0], ["/usr/bin/caffeinate", "-i", "-s", "-t", "13400"])
                stop.assert_called_once_with(9001)

                self.assertEqual(module._awake_sync(two, now=20000), 9002)
                self.assertEqual(spawn.call_count, 2)
                self.assertIsNone(module._awake_sync([], now=20001))
                self.assertEqual(stop.call_args_list, [mock.call(9001), mock.call(9002)])

    def test_sandbox_refusal_and_exit_code_survive_awake_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            module, _ = installed_copy(Path(temp) / "empty-bin")
            self.state(module, temp)
            module.STATE.mkdir()
            record = {"pid": 9001, "expires": 20000}
            (module.STATE / "awake.json").write_text(json.dumps(record), encoding="utf-8")
            active = [{"task": "task-one", "state": "taken", "taken": 1000, "sent": 1000}]
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.object(module.subprocess, "run", side_effect=PermissionError("sandbox")), \
                    mock.patch.object(module, "open_tasks", return_value=active), \
                    mock.patch.object(module.subprocess, "Popen") as spawn, \
                    redirect_stdout(stdout), redirect_stderr(stderr):
                code = module.main(["list"])
            self.assertEqual(code, 9)
            self.assertEqual(stdout.getvalue(), "refused sandboxed: send through Buzz\n")
            self.assertEqual(stderr.getvalue(), "")
            self.assertFalse(spawn.called)
            self.assertEqual(json.loads((module.STATE / "awake.json").read_text(encoding="utf-8")), record)

    def test_hold_exception_never_replaces_a_command_exit_code(self):
        with tempfile.TemporaryDirectory() as temp:
            module, _ = installed_copy(Path(temp) / "empty-bin")
            with mock.patch.object(module, "_main", return_value=2), \
                    mock.patch.object(module, "open_tasks", return_value=[{"state": "taken"}]), \
                    mock.patch.object(module, "_awake_sync", side_effect=PermissionError("sandbox")):
                self.assertEqual(module.main(["wait"]), 2)

    def test_unknown_old_holder_is_preserved_without_starting_another(self):
        with tempfile.TemporaryDirectory() as temp:
            module, _ = installed_copy(Path(temp) / "empty-bin")
            self.state(module, temp)
            module.STATE.mkdir()
            record = {"pid": 9001, "expires": 20000}
            (module.STATE / "awake.json").write_text(json.dumps(record), encoding="utf-8")
            active = [{"task": "task-two", "state": "taken", "taken": 11000}]
            with mock.patch.object(module, "_awake_command", return_value=None), \
                    mock.patch.object(module.subprocess, "Popen") as spawn:
                self.assertEqual(module._awake_sync(active, now=12000), 9001)
            self.assertFalse(spawn.called)
            self.assertEqual(json.loads((module.STATE / "awake.json").read_text(encoding="utf-8")), record)


if __name__ == "__main__":
    unittest.main()
