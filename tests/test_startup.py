import argparse
import ctypes
import datetime
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock

from scripts import v8_startup as startup

ROOT = Path(__file__).resolve().parents[1]



class IdentityTests(unittest.TestCase):
    @staticmethod
    def sysctl_stub(pid, seconds=1797871200, parent=7, status=0, returned_size=648):
        raw = bytearray(648)
        struct.pack_into("=q", raw, 0, seconds)
        struct.pack_into("=i", raw, 40, pid)
        struct.pack_into("=i", raw, 560, parent)

        class Stub:
            argtypes = None
            restype = None

            def __call__(self, mib, mib_length, oldp, oldlenp, newp, newlen):
                ctypes.memmove(oldp, bytes(raw), len(raw))
                ctypes.cast(oldlenp, ctypes.POINTER(ctypes.c_size_t)).contents.value = returned_size
                return status

        return Stub(), " ".join(datetime.datetime.fromtimestamp(seconds).strftime("%a %b %e %H:%M:%S %Y").split())

    def test_sysctl_start_time_matches_registry_and_a_different_start_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            processes = Path(directory)
            (processes / "4242").write_text("vsc-cx2\nMon Dec 21 11:52:00 2026\nvscode\n", encoding="utf-8")
            stub, start = self.sysctl_stub(4242, seconds=1797870720)
            with mock.patch.object(startup.sys, "platform", "darwin"), \
                    mock.patch.object(startup.ctypes, "CDLL", return_value=type("Lib", (), {"sysctl": stub})()):
                self.assertEqual(startup.process_started(4242), start)
            (processes / "4242").write_text(f"vsc-cx2\n{start}\nvscode\n", encoding="utf-8")
            self.assertEqual(startup.resolve_identity([4242], processes, start_reader=lambda _pid: start), ("vsc-cx2", "vscode"))
            self.assertEqual(startup.resolve_identity([4242], processes, start_reader=lambda _pid: "different"), ("", ""))

    def test_sysctl_failed_read_and_wrong_pid_are_refused(self):
        failed, _ = self.sysctl_stub(4242, status=-1)
        wrong_size, _ = self.sysctl_stub(4242, returned_size=647)
        wrong_pid, _ = self.sysctl_stub(4243)
        for stub in (failed, wrong_size, wrong_pid):
            with self.subTest(stub=stub), mock.patch.object(startup.ctypes, "CDLL", return_value=type("Lib", (), {"sysctl": stub})()):
                self.assertIsNone(startup.macos_process_info(4242))

    def test_parent_walk_uses_process_info(self):
        parents = {4242: 3131, 3131: 2020, 2020: 1}
        with mock.patch.object(startup, "process_info", side_effect=lambda pid: {"parent": parents[pid]}):
            self.assertEqual(startup.ancestors(pid=4242), [4242, 3131, 2020])

    def test_registry_directories_ignore_environment_overrides(self):
        with mock.patch.dict(os.environ, {"V8_WINDOW_REGISTRY": "elsewhere", "V8_CODEX_THREAD_REGISTRY": "elsewhere"}):
            self.assertEqual(startup.registry_dir(), Path.home() / ".lifeos" / "agent-start" / "registered")
            self.assertEqual(startup.thread_registry_dir(), Path.home() / ".lifeos" / "agent-start" / "vscode-codex")

    @unittest.skipUnless(sys.platform == "darwin", "macOS process table only")
    def test_macos_parent_read_matches_python_parent_pid(self):
        parent = os.getppid()
        info = startup.macos_process_info(parent)
        self.assertIsNotNone(info)
        self.assertEqual(info["pid"], parent)
        self.assertEqual(startup.ancestors(pid=os.getpid())[1], parent)

    def test_exact_thread_record_wins_for_its_own_live_thread(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processes = root / "registered"
            threads = root / "vscode-codex"
            processes.mkdir()
            threads.mkdir()
            thread = "1" * 8 + "-" + "2" * 4 + "-" + "4" * 4 + "-" + "8" * 4 + "-" + "3" * 12
            (threads / (thread + ".json")).write_text(json.dumps({"agent": "vsc-cx1", "thread": thread, "started": 1000.0}), encoding="utf-8")
            name, surface = startup.resolve_identity([4242], processes, thread, threads)
            self.assertEqual((name, surface), ("vsc-cx1", "vscode"))

    def test_thread_record_for_a_different_id_is_not_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processes = root / "registered"
            threads = root / "vscode-codex"
            processes.mkdir()
            threads.mkdir()
            thread = "1" * 8 + "-" + "2" * 4 + "-" + "4" * 4 + "-" + "8" * 4 + "-" + "3" * 12
            other = "a" * 8 + "-" + "b" * 4 + "-" + "4" * 4 + "-" + "8" * 4 + "-" + "c" * 12
            (threads / (thread + ".json")).write_text(json.dumps({"agent": "vsc-cx9", "thread": other, "started": 1000.0}), encoding="utf-8")
            name, surface = startup.resolve_identity([], processes, thread, threads)
            self.assertEqual((name, surface), ("", ""))

    def test_process_registry_uses_line_three_surface_and_rejects_reused_pid(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processes = root / "registered"
            processes.mkdir()
            (processes / "4242").write_text("vsc-cx2\nMon Dec 21 11:52:06 2026\nvscode\n", encoding="utf-8")
            reader = lambda _pid: "Mon Dec 21 11:52:06 2026"
            self.assertEqual(startup.resolve_identity([4242], processes, start_reader=reader), ("vsc-cx2", "vscode"))
            self.assertEqual(startup.resolve_identity([4242], processes, start_reader=lambda _pid: "Mon Dec 21 11:53:06 2026"), ("", ""))




class CheckpointTests(unittest.TestCase):
    def args(self, **changes):
        values = dict(case="CASE-1", kind="decision", title="Use one entry point", wording="original words", rationale="why",
                      conditions="none", evidence="link", next="do the next thing", id=None)
        values.update(changes)
        return argparse.Namespace(**values)

    def test_a_retry_never_creates_a_second_entry_and_a_change_updates_in_place(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Path(directory)
            first, entry = startup.prepare_checkpoint(self.args(), store)
            again, same = startup.prepare_checkpoint(self.args(), store)
            changed, newer = startup.prepare_checkpoint(self.args(rationale="better why"), store)
            self.assertEqual((first, again, changed), ("created", "unchanged", "updated"))
            self.assertEqual(entry["id"], same["id"])
            self.assertEqual(newer["revision"], 2)
            self.assertEqual(len(list(store.glob("*.json"))), 1)
            self.assertIn("<!-- checkpoint:" + entry["id"] + " -->", startup.render_entry(newer))

    def test_the_id_is_stable_and_differs_by_case_kind_or_title(self):
        a = startup.checkpoint_id("CASE-1", "decision", "Title")
        self.assertEqual(a, startup.checkpoint_id(" case-1", "DECISION", "title "))
        self.assertNotEqual(a, startup.checkpoint_id("CASE-2", "decision", "Title"))


    def marked(self, *entries):
        return "\n".join("<!-- checkpoint-data:" + json.dumps(dict(item, schema="v8.checkpoint.1")) + " -->" for item in entries)

    def test_recovery_finds_the_checkpoint_in_text_read_from_a_source(self):
        with tempfile.TemporaryDirectory() as directory:
            _, entry = startup.prepare_checkpoint(self.args(), Path(directory))
            found = startup.find_checkpoints(["comment\n" + startup.render_entry(entry).replace("\n", "  \n") + "  \n"])
            self.assertEqual([item["id"] for item in found], [entry["id"]])

    def test_malformed_bad_time_and_bad_digest_are_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            _, entry = startup.prepare_checkpoint(self.args(), Path(directory))
            malformed = dict(entry, case=[])
            bad_time = dict(entry, updated="zzzz")
            bad_digest = dict(entry, sha256="wrong")
            self.assertEqual(startup.find_checkpoints([self.marked(malformed, bad_time, bad_digest)]), [])

    def test_highest_revision_wins_and_same_revision_conflict_is_ambiguous(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Path(directory)
            _, first = startup.prepare_checkpoint(self.args(), store)
            _, second = startup.prepare_checkpoint(self.args(evidence="revision two"), store)
            first = dict(first, updated="2026-12-30T00:00:00Z")
            first["sha256"] = startup.checkpoint_digest(first)
            self.assertEqual([item["revision"] for item in startup.find_checkpoints([self.marked(first, second)])], [2])
            conflict = dict(second, evidence="conflicting copy")
            conflict["sha256"] = startup.checkpoint_digest(conflict)
            with self.assertRaises(startup.CheckpointAmbiguousError):
                startup.find_checkpoints([self.marked(second, conflict)])

    def test_identity_command_prints_agent_and_exits_3_when_unknown(self):
        with mock.patch.object(startup, "resolve_identity", return_value=("vsc-cc1", "vscode")):
            self.assertEqual(startup.main(["identity"]), 0)
        with mock.patch.object(startup, "resolve_identity", return_value=("", "")):
            self.assertEqual(startup.main(["identity"]), 3)


class InstructionFileTests(unittest.TestCase):
    def test_claude_md_only_imports_agents_md_and_agents_md_has_no_identity(self):
        self.assertEqual((ROOT / "CLAUDE.md").read_text().strip(), "@AGENTS.md")
        text = (ROOT / "AGENTS.md").read_text()
        self.assertIn("never grants access", text)
        self.assertNotIn("You are VSC", text)
        self.assertNotIn("receipt", text.lower())


if __name__ == "__main__":
    unittest.main()
