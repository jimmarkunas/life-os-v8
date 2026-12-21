import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCANNER = ROOT / "scripts" / "scan_outgoing.py"


def run_git(repo, *args, env=None):
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ).stdout.strip()


def commit(repo, message, email="248513254+jimmarkunas@users.noreply.github.com"):
    env = os.environ.copy()
    env.update({"GIT_AUTHOR_NAME": "Synthetic", "GIT_COMMITTER_NAME": "Synthetic",
                "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_EMAIL": email})
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-m", message, env=env)


class OutgoingScanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name)
        run_git(self.repo, "init", "-q")
        run_git(self.repo, "config", "user.name", "Synthetic")
        run_git(self.repo, "config", "user.email", "248513254+jimmarkunas@users.noreply.github.com")
        (self.repo / "fixture.txt").write_text("clean baseline\n", encoding="utf-8")
        commit(self.repo, "baseline")
        self.base = run_git(self.repo, "rev-parse", "HEAD")

    def tearDown(self):
        self.temp.cleanup()

    def scan(self):
        head = run_git(self.repo, "rev-parse", "HEAD")
        return subprocess.run(
            ["python3", str(SCANNER), f"{self.base}..{head}"], cwd=self.repo,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    def test_added_then_removed_secret_fails_intermediate_commit(self):
        synthetic = "sk" + "-" + "Z" * 24
        (self.repo / "fixture.txt").write_text(synthetic + "\n", encoding="utf-8")
        commit(self.repo, "LOS8-6: add synthetic fixture")
        (self.repo / "fixture.txt").write_text("clean again\n", encoding="utf-8")
        commit(self.repo, "LOS8-6: remove synthetic fixture")
        result = self.scan()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(":openai_style_key", result.stdout)
        self.assertNotIn(synthetic, result.stdout)

    def test_non_noreply_author_fails(self):
        (self.repo / "fixture.txt").write_text("clean change\n", encoding="utf-8")
        synthetic_email = "synthetic" + "@" + "example.net"
        commit(self.repo, "LOS8-6: synthetic identity fixture", email=synthetic_email)
        result = self.scan()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(":author_email", result.stdout)
        self.assertIn(":committer_email", result.stdout)


if __name__ == "__main__":
    unittest.main()
