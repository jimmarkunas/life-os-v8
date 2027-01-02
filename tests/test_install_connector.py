"""The installer must pin main, serialize updates, test the staged file and fail closed on incomplete checks."""

import importlib.machinery
import importlib.util
import json
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

path = str(Path(__file__).resolve().parents[1] / "connector" / "install-connector")
spec = importlib.util.spec_from_loader("install", importlib.machinery.SourceFileLoader("install", path))
install = importlib.util.module_from_spec(spec)
spec.loader.exec_module(install)
ORIGINAL_WORKS = install.works


ORIGINAL_APPROVE = install.approve


class Install(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bin = Path(folder.name)
        self.checks = [("completed", "success"), ("completed", "skipped")]
        self.total_count = None
        self.calls = []
        self.parts = ["agents.py", "install-connector", "store.py"]
        self.new = install.packed({f"connector/{name}": f"new contents/connector/{name}?ref=c1".encode() for name in ("agents.py", "store.py")})
        self.works = True
        (self.bin / "v8_agents.py").write_bytes(b"old")
        self.approvals, self.approve = [], lambda *asked: self.approvals.append(asked)
        for name, value in (
            ("approve", lambda *asked: self.approve(*asked)),
            ("BIN", self.bin),
            ("github", self.github),
            ("works", lambda path: self.works and path.read_bytes() in (self.new, b"old")),
        ):
            patch = mock.patch.object(install, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def github(self, asked, *_):
        self.calls.append(asked)
        if asked == "git/ref/heads/main":
            return json.dumps({"object": {"sha": "c1"}})
        if "check-runs" in asked:
            count = len(self.checks) if self.total_count is None else self.total_count
            return json.dumps({"total_count": count, "check_runs": [{"status": status, "conclusion": result} for status, result in self.checks]})
        if asked == "contents/connector?ref=c1":
            return json.dumps([{"name": name, "path": f"connector/{name}", "type": "file"} for name in self.parts])
        return b"new " + asked.encode()

    def files(self):
        return {one.name: one.read_bytes() for one in self.bin.iterdir() if not one.name.endswith(".lock")}

    def test_branch_ref_commit_and_file_are_pinned_to_the_same_sha(self):
        self.assertEqual(install.main(["LOS8-1"]), 0)
        self.assertEqual(self.calls[0], "git/ref/heads/main")
        self.assertIn("commits/c1/check-runs", self.calls[1])
        self.assertEqual(self.calls[2:], ["contents/connector?ref=c1", "contents/connector/agents.py?ref=c1", "contents/connector/store.py?ref=c1"])

    def test_every_part_on_main_is_in_the_one_file_and_a_main_without_the_program_is_refused(self):
        self.assertEqual(install.main(["LOS8-1"]), 0)
        with zipfile.ZipFile(self.bin / "v8_agents.py") as whole:
            self.assertEqual(whole.namelist(), ["__main__.py", "connector/agents.py", "connector/store.py"])
        self.parts = ["store.py"]
        self.assertEqual((install.main(["LOS8-1"]), self.files()["v8_agents.py"]), (2, self.new))

    def test_skipped_and_neutral_checks_pass_but_failed_cancelled_or_missing_checks_refuse(self):
        self.checks = [("completed", "skipped"), ("completed", "neutral")]
        self.assertEqual(install.main(["LOS8-1"]), 0)
        for checks, total in (
            ([("completed", "failed")], None),
            ([("completed", "cancelled")], None),
            ([("completed", None)], None),
            ([("in_progress", None)], None),
            ([], None),
            ([("completed", "success")], 2),
        ):
            self.bin.joinpath("v8_agents.py").write_bytes(b"old")
            self.bin.joinpath("v8_agents.py.previous").unlink(missing_ok=True)
            self.checks, self.total_count = checks, total
            self.assertEqual((install.main(["LOS8-1"]), self.files()), (2, {"v8_agents.py": b"old"}))

    def test_new_file_is_tested_under_a_temporary_name_before_replace(self):
        live = self.bin / "v8_agents.py"
        checked = []

        def works(staged):
            checked.append(staged)
            self.assertNotEqual(staged, live)
            self.assertEqual(staged.parent, live.parent)
            self.assertEqual(live.read_bytes(), b"old")
            return staged.read_bytes() == self.new

        with mock.patch.object(install, "works", works):
            self.assertEqual(install.main(["LOS8-1"]), 0)
        self.assertTrue(checked[0].name.startswith(".v8_agents.py."))
        self.assertEqual(live.read_bytes(), self.new)

    def test_two_runs_cannot_enter_install_logic_at_the_same_time(self):
        entered, release, second_started = threading.Event(), threading.Event(), threading.Event()
        calls = []

        def slow_merged():
            calls.append("merged")
            if len(calls) == 1:
                entered.set()
                release.wait(2)
            return "c1", self.new

        with mock.patch.object(install, "merged", slow_merged):
            first = threading.Thread(target=install.main, args=(["LOS8-1"],))
            second = threading.Thread(target=lambda: (second_started.set(), install.main(["LOS8-1"])))
            first.start()
            self.assertTrue(entered.wait(1))
            second.start()
            self.assertTrue(second_started.wait(1))
            time.sleep(0.05)
            self.assertEqual(calls, ["merged"])
            release.set()
            first.join(2)
            second.join(2)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(calls, ["merged", "merged"])

    def test_hook_probe_loads_only_the_hook_command_without_sending_or_starting(self):
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            return mock.Mock(returncode=0, stderr=b"", stdout=b"")

        with mock.patch.object(install.subprocess, "run", run):
            self.assertTrue(ORIGINAL_WORKS(self.bin / "v8_agents.py"))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0][-1], "list")
        self.assertEqual(calls[1][0][-2:], ["hook", "claude"])
        self.assertEqual(calls[1][1]["input"], b"{}")

    def test_nothing_is_installed_without_the_approval_of_this_very_commit(self):
        def refuse(*_):
            raise install.Refused("no signed approval")

        self.approve = refuse
        self.assertEqual((install.main(["LOS8-1"]), install.main([]), self.files()), (2, 2, {"v8_agents.py": b"old"}))
        self.approve = lambda *asked: self.approvals.append(asked)
        self.assertEqual((install.main(["LOS8-1"]), self.approvals), (0, [("LOS8-1", "c1")]))
        self.approve = refuse
        self.assertEqual((install.main(["LOS8-1"]), install.main(["--rollback"])), (0, 0))  # nothing to change, and the way back, ask for nothing

    def test_only_the_installed_connectors_own_yes_counts(self):
        for code, said, works in ((0, "approved_once\n", True), (3, "refused its approval has run out\n", False), (0, "usage", False), (2, "approved_once", False)):
            with mock.patch.object(install.subprocess, "run", return_value=mock.Mock(returncode=code, stdout=said)) as run:
                if works:
                    ORIGINAL_APPROVE("LOS8-1", "c" * 40)
                else:
                    self.assertRaises(install.Refused, ORIGINAL_APPROVE, "LOS8-1", "c" * 40)
            self.assertEqual(run.call_args[0][0][3:], ["spend", "LOS8-1", "install", "connector", "c" * 40, "Personal"])

    def test_a_green_main_is_installed_repeat_keeps_backup_and_rollback_restores(self):
        self.assertEqual(install.main(["LOS8-1"]), 0)
        self.assertEqual(self.files(), {"v8_agents.py": self.new, "v8_agents.py.previous": b"old"})
        self.assertEqual(install.main(["LOS8-1"]), 0)
        self.assertEqual(self.files()["v8_agents.py.previous"], b"old")
        self.assertEqual(install.main(["--rollback"]), 0)
        self.assertEqual(self.files()["v8_agents.py"], b"old")


if __name__ == "__main__":
    unittest.main()
