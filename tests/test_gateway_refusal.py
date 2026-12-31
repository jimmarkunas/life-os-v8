"""gateway/files/lifeos/buzz/relay.py: a refusal may carry a detail named `code`."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

PATH = Path(__file__).parents[1] / "gateway/files/lifeos/buzz/relay.py"


class Refusal(unittest.TestCase):
    def test_the_ticket_checks_refusal_keeps_its_code(self):
        nip98 = types.ModuleType("lifeos.buzz.nip98")  # the frozen base has it; loading the error class needs no signing
        fake = {"lifeos": types.ModuleType("lifeos"), "lifeos.buzz": types.ModuleType("lifeos.buzz"), "lifeos.buzz.nip98": nip98}
        fake["lifeos.buzz"].nip98 = nip98
        spec = importlib.util.spec_from_file_location("relay", PATH)
        relay = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, fake):
            spec.loader.exec_module(relay)
        refused = relay.BuzzError("ticket_check_failed", code="duplicate", say="Use that one.", reuse="LOS8-1")
        self.assertEqual((refused.code, refused.detail["code"], refused.detail["reuse"]), ("ticket_check_failed", "duplicate", "LOS8-1"))


if __name__ == "__main__":
    unittest.main()
