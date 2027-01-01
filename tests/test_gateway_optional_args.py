"""Two arguments that are listed as optional, and were refused: get_evidence without a filter, agent_status with a LOS8 ticket."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

FILES = Path(__file__).parents[1] / "gateway/files/lifeos"


def load(path, **stubs):
    names = ("lifeos", "lifeos.buzz", "lifeos.platform", "lifeos.platform.inbox", "lifeos.platform.jira")
    fake = {name: types.ModuleType(name) for name in names}
    for name, attributes in stubs.items():
        parent, _, child = name.replace("__", ".").rpartition(".")
        fake[f"{parent}.{child}"] = module = types.ModuleType(child)
        vars(module).update(attributes)
        setattr(fake[parent], child, module)
    spec = importlib.util.spec_from_file_location(path.stem + "_optional", FILES / path)
    found = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, fake):
        spec.loader.exec_module(found)
    return found


class OptionalArguments(unittest.TestCase):
    def test_evidence_without_a_filter_reads_every_evidence_type(self):
        relay = load(Path("buzz/relay.py"), lifeos__buzz__nip98={})
        asked = []
        one = relay.Relay.__new__(relay.Relay)
        one._paged = lambda community, op, flt, limit, cursor: asked.append(flt)
        one.evidence_page("buzz-production", limit=3)
        self.assertEqual(asked, [{"kinds": [9], "#t": list(relay.ETYPES) + list(relay.COUNCIL_TYPES)}])
        with self.assertRaises(relay.BuzzError):
            one.evidence_page("buzz-production", etype=relay.COUNCIL_TYPES[0], case="a")

    def test_agent_status_with_a_los8_ticket_answers_only_its_agents(self):
        orch = load(Path("platform/orchestrator.py"), lifeos__platform__agent_start={}, lifeos__platform__ct_stamp={},
                    lifeos__platform__native_first={}, lifeos__platform__inbox__inbox_send={}, lifeos__platform__jira__ticket_check={})
        asked = []

        def wire(op, client, args):
            asked.append(args)
            return {"agents": [{"agent": "a", "ticket": "LOS8-1"}, {"agent": "b", "ticket": "-"}]}

        with mock.patch.object(orch, "_client_of", lambda _: "c"), mock.patch.object(orch, "_data", lambda reply: reply), \
                mock.patch.object(orch, "_with_windows", lambda data, *_: data):
            got = orch.run("agent_status", {"ticket": "LOS8-1"}, {"gateway": wire})
            self.assertEqual((asked, [one["agent"] for one in got["agents"]]), ([{}], ["a"]))
            with self.assertRaises(orch.OrchestratorError):
                orch.run("agent_status", {"ticket": "JFM-1"}, {"gateway": wire})

    def test_a_dispatch_binds_an_open_watch_and_is_never_refused_for_one(self):
        orch = load(Path("platform/orchestrator.py"), lifeos__platform__agent_start={}, lifeos__platform__ct_stamp={},
                    lifeos__platform__native_first={}, lifeos__platform__inbox__inbox_send={}, lifeos__platform__jira__ticket_check={})
        asked = []
        watch = types.SimpleNamespace(dispatch_gate=lambda *a: asked.append(a) or ("LOS8-1", "no_panel"))
        buzz = types.ModuleType("lifeos.platform.buzz")
        buzz.buzz_watch = watch
        with mock.patch.dict(sys.modules, {"lifeos.platform.buzz": buzz}):
            self.assertIsNone(orch._bind_watch({"_client": "chatgpt-chat"}, "LOS8-1"))
        self.assertEqual(asked, [("chatgpt-chat", "LOS8-1", None)])


if __name__ == "__main__":
    unittest.main()
