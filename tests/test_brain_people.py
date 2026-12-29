import types
import unittest
from collections import Counter
from unittest import mock

from brain import load, people
from brain.contract import AREA_V7
from tests.test_brain_load import Fake, _h

HEAD = "Notes:\n\"A note, with a comma\"\n\nFirst Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
LIST = [{"ref": "drive:made-up", "what": "x", "workspace": "Personal", "use": "people"}]
LINE = "Ann,Example,https://example.com/in/ann,ann@example.com,\"Acme, Boats\",Sailor | Cook,05 Sep 2026\n"


def node(key, name, **more):
    return {"p": {"id": f"Personal/Person:{key}", "kind": "Person", "ws": "Personal", "name": name, **more}}


class Drive:
    """The refresh job's Drive reader with one made-up file."""

    def __init__(self, text, size=None, mime="text/csv"):
        self.data = text.encode()
        self.meta = {"name": "made up", "mimeType": mime, "modifiedTime": "2026-09-10T09:00:00Z", "size": str(size or len(self.data))}

    def _client(self):
        return self

    def _get(self, account, service, url, raw=False, limit=0, binary=False):
        assert (account, service, "/made-up?" in url) == ("personal", "drive", True)
        return bytearray(self.data[:limit]) if raw else self.meta


class People(unittest.TestCase):
    def setUp(self):
        platform = types.SimpleNamespace(drive_text=types.SimpleNamespace(barred=lambda name: False), google_read=types.SimpleNamespace(DRIVE="https://drive.invalid"))
        self.enterContext(mock.patch.dict("sys.modules", {"lifeos": types.SimpleNamespace(platform=platform), "lifeos.platform": platform}))

    def test_the_whole_file_is_read_and_only_name_title_company_and_day_are_taken(self):
        rows, day = people.export(Drive(HEAD + LINE * 6000), LIST)
        self.assertEqual((len(rows), day, set(rows)), (6000, "2026-09-10", {("Ann Example", "Sailor | Cook", "Acme, Boats", "2026-09-05")}))
        self.assertIsNone(people.export(None, []))

    def test_a_file_that_is_cut_strange_or_named_twice_keeps_the_last_rows(self):
        with mock.patch.object(people, "MAX_BYTES", 150):
            self.refused(Drive(HEAD + LINE * 9))
        for drive in (Drive(HEAD + LINE, size=9999), Drive(HEAD + LINE, mime="application/pdf"), Drive("Name,Day\na,b\n"), Drive(HEAD + "Ann,Example\n"), Drive(HEAD)):
            self.refused(drive)
        self.refused(Drive(HEAD + LINE), LIST * 2)
        v7, rid = Fake(), "Personal/Person:" + _h("a")
        good = {"kind": "Person", "ws": "Personal", "key": _h("a"), "source": people.SOURCE, "source_version": "2026-09-05", "job_title": "Sailor"}
        load.load(v7, ({people.SOURCE: ({rid: good}, {})}, {}, Counter(), {}), v7)
        load.load(v7, self.refused(Drive("")), v7)
        self.assertFalse(v7.n[rid]["suppressed"])

    def refused(self, drive, table=LIST):
        collected = ({}, {}, Counter(), {})
        load._people(collected, drive, table, None, Fake())
        self.assertEqual(collected[:2], ({}, {people.SOURCE: "SOURCE_UNAVAILABLE"}))
        return collected

    def test_only_a_clear_person_of_the_graph_gets_title_and_day(self):
        area = [node("a", "Ann Example"), node("b", "Bo S", alias="Bo Sample; B. Sample"), node("c", "Cy Twin"), node("d", "Di", alias="Di Full"),
                node("e", "Di"), node("h", "Hidden One", suppressed=True), node("f", "Flo Link"), node("g", "Gus Bare")]  # fmt: skip
        driver = types.SimpleNamespace(_run=lambda text, p: area if p == {"ns": AREA_V7} else [])
        day = "2024-03-01"
        rows = [("ann  EXAMPLE", "Sailor", "Acme", day), ("Bo Sample", "Sailor", "", day), ("Cy Twin", "Cook", "Acme", day), ("Cy Twin", "Cook", "Acme", day),
                ("Di", "Cook", "", day), ("Di Full", "Cook", "", day), ("Hidden One", "Cook", "", day), ("Flo Link", "write to flo@example.com", "", day),
                ("Gus Bare", "", "Acme", ""), ("Not Held", "Cook", "", day), (" ", "Cook", "", day)]  # fmt: skip
        notes = Counter()
        found = people.records(rows, "2026-09-10", Fake(), people.held(driver, Fake()), notes)
        facts = {i[-1]: (r.get("job_title"), r.get("connected_on")) for i, r in found.items()}
        self.assertEqual(facts, {"a": ("Sailor at Acme", day), "b": ("Sailor", day), "f": (None, day)})
        self.assertEqual(notes, {"linkedin:people_not_clear": 3, "linkedin:not_in_graph": 2, "linkedin:no_name": 1})
        for record in found.values():
            load.check_record(record)
            self.assertNotIn("name", record)
        for closed in ("see www.example.com", "example.com/in/ann", "TGP lead"):
            self.assertEqual(people._title(closed, "Acme"), "")


if __name__ == "__main__":
    unittest.main()
