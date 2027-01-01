"""V8's Buzz wake overlay keeps existing client routing explicit and accepts LOS8 completions."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "gateway/files/lifeos/platform/buzz/buzz_wake.py"


def module():
    orchestrator = types.ModuleType("lifeos.platform.orchestrator")
    orchestrator._data = lambda reply: reply["data"]
    orchestrator.OrchestratorError = type("OrchestratorError", (Exception,), {})
    events = types.ModuleType("lifeos.platform.buzz.buzz_events")
    events.hook = lambda *args: None
    production = types.ModuleType("lifeos.platform.buzz.buzz_production")
    production.COMMUNITY = "buzz-production"
    platform = types.ModuleType("lifeos.platform")
    platform.orchestrator = orchestrator
    buzz = types.ModuleType("lifeos.platform.buzz")
    buzz.buzz_events, buzz.buzz_production = events, production
    lifeos = types.ModuleType("lifeos")
    platform_package = types.ModuleType("lifeos.platform")
    platform_package.__path__ = []
    buzz.__path__ = []
    available = {
        "lifeos": lifeos,
        "lifeos.platform": platform_package,
        "lifeos.platform.orchestrator": orchestrator,
        "lifeos.platform.buzz": buzz,
        "lifeos.platform.buzz.buzz_events": events,
        "lifeos.platform.buzz.buzz_production": production,
    }
    spec = importlib.util.spec_from_file_location("v8_buzz_wake_under_test", SOURCE)
    loaded = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, available):
        spec.loader.exec_module(loaded)
    return loaded


class BuzzWake(unittest.TestCase):
    def test_los8_completion_is_not_skipped_and_life_cases_still_match(self):
        wake = module()
        self.assertTrue(wake.CASE.fullmatch("LOS8-999999"))
        self.assertTrue(wake.CASE.fullmatch("LIFE-999999"))
        self.assertNotIn("completion", wake.SKIP)
        self.assertIn("progress", wake.SKIP)

    def test_completion_routes_to_explicit_recipient_and_duplicate_is_ignored(self):
        wake = module()
        pending = []
        router = wake.Wake(
            ["codex"], ["claude-chat"], [("buzz-production", "channel")],
            {("codex", "buzz-production"): "codex-key"}, lambda *args: {}, lambda *args: None,
            spawn=pending.append,
        )
        event = {"id": "event-1", "sender": "claude-chat", "recipient": "codex-key", "community": "buzz-production",
                 "channel": "channel", "type": "completion", "case": "LOS8-999999"}
        router.emit(event)
        router.emit(event)
        self.assertEqual(len(pending), 1)

    def _delivered_router(self, dispatch=None):
        wake = module()
        watched, audits = [], []

        def run(operation, args):
            if operation == "agent_status":
                return {"agents": [{"online": True, "window": "window-cx1", "agent": "vsc-cx1"}]}
            if dispatch:
                return dispatch(operation, args)
            return {"state": "started"}

        router = wake.Wake(
            ["codex"], ["claude-chat"], [("buzz-production", "project")],
            {("codex", "buzz-production"): "codex-key", ("claude-chat", "buzz-production"): "sender-key"},
            run, audits.append, watch=watched.append,
        )
        event = {"id": "event-1234567890abcdef", "sender": "claude-chat", "recipient": "codex-key",
                 "community": "buzz-production", "channel": "project", "type": "completion", "case": "LOS8-999999"}
        router.deliver(event, "codex")
        return router, watched, audits, event

    def test_ack_requires_exact_recipient_community_and_channel(self):
        router, watched, _, original = self._delivered_router()
        pending = router.pending[original["id"]]
        base = {"type": "handoff_ack", "sender": "codex", "reply_to": original["id"], "case": original["case"],
                "community": original["community"], "channel": original["channel"], "recipient": "sender-key"}
        for change in ({"recipient": None}, {"recipient": "wrong-key"}, {"community": "other-community"}, {"channel": "other-channel"}):
            with self.subTest(change=change):
                router.emit({**base, **change})
                self.assertFalse(pending["ack"].is_set())
        router.emit(base)
        self.assertTrue(pending["ack"].is_set())
        watched[0]()
        self.assertNotIn(original["id"], router.pending)

    def test_dispatch_exception_clears_pending_ack(self):
        def fail(operation, _args):
            if operation == "agent_dispatch":
                raise RuntimeError("dispatch failed")
            return {"agents": [{"online": True, "window": "window-cx1", "agent": "vsc-cx1"}]}

        router, _, audits, event = self._delivered_router(fail)
        self.assertNotIn(event["id"], router.pending)
        self.assertEqual(audits[-1]["outcome"], "error")

    def test_missing_client_configuration_does_not_default_to_coding_clients(self):
        wake = module()
        relay = types.SimpleNamespace(keys={"buzz-production": "key"})
        relays = {"codex": relay, "claude-chat": relay}
        common = {"BUZZ_WAKE": "on", "BUZZ_WAKE_SENDERS": "claude-chat", "BUZZ_WAKE_CHANNELS": "buzz-production:channel"}
        self.assertIsNone(wake.wire(common, relays, lambda value: value, {}, lambda *args: None))
        self.assertIsNone(wake.wire({**common, "BUZZ_WAKE_CLIENTS": "claude-chat"}, relays, lambda value: value, {}, lambda *args: None))
        configured = wake.wire({**common, "BUZZ_WAKE_CLIENTS": "codex"}, relays, lambda value: value, {}, lambda *args: None)
        self.assertEqual(configured.clients, ["codex"])


if __name__ == "__main__":
    unittest.main()
