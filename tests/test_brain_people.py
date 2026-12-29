import contextlib
import time
import types
import unittest
from collections import Counter
from unittest import mock

from brain import load, people
from brain.contract import AREA_V7
from tests.test_brain_load import Fake, _h


def row(key, name, title="Sailor", company="Acme", day="2024-03-01", unfinished=0):
    return key, name, day, "2026-09-05", title, company, unfinished


def node(key, name, **more):
    return {"p": {"id": f"Personal/Person:{key}", "kind": "Person", "ws": "Personal", "name": name, **more}}


class People(unittest.TestCase):
    def store(self, rows, wait=0):
        cursor = mock.MagicMock()
        cursor.__enter__.return_value.fetchall.side_effect = lambda: time.sleep(wait) or rows
        return lambda: contextlib.nullcontext(types.SimpleNamespace(cursor=lambda: cursor))

    def test_only_a_clear_person_of_the_graph_gets_title_and_day(self):
        area = [node("a", "Ann Example"), node("b", "Bo S", alias="Bo Sample; B. Sample"), node("c", "Cy Twin"), node("d", "Di"),
                node("e", "Di"), node("h", "Hidden One", suppressed=True), node("f", "Flo Link"), node("g", "Gus Bare")]  # fmt: skip
        driver = types.SimpleNamespace(_run=lambda text, p: area if p == {"ns": AREA_V7} else [])
        rows = [row("1", "ann  EXAMPLE"), row("2", "Bo Sample", company=None), row("3", "Cy Twin"), row("4", "Cy Twin"), row("5", "Di"),
                row("6", "Hidden One"), row("7", "Flo Link", "write to flo@example.com"), row("8", "Gus Bare", None, None, None),
                row("9", "Not Held")]  # fmt: skip
        notes = Counter()
        found = people.records(rows, Fake(), people.held(driver, Fake()), notes)
        facts = {i[-1]: (r.get("job_title"), r.get("connected_on")) for i, r in found.items()}
        self.assertEqual(facts, {"a": ("Sailor at Acme", "2024-03-01"), "b": ("Sailor", "2024-03-01"), "f": (None, "2024-03-01")})
        self.assertEqual(notes, {"linkedin:name_not_clear": 3, "linkedin:not_in_graph": 2})
        for record in found.values():
            load.check_record(record)
            self.assertNotIn("name", record)
        for closed in ("see www.example.com", "example.com/in/ann", "TGP lead"):
            self.assertEqual(people._title(closed, "Acme"), "")

    def test_a_store_that_fails_is_late_or_half_imported_keeps_the_last_rows(self):
        self.assertEqual(len(people.export(self.store([row("1", "Ann Example")]))), 1)
        for bad in (mock.Mock(side_effect=OSError("secret")), self.store([]), self.store([row("1", "Ann", unfinished=1)]), self.store([row("1", "Ann")], 1)):
            with self.assertRaisesRegex(ValueError, "^SOURCE_UNAVAILABLE$"):
                people.export(bad, 0.2)
        v7, rid = Fake(), "Personal/Person:" + _h("a")
        good = {"kind": "Person", "ws": "Personal", "key": _h("a"), "source": people.SOURCE, "source_version": "2026-09-05", "job_title": "Sailor"}
        load.load(v7, ({people.SOURCE: ({rid: good}, {})}, {}, Counter(), {}), v7)
        late = ({}, {}, Counter(), {})
        load._people(late, None, v7, mock.Mock(side_effect=ValueError))
        self.assertEqual(load.load(v7, late, v7)["held"], [people.SOURCE])
        self.assertFalse(v7.n[rid]["suppressed"])


if __name__ == "__main__":
    unittest.main()
