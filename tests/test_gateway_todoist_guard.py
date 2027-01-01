"""Only the exact outside label asks for approval; other source labels pass."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

PATH = Path(__file__).parents[1] / "gateway/files/lifeos/platform/todoist_guard.py"


class Refused(ValueError):
    def __init__(self, reason, **detail):
        super().__init__(reason)
        self.reason = reason


def load():
    stubs = {"lifeos.platform.memory_monitor": {name: lambda *a, **k: "" for name in ("_background", "_ct", "_report", "_stderr")},
             "lifeos.platform.todoist_governed": {"GovernedError": Refused}, "lifeos.platform.clock": {"CT": None},
             "lifeos.platform.inbox.agent_inbox": {"locate": lambda client: "/inbox/agent.json"}}
    fake = {name: types.ModuleType(name) for name in ("lifeos", "lifeos.platform", "lifeos.platform.inbox", *stubs)}
    for name, attributes in stubs.items():
        vars(fake[name]).update(attributes)
        setattr(fake["lifeos.platform"], name.rpartition(".")[2], fake[name])
    fake["lifeos.platform.inbox"].__path__ = []
    spec = importlib.util.spec_from_file_location("todoist_guard_rules", PATH)
    found = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, fake):
        spec.loader.exec_module(found)
    return found


class TodoistGuard(unittest.TestCase):
    def test_an_enabled_guard_without_inbox_records_a_fail_closed_error(self):
        module, state = load(), {}
        module.wire({"TODOIST_GUARD": "on"}, state, types.SimpleNamespace(run=lambda *a: None), {})
        self.assertIsNone(state["guard"])
        self.assertEqual(state["guard_error"], "inbox_not_configured")

    def test_wire_constructs_guard_for_the_service_state_when_enabled(self):
        module = load()
        state, inbox_state = {}, {"client": "codex"}
        inbox = types.ModuleType("lifeos.platform.inbox")
        inbox.__path__ = []
        agent_inbox = types.ModuleType("lifeos.platform.inbox.agent_inbox")
        agent_inbox.locate = lambda client: "/inbox/agent.json"
        with mock.patch.dict(sys.modules, {"lifeos": types.ModuleType("lifeos"),
                "lifeos.platform": types.ModuleType("lifeos.platform"), "lifeos.platform.inbox": inbox,
                "lifeos.platform.inbox.agent_inbox": agent_inbox}):
            module.wire({"TODOIST_GUARD": "on", "STATE_DIRECTORY": "/state"}, state,
                        types.SimpleNamespace(run=lambda *a: None), inbox_state)
        self.assertIsInstance(state.get("guard"), module.Guard)

    def test_only_a_write_from_outside_content_asks(self):
        module, asked = load(), []
        approvals = types.SimpleNamespace(state=lambda rid, now: ("none", None), ask=lambda rid, *a: asked.append(rid))
        guard = module.Guard(lambda item: None, approvals, clock=lambda: 0.0, dispatch=lambda *a: None, cap_enabled=False)
        guard.denied = lambda *a: None
        for source in (None, "own", "chat", "https://made.up/ticket"):
            clean, _ = guard.before("codex", "todoist_task_move", {"task_id": "1", **({"source": source} if source else {})})
            self.assertEqual(clean, {"task_id": "1"})
        for source, reason in (("outside", "approval_required"), ("outside: mail", "ok"), (" Outside: mail", "ok"),
                               ("x" * 201, "bad_source"), (5, "bad_source")):
            if reason == "ok":
                clean, _ = guard.before("codex", "todoist_task_create", {"content": "x", "source": source})
                self.assertEqual(clean, {"content": "x"})
                continue
            with self.assertRaises(Refused) as refused:
                guard.before("codex", "todoist_task_create", {"content": "x", "source": source})
            self.assertEqual(refused.exception.reason, reason, source)
        self.assertEqual(len(asked), 1)


if __name__ == "__main__":
    unittest.main()
