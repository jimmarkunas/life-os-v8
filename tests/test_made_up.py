"""brain/made_up.py: the proofs' own data and the real brain never meet, and its grants are the two that Jim approved."""

import importlib.util
import json
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from brain import made_up
from brain.contract import Refused

ROOT = Path(__file__).parents[1]


class MadeUp(unittest.TestCase):
    def test_each_tool_answers_from_the_made_up_data(self):
        read, part = "", 1
        while part:
            got = made_up.ask({"tool": "brain_read", "ref": f"drive:{made_up.LONG}", "part": part})
            self.assertLessEqual(got["characters"], 60_000)
            read, got = read + got["answer"]["text"], got["answer"]
            part = got.get("rest") or (got["part"] + 1 if got["part"] < got["parts"] else None)
        self.assertEqual(read, made_up.FILES[made_up.LONG][1])
        self.assertFalse(any(c.isascii() for c in read))
        [task] = made_up.ask({"tool": "brain_find", "query": '{"kind": "Task"}'})["answer"]["rows"]
        self.assertEqual((task["status"], task["conflicts"][0]["value"]), ("Done", "To Do"))
        found = made_up.ask({"tool": "brain_search", "question": "the made-up kite is blue"})["answer"]
        self.assertEqual((found["status"], found["passages"][0]["source"]), ("ok", "memory"))
        [old] = [p for p in made_up.ask({"tool": "brain_search", "question": "KITE-1 status"})["answer"]["passages"] if p["ref"] == f"drive:{made_up.OLD}"]
        self.assertEqual((old["text"], old["edited"]), ("KITE-1 status: To Do", "2026-01-05"))
        self.assertEqual(made_up.ask({"tool": "brain_map"})["answer"]["kinds"]["Task"]["count"], {"Personal": 1})

    def test_a_real_ref_and_the_lookup_log_are_unknown(self):
        for ref in ("lookups", "saturn", "goals", "jira:KITE-1", "notion:" + "1" * 32, "drive:some-real-file-id-000001"):
            with self.subTest(ref), self.assertRaisesRegex(Refused, "UNKNOWN_REF"):
                made_up.ask({"tool": "brain_read", "ref": ref})

    def test_the_process_gets_no_login_no_caller_and_no_path(self):
        done = types.SimpleNamespace(stdout=b"{}")
        with mock.patch.object(made_up.subprocess, "run", return_value=done) as run:
            made_up.ask({"tool": "brain_map", "_client": "codex", "ref": "x"})
        self.assertEqual((run.call_args.kwargs["env"], json.loads(run.call_args.kwargs["input"])), ({}, ["brain_map", {}]))
        self.assertIn("-I", run.call_args.args[0])
        self.assertFalse(Path(run.call_args.kwargs["cwd"]).exists())  # nothing of a call stays behind

    def test_only_the_gateways_one_operation_knows_the_made_up_data(self):  # so no index, refresh, map, count or briefing does
        files = [*(ROOT / "brain").glob("*.py"), *(ROOT / "gateway/files").rglob("*.py")]
        knows = {p.name for p in files if "made_up" in p.read_text() or "madeup" in p.read_text()}
        self.assertEqual(knows, {"made_up.py", "brain_host.py"})

    def test_its_grant_opens_no_workspace_and_its_call_does_not_reach_the_live_brain(self):
        spec = importlib.util.spec_from_file_location("made_up_gateway", ROOT / "gateway/files/lifeos/platform/brain_host.py")
        host = importlib.util.module_from_spec(spec)
        names = ("", ".platform", ".platform.clock", ".platform.gate", ".platform.graph", ".platform.notion", ".platform.notion.notion_adapter")
        listed = (ROOT / "gateway/files/lifeos/buzz/gateway_ops_v8.json").read_text()  # V7's list is not in this repository
        with mock.patch.dict("sys.modules", {f"lifeos{n}": mock.MagicMock() for n in names}), mock.patch.object(Path, "read_text", return_value=listed):
            spec.loader.exec_module(host)
        self.assertEqual(host.OPS["test_brain"][1]["tool"], ("str", True))
        host.mcp_access = types.SimpleNamespace(identify=lambda *_: "c", principal_id=lambda *_: "codex", AccessError=KeyError)
        host.authorization_gate = types.SimpleNamespace(TENANTS=("personal",))
        grant = {"tenant": "personal", "principal": "codex", "revoked": False, "pages": None, "actions": ("read",),
                 "expires": datetime(2100, 1, 1, tzinfo=timezone.utc)}  # fmt: skip
        held = lambda tool: lambda: types.SimpleNamespace(grants=[types.SimpleNamespace(**grant, tool=tool)])
        self.assertEqual(host.scope("codex", held("test_brain")), frozenset())
        self.assertEqual(host.scope("codex", held("brain_find")), {"Personal", "TGP"})  # who reads Personal reads TGP
        live = {"server": mock.Mock(), "host": mock.Mock()}
        self.assertEqual(host.run("test_brain", {"tool": "brain_map", "_client": "codex"}, live)["workspace"], "Test")
        self.assertEqual(live["server"].mock_calls + live["host"].mock_calls, [])

    def test_the_grants_are_what_jim_approved_and_nothing_else(self):
        rows = json.loads((ROOT / "gateway/test_brain.grants.json").read_text())
        self.assertEqual([(g["principal"], g["tenant"], g["tool"], g["actions"], g["expires"], g["revoked"]) for g in rows["grants"]],
                         [(who, "personal", "test_brain", ["read"], "2027-03-31", False) for who in ("mac-claude-code", "codex")])  # fmt: skip


if __name__ == "__main__":
    unittest.main()
