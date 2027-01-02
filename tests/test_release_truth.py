"""Release truth and AD-41 lock parity use only runtime/GitHub evidence."""

import hashlib
import subprocess
import unittest
from unittest import mock

from connector import releasing


class LockParity(unittest.TestCase):
    def test_exact_installed_lock_bundle_matches_candidate(self):
        bodies = {name: f"candidate {name}".encode() for name in releasing.LOCK_PARTS}
        actual = "\n".join(f"{hashlib.sha256(body).hexdigest()}  /opt/lifeos-release-lock/{name}" for name, body in bodies.items())

        def git(command, **_options):
            if "fetch" in command:
                return mock.Mock(stdout=b"")
            name = command[command.index("show") + 1].rsplit("/", 1)[1]
            return mock.Mock(stdout=bodies[name])

        with mock.patch.object(releasing.subprocess, "run", side_effect=git), mock.patch.object(releasing, "server", return_value=actual):
            self.assertEqual(releasing.lock_matches("a" * 40), (True, ""))

    def test_lock_mismatch_and_unreadable_runtime_fail_closed(self):
        bodies = {name: f"candidate {name}".encode() for name in releasing.LOCK_PARTS}
        actual = "\n".join(f"{hashlib.sha256(body).hexdigest()}  /opt/lifeos-release-lock/{name}" for name, body in bodies.items())

        def git(command, **_options):
            if "fetch" in command:
                return mock.Mock(stdout=b"")
            name = command[command.index("show") + 1].rsplit("/", 1)[1]
            return mock.Mock(stdout=bodies[name])

        wrong = actual.replace(hashlib.sha256(bodies["lock.py"]).hexdigest(), "0" * 64)
        with mock.patch.object(releasing.subprocess, "run", side_effect=git), mock.patch.object(releasing, "server", return_value=wrong):
            same, why = releasing.lock_matches("a" * 40)
        self.assertFalse(same)
        self.assertIn("lock.py", why)
        with mock.patch.object(releasing, "server", return_value=None), mock.patch.object(releasing.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "git")):
            self.assertFalse(releasing.lock_matches("a" * 40)[0])

    def test_lock_mismatch_stops_before_release_assignment(self):
        pr = {"files": [{"path": "gateway/base.txt"}]}
        with mock.patch.object(releasing, "places", return_value={releasing.LIVE_GATEWAY: ""}), \
             mock.patch.object(releasing, "lock_matches", return_value=(False, "installed lock differs")), \
             mock.patch.object(releasing, "standing", side_effect=AssertionError("must stop before release planning")):
            self.assertEqual(releasing.unreleased(pr, "a" * 40), ({}, "installed lock differs"))


class Lifecycle(unittest.TestCase):
    def test_live_truth_keeps_lifecycle_states_separate(self):
        revision, main = "a" * 40, "b" * 40
        pr = {"mergeCommit": {"oid": revision}}
        lifecycle = {"commit": revision, "staged": True, "started": True, "rejected": False, "released": False, "live_verified": False}
        with mock.patch.object(releasing.outside, "github_field", side_effect=lambda path, _field: {"git/ref/heads/main": {"sha": main},
                                                                                                    f"compare/{revision}...{main}": "behind",
                                                                                                    f"compare/{'c' * 40}...{main}": "behind"}.get(path)), \
             mock.patch.object(releasing, "server", lambda command: "NONE" if " verdict " in command else __import__("json").dumps(lifecycle)), \
             mock.patch.object(releasing, "running", return_value=(False, "candidate is not live")), \
             mock.patch.object(releasing, "live_gateway", return_value=("c" * 40, "")), \
             mock.patch.object(releasing, "artifact_manifest", return_value={"file_count": 1, "sha256": "d" * 64, "files": []}):
            got = releasing.live_truth(pr, revision)
        self.assertEqual((got["revision"], got["main"], got["divergence"]), (revision, main, "behind"))
        self.assertEqual((got["merged"], got["staged"], got["started"], got["rejected"], got["released"], got["live_verified"]),
                         (True, True, True, False, False, False))
        self.assertEqual((got["runtime_revision"], got["runtime_divergence"], got["artifact_manifest"]["file_count"]), ("c" * 40, "behind", 1))

    def test_the_report_line_says_unknown_where_the_lock_says_nothing_and_rejected_as_its_verdict(self):
        revision = "a" * 40
        pr = {"mergeCommit": {"oid": revision}, "files": [{"path": "gateway/base.txt"}]}
        with mock.patch.object(releasing.outside, "github_field", return_value=None), mock.patch.object(releasing, "server", lambda command: "FAIL" if " verdict " in command else None), \
             mock.patch.object(releasing, "running", return_value=(False, "not live")), mock.patch.object(releasing, "live_gateway", return_value=("", "away")):
            said = releasing.report(pr, revision)
        self.assertIn("merged yes, staged unknown, started unknown, rejected yes, released unknown, live-verified unknown", said)
        self.assertIn("the live Edge Gateway runs unknown", said)
        self.assertEqual(releasing.report({"files": [{"path": "connector/work.py"}]}, revision), "")


if __name__ == "__main__":
    unittest.main()
