import contextlib
import importlib.util
import io
import json
import pathlib
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from brain import server
from brain.contract import Refused


class Server(unittest.TestCase):
    def test_a_slow_memory_warm_does_not_delay_the_first_answer(self):
        warm_started, release_warm, index_started = threading.Event(), threading.Event(), threading.Event()
        state = {}

        def slow_warm(_host):
            warm_started.set()
            self.assertTrue(release_warm.wait(2))

        def index(_host):
            index_started.set()
            return {"status": "ok"}

        with mock.patch.object(server.text, "warm", side_effect=slow_warm), \
                mock.patch.object(server.text, "index", side_effect=index), \
                mock.patch.object(server.text, "_recent"), \
                mock.patch.object(server, "_run", return_value={"status": "ok"}), \
                mock.patch.object(server, "_log"):
            try:
                started = time.monotonic()
                server.wire(object(), state)
                self.assertTrue(warm_started.wait(1))
                answer = server.run("brain_map", {"_client": "claude"}, state)
                elapsed = time.monotonic() - started
                self.assertEqual(answer, {"status": "ok"})
                self.assertLess(elapsed, 0.15)
                self.assertFalse(index_started.is_set())
            finally:
                release_warm.set()
                state["stop"].set()
            self.assertTrue(index_started.wait(1))

    def test_an_answer_the_gateway_would_refuse_as_a_secret_arrives_with_that_text_hidden(self):  # SO-02 defect 3
        word = "tok" + "en"  # built here: no line of this file looks like a secret
        passages = [{"ref": "jira:SYN-1", "title": f"client_{word}={'q' * 12}", "text": f"Reset the {word}:\nafterwards tell Bo"},
                    {"ref": "jira:SYN-2", "title": "Paint the shed", "text": f"The {word}: see below"}]
        gate = server._GATE  # the gateway searches its reply, which holds the answer as JSON
        self.assertTrue(gate.search(repr(json.dumps(passages))))
        said = io.StringIO()
        with mock.patch.object(server, "_run", return_value={"status": "ok", "passages": passages}), mock.patch.object(server, "_log"), \
                contextlib.redirect_stderr(said):
            got = server.run("brain_search", {"_client": "claude"}, {})
        lines = [json.loads(line) for line in said.getvalue().splitlines()]
        self.assertEqual({(line["part"], line["ref"]) for line in lines}, {(f"label:{word}", "jira:SYN-1")})
        self.assertNotIn("qqqq", said.getvalue())  # never what matched
        self.assertFalse(gate.search(repr(json.dumps(got))))
        self.assertEqual([p["ref"] for p in got["passages"]], ["jira:SYN-1", "jira:SYN-2"])
        self.assertIn("[hidden]", got["passages"][0]["text"])
        self.assertEqual(got["passages"][1], passages[1])  # what the check allows stays as it is

    def test_gateway_notion_clients_are_thread_local_and_share_attempt_pacing(self):
        path = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/platform/brain_host.py"
        spec = importlib.util.spec_from_file_location("made_up_paced_host", path)
        host_module = importlib.util.module_from_spec(spec)
        lock, active, peak, started, clients = threading.Lock(), [0], [0], [], []

        class Client:
            def __init__(self, _environ, clock, **_kwargs):
                self.clock, self._client = clock, types.SimpleNamespace(_gap=0.4)
                clients.append(self)

            def call(self, *_args):
                self.clock()  # V7's local gap check.
                self.clock()  # The V8 shared gate immediately before each request attempt.
                with lock:
                    started.append(time.monotonic())
                    active[0] += 1
                    peak[0] = max(peak[0], active[0])
                try:
                    time.sleep(0.45)
                finally:
                    with lock:
                        active[0] -= 1
                return {}

        adapter = types.ModuleType("lifeos.platform.notion.notion_adapter")
        adapter.Client = Client
        platform = mock.MagicMock()
        platform.limits = types.SimpleNamespace(
            NOTION_GAP_SECONDS=0.4, NOTION_GAP_MAX_SECONDS=3.2, NOTION_RATE_SLOWDOWN=2.0
        )
        modules = {f"lifeos{name}": mock.MagicMock() for name in ("", ".platform", ".platform.clock", ".platform.gate", ".platform.graph", ".platform.notion")}
        modules["lifeos.platform"] = platform
        modules["lifeos.platform.notion.notion_adapter"] = adapter
        with mock.patch.dict(sys.modules, modules):
            with mock.patch.object(pathlib.Path, "read_text", return_value='{"operations": []}'):
                spec.loader.exec_module(host_module)
        reader = host_module.Readers("synthetic", {}, ("", ""))
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(reader.notion, ("pages/a", "pages/b", "pages/c")))
        request_clients = {id(client) for client in clients if client is not reader._notion}
        self.assertEqual(len(request_clients), 3)
        self.assertGreater(peak[0], 1)
        self.assertTrue(all(b - a >= 0.39 for a, b in zip(started, started[1:])), started)

        # a limit slows every client once, 20 good calls undo it, and the client that met it does not bring it back
        client, limited = reader._notion, [True]
        reader._pace_notion = lambda box: None

        def call(*_args):
            if limited.pop() if limited else False:
                client._client._gap *= 2
                raise RuntimeError("NOTION_RATE_LIMITED")
            return {}

        client.call = call
        timed = server.text.Timed(types.SimpleNamespace(notion=reader.notion, notion_pace=reader.notion_pace))
        timed.spent = {"page": 1.0}
        with self.assertRaises(RuntimeError):
            timed.notion("pages/a")
        with mock.patch.object(server, "_WAITING") as waiting:
            server._log(object(), "brain_read", {}, {"ref": None, "status": "ok"}, "ok", time.monotonic(), timed)
        line = json.loads(waiting.put_nowait.call_args[0][0][1])
        self.assertEqual((line["notion"], line["notion_gap_ms"], line["notion_limits"]), (1, [400, 800], 1))
        for _ in range(20):
            reader.notion("pages/a")
        reader._heed(client)
        self.assertEqual(reader.notion_pace(), (0.4, 1))

    def test_a_long_answer_says_it_is_cut(self):
        whole = {"status": "ok", "rows": [{"name": "x" * 900}] * 100, "total": 100}
        cut = server.fit(whole, "rows")
        self.assertTrue(0 < cut["shown"] == len(cut["rows"]) < 100 and cut["total"] == 100)
        self.assertEqual(server.fit({"rows": [1]}, "rows"), {"rows": [1]})

    def test_a_part_too_long_for_one_reply_is_cut_and_every_character_can_still_be_read(self):
        kids = [{"ref": "memory:x", "title": "Дочерняя страница"}] * 40
        words = "".join(chr(0x400 + n % 256) for n in range(12_000))
        for name, whole, more in (("one part", words, {}), ("three parts, astral signs", "🙂é\n" * 9_000, {"children": kids}), ("check with a source it could not read", words, {"could_not_read": ["Ж" * 100] * 6})):
            with self.subTest(name):
                read, part, seen, cuts = "", 1, [], 0
                while part:
                    got = self.read(whole, part, **more)
                    self.assertLessEqual(len(json.dumps(got)), 60_000)
                    self.assertEqual(got.get("children"), more.get("children"))
                    self.assertEqual([c["source"] for c in got["context"]["claims"]], ["memory:made up"])  # its source whole
                    self.assertTrue(all("first" in held for held in got["check"].values()), got["check"])  # and its check
                    self.assertEqual(got["check"].get("found_but_left_out", {"count": 0})["count"], got["parts"] - 1)
                    read, seen = read + got["text"], [*seen, part]
                    if "rest" in got:
                        cuts += 1
                        self.assertIn(f"part {got['part']} stops early. brain_read the same ref with part {got['rest']} for the rest of it", got["cut"])
                    part = got.get("rest") or (got["part"] + 1 if got["part"] < got["parts"] else 0)
                self.assertEqual(read, whole)
                self.assertTrue(cuts and len(seen) < 12, seen)

    def test_an_ordinary_part_is_the_same_as_before(self):
        for whole in ("Plain English words, \"quoted\".\n" * 900, "short", ""):
            for part in range(1, max(1, -(-len(whole) // 12_000)) + 1):
                got = self.read(whole, part)
                with mock.patch.object(server, "_within", lambda _op, args, run_with: run_with(args)):
                    self.assertEqual(got, self.read(whole, part))
                self.assertEqual(got["text"], whole[(part - 1) * 12_000:part * 12_000])
                self.assertFalse({"cut", "rest", "starts_at"} & {*got})
        for wrong in (3, 12_000 * server.REST + 1, server.REST + 3):  # no such part, nothing after its last character
            with self.assertRaises(Refused) as refused:
                self.read("x" * 24_000, wrong)
            self.assertEqual(refused.exception.reason, "BAD_QUERY")

    def read(self, whole, part, **more):
        """brain_read as the gateway calls it, on a made-up original."""
        original = {"source": "memory", "title": "Made up", "edited": "2026-12-31", "text": whole, **more}
        with mock.patch.object(server.text, "_allowed", return_value={"Personal"}), mock.patch.object(server.text, "_original", side_effect=lambda *_: dict(original)), \
             mock.patch.object(server.text, "_seen", side_effect=lambda _host, _ws, _ref, children, _allowed: children), mock.patch.object(server, "_log"):
            return server.run("brain_read", {"_client": "claude", "ref": "memory:made up", "part": part}, {"host": mock.MagicMock()})

    def test_a_failed_refresh_is_tried_again_soon_and_the_goals_hook_keeps_its_four_hours(self):
        waits, hooks, state = [], [], {}
        host = types.SimpleNamespace(after_index=lambda: hooks.append(sum(waits)))
        limited = Refused("SOURCE_UNAVAILABLE")
        limited.__context__ = RuntimeError("NOTION_HTTP_429")
        outcomes = [limited, sqlite3.OperationalError("made up"), *[{"status": "partial"}] * 5, {"status": "ok"}, {"status": "ok"}]
        state["stop"] = types.SimpleNamespace(is_set=lambda: len(waits) == len(outcomes), wait=waits.append)
        seen = []

        def index(_):
            seen.append(state.get("index", {}).get("failure"))
            got = outcomes[len(waits)]
            if isinstance(got, Exception):
                raise got
            return got

        with mock.patch.object(server.text, "index", side_effect=index), mock.patch.object(server.text, "_recent", side_effect=OSError) as ahead:
            server._index(host, state)
        self.assertEqual(ahead.call_args_list, [mock.call(host, frozenset(server.WORKSPACES))] * len(hooks))  # and its failure stops nothing
        self.assertEqual(seen[1:3], ["rate_limited", "database"])
        self.assertEqual(waits, [300, 900, 3600, 3600, 3600, 2400, 3600, 14400, 14400])
        self.assertEqual(hooks[:2], [0, 14400])
        self.assertTrue(all(b - a >= 14400 for a, b in zip(hooks, hooks[1:])), hooks)

    def test_warm_is_said_only_when_the_graph_is_held_too(self):
        for broken, warm in ((OSError, False), (None, True)):
            state = {"warm": threading.Event()}
            with mock.patch.object(server.graph, "warm", side_effect=broken), mock.patch.object(server.text, "warm"):
                server._warm(None, state)
            self.assertEqual(state["warm"].is_set(), warm)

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

    def test_what_is_read_ahead_is_what_a_live_login_may_read_through_its_scope(self):
        path = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/platform/brain_host.py"
        spec = importlib.util.spec_from_file_location("made_up_scopes_host", path)
        module, names = importlib.util.module_from_spec(spec), ("", ".platform", ".platform.clock", ".platform.gate", ".platform.graph")
        names += (".platform.notion", ".platform.notion.notion_adapter")
        with mock.patch.dict(sys.modules, {f"lifeos{n}": mock.MagicMock() for n in names}):
            with mock.patch.object(pathlib.Path, "read_text", return_value='{"operations": []}'):
                spec.loader.exec_module(module)
        clients = [{"transport": "http", "facts": {"oauth_client": "pat"}}, {"transport": "http", "facts": {"credential": "gone"}},
                   {"transport": "stdio", "facts": {"os_user": "made-up"}}]
        module.mcp_access.load.return_value = types.SimpleNamespace(clients=clients)
        held = {"pat": frozenset({"Personal", "TGP"})}
        host = object.__new__(module.Host)
        host._refused = Refused
        with mock.patch.object(module, "scope", side_effect=lambda caller: held.get(caller, frozenset())):
            self.assertEqual(host.held_scopes(), {"Personal", "TGP"})
            own = module.Host.scope  # as the run on real data takes a workspace away
            with mock.patch.object(module.Host, "scope", lambda self, caller: own(self, caller) - {"TGP"}):
                self.assertEqual(host.held_scopes(), {"Personal"})

    def test_questions_go_to_the_model_in_one_call_and_come_back_in_order(self):
        path = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/platform/brain_host.py"
        spec = importlib.util.spec_from_file_location("made_up_embedding_host", path)
        module, names = importlib.util.module_from_spec(spec), ("", ".platform", ".platform.clock", ".platform.gate", ".platform.graph")
        names += (".platform.notion", ".platform.notion.notion_adapter")
        with mock.patch.dict(sys.modules, {f"lifeos{n}": mock.MagicMock() for n in names}):
            with mock.patch.object(pathlib.Path, "read_text", return_value='{"operations": []}'):
                spec.loader.exec_module(module)
        waiting, calls = [0], []
        module.graph_connected = types.SimpleNamespace(_TURN=threading.Condition(), _QUESTIONS=waiting, MODEL="made-up", DIMENSIONS=2)
        rows = [{"index": 1, "embedding": [3, 4]}, {"index": 0, "embedding": [1, 2]}]

        def call(path, body):
            calls.append((path, body, waiting[0]))
            return {"data": rows}

        host = object.__new__(module.Host)
        host._embed = types.SimpleNamespace(_call=call)
        self.assertEqual(host.embed_questions(["kite", "sail"]), [[1.0, 2.0], [3.0, 4.0]])
        sent = {"model": "made-up", "input": ["search_query: kite", "search_query: sail"]}
        self.assertEqual(calls, [("/v1/embeddings", sent, 1)])  # documents wait meanwhile
        self.assertEqual(host.embed_memories(["kite", "sail"]), [[1.0, 2.0], [3.0, 4.0]])
        self.assertEqual(calls[1][1]["input"], ["search_document: kite", "search_document: sail"])
        rows.pop()
        with self.assertRaises(ValueError):
            host.embed_questions(["kite", "sail"])
        self.assertEqual(waiting, [0])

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


class Kept:
    def __init__(self, folder, scope=("Personal",)):
        self.folder, self.held = folder, frozenset(scope)

    def scope(self, caller):
        return self.held

    def state_dir(self):
        return self.folder

    def today(self):
        return "2027-03-10"


class Lookups(unittest.TestCase):
    def setUp(self):
        self.host = Kept(tempfile.mkdtemp())
        self.path = pathlib.Path(self.host.folder) / "lookups.jsonl"
        self.row, self.page = "Personal/Person:" + "a1" * 8, "notion:" + "b2" * 16
        for name, got in (("brain_map", {"status": "ok"}), ("brain_find", {"status": "ok", "rows": [{"id": self.row, "name": "Made Up"}] * 30})):
            self.stub(server.graph, name, return_value=got)
        passages = [{"ref": self.page, "title": "Secret title", "text": "secret words"}, {"ref": "memory:a secret question"}]
        self.stub(server.text, "brain_search", return_value={"status": "partial", "passages": passages})
        self.stub(server.text, "brain_read", return_value={"status": "ok", "ref": self.page, "title": "Secret title", "text": "secret words"})

    def stub(self, where, name, **how):
        patch = mock.patch.object(where, name, **how)
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, op, caller="claude", **args):
        try:
            return server.run(op, {"_client": caller, **args}, {"host": self.host})
        finally:
            server._WAITING.join()  # the line is written by its own thread

    def test_brain_map_never_hints_at_a_failure_in_a_workspace_the_caller_cannot_see(self):
        def seen(**index):
            with mock.patch.object(server.text, "failed_rows", return_value={}):
                return server.run("brain_map", {"_client": "claude"}, {"host": self.host, "index": {"as_of": "now", **index}})["text_index"]
        nothing_failed, elsewhere_failed = seen(status="ok"), seen(status="partial", failure="drive")
        self.assertEqual(nothing_failed, {"status": "ok", "as_of": "now"})
        self.assertEqual(elsewhere_failed, nothing_failed)
        whole = {"status": "SOURCE_UNAVAILABLE", "failure": "drive"}  # the whole refresh failed: everyone reads why
        self.assertEqual(seen(**whole), {"as_of": "now", **whole})

    def lines(self):
        return [json.loads(x) for x in self.path.read_text().splitlines()]

    def test_every_call_leaves_one_line_with_ids_and_no_words(self):
        self.call("brain_map")
        self.call("brain_find", query="secret query")
        self.call("brain_search", question="a secret question")
        self.call("brain_read", ref=self.page)
        server.text.brain_read.side_effect = Refused("UNKNOWN_REF")
        with self.assertRaises(Refused):
            self.call("brain_read", "codex", ref=self.page)
        got = self.lines()
        self.assertEqual([sorted(x) for x in got], [["caller", "ms", "n", "op", "refs", "status", "t", "ws"]] * 4 + [["op", "status", "t"]])
        self.assertEqual([x["op"] for x in got], ["brain_map", "brain_find", "brain_search", "brain_read", "brain_read"])
        self.assertEqual([x["refs"] for x in got[:4]], [[], [self.row], [self.page, "memory"], [self.page]])
        self.assertEqual([x["n"] for x in got[:4]], [1, 30, 2, 1])
        self.assertEqual([x["status"] for x in got], ["ok", "ok", "partial", "ok", "UNKNOWN_REF"])
        self.assertEqual((got[0]["caller"], got[3]["caller"], self.path.stat().st_mode & 0o777), ("claude", "claude", 0o600))
        self.assertNotIn("secret", self.path.read_text().casefold())
        self.assertNotIn("Made Up", self.path.read_text())
        server.graph.brain_find.return_value = {"status": "ok", "rows": [{"id": f"Personal/Task:{n:016x}"} for n in range(30)]}
        self.call("brain_find", query="q")
        self.assertEqual(len(self.lines()[-1]["refs"]), 20)

    def test_parallel_stage_sums_are_labeled_in_the_lookup_line(self):
        self.stub(server.text, "Timed", return_value=types.SimpleNamespace(
            spent={"page": 0.3, "blocks": 0.6, "recent": 0.2}, requests=3, parallel_stages={"page", "blocks"}
        ))
        self.call("brain_read", ref=self.page)
        line = self.lines()[-1]
        self.assertEqual(line["parallel_stage_sums"], ["blocks", "page"])
        self.assertEqual(line["notion"], 3)

    def test_only_the_newest_lines_are_kept(self):
        self.path.write_text("".join(json.dumps({"t": str(n)}) + "\n" for n in range(5000)))
        self.call("brain_map")
        got = self.lines()
        self.assertLessEqual(len(got), 5000)
        self.assertEqual((got[-1]["op"], got[-2]["t"]), ("brain_map", "4999"))

    def test_a_log_that_fails_changes_no_answer(self):
        self.stub(Kept, "state_dir", side_effect=OSError("full"))
        self.assertEqual(self.call("brain_map")["status"], "ok")
        server.text.brain_read.side_effect = Refused("UNKNOWN_REF")
        with self.assertRaisesRegex(Refused, "UNKNOWN_REF"):
            self.call("brain_read", ref=self.page)

    def test_times_that_cannot_be_written_change_no_answer(self):
        self.stub(server.text, "Timed", return_value=mock.Mock(spent={"page": "no number"}, requests=1))
        self.assertEqual(self.call("brain_read", ref=self.page)["text"], "secret words")
        self.assertFalse(self.path.exists())

    def test_refs_are_shown_only_to_who_holds_every_workspace_they_came_from(self):
        server.graph.brain_find.return_value = {"status": "ok", "rows": [{"id": self.row, "ws": "Personal"}, {"id": "TGP/Person:" + "c3" * 8, "ws": "TGP"}]}
        self.call("brain_find", query="q")

        def shown():
            return json.loads(self.call("brain_read", ref="lookups")["text"].splitlines()[-1])

        self.assertEqual((shown()["op"], "refs" in shown(), "ws" in shown(), shown()["n"]), ("brain_find", False, False, 2))
        self.host.held = frozenset({"Personal", "TGP"})
        self.assertEqual(len(shown()["refs"]), 2)

    def test_the_answer_does_not_wait_for_the_log(self):
        hold, started = threading.Event(), threading.Event()

        def slow(*_):
            started.set()
            hold.wait(5)

        with mock.patch.object(server, "_append", side_effect=slow) as written:
            began = time.monotonic()
            for _ in range(server.LOG_QUEUE + 5):  # the writer is stuck: the queue fills and further lines are dropped
                self.assertEqual(server.run("brain_map", {"_client": "claude"}, {"host": self.host})["status"], "ok")
            self.assertLess(time.monotonic() - began, 2)
            self.assertTrue(started.wait(2))
            hold.set()
            server._WAITING.join()
        self.assertLessEqual(written.call_count, server.LOG_QUEUE + 1)

    def test_search_log_keeps_numeric_stage_times_without_the_question(self):
        def search(timed, caller, question, workspace=None, limit=None):
            timed.stage("question embedding")
            timed.stage(None)
            timed.stage("memory vectors")
            timed.stage(None)
            return {"status": "ok", "passages": []}

        with mock.patch.object(server.text, "brain_search", side_effect=search):
            self.call("brain_search", question="Synthetic private query")
        line = self.lines()[-1]
        self.assertIn("memory vectors", line["stages"])
        self.assertTrue(all(type(value) is int for value in line["stages"].values()))
        self.assertNotIn("Synthetic private query", json.dumps(line))

    def test_only_jims_chat_reads_the_log_newest_first(self):
        self.call("brain_map", "codex")
        self.call("brain_find", query="q")
        got = self.call("brain_read", ref="lookups")
        shown = [json.loads(x) for x in got["text"].splitlines()]
        self.assertEqual([x["op"] for x in shown], ["brain_find", "brain_map"])
        self.assertEqual((got["part"], got["parts"], got["ref"]), (1, 1, "lookups"))
        for caller in ("codex", "mac-claude-code", "claude-code-web", "duet", "muse", "openclaw"):
            with self.assertRaisesRegex(Refused, "UNKNOWN_REF"):
                self.call("brain_read", caller, ref="lookups")
        self.host.held = frozenset({"Bytalos"})
        with self.assertRaisesRegex(Refused, "UNKNOWN_REF"):
            self.call("brain_read", ref="lookups")
        server.text.brain_read.assert_not_called()
