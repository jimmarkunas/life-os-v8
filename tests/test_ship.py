import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]

SSH_STUB = """#!/usr/bin/env bash
echo \"$*\" >> \"$STUB_LOG\"
case \"$*\" in
  *state/previous*) cat \"$STUB_PREV\" ;;
  *curl*) cat \"$STUB_HEALTH\"; printf '\\n%s' \"${STUB_HTTP:-200}\" ;;
  *\"bash -s\"*) cat > /dev/null; exit \"${STUB_REMOTE_RC:-0}\" ;;
esac
"""
GH_STUB = """#!/usr/bin/env bash
cat \"$STUB_RUNS\"
"""


def run(cmd, cwd, env=None):
    return subprocess.run(cmd, cwd=cwd, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class ShipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        origin = base / "origin.git"
        self.work = base / "work"
        run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], base)
        run(["git", "clone", "-q", str(origin), str(self.work)], base)
        for key, value in (("user.name", "Synthetic"), ("user.email", "synthetic@example.com")):
            run(["git", "config", key, value], self.work)
        (self.work / "deploy").mkdir()
        for name in ("v8-ship.sh", "v8-test-deploy.sh", "v8-test-rollback.sh"):
            target = self.work / "deploy" / name
            target.write_text((REPO / "deploy" / name).read_text())
            target.chmod(target.stat().st_mode | stat.S_IXUSR)
        run(["git", "add", "."], self.work)
        run(["git", "commit", "-q", "-m", "baseline"], self.work)
        run(["git", "push", "-q", "origin", "HEAD:main"], self.work)
        self.old = run(["git", "rev-parse", "HEAD"], self.work).stdout.strip()
        (self.work / "next.txt").write_text("next")
        run(["git", "add", "."], self.work)
        run(["git", "commit", "-q", "-m", "next"], self.work)
        run(["git", "push", "-q", "origin", "HEAD:main"], self.work)
        self.sha = run(["git", "rev-parse", "HEAD"], self.work).stdout.strip()
        bin_dir = base / "bin"
        bin_dir.mkdir()
        for name, body in (("ssh", SSH_STUB), ("gh", GH_STUB)):
            path = bin_dir / name
            path.write_text(body)
            path.chmod(0o755)
        self.log = base / "ssh.log"
        self.log.write_text("")
        self.files = {}
        for name, text in (("prev", f"releases/{self.old}\n"), ("health", '{"sha":"%s"}' % self.sha),
                           ("runs", '[{"status":"completed","conclusion":"success"}]')):
            self.files[name] = base / name
            self.files[name].write_text(text)
        self.env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", STUB_LOG=str(self.log),
                        STUB_PREV=str(self.files["prev"]), STUB_HEALTH=str(self.files["health"]),
                        STUB_RUNS=str(self.files["runs"]), V8_TEST_HOST="test-host")
        self.env.pop("HTTPS_PROXY", None)

    def tearDown(self):
        self.tmp.cleanup()

    def ship(self, *args, env=None):
        return run([str(self.work / "deploy" / "v8-ship.sh"), *args], self.work, env or self.env)

    def remote_ran(self):
        return "bash -s" in self.log.read_text()

    def test_refuses_commit_not_on_origin_main(self):
        (self.work / "extra.txt").write_text("local")
        run(["git", "add", "."], self.work)
        run(["git", "commit", "-q", "-m", "local only"], self.work)
        local = run(["git", "rev-parse", "HEAD"], self.work).stdout.strip()
        result = self.ship(local)
        self.assertEqual(result.returncode, 2)
        self.assertIn("not on origin/main", result.stderr)
        self.assertFalse(self.remote_ran())

    def test_refuses_when_main_checks_are_not_green(self):
        for text in ('[{"status":"completed","conclusion":"failure"}]',
                     '[{"status":"in_progress","conclusion":""}]', "[]", "not json"):
            with self.subTest(runs=text):
                self.files["runs"].write_text(text)
                result = self.ship()
                self.assertEqual(result.returncode, 2)
                self.assertIn("CI is not green", result.stderr)
        self.assertFalse(self.remote_ran())

    def test_reports_fail_when_wrong_sha_is_live(self):
        self.files["health"].write_text('{"sha":"%s"}' % self.old)
        result = self.ship()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.strip().splitlines()[-1], f"live_sha={self.old} FAIL")

    def test_ssh_keeps_strict_host_key_checking(self):
        self.ship()
        self.assertIn("StrictHostKeyChecking=yes", self.log.read_text())

    def test_rollback_requires_previous_release_on_origin_main(self):
        for value in ("", "releases/" + "b" * 40 + "\n"):
            with self.subTest(previous=value):
                self.files["prev"].write_text(value)
                result = self.ship("--rollback")
                self.assertEqual(result.returncode, 2)
                self.assertFalse(self.remote_ran())


if __name__ == "__main__":
    unittest.main()
