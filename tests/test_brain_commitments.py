import json
import time
import types
import unittest
from collections import Counter
from datetime import datetime, timezone
from unittest import mock

from brain import commitments as c
from brain import load
from brain.contract import AREA_V7
from tests import test_brain_load as base

NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
NOTE, TODO = json.dumps([c.NOTE + "x"]), json.dumps(["https://todo.invalid/1"])
RULES = (lambda words: "secret" in words, lambda words: "Sample" in words, lambda basis, override, due: "source" if basis == "source" else "guess")
TABLE = [{"ref": f"`{c.SOURCE}`", "what": "x", "workspace": "Personal", "use": "meta"}]


def thread(n, words, owner="external", refs=NOTE, due="", basis=""):
    return (f"{n:016d}" + "0" * 48, due, "2026-12-20T10:00:00Z", owner, words, basis, None, refs)


OPEN = [
    thread(1, "Pat Sample: send the draft", due="2027-01-04T12:00:00Z", basis="source"),
    thread(2, "Call Pat Sample", refs=TODO),  # a name among words
    thread(3, "Pat: send it"),  # a first name only
    thread(4, "Pat Sample and Al Moe: meet"),
    thread(5, "Cy Twin: send it"),  # two people have that name
    thread(6, "No Body: send it"),
    thread(7, "Send the plan", owner="jim"),
    thread(8, "Pat Sample: the secret thing"),
    thread(9, "Pat Sample: call back", refs=TODO),  # no meeting note says so
]


def person(key, name, **more):
    return {"p": {"id": f"Personal/Person:{key}", "kind": "Person", "ws": "Personal", "key": key, "name": name, **more}}


AREA = [person("pat", "Pat Sample"), person("c1", "Cy Twin"), person("c2", "Cy Twin"), person("h", "No Body", suppressed=True),
        *({"p": {"kind": "Commitment", "ws": "Personal", "key": f"{n:016d}", "source": c.SOURCE, "status": "open"}} for n in (1, 20, 22))]  # fmt: skip


class Store:
    """The follow-up store: answers the three reads and nothing else."""

    def __init__(self, rows=OPEN, stamp="2026-12-29T11:00:00+00:00", state="PASS"):
        self.answers = {c._SCOPES: [(stamp, state)], c._OPEN: rows, c._CLOSED: [(f"{20:016d}",), (f"{21:016d}",)]}

    __enter__ = cursor = __call__ = lambda self: self
    __exit__ = lambda self, *_: None

    def execute(self, text):
        self.now = self.answers[text]

    def fetchall(self):
        return self.now


class Both(base.Fake):
    """V8's area as the fake keeps it, and V7's area with made-up people."""

    def _run(self, text, params):
        return AREA if params.get("ns") == AREA_V7 else super()._run(text, params)


def built(driver, store):
    build = load._Build(base.Fake(), c.SOURCE, "2026-12-29", Counter())
    c.build(build, driver, store, RULES, NOW)
    return build


class Owes(unittest.TestCase):
    def test_only_a_named_owner_in_a_meeting_note_who_is_one_person_gives_a_link(self):
        build = built(Both(), Store())
        (link,) = build.links.values()
        one = f"Personal/Commitment:{1:016d}"
        self.assertEqual((link["type"], link["src"], link["dst"], link["basis"]), ("OWES", "Personal/Person:pat", one, "inferred"))
        rec = build.records[one]
        self.assertEqual((rec["owed"], rec["due"], rec["due_basis"], rec["status"]), ("to_jim", "2027-01-04", "source", "open"))
        self.assertEqual(build.records[f"Personal/Commitment:{7:016d}"]["owed"], "by_jim")
        self.assertEqual(build.records[f"Personal/Commitment:{20:016d}"]["status"], "closed")  # V7's copy still says open
        self.assertNotIn(f"Personal/Commitment:{21:016d}", build.records)
        self.assertNotIn(f"Personal/Commitment:{8:016d}", build.records)
        self.assertEqual(build.notes, {"owes:stated": 3, "owes:guess_not_linked": 3, "owes:several_people": 1, "owes:no_such_person": 1, "owes:left_out": 1})
        self.assertNotIn("name", {k for r in build.records.values() for k in r})
        self.assertEqual(len(load._checked(build.records, Counter())), len(build.records))
        self.assertEqual(len(load._merge({"x": (build.records, build.links)})[1]), 1)
        self.assertEqual(len(built(None, Store()).links), 3)  # print-only: the most there can be

    def test_a_sentence_of_any_source_links_in_its_own_direction_and_one_that_is_gone_is_no_longer_open(self):
        rows = [
            thread(1, "Jim owes Pat Sample the draft", "jim", TODO, "2027-01-04T12:00:00Z", "source"),
            thread(2, "Pat Sample owes Jim a review", refs=TODO),  # no date
            thread(3, "Pat Sample owes Jim a review", "jim", TODO),  # the store says the other direction
            thread(4, "Jim owes Pat a call", "jim", TODO),  # a first name only
            thread(5, "Ask if Jim owes Pat Sample a call", "jim", TODO),
            thread(6, "Jim owes Pat Sample a call", "ambiguous", TODO),
            thread(7, "Jim owes Pat Sample and Cy Twin a call", "jim", TODO),
            thread(8, "Jim owes Pat Sample a call and owes Cy Twin a plan", "jim", TODO),
            thread(9, "Pat Sample owes Jim a call and Cy Twin owes Jim a plan", refs=TODO),
        ]
        build, ident = built(Both(), Store(rows)), "Personal/Commitment:{:016d}".format
        links = {(e["src"], e["dst"]): e for e in build.links.values()}
        self.assertEqual(set(links), {(ident(1), "Personal/Person:pat"), ("Personal/Person:pat", ident(2))})
        for link in links.values():
            self.assertEqual((link["source"], link["source_version"], link["basis"]), (c.SOURCE, "2026-12-20", "inferred"))
            load.check_link(link, build.records)
        self.assertNotIn("due", build.records[ident(2)])
        self.assertEqual([build.records[ident(n)]["status"] for n in (1, 20, 22)], ["open", "closed", "withdrawn"])

    def test_a_store_that_is_old_silent_or_shut_keeps_the_last_links_and_the_switch_hides_them(self):
        v7 = Both()

        def run(store, table=TABLE):
            collected = ({}, {}, Counter(), {r["ref"].strip("`"): r["use"] for r in table})
            with mock.patch.object(c, "_connect", store), mock.patch.object(c, "_rules", lambda: RULES), mock.patch.object(c, "WAIT", 0.2), \
                    mock.patch.object(c, "datetime", types.SimpleNamespace(now=lambda tz: NOW, fromisoformat=datetime.fromisoformat)):
                load._commitments(collected, table, v7, v7, "2026-12-29")
            load.load(v7, collected, v7)
            return collected, [e["suppressed"] for e in v7.e.values()]

        self.assertEqual(run(Store())[1], [False])
        for store, word in ((Store(stamp="2026-12-28T11:00:00+00:00"), "FOLLOWUPS_NOT_FRESH"), (Store([], state="DEGRADED"), "FOLLOWUPS_INCOMPLETE"),
                            (mock.Mock(side_effect=SystemExit("secret_missing")), "SystemExit"), (lambda: time.sleep(1), "FOLLOWUPS_TIMEOUT")):  # fmt: skip
            collected, shown = run(store)
            self.assertEqual((collected[1], dict(collected[2]), shown), ({c.SOURCE: "SOURCE_UNAVAILABLE"}, {"followups:" + word: 1}, [False]))
        self.assertEqual(run(Store([]))[1], [True])  # every promise is kept
        self.assertEqual(run(Store())[1], [False])
        self.assertEqual(run(Store(), [{**TABLE[0], "use": "out"}])[1], [True])

    def test_the_bare_person_never_takes_the_place_of_a_fuller_row(self):
        bare = {"kind": "Person", "ws": "Personal", "key": "pat", "source": c.SOURCE, "source_version": "2026-12-29"}
        full = {**bare, "source": "linkedin:export", "job_title": "Sailor", "suppressed": False}
        for done, held in (({"a": ({"p": full}, {}), "b": ({"p": bare}, {})}, None), ({"b": ({"p": bare}, {})}, ({"p": full}, {}))):
            self.assertEqual(load._merge(done, held)[0]["p"], full)


class DecisionLinks(unittest.TestCase):
    setUp = base.LoadTest.setUp

    def test_a_row_links_to_the_listed_page_and_the_row_that_replaced_it_and_keeps_both_when_the_log_is_down(self):
        plan, other = "a" * 32, "b" * 32
        at = lambda ident, kind="page": {"plain_text": "A page", "mention": {"type": kind, kind: {"id": ident}}}
        cell = lambda *parts: base.prop("rich_text", [p if isinstance(p, dict) else {"plain_text": p} for p in parts])
        row = lambda ident, name, status="Approved", **cells: base.page(ident, Decision=base.prop("title", base.text(name)), Status=base.sel(status), **cells)
        cites = lambda *ids: {"Evidence / Links": cell(*(at(i) for i in ids), at(plan, "database"))}
        rows = [row("n1", "New way", **cites(plan, other)), row("n2", "Costs $5,000"), row("t1", "For TGP", **cites(plan)),
                row("o1", "Old way", "Superseded", Implications=cell("Not ", at("t1"), ". Superseded by ", at("n1"))),
                row("o2", "Old cost", "Superseded", Implications=cell("Superseded by ", at("n2"))),
                row("o3", "Old words", "Superseded", Implications=cell("Superseded by New way")),
                row("o4", "Still on", Implications=cell("Superseded by ", at("n1")))]  # fmt: skip
        table = [base.TABLE[0], base.TABLE[3], ["notion:" + plan, "The plan", "Bytalos", "text"], ["notion:" + other, "Not his", "Personal", "text"]]
        v7 = base.Fake()
        with mock.patch.dict(base.ROWS, {"d": rows}):
            load.load(v7, base.collect(base.Readers(table=table), v7), v7)
        ident = lambda i: "Bytalos/Decision:" + v7.id_key("decision", i)
        page = "Bytalos/Page:" + v7.id_key("page", plan)
        want = {("DOCUMENTED_IN", ident("n1"), page), ("DOCUMENTED_IN", ident("t1"), page), ("REPLACES", ident("n1"), ident("o1"))}
        shown = lambda: {(e["type"], e["src"], e["dst"]) for e in v7.e.values() if not e["suppressed"]}
        self.assertEqual((shown(), v7.n[page]["source"], v7.n[page]["name"]), (want, "notion:" + plan, "The plan"))
        load.load(v7, base.collect(base.Readers(fail=("d",), table=table), v7), v7)
        self.assertEqual((shown(), v7.n[page]["suppressed"]), (want, False))
        load.load(v7, base.collect(base.Readers(table=[base.TABLE[0], base.TABLE[1]]), v7), v7)
        self.assertEqual((shown(), v7.n[page]["suppressed"]), (set(), True))


if __name__ == "__main__":
    unittest.main()
