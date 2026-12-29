import importlib.util
import json
import pathlib
import sys
import types
import unittest
from unittest import mock

from brain import server
from brain.contract import Refused


class Server(unittest.TestCase):
    def test_a_long_answer_says_it_is_cut(self):
        whole = {"status": "ok", "rows": [{"name": "x" * 900}] * 100, "total": 100}
        cut = server.fit(whole, "rows")
        self.assertTrue(0 < cut["shown"] == len(cut["rows"]) < 100 and cut["total"] == 100)
        self.assertEqual(server.fit({"rows": [1]}, "rows"), {"rows": [1]})

    def test_no_caller_and_a_broken_source_give_a_fixed_code_only(self):
        with self.assertRaisesRegex(Refused, "NOT_ALLOWED"):
            server.run("brain_map", {}, {"host": object()})
        with mock.patch.object(server.graph, "brain_map", side_effect=RuntimeError("Made-up Person")):
            with self.assertRaises(Refused) as caught:
                server.run("brain_map", {"_client": "made-up"}, {"host": object()})
        self.assertEqual(str(caught.exception), "SOURCE_UNAVAILABLE")

    def test_the_old_route_points_a_caller_that_holds_the_brain_to_it(self):
        path = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/platform/brain_host.py"
        spec = importlib.util.spec_from_file_location("made_up_host", path)
        host, names = importlib.util.module_from_spec(spec), ("", ".platform", ".platform.clock", ".platform.gate", ".platform.graph")
        names += (".platform.notion", ".platform.notion.notion_adapter")
        with mock.patch.dict(sys.modules, {f"lifeos{n}": mock.MagicMock() for n in names}):
            with mock.patch.object(pathlib.Path, "read_text", return_value='{"operations": []}'):
                spec.loader.exec_module(host)
        old = {"status": "OK", "facts": ["made up"]}
        held = {"holder": {"Personal"}, "other": frozenset(), "part": {"Bytalos"}}
        with mock.patch.object(host, "scope", side_effect=held.__getitem__):  # an unknown name raises: the answer still comes
            ask = host.pointing(lambda op, args, _: args.get("out", old), {"server": object()})
            got = ask("ask_sources", {"_client": "holder"}, {})
            self.assertEqual((next(iter(got)), {k: v for k, v in got.items() if k != "use_instead"}), ("use_instead", old))
            self.assertTrue(all(tool in got["use_instead"] for tool in server.TOOLS))
            long = {"facts": ["x" * host.MAX_POINTED]}
            for op, args in (("ask_sources", {"_client": "other"}), ("ask_sources", {"_client": "part"}), ("graph_related", {"_client": "holder"}),
                             ("ask_sources", {"_client": "unknown"}), ("ask_sources", {"_client": "holder", "out": long})):  # fmt: skip
                self.assertIs(ask(op, args, {}), args.get("out", old))
            self.assertIs(host.pointing(lambda *_: old, {})("ask_sources", {"_client": "holder"}, {}), old)  # no brain running

    def test_memory_history_never_returns_a_revoked_version(self):
        path = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/platform/brain_host.py"
        spec = importlib.util.spec_from_file_location("made_up_history_host", path)
        host_module = importlib.util.module_from_spec(spec)
        names = ("", ".platform", ".platform.clock", ".platform.gate", ".platform.graph")
        names += (".platform.notion", ".platform.notion.notion_adapter")
        with mock.patch.dict(sys.modules, {f"lifeos{name}": mock.MagicMock() for name in names}):
            with mock.patch.object(pathlib.Path, "read_text", return_value='{"operations": []}'):
                spec.loader.exec_module(host_module)

        tombstone = {"lifeos_memory": 1, "kind": "tombstone", "of": "old-id", "why": "revoked"}
        quarantine = {
            "lifeos_memory": 1,
            "kind": "quarantined",
            "of": "old-id",
            "fact": {"text": "Synthetic revoked memory", "source": "fixture", "ct": "2026-12-28T12:00:00-06:00"},
        }

        class Honcho:
            def listing(self, workspace, peer="lifeos-memory"):
                row = quarantine if peer == "lifeos-memory-quarantine" else tombstone
                return [{"content": json.dumps(row)}]

        def envelope(row):
            return json.loads(row["content"])

        def dead(rows):
            return {
                row["of"]: {"why": row.get("why")}
                for item in rows
                if (row := envelope(item)).get("kind") == "tombstone"
            }

        host_module.memory_honcho = types.SimpleNamespace(
            WORKSPACES={"Personal": "personal"},
            QUARANTINE="life-os-memory-quarantine",
            run=lambda *args: {
                "items": [{"id": "new-id", "status": "active", "text": "Synthetic current memory", "supersedes": "old-id", "stored_at_ct": "2026-12-29T12:00:00-06:00"}]
            },
            _dead=dead,
            _envelope=envelope,
        )
        host = object.__new__(host_module.Host)
        host._honcho = Honcho()
        host.scope = lambda caller: frozenset({"Personal"})
        got = host.memory_history("fixture-caller", "fixture topic")
        joined = str(got)
        self.assertIn("Synthetic current memory", joined)
        self.assertIn("missing", joined)
        self.assertNotIn("Synthetic revoked memory", joined)
