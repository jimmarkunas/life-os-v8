import pathlib
import subprocess
import sys
import tempfile
import unittest

from scripts.impact import impact

ROOT = pathlib.Path(__file__).resolve().parents[1]


def build(files):
    root = pathlib.Path(tempfile.mkdtemp())
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


class ImpactTests(unittest.TestCase):
    def test_lists_every_candidate_and_its_evidence_without_a_hidden_tail(self):
        files = {
            "pkg/__init__.py": "",
            "pkg/core.py": "X = 1\n",
            "pkg/other.py": "Y = 1\n",
            "docs/map.json": '{"pkg/core.py": 1}',
            ".github/workflows/ci.yml": "run: python3 -m pkg.core\n",
            "pkg/note.md": "pkg/core.py",
            ".worktrees/copy/pkg/shadow.py": "from pkg import core\nprint(core.X)\n",
        }
        for n in range(14):
            files[f"pkg/user{n}.py"] = "from pkg import core\nprint(core.X)\n"
        for n in range(9):
            files[f"tests/test_u{n}.py"] = "from pkg import core\n"
        files["tests/test_far.py"] = "from pkg import user1\n"
        out = impact(build(files), ["pkg/core.py"])
        listed = dict(out["first"])
        self.assertEqual(set(listed), {".github/workflows/ci.yml", *(f"pkg/user{n}.py" for n in range(14))})
        self.assertEqual(listed[".github/workflows/ci.yml"], "runs or ships core.py")
        self.assertNotIn("docs/map.json", listed)  # a registry that names it is not a user
        self.assertNotIn(".worktrees/copy/pkg/shadow.py", listed)  # a copied checkout is not this repository
        self.assertEqual({f for f, _ in out["tests"]}, {*(f"tests/test_u{n}.py" for n in range(9)), "tests/test_far.py"})
        reasons = dict(out["tests"])
        self.assertTrue(all("directly" in reasons[f"tests/test_u{n}.py"] for n in range(9)))
        self.assertIn("which uses a changed file", reasons["tests/test_far.py"])

    def test_a_test_that_loads_a_python_file_by_path_is_named(self):
        files = {
            "pkg/core.py": "VALUE = 1\n",
            "tests/test_core.py": (
                'import importlib.util\n'
                'spec = importlib.util.spec_from_file_location("core", "pkg/core.py")\n'
                "module = importlib.util.module_from_spec(spec)\n"
            ),
        }
        out = impact(build(files), ["pkg/core.py"])
        self.assertEqual(out["tests"], [("tests/test_core.py", "names core.py directly")])

    def test_two_files_and_the_test_of_both_come_first(self):
        files = {"a.py": "", "b.py": "import a\n", "c.py": "import a\n", "tests/test_both.py": "import a\nimport b\n"}
        out = impact(build(files), ["a.py", "b.py"])
        self.assertEqual([f for f, _ in out["first"]][:3], ["a.py", "b.py", "tests/test_both.py"])
        self.assertEqual(out["tests"][0][0], "tests/test_both.py")

    def test_a_file_that_is_not_python(self):
        files = {
            "deploy/ship.sh": "echo",
            "tests/test_ship.py": "SH = 'deploy/ship.sh'\n",
            "deploy/run.sh": "sh deploy/ship.sh\n",
        }
        out = impact(build(files), ["deploy/ship.sh"])
        self.assertEqual([f for f, _ in out["first"]], ["deploy/run.sh"])
        self.assertEqual([f for f, _ in out["tests"]], ["tests/test_ship.py"])

    def test_an_operation_its_grant_and_the_module_it_is_handed_to(self):  # life-os-v7 #2576
        files = {
            "app/threads.py": 'OPS = {"followup_threads": 1}\ndef run(op): ...\n',
            "app/context.py": "def wire(readers): ...\n",
            "app/report.py": "def show(rows): ...\n",
            "app/server.py": "from app import context, report, threads\n"
            'context.wire({"followup": (lambda: threads.run("x")) if threads else None})\nreport.show(threads.run("x"))\n',
            "app/ops.json": '[{"name": "followup_threads"}]',
            "app/access.json": '{"grants": [{"tool": "followup_threads"}]}',
            "app/other.json": '[{"name": "followup_threads_old"}, "app/threads.py"]',
        }
        listed = [f for f, _ in impact(build(files), ["app/threads.py"])["first"]]
        # not other.json (another operation, a mere mention) and not report.py (it is given a result)
        self.assertEqual(listed, ["app/access.json", "app/ops.json", "app/context.py", "app/server.py"])

    def test_a_workflow_and_the_stage_it_runs(self):  # life-os-v7 #1697
        week, goals = ".github/workflows/week.yml", ".github/workflows/goals.yml"
        files = {
            "app/week.py": "",
            "app/goals.py": "",
            "app/run.py": 'def _goals():\n    from app import goals\nT = {"the-week": lazy("app.week"), "the-goals": _goals}\n',
            week: "run: python -m app.run the-week --live\n",
            goals: "run: python -m app.run the-goals\n",
            "app/jobs.json": '{"week.yml::job": 1}',
            "app/config.txt": "WEEK_VIEW flag",
            "other/config.txt": "OTHER flag",
        }
        root = build(files)
        for target, expected in (
            ("app/week.py", [week]),
            ("app/goals.py", [goals, "app/run.py"]),
            (week, ["app/week.py", "app/config.txt", "app/jobs.json"]),
        ):
            self.assertEqual([f for f, _ in impact(root, [target])["first"]], expected, target)

    def test_a_link_out_of_the_folder_is_not_read_and_a_table_name_is_never_printed(self):
        table = 'OPS = {"private_marker": 1}\n'
        outside = build({"secret.py": table, "secret.json": '{"tool": "private_marker"}'})
        root = build({"app/real.py": table, "app/ops.json": '{"tool": "private_marker"}'})
        (root / "app/linked.py").symlink_to(outside / "secret.py")
        (root / "app/linked.json").symlink_to(outside / "secret.json")
        with self.assertRaises(SystemExit) as stopped:
            impact(root, ["app/linked.py"])
        self.assertEqual(str(stopped.exception), "not a file of the repository: app/linked.py")
        self.assertEqual(impact(root, ["app/real.py"])["first"], [("app/ops.json", "holds an entry for real.py")])

    def test_runs_on_this_repository(self):
        done = subprocess.run(
            [sys.executable, "scripts/impact.py", ".", "brain/graph.py"], check=False, cwd=ROOT, capture_output=True, text=True
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("tests/test_brain_graph.py", done.stdout)
        self.assertIn("\nNot seen: files found only by a run-time pattern", done.stdout)


if __name__ == "__main__":
    unittest.main()
