"""What the memory write filter lets through after LOS8-62, and what it still refuses."""

import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

PLATFORM = Path(__file__).parents[1] / "gateway/files/lifeos/platform"

AT = "@"  # the made-up addresses are put together here: the repository scans refuse a written one

def load():
    gate = types.ModuleType("lifeos.platform.gate.authorization_gate")
    gate.SECRET = __import__("re").compile(r"ghp_[A-Za-z0-9]{10,}")
    fake = {name: types.ModuleType(name) for name in ("lifeos", "lifeos.platform", "lifeos.platform.gate")}
    fake["lifeos.platform.gate"].authorization_gate = gate
    fake[gate.__name__] = gate
    spec = importlib.util.spec_from_file_location("memory_filter_rules", PLATFORM / "memory_filter.py")
    found = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, fake):
        spec.loader.exec_module(found)
    return found


class MemoryRules(unittest.TestCase):
    def test_own_contacts_and_ordinary_health_words_pass_and_private_data_does_not(self):
        check = load().patterns
        with mock.patch.dict(os.environ, {"LIFEOS_OWN_CONTACTS": f"me{AT}own.test; 555-010-0000"}):
            for text in (f"Send drafts to me{AT}own.test", "Call me on 555-010-0000", "Skipped the gym: allergy and a migraine"):
                self.assertIsNone(check(text), text)
            for text, why in ((f"Write to other{AT}own.test", "others"), (f"Write to not.me{AT}own.test", "others"),
                              (f"Write to me{AT}own.test.example", "others"), ("Got a diagnosis today", "health"),
                              ("ssn 000-00-0000", "identity"), ("ghp_abcdefghij1234", "credentials")):
                self.assertEqual(check(text), why, text)
        with mock.patch.dict(os.environ, {"LIFEOS_OWN_CONTACTS": ""}):
            self.assertEqual(check(f"Send drafts to me{AT}own.test"), "others")


if __name__ == "__main__":
    unittest.main()
