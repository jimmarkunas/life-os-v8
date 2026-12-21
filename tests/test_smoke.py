import json
import os
import tempfile
import unittest

from smoke.app import health_payload, route


class SmokeHealthTests(unittest.TestCase):
    def test_health_reads_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "REVISION")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("abc123\n")
            status, body = route("/health", path)
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(set(data), {"ok", "sha", "version"})
            self.assertTrue(data["ok"])
            self.assertEqual(data["sha"], "abc123")
            self.assertIsInstance(data["version"], str)

    def test_health_unknown_without_revision(self):
        payload = health_payload("/nonexistent/REVISION")
        self.assertEqual(payload["sha"], "unknown")
        self.assertTrue(payload["ok"])

    def test_other_paths_404(self):
        for path in ("/", "/healthz", "/health/x"):
            with self.subTest(path=path):
                status, _ = route(path)
                self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
