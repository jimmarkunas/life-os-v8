import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from scripts.scan import allowed_email, rules

ROOT = Path(__file__).resolve().parents[1]
SCANNER = ROOT / "scripts" / "scan.py"
NOREPLY = "248513254+jimmarkunas@users.noreply.github.com"


def run_git(repo, *args, env=None):
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout.strip()


class PatternTests(unittest.TestCase):
    def test_every_secret_pattern_catches_a_synthetic_example(self):
        patterns = dict(rules()["secrets"])
        examples = {
            "aws_access_key_id": ("A" + "KIA" + "A" * 16, "ordinary identifier"),
            "github_token": ("gh" + "p_" + "A" * 24, "ordinary identifier"),
            "pem_private_key": ("-" * 5 + "BEGIN " + "PRIVATE KEY" + "-" * 5, "BEGIN PUBLIC KEY"),
            "slack_token": ("xox" + "b-" + "A" * 16, "chat message"),
            "openai_style_key": ("sk" + "-" + "A" * 24, "skillful"),
        }
        for name, (bad, clean) in examples.items():
            with self.subTest(pattern=name):
                self.assertIsNotNone(patterns[name].search(bad))
                self.assertIsNone(patterns[name].search(clean))

    def test_every_privacy_pattern_catches_a_synthetic_example(self):
        patterns = dict(rules()["privacy"])
        examples = {
            "email_address": ("person" + "@" + "private" + ".net", "person@example.com"),
            "notion_hex_id": ("a" * 32, "short identifier"),
            "uuid": ("a" * 8 + "-" + "b" * 4 + "-" + "c" * 4 + "-" + "d" * 4 + "-" + "e" * 12, "not a UUID"),
            "absolute_home_path": ("/Users/" + "sample" + "/docs", "relative/docs"),
            "tailscale_ipv4": ("100." + "64.1.2", "192.168.1.2"),
            "phone_number": ("212" + "-555-" + "0123", "call support"),
        }
        for name, (bad, clean) in examples.items():
            with self.subTest(pattern=name):
                match = patterns[name].search(bad)
                self.assertIsNotNone(match)
                if name == "email_address":
                    self.assertFalse(allowed_email(match.group(0)))
                    clean_match = patterns[name].search(clean)
                    self.assertIsNotNone(clean_match)
                    self.assertTrue(allowed_email(clean_match.group(0)))
                else:
                    self.assertIsNone(patterns[name].search(clean))
        for address in ("person@example.com", "person@example.org", "id@users.noreply.github.com"):
            self.assertTrue(allowed_email(address))


class OutgoingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        origin = root / "origin.git"
        self.repo = root / "work"
        run_git(root, "init", "-q", "--bare", "-b", "main", str(origin))
        run_git(root, "clone", "-q", str(origin), str(self.repo))
        run_git(self.repo, "config", "user.name", "Synthetic")
        run_git(self.repo, "config", "user.email", NOREPLY)
        (self.repo / "fixture.txt").write_text("clean baseline\n", encoding="utf-8")
        self.commit("BASE" + "-1: baseline")
        run_git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.base = run_git(self.repo, "rev-parse", "HEAD")

    def tearDown(self):
        self.temp.cleanup()

    def commit(self, message, author_email=NOREPLY, committer_email=NOREPLY, allow_empty=False):
        env = dict(os.environ, GIT_AUTHOR_NAME="Synthetic", GIT_COMMITTER_NAME="Synthetic",
                   GIT_AUTHOR_EMAIL=author_email, GIT_COMMITTER_EMAIL=committer_email)
        run_git(self.repo, "add", "-A")
        args = ["commit", "-q", "-m", message]
        if allow_empty:
            args.append("--allow-empty")
        run_git(self.repo, *args, env=env)

    def scan(self):
        head = run_git(self.repo, "rev-parse", "HEAD")
        return subprocess.run(["python3", str(SCANNER), "--outgoing", f"{self.base}..{head}"],
                              cwd=self.repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_added_lines_are_checked_even_if_removed_later(self):
        secret = "sk" + "-" + "Z" * 24
        private_email = "person" + "@" + "private" + ".net"
        (self.repo / "fixture.txt").write_text(secret + "\n" + private_email + "\n", encoding="utf-8")
        self.commit("synthetic added examples")
        (self.repo / "fixture.txt").write_text("clean again\n", encoding="utf-8")
        self.commit("remove synthetic examples")
        result = self.scan()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(":openai_style_key", result.stdout)
        self.assertIn(":email_address", result.stdout)
        self.assertNotIn(secret, result.stdout)
        self.assertNotIn(private_email, result.stdout)

    def test_commit_messages_and_issue_key_rule_are_checked(self):
        self.commit("BASE" + "-1: allowed historical issue reference", allow_empty=True)
        synthetic = "sk" + "-" + "Z" * 24
        self.commit("message " + synthetic, allow_empty=True)
        self.commit("AB" + "-9: unapproved synthetic issue", allow_empty=True)
        result = self.scan()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(":commit_message:1:openai_style_key", result.stdout)
        self.assertIn(":commit_message:1:unapproved_issue_key", result.stdout)
        self.assertNotIn(synthetic, result.stdout)

    def test_author_and_committer_emails_are_checked_separately(self):
        (self.repo / "fixture.txt").write_text("safe change\n", encoding="utf-8")
        bad_email = "synthetic" + "@" + "example.net"
        self.commit("synthetic metadata", author_email=bad_email)
        self.commit("synthetic metadata", committer_email=bad_email, allow_empty=True)
        result = self.scan()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(":author_email", result.stdout)
        self.assertIn(":committer_email", result.stdout)


if __name__ == "__main__":
    unittest.main()
