import hashlib
import importlib.util
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock


FIXTURE = Path(__file__).parent / "fixtures/canon_drift_frozen_v7.py"
# Verbatim checker fixture from the frozen V7 base used by this task.
FIXTURE_SOURCE_COMMIT = "a5d260bcaeb682dd7d57ac19cb081171c7eefa9f"
FIXTURE_SHA256 = "ece7b5ffb92b5b3dfdb66be4298c93c047ed8d0714b092daf7ff890528c833ae"


def frozen_checker():
    platform = types.ModuleType("lifeos.platform")
    platform.__path__ = []
    rules = types.ModuleType("lifeos.platform.rule_materializer")
    rules.DRIFT_KEY = "canon-rule-copy-drift"
    rules.CANON_TITLE = "Frozen fixture canon"
    source_lookup = types.ModuleType("lifeos.platform.source_lookup")
    source_lookup.LookupError_ = type("LookupError_", (Exception,), {})
    source_lookup.read_source = lambda *_args, **_kwargs: None
    lifeos = types.ModuleType("lifeos")
    lifeos.__path__ = []
    for name in ("rule_groom", "switches"):
        setattr(platform, name, types.ModuleType(f"lifeos.platform.{name}"))
    platform.rule_materializer = rules
    spec = importlib.util.spec_from_file_location("frozen_v7_canon_drift", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {
        "lifeos": lifeos,
        "lifeos.platform": platform,
        "lifeos.platform.rule_groom": platform.rule_groom,
        "lifeos.platform.rule_materializer": rules,
        "lifeos.platform.switches": platform.switches,
        "lifeos.platform.source_lookup": source_lookup,
    }):
        spec.loader.exec_module(module)
    return module


class CanonDriftFixture(unittest.TestCase):
    def test_frozen_checker_raises_and_clears_a_stale_copy_row(self):
        self.assertEqual(hashlib.sha256(FIXTURE.read_bytes()).hexdigest(), FIXTURE_SHA256)
        checker = frozen_checker()
        with tempfile.TemporaryDirectory() as folder:
            state_path = str(Path(folder) / "flag.json")
            first, changed = checker.record(
                state_path,
                {"drift": ["AGENTS.md"], "canon_revision": "fixture-r1", "commit": "fixture-commit"},
                datetime(2026, 12, 31, tzinfo=timezone.utc),
            )
            self.assertTrue(changed)
            self.assertEqual(first["status"], "raised")
            stale = checker.rows(first, [])
            self.assertEqual((len(stale), stale[0][1][1], stale[0][1][4]), (1, "S06-DRIFT:AGENTS.md", "Stale"))

            second, changed = checker.record(
                state_path,
                {"drift": [], "canon_revision": "fixture-r1", "commit": "fixture-commit"},
                datetime(2027, 1, 1, tzinfo=timezone.utc),
            )
            self.assertTrue(changed)
            self.assertEqual(second["status"], "cleared")
            cleared = checker.rows(second, [stale[0][1]])
            self.assertEqual((len(cleared), cleared[0][1][1], cleared[0][1][4]),
                             (1, "S06-DRIFT:AGENTS.md", "Cleared"))


if __name__ == "__main__":
    unittest.main()
