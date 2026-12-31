"""One state for every row of the source list. All rows, ids and names are made up."""

import json
import os
import pathlib
import stat
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from brain import load, server, states, text
from tests import test_brain_load as made_load
from tests import test_brain_text as made_text

NOW = datetime(2027, 3, 10, 12, tzinfo=timezone.utc)
ALL = {"Personal", "Bytalos", "TGP"}


class Refresh(unittest.TestCase):
    """The rows that are loaded into the graph."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.path = f"{self.folder}/{os.path.basename(states.RESULT)}"

    def test_each_way_a_load_can_end(self):
        got = ({"id": {}}, {})
        uses = {"notiondb:good": "load", "jira:project KITE": "meta", "drive:file": "people", "notiondb:none": "load",
                "notiondb:few": "load", "notiondb:down": "load", "notion:top": "load", "notion:cut": "load",
                "notion:bare": "load", "notiondb:never": "load", "notion:text": "text", "notion:out": "out"}  # fmt: skip
        found = states.of_refresh(
            uses,
            done={"notiondb:good": got, "jira:KITE": got, "linkedin:export": got, "notiondb:few": got, "notion:kid": got, "notion:cut": got},
            failed={"notiondb:none": "EMPTY_SOURCE", "notiondb:few": "EMPTY_SOURCE", "notiondb:down": "SOURCE_UNAVAILABLE", "notion:lost": "SOURCE_UNAVAILABLE"},
            labels={"jira:project KITE": "jira:KITE", "drive:file": "linkedin:export"},
            tops={"notion:top": "notion:top", "notion:kid": "notion:top", "notion:cut": "notion:cut", "notion:lost": "notion:cut", "notion:bare": "notion:bare"},
        )  # fmt: skip
        self.assertEqual({ref: state for ref, (state, _) in found.items()}, {
            "notiondb:good": "readable", "jira:project KITE": "readable", "drive:file": "readable", "notion:top": "readable",
            "notiondb:none": "empty", "notion:bare": "empty", "notiondb:few": "partial", "notion:cut": "partial",
            "notiondb:down": "unavailable", "notiondb:never": "unknown",
        })  # fmt: skip

    def test_the_file_holds_no_id_and_a_failed_read_keeps_the_last_good_day(self):
        states.write({"notiondb:a-b": ("readable", None)}, self.folder, "2027-03-09T12:00:00+00:00")
        states.write({"notiondb:a-b": ("unavailable", "source_unavailable")}, self.folder, "2027-03-10T12:00:00+00:00")
        said = pathlib.Path(self.path).read_text()
        self.assertNotIn("notiondb", said)
        self.assertEqual(json.loads(said), {states.mark("notiondb:ab"): {
            "state": "unavailable", "reason": "source_unavailable", "at": "2027-03-10T12:00:00+00:00", "good": "2027-03-09T12:00:00+00:00"}})  # fmt: skip
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o644)  # the gateway is another user

    def test_a_live_refresh_leaves_its_result_and_a_dry_run_leaves_none(self):
        loads = made_load.LoadTest()
        loads.setUp()
        self.addCleanup(loads.doCleanups)
        v7, career = made_load.Fake(), types.SimpleNamespace(rows=lambda *_: ([], [], []))
        run = lambda login: load.refresh(made_load.Readers(fail=("d",)), career, login, v7=v7)
        with mock.patch.dict(os.environ, {"STATE_DIRECTORY": self.folder}), mock.patch.object(load, "_store", return_value=v7):
            run(None)
            self.assertFalse(os.path.exists(self.path))
            counts = run(("a", "b", "c"))
            kept = states._result(self.path)
            self.assertEqual(counts["states"], {"readable": 3, "unavailable": 2})
            self.assertEqual([kept[states.mark(r)]["state"] for r in ("notiondb:c", "jira:project BAD", "notiondb:d")],
                             ["readable", "readable", "unavailable"])  # fmt: skip
            with mock.patch.object(states, "write", side_effect=OSError):  # a full disk never undoes a load
                self.assertEqual(run(("a", "b", "c"))["notes"]["states_not_written"], 1)


class Index(unittest.TestCase):
    """The rows that are held as text, and what a caller is shown."""

    def setUp(self):
        self.made = made_text.Text()
        self.made.setUp()
        self.host = self.made.host
        self.host.grants["all"] = ALL
        self.path = f"{self.host.folder}/result.json"
        patch = mock.patch.object(states, "RESULT", self.path)
        patch.start()
        self.addCleanup(patch.stop)

    def again(self):
        with mock.patch("brain.sources.SOURCES_MARK", made_text.MARK), mock.patch.object(load, "workspaces", made_text.rule, create=True):
            return text.index(self.host)

    def seen(self, caller="all"):
        return {row["row"]: row for row in text.source_rows(self.host, caller)[0]}

    def test_a_readable_an_excluded_and_a_row_the_refresh_has_not_told_of(self):
        rows = self.seen()
        self.assertEqual([rows[n]["state"] for n in sorted(rows)], ["readable", "excluded", "readable", "readable", "readable", "unknown"])
        self.assertEqual(rows[1]["last_read"], rows[1]["last_good_read"])
        self.assertEqual(rows[2], {"row": 2, "ws": "Personal", "use": "out", "state": "excluded", "reason": "marked_out"})
        self.assertEqual((rows[6]["reason"], rows[6]["last_read"], rows[6]["last_good_read"]), ("no_result_yet", "unknown", "unknown"))

    def test_unavailable_keeps_the_last_good_read_and_empty_is_no_failure(self):
        good = self.seen()[3]["last_good_read"]
        self.host.drive = mock.Mock(side_effect=OSError("kite file"))
        self.host.blocks[made_text.TABLE][1]["table_row"]["cells"][0] = made_text.rich("notion:" + "c" * 32)  # a page with no text
        with mock.patch.object(text, "_now", return_value="2027-03-10T12:00:00+00:00"):
            self.again()
        with text._own(self.host) as db:
            rows = {r["row"]: r for r in states.rows(db, ALL, NOW)[0]}
        self.assertEqual((rows[3]["state"], rows[3]["reason"], rows[3]["last_good_read"]), ("unavailable", "drive", good))
        self.assertEqual((rows[1]["state"], rows[1]["reason"], rows[1]["last_good_read"]), ("empty", "no_text", "2027-03-10T12:00:00+00:00"))
        self.assertNotIn("kite", str(rows))

    def test_partial_when_the_page_was_read_but_not_its_place(self):
        ref = f"notion:{made_text.GUIDE}"
        with mock.patch.object(text, "_live", return_value=({}, {ref: "notion"})):
            self.again()
        self.assertEqual((self.seen()[1]["state"], self.seen()[1]["reason"]), ("partial", "notion"))

    def test_a_refresh_result_is_shown_and_an_old_or_damaged_one_is_unknown(self):
        ref, at = f"notion:{made_text.MAP}", lambda hours: (NOW - timedelta(hours=hours)).isoformat()

        def shown(entry):
            pathlib.Path(self.path).write_text(json.dumps({states.mark(ref): entry}) if isinstance(entry, dict) else entry)
            with text._own(self.host) as db:
                return states.rows(db, ALL, NOW)[0][5]

        fine = shown({"state": "readable", "reason": None, "at": at(1), "good": at(1)})
        self.assertEqual((fine["state"], fine["last_good_read"]), ("readable", at(1)))
        old = shown({"state": "readable", "reason": None, "at": at(10), "good": at(10)})
        self.assertEqual((old["state"], old["reason"], old["last_good_read"]), ("unknown", "last_result_is_old", at(10)))
        self.assertEqual(shown("{ not json")["reason"], "no_result_yet")
        never = shown({"state": "unavailable", "reason": "drive", "at": at(1), "good": None})
        self.assertEqual((never["state"], never["last_good_read"]), ("unavailable", "unknown"))
        self.assertEqual(shown({"state": "unknown", "reason": "not_tried", "at": at(1), "good": None})["last_read"], "unknown")
        for state, read, good in (("readable", at(1), None), ("empty", at(1), "x"), ("readable", at(1), at(2)), ("readable", at(-1), at(-1)),
                                  ("readable", "x", at(1)), ("unavailable", at(1), "x"), ("partial", at(2), at(1)), ("fine", at(1), at(1))):  # fmt: skip
            bad = shown({"state": state, "reason": None, "at": read, "good": good})
            self.assertEqual((bad["state"], bad["reason"], bad["last_read"], bad["last_good_read"]), ("unknown", "result_is_damaged", "unknown", "unknown"))
        for no_time in ("", 0, False, [], {}):
            for entry in ({"at": at(1), "good": no_time}, {"at": no_time, "good": None}):
                self.assertEqual(shown({"state": "unavailable", "reason": "drive", **entry})["reason"], "result_is_damaged")
        for state in ("readable", "unavailable"):  # `good` or `at` left out
            for entry in ({"at": at(1)}, {"good": at(1)}, {"good": None}):
                self.assertEqual(shown({"state": state, "reason": None, **entry})["reason"], "result_is_damaged")
        self.assertEqual(shown({})["reason"], "result_is_damaged")
        for good in ("x", at(-1)):
            self.assertIsNone(states.kept("unavailable", "drive", at(0), {"good": good})["good"])
        self.assertNotIn("Secret", str(shown({"state": "unavailable", "reason": "Secret title", "at": at(1), "good": "Secret"})))

    def test_who_lacks_a_workspace_sees_neither_its_rows_nor_a_gap(self):
        self.host.drive = mock.Mock(side_effect=OSError("down"))
        index = self.again()
        with mock.patch.object(server.graph, "brain_map", return_value={"status": "ok"}):
            seen = {who: server.run("brain_map", {"_client": who}, {"host": self.host, "index": index}) for who in ("pat", "bea", "all")}
        self.assertEqual([r["row"] for r in seen["pat"]["sources"]], [1, 2, 3, 4])  # rows 1, 2, 5 and 6 of the list
        self.assertEqual({r["ws"] for r in seen["pat"]["sources"]}, {"Personal"})
        self.assertNotIn("failed_rows", seen["pat"]["text_index"])
        self.assertEqual([r["row"] for r in seen["all"]["sources"]], [1, 2, 3, 4, 5, 6])
        self.assertEqual(seen["bea"]["text_index"]["failed_rows"], [{"row": 3, "reason": "drive"}])
        self.assertEqual(seen["bea"]["sources"][2]["state"], "unavailable")
