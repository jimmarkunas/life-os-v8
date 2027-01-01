"""gateway/release.py: V8's files win over the frozen ones, a changed or strange file stops the release, verify finds each difference."""

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from gateway import release as r

OLD = "a" * 40


def line(path, data):
    return f"{hashlib.sha256(data).hexdigest()}  {path}"


class Release(unittest.TestCase):
    def setUp(self):
        self.text = "\n".join(["# made up", OLD, line("lifeos/one.py", b"one"), line("bin/run", b"run"), line("lifeos/two.py", b"two")])
        self.tree = {"brain/server.py": b"brain", "gateway/files/lifeos/two.py": b"new two", "gateway/base.txt": self.text.encode()}
        self.web = {"lifeos/one.py": b"one", "deploy/buzz-mcp/run": b"run"}
        self.enterContext(mock.patch.object(r, "git", self.git))
        self.guard_patch = mock.patch.object(r, "guard_commit")
        self.guard_patch.start()
        self.addCleanup(self.guard_patch.stop)

    def git(self, verb, *args):
        return "\n".join(n for n in self.tree if n != "gateway/base.txt").encode() if verb == "ls-tree" else self.tree[args[0].split(":")[1]]

    def open(self, url, timeout):
        return io.BytesIO(self.web[url.split(OLD + "/")[1]])

    def test_v8_files_win_and_the_rest_is_the_frozen_version(self):
        got = r.release("c", self.open)
        self.assertEqual(got, {"lifeos/one.py": b"one", "bin/run": b"run", "lifeos/two.py": b"new two", "vendor/brain/server.py": b"brain"})

    def test_a_changed_frozen_file_or_a_strange_line_stops_the_release(self):
        self.web["lifeos/one.py"] = b"other"
        with self.assertRaises(SystemExit):
            r.release("c", self.open)
        for bad in (line("../etc/x", b""), "zz  lifeos/x.py"):
            with self.assertRaises(SystemExit):
                r.base(f"{OLD}\n{bad}")

    def test_a_package_is_the_pinned_wheel_or_the_release_stops(self):
        held, url = io.BytesIO(), "https://files.pythonhosted.org/kite.whl"
        with zipfile.ZipFile(held, "w") as wheel:
            wheel.writestr("kite/__init__.py", b"up")
        web = lambda *_, **__: io.BytesIO(held.getvalue())  # noqa: E731
        good = line(url, held.getvalue()).replace("  ", " ")
        self.assertEqual(r.packages(f"# made up\n{good}", web), {"vendor/kite/__init__.py": b"up"})
        for bad in (line(url, b"other"), good.replace("files.pythonhosted.org", "example.org")):
            with self.assertRaises(SystemExit):
                r.packages(bad, web)

    def test_verify_names_each_difference(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "a").write_bytes(b"1")
        with mock.patch("builtins.print"):
            self.assertEqual((r.verify("c", folder, {"a": b"1"}), r.verify("c", folder, {"a": b"2"}), r.verify("c", folder, {"b": b"1"})), (0, 1, 1))

    def test_verify_names_a_link_a_planted_cache_and_a_tool_that_cannot_run(self):
        for plant in ("link", "cache", "mode"):
            folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
            (folder / "bin").mkdir()
            (folder / "bin/run").write_bytes(b"1")
            (folder / "bin/run").chmod(0o600 if plant == "mode" else 0o755)
            if plant == "link":
                (folder / "linked").symlink_to(tempfile.gettempdir())
                (folder / "bin/ghost").symlink_to("nowhere")
            if plant == "cache":
                (folder / "__pycache__").mkdir()
                (folder / "__pycache__/a.pyc").write_bytes(b"x")
            with mock.patch("builtins.print"):
                self.assertEqual(r.verify("c", folder, {"bin/run": b"1"}), 1, plant)

    def test_a_brain_import_the_release_does_not_hold_stops_it(self):
        self.tree["brain/server.py"] = b"def f():\n    from lifeos import one, gone\n    from lifeos.two import thing\n"
        with self.assertRaisesRegex(SystemExit, "brain_import_missing lifeos.gone$"):
            r.release("c", self.open)

    def test_every_import_of_the_real_brain_is_in_the_release(self):
        _, files = r.base((r.ROOT / "gateway/base.txt").read_text())
        held = dict.fromkeys([*files, *(p.relative_to(r.ROOT / r.OWN).as_posix() for p in (r.ROOT / r.OWN).rglob("*.py"))], b"")
        held.update({f"vendor/brain/{p.name}": p.read_bytes() for p in (r.ROOT / "brain").glob("*.py")})
        self.assertEqual(r.unmet(held), [])

    def test_a_release_keeps_the_switched_on_grants(self):
        self.tree.update({name: (r.ROOT / name).read_bytes() for name in r.GRANTS})
        empty = {"clients": [], "credentials": [], "policy": {"agents": {}}}
        whole = {p: json.dumps({**({"principals": []} if "catalog" in p else empty), **{part: {} if part == "tool_purpose" else [] for part in parts}}).encode()
                 for p, parts in r.ACCESS.items()}
        got = {p: json.loads(data) for p, data in r.granted("c", whole).items()}
        held = {(row["principal"], row["tool"]) for row in got["lifeos/platform/mcp_access.json"]["grants"]}
        self.assertEqual(held, {("claude-chat", "goals_save"), ("chatgpt-chat", "goals_save"), ("dcc-briefing", "daily_briefing"),
                                ("mac-claude-code", "test_brain"), ("codex", "test_brain"),
                                *((login, tool) for login in ("mac-claude-code", "codex") for tool in ("brain_map", "brain_find", "brain_search", "brain_read")),
                                ("mac-claude-code-bytalos", "brain_find"), ("codex-bytalos", "brain_find"),
                                *(("claude-chat", tool) for tool in ("app_chats", "app_chat_show", "app_chat_new"))})
        self.assertEqual(len(got["lifeos/platform/capability_catalog.json"]["capabilities"]), 18)
        self.assertEqual([p["id"] for p in got["lifeos/platform/capability_catalog.json"]["principals"]], ["codex-bytalos", "dcc-briefing"])  # no TGP one
        self.assertEqual(list(got["lifeos/platform/mcp_access.json"]["policy"]["agents"].values()), [{"buzz": "read"}])  # the one login: it reads

    def test_a_login_brings_its_client_credential_and_policy(self):
        login = {"client": {"id": "x", "policy_key": "k"}, "credential": {"id": "x"}, "policy": {"buzz": "read"}}
        plain = {"tool_purpose": {}, "grants": [], "capabilities": []}
        rows = {**plain, "login": login}
        self.tree.update({name: json.dumps(rows if name == r.GRANTS[0] else plain).encode() for name in r.GRANTS})
        access = {"tool_purpose": {}, "grants": [], "clients": [], "credentials": [], "policy": {"agents": {}}}
        whole = {p: json.dumps(access if "mcp_access" in p else {"principals": [], "capabilities": []}).encode() for p in r.ACCESS}
        whole = r.granted("c", whole)
        got = json.loads(whole["lifeos/platform/mcp_access.json"])
        self.assertEqual([p["id"] for p in json.loads(whole["lifeos/platform/capability_catalog.json"])["principals"]], ["x"])
        self.assertEqual((got["clients"], got["credentials"], got["policy"]["agents"]), ([login["client"]], [login["credential"]], {"k": login["policy"]}))

    def test_the_real_list_is_well_formed(self):
        _, files = r.base((r.ROOT / "gateway/base.txt").read_text())
        self.assertIn("lifeos/buzz/mcp.py", files)
        self.assertFalse([p for p in files if p.startswith("vendor/brain/")])

    def test_real_data_record_is_exact_commit_all_pass_and_has_all_real_reads(self):
        runner = hashlib.sha256(b"runner-account").hexdigest()
        author = "synthetic-author-id"
        record = {"schema": 1, "commit": OLD, "runner_sha256": runner, "source_reads": {"index": "READ", "graph": "READ", "memories": "READ"},
                  "questions": [{"number": 1, "result": "PASS"}, {"number": 2, "result": "PASS"}], "finished_at": "2026-12-31T23:59:59Z"}
        self.assertTrue(r.valid_real_data_record(OLD, author, record))
        variants = []
        variants.append({**record, "commit": "b" * 40})
        variants.append({**record, "runner_sha256": hashlib.sha256(author.encode()).hexdigest()})
        variants.append({**record, "source_reads": {**record["source_reads"], "graph": "NOT_READ"}})
        variants.append({**record, "questions": [{"number": 1, "result": "PASS"}, {"number": 2, "result": "FAIL"}]})
        variants.append({**record, "questions": [{"number": 1, "result": "PASS"}, {"number": 3, "result": "PASS"}]})
        variants.append({**record, "question_text": "must not be recorded"})
        variants.append({**record, "schema": True})
        variants.append({**record, "finished_at": "2026-13-31T23:59:59Z"})
        self.assertTrue(all(not r.valid_real_data_record(OLD, author, bad) for bad in variants))

    def test_guard_requires_record_for_brain_and_gateway_changes_but_not_grants_only(self):
        self.guard_patch.stop()
        with mock.patch.object(r, "protected_paths", return_value=["brain/server.py"]), mock.patch.object(r, "require_real_data", side_effect=SystemExit("real_data_record_missing")) as need:
            with self.assertRaisesRegex(SystemExit, "real_data_record_missing"):
                r.guard_commit(OLD)
            need.assert_called_once_with(OLD)
        with mock.patch.object(r, "protected_paths", return_value=[]), mock.patch.object(r, "require_real_data") as need:
            r.guard_commit(OLD)
            need.assert_not_called()

    def test_rollback_is_only_the_ancestor_direction(self):
        with mock.patch.object(r.subprocess, "run", return_value=None) as run:
            self.assertTrue(r.rollback_from("new", "old"))
            args = run.call_args.args[0]
            self.assertEqual(args[-4:], ["merge-base", "--is-ancestor", "old", "new"])

    def test_release_entrypoints_call_the_gate(self):
        import ast
        source = (r.ROOT / "gateway/release.py").read_text()
        tree = ast.parse(source)
        calls = {}
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in {"release", "build", "brain", "activate"}:
                calls[node.name] = any(isinstance(item, ast.Call) and isinstance(item.func, ast.Name) and item.func.id == "guard_commit" for item in ast.walk(node))
        self.assertEqual(calls, {"release": True, "build": True, "brain": True, "activate": True})

    def test_activation_refuses_before_switch_when_the_gate_fails(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        old, target = folder / OLD, folder / ("b" * 40)
        old.mkdir()
        target.mkdir()
        link = folder / "current"
        link.symlink_to(old)
        with mock.patch.object(r, "guard_commit", side_effect=SystemExit("real_data_record_missing")), mock.patch.object(r.subprocess, "run") as run:
            with self.assertRaisesRegex(SystemExit, "real_data_record_missing"):
                r.activate("b" * 40, target, link)
        self.assertEqual(link.resolve(), old.resolve())
        run.assert_not_called()
