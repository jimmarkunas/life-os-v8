import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

SSH_STUB = """#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case "$*" in
  *state/previous*) cat "$STUB_PREV" ;;
  *curl*) cat "$STUB_HEALTH"; printf '\n%s' "${STUB_HTTP:-200}" ;;
  *"bash -s"*) cat > /dev/null; exit "${STUB_REMOTE_RC:-0}" ;;
esac
"""
GH_STUB = """#!/usr/bin/env bash
cat "$STUB_RUNS"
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
        for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
            run(["git", "config", key, value], self.work)
        (self.work / "deploy").mkdir()
        for name in ("v8-ship.sh", "v8-test-deploy.sh", "v8-test-rollback.sh"):
            target = self.work / "deploy" / name
            target.write_text((REPO / "deploy" / name).read_text())
            target.chmod(target.stat().st_mode | stat.S_IXUSR)
        run(["git", "add", "."], self.work)
        run(["git", "commit", "-q", "-m", "init"], self.work)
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

    def test_deploy_pass_reads_sha_back(self):
        result = self.ship()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().splitlines()[-1], f"live_sha={self.sha} PASS")
        self.assertIn(f"bash -s -- {self.sha}", self.log.read_text())

    def test_deploy_fail_when_health_shows_other_sha(self):
        self.files["health"].write_text('{"sha":"%s"}' % self.old)
        result = self.ship()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.strip().splitlines()[-1], f"live_sha={self.old} FAIL")

    def test_deploy_fail_when_remote_script_fails(self):
        env = dict(self.env, STUB_REMOTE_RC="1")
        result = self.ship(env=env)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stdout.strip().splitlines()[-1].endswith("FAIL"))

    def test_proxy_adds_proxycommand(self):
        env = dict(self.env, HTTPS_PROXY="http://user:pw@127.0.0.1:3128/path")
        result = self.ship(env=env)
        self.assertEqual(result.returncode, 0)
        self.assertIn("ProxyCommand=nc -X connect -x 127.0.0.1:3128 %h %p", self.log.read_text())
        self.assertNotIn("pw", self.log.read_text())

    def test_bad_proxy_is_refused_and_no_proxy_stays_plain(self):
        bad = self.ship(env=dict(self.env, HTTPS_PROXY="http://bad host:99"))
        self.assertEqual(bad.returncode, 2)
        self.assertFalse(self.remote_ran())
        self.ship()
        self.assertNotIn("ProxyCommand", self.log.read_text())

    def test_non_200_health_is_fail_even_with_matching_sha(self):
        env = dict(self.env, STUB_HTTP="503")
        result = self.ship(env=env)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.strip().splitlines()[-1], "live_sha=unknown FAIL")

    def test_ssh_enforces_host_key_checking(self):
        self.ship()
        self.assertIn("StrictHostKeyChecking=yes", self.log.read_text())

    def test_rollback_refused_when_previous_not_on_origin_main(self):
        self.files["prev"].write_text("releases/" + "b" * 40 + "\n")
        result = self.ship("--rollback")
        self.assertEqual(result.returncode, 2)
        self.assertIn("not a commit on origin/main", result.stderr)
        self.assertFalse(self.remote_ran())

    def test_refuses_when_main_ci_not_green(self):
        for text in ('[{"status":"completed","conclusion":"failure"}]', '[{"status":"in_progress","conclusion":""}]', "[]", "not json"):
            self.files["runs"].write_text(text)
            result = self.ship()
            self.assertEqual(result.returncode, 2, text)
            self.assertIn("CI is not green", result.stderr)
        self.assertFalse(self.remote_ran())

    def test_refuses_commit_not_on_origin_main(self):
        (self.work / "extra.txt").write_text("x")
        run(["git", "add", "."], self.work)
        run(["git", "commit", "-q", "-m", "local only"], self.work)
        local = run(["git", "rev-parse", "HEAD"], self.work).stdout.strip()
        result = self.ship(local)
        self.assertEqual(result.returncode, 2)
        self.assertIn("not on origin/main", result.stderr)
        self.assertFalse(self.remote_ran())

    def test_refuses_without_or_with_bad_host_alias(self):
        for host in (None, "-oProxyCommand=x", "a b"):
            env = {k: v for k, v in self.env.items() if k != "V8_TEST_HOST"}
            if host:
                env["V8_TEST_HOST"] = host
            result = self.ship(env=env)
            self.assertEqual(result.returncode, 2, host)
        self.assertFalse(self.remote_ran())

    def test_host_alias_from_untracked_config(self):
        (self.work / ".v8").mkdir()
        (self.work / ".v8" / "ship.env").write_text("V8_TEST_HOST=from-file\n")
        env = {k: v for k, v in self.env.items() if k != "V8_TEST_HOST"}
        result = self.ship(env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("from-file", self.log.read_text())

    def test_rollback_pass(self):
        self.files["health"].write_text('{"sha":"%s"}' % self.old)
        result = self.ship("--rollback")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().splitlines()[-1], f"live_sha={self.old} PASS")

    def test_rollback_fail_when_still_on_new_sha(self):
        result = self.ship("--rollback")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.strip().splitlines()[-1], f"live_sha={self.sha} FAIL")

    def test_rollback_refused_without_previous_release(self):
        self.files["prev"].write_text("")
        result = self.ship("--rollback")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.remote_ran())


if __name__ == "__main__":
    unittest.main()
