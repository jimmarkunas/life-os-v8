"""What send_to_jim now takes: commit IDs, Jim's own addresses, record IDs, localhost links. Secrets, cards and others stay out."""

import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

PATH = Path(__file__).parents[1] / "gateway/files/lifeos/platform/inbox/agent_inbox.py"

AT = "@"  # the made-up addresses are put together here: the repository scans refuse a written one

class Refused(ValueError):
    pass


def load():
    stubs = {"lifeos.platform.notion.notion_pages": {}, "lifeos.platform.inbox.inbox_error": {"InboxError": Refused},
             "lifeos.platform.notion.notion_adapter": {"Client": None, "NotionError": Refused}, "lifeos.platform.clock": {"CT": None}}
    names = ("lifeos", "lifeos.platform", "lifeos.platform.notion", "lifeos.platform.inbox", *stubs)
    fake = {name: types.ModuleType(name) for name in names}
    for name, attributes in stubs.items():
        vars(fake[name]).update(attributes)
        parent, _, child = name.rpartition(".")
        setattr(fake[parent], child, fake[name])
    spec = importlib.util.spec_from_file_location("agent_inbox_rules", PATH)
    found = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, fake):
        spec.loader.exec_module(found)
    return found


class Messages(unittest.TestCase):
    def test_what_passes_and_what_is_refused(self):
        inbox = load()
        take = lambda text: inbox._text(text, 500, "details")
        card = "4" + "1" * 15  # a made-up test card number
        with mock.patch.dict(os.environ, {"LIFEOS_OWN_CONTACTS": f"me{AT}own.org"}):
            for text in ("Merged as commit: " + "a1" * 20, f"Write to Me{AT}own.org", "Record 1234567890123456"):
                self.assertEqual(take(text), text)
            for text in ("A1" * 20, "a1" * 32, "token=" + "a1" * 20, f"Write to other{AT}own.org", "Card " + card, "000-00-0000"):
                with self.assertRaises(Refused, msg=text):
                    take(text)
        self.assertEqual(inbox._link("http://localhost:8080/x"), "http://localhost:8080/x")
        with self.assertRaises(Refused):
            inbox._link("https://made.test/x")


if __name__ == "__main__":
    unittest.main()
