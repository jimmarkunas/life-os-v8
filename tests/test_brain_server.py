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

    def test_history_chain_versions_and_tombstones_do_not_depend_on_row_order(self):
        path = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/platform/brain_host.py"
        spec = importlib.util.spec_from_file_location("made_up_history_chain_host", path)
        host_module = importlib.util.module_from_spec(spec)
        names = ("", ".platform", ".platform.clock", ".platform.gate", ".platform.graph")
        names += (".platform.notion", ".platform.notion.notion_adapter")
        with mock.patch.dict(sys.modules, {f"lifeos{name}": mock.MagicMock() for name in names}):
            with mock.patch.object(pathlib.Path, "read_text", return_value='{"operations": []}'):
                spec.loader.exec_module(host_module)

        def envelope(row):
            return json.loads(row["content"])

        def memory_fact(text, supersedes=None):
            return {"lifeos_memory": 1, "kind": "fact", "text": text, "source": "fixture",
                    "client": "fixture-caller", "workspace": "Personal", "ct": "2026-12-27T12:00:00-06:00",
                    "supersedes": supersedes}

        def run(current, tombstones, facts):
            primary_lists = []

            class Honcho:
                def listing(self, workspace, peer="lifeos-memory"):
                    if peer == "life-os-memory-quarantine":
                        return [
                            {"id": f"q-{ident}", "content": json.dumps({
                                "lifeos_memory": 1, "kind": "quarantined", "of": ident, "why": "superseded",
                                "client": "fixture-caller", "ct": "2026-12-28T12:00:00-06:00", "fact": fact,
                            })}
                            for ident, fact in facts.items()
                        ]
                    primary_lists.append(workspace)
                    active = {"id": current["item"]["id"], "content": json.dumps(current["envelope"])}
                    hidden = [
                        {"id": f"t-{index}", "content": json.dumps({
                            "lifeos_memory": 1, "kind": "tombstone", "of": ident, "why": why,
                            "by": "fixture-new-id", "client": "fixture-caller", "ct": "2026-12-29T12:00:00-06:00",
                        })}
                        for index, (ident, why) in enumerate(tombstones)
                    ]
                    return [active, *hidden]

            host_module.memory_honcho = types.SimpleNamespace(
                WORKSPACES={"Personal": "personal"}, QUARANTINE="life-os-memory-quarantine",
                run=lambda *args: {"items": [current["item"]]}, _envelope=envelope,
            )
            host = object.__new__(host_module.Host)
            host._honcho = Honcho()
            host.scope = lambda caller: frozenset({"Personal"})
            result = host.memory_history("fixture-caller", "fixture topic")
            self.assertEqual(primary_lists, ["personal"])
            return result

        def current_record(ident, text, supersedes):
            item = {"id": ident, "status": "active", "text": text, "source": "fixture",
                    "stored_at_ct": "2026-12-29T12:00:00-06:00", "supersedes": supersedes}
            return {"item": item, "envelope": memory_fact(text, supersedes)}

        current = current_record("new-id", "Synthetic current", "middle-id")
        facts = {"middle-id": memory_fact("Synthetic middle", "old-id"),
                 "old-id": memory_fact("Synthetic oldest")}
        result = run(current, [("middle-id", "superseded"), ("old-id", "superseded")], facts)
        self.assertEqual([row["status"] for row in result], ["in force", "replaced", "replaced"])
        self.assertEqual([row["text"] for row in result], ["Synthetic current", "Synthetic middle", "Synthetic oldest"])

        facts["middle-id"] = memory_fact("Synthetic middle", "revoked-id")
        facts["revoked-id"] = memory_fact("Synthetic revoked", "old-id")
        facts["old-id"] = memory_fact("Synthetic oldest")
        base = [("middle-id", "superseded"), ("revoked-id", "revoked"), ("old-id", "superseded")]
        both = [("middle-id", "superseded"), ("revoked-id", "superseded"), ("revoked-id", "revoked"),
                ("old-id", "superseded")]
        for tombstones in (base, both, [base[0], both[2], both[1], base[2]]):
            result = run(current, tombstones, facts)
            shown = str(result)
            self.assertIn("Synthetic middle", shown)
            self.assertIn("Synthetic oldest", shown)
            self.assertNotIn("Synthetic revoked", shown)
            self.assertEqual(shown.count("missing"), 1)

        revoked_current = current_record("revoked-current", "Synthetic current", "middle-id")
        self.assertEqual(run(revoked_current, [("revoked-current", "revoked"),
                                               ("middle-id", "superseded")], facts), [])
