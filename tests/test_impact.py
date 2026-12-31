import pathlib
import subprocess
import sys
import tempfile
import unittest

from scripts.impact import FIRST_MAX, TESTS_MAX, impact

ROOT = pathlib.Path(__file__).resolve().parents[1]


def build(files):
    root = pathlib.Path(tempfile.mkdtemp())
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


class ImpactTests(unittest.TestCase):
    def test_users_tests_and_limits(self):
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
        listed = [f for f, _ in out["first"]]
        self.assertEqual(len(listed), FIRST_MAX)
        self.assertEqual(out["first_left"], 14 + 1 - FIRST_MAX)  # 14 users and the workflow
        self.assertEqual(listed[0], ".github/workflows/ci.yml")  # what runs it comes before a plain user
        self.assertNotIn("docs/map.json", listed)  # a registry that names it is not a user
        self.assertNotIn(".worktrees/copy/pkg/shadow.py", listed)  # a copied checkout is not this repository
        self.assertEqual(len(out["tests"]), TESTS_MAX)
        self.assertEqual(out["tests_left"], 9 + 1 - TESTS_MAX)
        self.assertTrue(all("directly" in why for _, why in out["tests"]))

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

    def test_stage_names_registries_and_hand_overs(self):
        files = {
            "app/__init__.py": "",
            "app/run.py": 'STAGES = {"week-view": lazy("app.jobs.week_view"), "other": lazy("app.jobs.other")}\n',
            "app/jobs/week_view.py": "def run(): pass\n",
            "app/jobs/other.py": "def run(): pass\n",
            "app/jobs/config.txt": "settings",
            "app/pack.py": "def wire(readers): pass\n",
            "app/server.py": "from app import pack\nfrom app.jobs import week_view\npack.wire({'w': lambda: week_view.run()})\n",
            "app/ops.json": '{"name": "week_view"}',
            "app/catalog.json": '{"source": "app/jobs/week_view.py", "tool": "week_view"}',
            "app/jobs.json": '{"source": "weekly.yml"}',
            ".github/workflows/weekly.yml": "run: python -m app.run week-view --live\n",
            ".github/workflows/else.yml": "run: python -m app.run other\n",
        }
        root = build(files)
        listed = [f for f, _ in impact(root, ["app/jobs/week_view.py"])["first"]]
        self.assertEqual(listed, [".github/workflows/weekly.yml", "app/ops.json", "app/server.py", "app/pack.py"])
        listed = [f for f, _ in impact(root, [".github/workflows/weekly.yml"])["first"]]
        self.assertEqual(listed, ["app/jobs.json", "app/jobs/week_view.py", "app/jobs/config.txt"])

    def test_runs_on_this_repository(self):
        done = subprocess.run(
            [sys.executable, "scripts/impact.py", ".", "brain/graph.py"], check=False, cwd=ROOT, capture_output=True, text=True
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("tests/test_brain_graph.py", done.stdout)


if __name__ == "__main__":
    unittest.main()
