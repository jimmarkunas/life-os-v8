"""brain/text.py against a made-up host: scope first and last, whole sections, out and secret text never held, V8 owns
what the list names, table rows by their properties, a workspace per ticket from load.py, sub-tasks."""

import datetime
import hashlib
import json
import os
import random
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock

from brain import load, server, states, text
from brain.contract import SOURCES_TITLE, Refused

LIST, TABLE, GUIDE, OLD, KID, BELOW, DB, ROW, MAP = (str(n) * 32 for n in range(1, 10))
MARK = hashlib.sha256(LIST.encode()).hexdigest()[:16]


def rich(s):
    return [{"plain_text": s}]


def para(s, kind="paragraph"):
    return {"id": s[:8], "type": kind, kind: {"rich_text": rich(s)}}


def _held(records):
    """The made-up records as the graph gives them: a hash for id and key, the ticket number in `ticket`."""
    real = {}
    for r in records.values():
        key = hashlib.sha256(r["key"].encode()).hexdigest()[:16]
        real[key] = {**r, "id": f"{r['ws']}/{r['kind']}:{key}", "key": key, "ticket": r["key"]}
    return SimpleNamespace(records=real)


class Host:
    def __init__(self, folder):
        self.folder, self.calls, self.grants = folder, [], {"pat": {"Personal"}, "bea": {"Personal", "Bytalos"}}
        self.history, self.parents, self.jqls = [], {}, []  # id -> Notion's parent; else the top of the workspace
        cells = [["Ref", "What", "Workspace", "Use"], [f"notion:{GUIDE}", "kite guide", "Personal", "text"],
                 [f"notion:{OLD}", "old notes", "Personal", "out"], ["drive:file1", "kite file", "Bytalos", "text"],
                 ["jira:project KITE", "kite tickets", "Bytalos", "text"], [f"notiondb:{DB}", "kite log", "Personal", "text"],
                 [f"notion:{MAP}", "kite map", "Personal", "meta"]]  # fmt: skip
        self.list(cells)
        guide = [para("Launch", "heading_2"), para("Two people launch a kite."), para("One holds the line."),
                 {"id": KID, "type": "child_page", "child_page": {"title": "Kite knots"}},
                 {"id": MAP, "type": "child_page", "child_page": {"title": "Kite map"}}]  # fmt: skip
        self.blocks.update({LIST: [{"id": TABLE, "type": "table"}], GUIDE: guide, KID: [para("Tie a bowline.")], MAP: [para("Field B.")]})
        self.cells, self.broken = cells, set()

    def list(self, cells):
        self.blocks = getattr(self, "blocks", {})
        self.blocks[TABLE] = [{"type": "table_row", "table_row": {"cells": [rich(c) for c in r]}} for r in cells]

    def scope(self, caller):
        if not self.grants.get(caller):
            raise Refused("NOT_ALLOWED")
        return frozenset(self.grants[caller])

    def embed(self, s, query):
        v = [0.0] * 768
        for word in s.casefold().replace(".", " ").split():
            v[int(hashlib.sha256(word.encode()).hexdigest(), 16) % 768] += 1.0
        return v

    def notion(self, path, body=None):
        self.calls.append(path)
        part = path.split("?")[0].split("/")
        if set(part) & self.broken:
            raise OSError("down")
        if part[0] == "search":
            return {"results": [{"id": LIST, "properties": {"t": {"type": "title", "title": rich(SOURCES_TITLE)}}}]}
        if part[0] == "pages":
            return {"id": part[1], "last_edited_time": "2027-03-01", "properties": {"t": {"type": "title", "title": rich("Kite guide")}},
                    "parent": self.parents.get(part[1], {"type": "workspace"})}
        if part[0] in ("blocks", "databases") and len(part) == 2:
            return {"parent": self.parents[part[1]]}
        if part[0] == "data_sources" and len(part) == 2:
            return {"properties": {"Name": {}, "Note": {}}}  # no shape load.py knows: the row's workspace holds
        if part[0] == "data_sources":
            props = {"Name": {"type": "title", "title": rich("Kite day")}, "Note": {"type": "rich_text", "rich_text": rich("Bring spare line")},
                     "Kind": {"type": "select", "select": {"name": "Plan"}}, "Day": {"type": "date", "date": {"start": "2027-03-12"}}}  # fmt: skip
            return {"results": [{"id": ROW, "last_edited_time": "2027-03-01", "properties": props}]}
        return {"results": self.blocks.get(part[1], [])}

    def drive(self, file_id):
        return {"title": "Kite file", "edited": "2027-03-02", "text": "# Colors\nThe tail is blue.\n# Keys\npassword: hunter22x"}

    def jira(self, path, params):
        self.calls.append(params.get("nextPageToken", "first"))
        if params.get("jql"):
            self.jqls.append(params["jql"])
        if params.get("jql", "").startswith("project = JFM"):
            return {"issues": [{"key": "JFM-1", "fields": {"summary": "JFM check", "updated": "2027-03-09",
                                                               "description": "Quarter plan tasks"}}], "isLast": True}
        if path.endswith("/issue/KITE-1"):
            subs = [{"key": "KITE-2"}, {"key": "KITE-3"}]
            return {"fields": {"summary": "Fly the kite", "parent": {"key": "KITE-0"}, "subtasks": subs, "status": {"name": "To Do"}}}
        if params["jql"].startswith("key in"):
            return {"issues": [{"key": "KITE-2", "fields": {"duedate": "2027-04-02"}}, {"key": "KITE-3", "fields": {"duedate": "2027-04-01"}}]}
        if "nextPageToken" not in params:
            return {"issues": [{"key": "KITE-9", "fields": {"summary": "Old kite", "updated": "2027-01-01"}}], "nextPageToken": "p2"}
        comment = {"created": "2027-03-03", "body": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Wind is up"}]}]}}
        named = {"created": "2027-03-04", "body": {"type": "paragraph", "content": [{"type": "text", "text": "For TGP"}]}}
        return {"issues": [{"key": "KITE-1", "fields": {"summary": "Fly the kite", "updated": "2027-03-03", "comment": {"comments": [comment]}}},
                           {"key": "KITE-3", "fields": {"summary": "Pack the kite", "updated": "2027-03-03"}},
                           {"key": "KITE-4", "fields": {"summary": "Mend the kite", "updated": "2027-03-04", "comment": {"comments": [named]}}}],
                "isLast": True}  # fmt: skip

    def calendar(self, start, end):
        self.calls.append((start, end))
        return [{"title": "Kite club", "start": "2027-03-11T10:00", "end": "2027-03-11T11:00", "ws": "Personal"},
                {"title": "Hidden", "start": "2027-03-11T12:00", "end": "2027-03-11T13:00", "ws": "TGP"}]  # fmt: skip

    def memory(self, caller, what):
        raise OSError("down")

    def memory_history(self, caller, what):
        return self.history

    def sections(self):
        return f"{self.folder}/v7.sqlite"

    def state_dir(self):
        return self.folder

    def today(self):
        return "2027-03-10"


def rule(host, ref, rules):  # load.py's rule, as made up here
    return {"KITE-9": "TGP", "KITE-1": "Bytalos", "KITE-3": "Bytalos", "KITE-4": "Bytalos"} if ref.startswith("jira:") else {}


def _tickets(due, then=None):
    """Jira's answer to `key in (...)` for the tickets of `due`; any other request goes to `then`."""
    def jira(path, params):
        jql = params.get("jql", "")
        if jql.startswith("key in"):
            return {"issues": [{"key": k, "fields": {"duedate": d}} for k, d in due.items() if k in jql]}
        return then(path, params) if then else {"issues": [], "isLast": True}

    return jira


class Text(unittest.TestCase):
    def setUp(self):
        self.host = Host(tempfile.mkdtemp())
        free, gone = "a" * 32, "b" * 32
        with sqlite3.connect(self.host.sections()) as db:
            db.executescript("CREATE TABLE node (id, kind, parent, out, edited); CREATE TABLE page (id, edited, final);"
                             "CREATE TABLE passage (id INTEGER PRIMARY KEY, page, vector);"
                             "CREATE VIRTUAL TABLE words USING fts5 (title, heading, text);")  # fmt: skip
            nodes = [(free, "", 0), (gone, "", 1), (BELOW, "page_id:" + OLD, 0), (OLD, "", 0), (GUIDE, "", 0)]
            db.executemany("INSERT INTO node VALUES (?, 'page', ?, ?, '')", nodes)
            db.executemany("INSERT INTO page VALUES (?, '2027-02-01', 1)", [(free,), (gone,), (BELOW,), (GUIDE,)])
            lines = [(free, "A kite needs wind."), (free, "Wind from behind."), (gone, "A kite needs a storm."),
                     (BELOW, "Test answer: a kite needs rain."), (GUIDE, "Old copy: a kite needs wind.")]  # fmt: skip
            for n, (page, s) in enumerate(lines, 1):
                db.execute("INSERT INTO passage VALUES (?, ?, ?)", (n, page, text._small(self.host.embed(s, False))))
                db.execute("INSERT INTO words (rowid, title, heading, text) VALUES (?, 'Field notes', 'Wind', ?)", (n, s))
        with mock.patch("brain.sources.SOURCES_MARK", MARK), mock.patch.object(load, "workspaces", rule, create=True):
            self.first = text.index(self.host)

    def held(self):
        with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
            return dict(db.execute("SELECT ref, group_concat(text, '|') FROM passage GROUP BY ref"))

    def test_index_reads_no_out_row_holds_no_secret_and_reads_again_only_what_changed(self):
        self.assertEqual((self.first["status"], self.first["documents"]), ("ok", 8))
        self.assertFalse(any(OLD in str(c) for c in self.host.calls))
        held = self.held()
        self.assertIn("Two people launch a kite.\nOne holds the line.", held[f"notion:{GUIDE}"])
        self.assertNotIn("hunter", held["drive:file1"])
        self.assertIn("Note: Bring spare line\nKind: Plan\nDay: 2027-03-12", held[f"notion:{ROW}"])
        self.assertIn("2027-03-03: Wind is up", held["jira:KITE-1"])  # the second page of tickets, with its comments
        self.host.calls.clear()
        with mock.patch("brain.sources.SOURCES_MARK", MARK), mock.patch.object(load, "workspaces", rule, create=True):
            text.index(self.host)
        self.assertFalse([c for c in self.host.calls if GUIDE in str(c) and "blocks" in str(c)])

    def test_simultaneous_warm_searches_share_one_question_embedding_turn(self):
        embed, batches = self.host.embed, []
        self.host.memory = lambda caller, question: []

        def together(questions):
            batches.append(len(questions))
            time.sleep(0.4)
            return [embed(question, True) for question in questions]

        self.host.embed_questions = together
        # The prior index pass has completed, so this isolates simultaneous requests on a warm service.
        with mock.patch.multiple(text, TURN=0.7, CALL=0.7), ThreadPoolExecutor(6) as pool:
            found = list(pool.map(lambda n: text.brain_search(self.host, "pat", f"launch kite wind question {n}"), range(6)))
        self.assertEqual(batches, [6])
        self.assertTrue(all(got["status"] == "ok" and got["passages"] for got in found))

    def test_thirty_nine_searches_do_not_let_earlier_lanes_spend_the_shared_deadline(self):
        """Every retrieval lane gets the same search deadline, even at the full examiner load."""
        def slow_words(*args, **kwargs):
            time.sleep(0.3)
            return []

        def slow_memory(caller, question):
            time.sleep(0.3)
            return []

        self.host.memory = slow_memory
        batches, batch_lock = [], threading.Lock()

        def shared_turn(questions):
            with batch_lock:
                batches.append(len(questions))
            time.sleep(0.15)
            return [self.host.embed(question, True) for question in questions]

        self.host.embed_questions = shared_turn

        def search(n):
            timed = text.Timed(self.host)
            return text.brain_search(timed, "pat", f"launch kite {n}"), timed

        with (mock.patch.multiple(text, TURN=1.0, END=0.9,
                                  LIMITS={"tickets": 5.0, "pages": 5.0, "memory": 5.0,
                                          "graph": 5.0, "notion": 5.0, "index": 5.0}),
              mock.patch.object(text, "_v8", return_value=[]),
              mock.patch.object(text, "_v7", return_value=[]),
              mock.patch.object(text, "_v8_words", side_effect=slow_words),
              mock.patch.object(text, "_v7_words", side_effect=slow_words),
              ThreadPoolExecutor(39) as pool):
            found = list(pool.map(search, range(39)))

        self.assertEqual([got["could_not_read"] for got, _ in found], [[]] * 39)
        self.assertTrue(all("memory" in timed.parallel_stages for _, timed in found))
        self.assertEqual(sum(batches), 39)
        self.assertLessEqual(max(batches), text.QUESTIONS)

    def test_question_embedding_timeout_keeps_word_matches_and_names_embedding(self):
        embed, finished = self.host.embed, threading.Event()
        self.host.memory = lambda caller, question: []

        def late(questions):
            time.sleep(0.12)
            finished.set()
            return [embed(question, True) for question in questions]

        self.host.embed_questions = late
        try:
            with mock.patch.multiple(text, TURN=0.02, END=0.5):
                got = text.brain_search(self.host, "pat", "launch kite wind")
            self.assertEqual(got["status"], "partial")
            self.assertIn("embedding", got["could_not_read"])
            self.assertTrue(got["passages"])
            self.assertIn("wind", str(got["passages"]).casefold())
        finally:
            finished.wait(1)
        self.host.embed_questions = mock.Mock(side_effect=OSError("model unavailable"))
        record = text.brain_search(self.host, "bea", "Fly the kite", limit=8)
        self.assertEqual(record["status"], "partial")
        self.assertIn("embedding", record["could_not_read"])
        self.assertIn("Fly the kite", str(record["passages"]))

    def test_a_source_whose_workspaces_fail_is_named_and_not_guessed(self):
        with mock.patch("brain.sources.SOURCES_MARK", MARK), mock.patch.object(load, "workspaces", side_effect=ValueError):
            got = text.index(self.host)
        self.assertEqual(got["could_not_read"], [(4, "jira", "Bytalos")])

    def test_a_row_that_cannot_be_read_is_named_only_to_who_holds_its_workspace(self):
        self.host.list([*self.host.cells[:-1], [f"notion:{MAP}", "kite map", "nowhere", "meta"]])
        self.host.broken = {GUIDE, MAP}
        self.host.drive = mock.Mock(side_effect=OSError("kite file"))
        with mock.patch("brain.sources.SOURCES_MARK", MARK), mock.patch.object(load, "workspaces", rule, create=True):
            got = text.index(self.host)
        guide, drive, unknown = ({"row": n, "reason": why} for n, why in ((1, "notion"), (3, "drive"), (6, "notion")))
        self.host.grants["all"] = {"Personal", "Bytalos", "TGP"}
        self.assertEqual(text.failed_rows(self.host, "pat", got), {"failed_rows": [guide], "failed_total": 1})
        self.assertEqual(text.failed_rows(self.host, "bea", got), {"failed_rows": [guide, drive], "failed_total": 2})
        self.assertEqual(text.failed_rows(self.host, "all", got), {"failed_rows": [guide, drive, unknown], "failed_total": 3})
        for said, shown in (("scan_no_text", "scan_no_text"), ("kite file", "drive")):  # only a known word goes out
            self.host.drive.side_effect.detail = {"file": said}
            with mock.patch("brain.sources.SOURCES_MARK", MARK), mock.patch.object(load, "workspaces", rule, create=True):
                self.assertIn((3, shown, "Bytalos"), text.index(self.host)["could_not_read"])
        many = text.failed_rows(self.host, "pat", {"could_not_read": [(n, "notion", "Personal") for n in range(30)]})
        self.assertEqual((len(many["failed_rows"]), many["failed_total"]), (20, 30))

    def test_search_skips_out_pages_and_v7_copies_of_what_v8_holds(self):
        got = text.brain_search(self.host, "pat", "how many people launch a kite in the wind")
        said = " ".join(p["text"] for p in got["passages"])
        self.assertIn("A kite needs wind.\nWind from behind.", said)
        for never in ("storm", "rain", "Old copy", "blue", "Fly the kite"):
            self.assertNotIn(never, said)
        self.assertEqual((got["status"], got["could_not_read"]), ("partial", ["memory"]))

    def test_a_finished_ticket_never_reads_as_open(self):
        read = self.host.jira

        def closed(path, params):  # KITE-1 is Done now, and Jira's `updated` is the same
            got = read(path, params)
            for issue in got.get("issues", ()):
                if issue["key"] == "KITE-1":
                    issue["fields"]["status"] = {"name": "Done", "statusCategory": {"key": "done"}}
            return got

        titles = "SELECT DISTINCT title FROM passage WHERE ref = 'jira:KITE-1'"
        with mock.patch.object(self.host, "jira", closed), mock.patch("brain.sources.SOURCES_MARK", MARK), \
             mock.patch.object(load, "workspaces", rule, create=True):
            text.index(self.host)
        with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
            self.assertEqual(db.execute(titles).fetchall(), [("KITE-1 Fly the kite [status: Done, done]",)])

    def test_every_passage_of_a_ticket_says_when_it_is_due(self):  # SO-02 defect 1
        read = self.host.jira

        def dated(path, params):
            got = read(path, params)
            for issue in got.get("issues", ()):
                if issue["key"] == "KITE-1":
                    issue["fields"]["duedate"] = "2027-04-05"
            return got

        with mock.patch.object(self.host, "jira", dated), mock.patch("brain.sources.SOURCES_MARK", MARK), \
             mock.patch.object(load, "workspaces", rule, create=True):
            text.index(self.host)
        found = text.brain_search(self.host, "bea", "when is fly the kite due")["passages"]
        self.assertIn("due: 2027-04-05", next(p["title"] for p in found if p["ref"] == "jira:KITE-1"))

    def test_a_done_card_named_by_the_question_is_given_and_a_guess_is_never_confirmed(self):  # SO-02 defect 2
        held = _held({"x": {"ws": "Bytalos", "kind": "Task", "key": "SYN-1", "name": "Paint the harbour shed",
                            "source": "jira:synthetic", "source_version": "2027-12-30", "status": "To Do"}})
        with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
            db.execute("INSERT INTO doc (ref, ws, title, edited) VALUES ('jira:SYN-2', 'Bytalos', "
                       "'SYN-2 Varnish the harbour oars [status: Done, due: 2027-02-01, done]', '2027-02-02')")
        def top(question, caller="bea"):
            with mock.patch.object(text.graph, "_graph", return_value=held), mock.patch.object(self.host, "jira", _tickets(
                    {"SYN-1": None, "SYN-2": "2027-02-01"}, self.host.jira)):
                return [p for p in text.brain_search(self.host, caller, question)["passages"] if p.get("owner_current")]

        first = top("Is varnish the harbour oars done?")[0]
        self.assertEqual((first["ref"], first["basis"]), ("jira:SYN-2", "confirmed"))
        self.assertIn("status: Done\ndue: 2027-02-01", first["text"])
        self.assertEqual([(p["ref"], p["basis"]) for p in top("What is the status of the harbour shed?")], [("jira:SYN-1", "inferred")])
        self.assertEqual(top("What is the status of SYN-7, the harbour shed?"), [])  # no other ticket stands in for it
        self.assertEqual([p["ref"] for p in top("What is the status of the Q1-2027 harbour shed?")], ["jira:SYN-1"])  # no ticket number
        self.assertEqual(top("Is varnish the harbour oars done?", "pat"), [])  # pat holds no Bytalos

    def test_many_searches_at_once_take_turns_and_each_is_whole(self):  # SO-02 defect 4
        slow = threading.Lock()

        def memory(caller, question):  # one slow store that all searches share
            with slow:
                time.sleep(0.05)
            return []

        self.host.memory = memory
        with mock.patch.object(text, "END", 1.2), mock.patch.object(text, "TURN", 1.0), ThreadPoolExecutor(32) as pool:
            found = list(pool.map(lambda n: text.brain_search(self.host, "pat", f"kite {n}"), range(32)))
        self.assertEqual([got["could_not_read"] for got in found], [[]] * 32)
        with mock.patch.object(text, "_SEARCHING", threading.BoundedSemaphore(1)) as one, mock.patch.object(text, "WAIT", 0.01):
            one.acquire()
            with self.assertRaises(Refused):  # said, not answered empty
                text.brain_search(self.host, "pat", "kite")

    def test_every_ticket_item_has_its_due_date_as_a_field_confirmed_only_by_jira_now(self):
        row = lambda: {**text._passage("jira:SYN-1", "jira", "Bytalos", "SYN-1 Shed [status: To Do, due: 2027-04-05]", "", ("x", False),
                                       "2027-03-03", 0.5), "basis": "confirmed"}
        def checked(jira):
            item = row()
            with mock.patch.object(self.host, "jira", jira):
                text._current(self.host, [item], time.monotonic() + 2)
            return item["due"], item["due_basis"], item["basis"]

        self.assertEqual(checked(_tickets({"SYN-1": "2027-04-05"})), ("2027-04-05", "confirmed", "confirmed"))
        self.assertEqual(checked(_tickets({"SYN-1": "2027-04-09"})), ("2027-04-09", "confirmed", "unverified"))  # the held text is old
        self.assertEqual(checked(_tickets({})), ("2027-04-05", "inferred", "inferred"))  # the read gave nothing
        got = text.brain_read(self.host, "bea", "jira:KITE-1")
        self.assertEqual((got["due"], got["due_basis"]), (None, "confirmed"))

    def test_a_ticket_asked_by_number_is_read_when_nothing_holds_it_and_one_of_two_alike_is_not_confirmed(self):
        twin = lambda n: {"ws": "Bytalos", "kind": "Task", "key": f"KITE-{n}", "name": "Paint the harbour shed",
                          "source": "jira:synthetic", "source_version": "2027-12-30", "status": "To Do", "due": "2027-05-01"}
        old = {"summary": "Varnish the oars", "updated": "2025-01-02", "duedate": "2025-02-01", "status": {"name": "Done"},
               "issuetype": {"name": "Task"}, "parent": {"key": "KITE-1"}}
        epic = {"summary": "Oars", "issuetype": {"name": "Epic"}}

        def jira(path, params):
            if path.endswith("/issue/KITE-50"):
                return {"fields": old}
            if path.endswith("/issue/KITE-1"):
                return {"fields": epic}
            return _tickets({"KITE-50": "2025-02-01", "KITE-61": "2027-05-01", "KITE-62": "2027-05-01"})(path, params)

        def top(question, caller="bea"):
            with mock.patch.object(text.graph, "_graph", return_value=_held({"a": twin(61), "b": twin(62)})), \
                 mock.patch.object(self.host, "jira", jira), mock.patch("brain.sources.SOURCES_MARK", MARK):
                return [(p["ref"], p["basis"], p.get("due")) for p in text.brain_search(self.host, caller, question)["passages"]
                        if p.get("owner_current")]

        self.assertEqual(top("When was KITE-50 due?"), [])  # its epic names no product of his: TGP, which bea does not hold
        self.host.grants["bea"].add("TGP")
        self.assertEqual(top("When was KITE-50 due?"), [("jira:KITE-50", "confirmed", "2025-02-01")])
        self.assertEqual(sorted(top("When is paint the harbour shed due?")),
                         [("jira:KITE-61", "inferred", "2027-05-01"), ("jira:KITE-62", "inferred", "2027-05-01")])

    def test_find_search_and_read_give_one_ticket_the_same_facts_from_the_ticket_itself(self):
        record = {"ws": "Bytalos", "kind": "Task", "key": "KITE-1", "name": "Fly the kite", "source": "jira:synthetic",
                  "source_version": "2027-03-01", "due": "2027-04-01", "status": "To Do"}  # as the last load had it
        held, now = _held({"a": record}), {"summary": "Fly the kite", "status": {"name": "Done"}, "duedate": "2027-04-09",
                                           "updated": "2027-03-08", "description": "Blocked by KITE-3 before."}

        def jira(path, params):
            if path.endswith("/issue/KITE-1"):
                return {"fields": now}
            if params.get("jql", "").startswith("key in"):
                return {"issues": [{"key": "KITE-1", "fields": now}] if "KITE-1" in params["jql"] else []}
            return {"issues": []}

        other = {**record, "key": "KITE-3", "name": "Pack the kite"}
        held = _held({"a": record, "b": other})
        with mock.patch.object(text.graph, "_graph", return_value=held), mock.patch.object(self.host, "jira", jira):
            read = text.brain_read(self.host, "bea", "jira:KITE-1")
            found = next(p for p in text.brain_search(self.host, "bea", "what is the status of KITE-1")["passages"]
                         if p["ref"] == "jira:KITE-1" and p.get("owner_current"))
            row = next(r for r in held.records.values() if r["ticket"] == "KITE-1")
            rows = [dict(row), {**dict(row), "ticket": "KITE-404"}]
            text.find_rows(self.host, rows)
        facts = ("Done", "2027-04-09")
        self.assertEqual([(x["status"], x["due"]) for x in (read, found, rows[0])], [facts] * 3)
        self.assertEqual((read["basis"], read["owner"]), ("confirmed", "jira:KITE-1"))  # it names another ticket too
        self.assertEqual((found["basis"], found["owner"]), ("confirmed", "jira:KITE-1"))
        self.assertIn("status: Done\ndue: 2027-04-09", found["text"])
        self.assertEqual((rows[0]["live"], rows[1]["live"]), (True, False))  # a ticket that cannot be read is said not to be
        claims = server.context._of_rows(rows[1:])[0]
        self.assertEqual(claims[0]["basis"], "inferred")

    def test_a_ticket_of_its_own_source_is_confirmed_by_identity_when_it_names_another(self):
        records = {n: {"ws": "Personal", "kind": "Task", "key": f"SYN-{n}", "name": f"Varnish oar {n}", "source": "jira:synthetic",
                       "source_version": "2027-03-01"} for n in (1, 2)}
        mine = text._passage("jira:SYN-1", "jira", "Personal", "SYN-1 Varnish oar 1", "", ("After SYN-2.", False), "2027-03-02", 0.9)
        copy = text._passage("notion:" + "e" * 32, "notion", "Personal", "Page", "", ("SYN-1 notes", False), "2027-03-02", 0.9)
        with mock.patch.object(text.graph, "_graph", return_value=_held(records)):
            text._truth(self.host, "pat", [mine, copy], {"Personal"}, time.monotonic() + 1)
        self.assertEqual((mine["basis"], mine["owner"]), ("confirmed", "jira:SYN-1"))
        self.assertNotEqual(copy["basis"], "confirmed")  # as new, and not the owning source

    def test_a_source_that_hangs_never_has_more_threads_than_its_workers_and_the_queue_has_a_limit(self):
        release, started, active = threading.Event(), [], [0]
        lock = threading.Lock()

        def hang():
            with lock:
                started.append(True)
                active[0] += 1
            try:
                release.wait(5)
            finally:
                with lock:
                    active[0] -= 1

        with mock.patch.object(text, "WORKERS", 3), mock.patch.object(text, "_WORKERS", {}):
            try:
                for _ in range(10):
                    with self.assertRaises(TimeoutError):
                        text._by(time.monotonic() + 0.02, hang, "slow")
                with lock:
                    self.assertEqual((len(started), active[0]), (3, 3))
            finally:
                release.set()
        with mock.patch.object(text, "QUEUE", 0), self.assertRaises(Refused):
            text.brain_search(self.host, "pat", "kite")

    def test_every_provider_has_its_own_time_limit_inside_the_whole_budget(self):
        for source in ("tickets", "pages", "memory", "graph", "notion"):
            self.assertLess(text.LIMITS[source], text.END, source)
        release = threading.Event()
        try:
            with mock.patch.object(text, "LIMITS", {"memory": 0.05}), mock.patch.object(text, "_WORKERS", {}):
                began = time.monotonic()
                with self.assertRaises(TimeoutError):
                    text._by(began + 5, lambda: release.wait(5), "memory")  # the whole budget has seconds left
                self.assertLess(time.monotonic() - began, 1)
                self.assertEqual(text._by(time.monotonic() + 5, lambda: "read", "graph"), "read")  # another source is not held back
        finally:
            release.set()

    def test_a_notion_claim_is_confirmed_only_by_its_own_page_at_its_current_revision(self):
        own, other = "c" * 32, "d" * 32
        page = lambda ident, edited: text._passage(f"notion:{ident}", "notion", "Personal", "Oar rule", "",
                                                   ("Varnish the oars in spring", False), edited, 0.9)
        rule_ = {"ws": "Personal", "kind": "Rule", "key": "R", "name": "Varnish the oars in spring", "source": f"notion:{own}",
                 "source_version": "2027-03-01"}
        held = SimpleNamespace(records={own: {**rule_, "id": f"Personal/Rule:{own}", "key": own}})
        mine, copy = page(own, "2027-03-01"), page(other, "2027-03-02")
        with mock.patch.object(text.graph, "_graph", return_value=held):
            text._truth(self.host, "pat", [mine, copy], {"Personal"}, time.monotonic() + 1)
        self.assertEqual((mine["basis"], copy["basis"]), ("confirmed", "inferred"))
        text._current(self.host, [mine], time.monotonic() + 2)  # Notion says the page was last edited 2027-03-01
        self.assertEqual(mine["basis"], "confirmed")
        older = {**page(own, "2027-02-01"), "basis": "confirmed"}
        text._current(self.host, [older], time.monotonic() + 2)
        self.assertEqual(older["basis"], "inferred")

    def test_searches_share_one_revision_read_for_a_short_time_and_read_their_pages_together(self):
        pages, edited, calls = [f"{n}" * 32 for n in range(1, 9)], ["2027-03-01"], []

        def notion(path, body=None):
            calls.append(path)
            time.sleep(0.2)
            return {"last_edited_time": edited[0]}

        def check(refs=pages):
            found = [{"ref": f"notion:{p}", "title": "Oar rule", "text": "x", "edited": "2027-03-01", "basis": "confirmed"}
                     for p in refs]
            text._current(self.host, found, time.monotonic() + 5)
            return {p["basis"] for p in found}

        self.host.notion = notion
        began = time.monotonic()
        with ThreadPoolExecutor(6) as pool:
            self.assertEqual(list(pool.map(lambda _: check(), range(6))), [{"confirmed"}] * 6)
        self.assertLess(time.monotonic() - began, 1.0)  # one after another, eight reads take 1.6 s
        self.assertEqual(len(calls), len(pages))
        edited[0] = "2027-03-02"
        with mock.patch.object(text, "REUSE", 0):  # the time is over: the page is asked again
            self.assertEqual(check(pages[:1]), {"inferred"})

    def test_a_revision_that_could_not_be_read_confirms_nothing_and_is_asked_again(self):
        answers = [TimeoutError(), {"last_edited_time": "2027-03-01"}]

        def notion(path, body=None):
            got = answers.pop(0)
            if isinstance(got, Exception):
                raise got
            return got

        self.host.notion = notion
        for basis in ("inferred", "confirmed"):
            item = {"ref": f"notion:{'9' * 32}", "title": "Oar rule", "text": "x", "edited": "2027-03-01", "basis": "confirmed"}
            text._current(self.host, [item], time.monotonic() + 2)
            self.assertEqual(item["basis"], basis)

    def test_jfm_text_and_load_rows_keep_text_search_with_one_index_read(self):
        self.host.list([*self.host.cells,
                        ["jira:project JFM", "Jim's goals and tasks in Jira, as text", "Personal", "text"],
                        ["jira:project JFM", "Jim's goals and tasks in Jira, as a graph source", "Personal", "load"]])
        with mock.patch("brain.sources.SOURCES_MARK", MARK), mock.patch.object(load, "workspaces", rule, create=True):
            got = text.index(self.host)
        self.assertEqual(got["status"], "ok")
        self.assertIn("jira:JFM-1", self.held())
        self.assertEqual([jql for jql in self.host.jqls if jql.startswith("project = JFM")],
                         ["project = JFM ORDER BY updated DESC"])
        with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
            self.assertEqual(db.execute("SELECT ws, use FROM listed WHERE ref = ?", ("jira:project JFM",)).fetchone(),
                             ("Personal", "load"))
        with self.assertRaises(Refused):
            text.brain_search(self.host, "pat", "kite", workspace="TGP")

    def served(self, **args):
        return server.run("brain_search", {"_client": "pat", "question": "kite", **args}, {"host": self.host})

    def test_what_was_found_and_left_out_is_named(self):
        self.host.memory = lambda caller, question: []
        every = self.served(limit=20)
        self.assertNotIn("found_but_left_out", every["check"])
        with mock.patch.object(text, "_turns", side_effect=lambda own, rest, n, asked=(): sorted(own + rest, key=lambda p: p["score"])):
            got = self.served(limit=1)  # the weakest is shown, so each other one is as near
        left, shown = got["check"]["found_but_left_out"], got["passages"][0]["ref"]
        self.assertTrue(left["count"] == len(left["first"]) >= 1)
        self.assertLessEqual({x["ref"] for x in left["first"]}, {p["ref"] for p in every["passages"]})
        self.assertTrue(all(x["name"] and x["date"] != "unknown" for x in left["first"]), shown)

    def test_a_source_that_failed_is_named_in_the_check(self):
        got = self.served()
        self.assertEqual((got["status"], got["check"]["could_not_read"]), ("partial", {"count": 1, "first": ["memory"]}))

    def test_ten_searches_at_once_each_have_their_live_memories_and_the_model_answers_one_at_a_time(self):
        text._VECTORS.clear()
        embed, lock, asked = self.host.embed, threading.Lock(), []

        def one_at_a_time(value, query):
            self.assertTrue(lock.acquire(blocking=False))
            asked.append(value)
            time.sleep(0.005)
            lock.release()
            return embed(value, query)

        live = [{"text": f"Kite memory {n}", "source": "memory", "day": "2027-03-01"} for n in range(4)]
        self.host.embed, self.host.memory = one_at_a_time, lambda caller, question: list(live)
        search = lambda n: text.brain_search(self.host, "pat", f"kite memory question {n}")
        with ThreadPoolExecutor(10) as pool:
            found = list(pool.map(search, range(10)))
        for got in found:
            self.assertEqual((got["status"], sum(p["source"] == "memory" for p in got["passages"])), ("ok", 4))
        self.assertEqual(len(asked), 14)
        batches, held = [], threading.Event()

        def together(texts):  # the first call holds the model until the other nine wait
            batches.append(len(texts))
            held.wait(2)
            return [embed(t, True) for t in texts]

        self.host.embed_questions = together
        with ThreadPoolExecutor(10) as pool:
            first = pool.submit(text._meaning, self.host, "kite 0", True, time.monotonic() + 5)
            while not batches:
                time.sleep(0.001)
            rest = [pool.submit(text._meaning, self.host, f"kite {n}", True, time.monotonic() + 5) for n in range(1, 10)]
            while len(text._ASKING) < 9:
                time.sleep(0.001)
            held.set()
            self.assertEqual([f.result() for f in (first, *rest)], [embed(f"kite {n}", True) for n in range(10)])
        self.assertEqual(batches, [1, 8, 1])  # never more in one call than the model answers within its limit
        live[:] = [{"text": "Kite memory corrected", "source": "memory", "day": "2027-03-02"}]  # one corrected, the rest revoked
        self.assertEqual([p["text"] for p in search(11)["passages"] if p["source"] == "memory"], ["Kite memory corrected"])
        model = ["one"]
        self.host.embed_model = lambda: model[0]
        self.host.memories = lambda: [f"Old {n}" for n in range(9)]
        with mock.patch.object(text, "VECTORS", 3):
            text.warm(self.host)
        self.assertEqual(len(text._VECTORS), 3)
        self.host.memories = lambda: ["Old 1", "Old 2"]  # the third is revoked
        text.warm(self.host)
        text._VECTORS.clear()  # a restart: no model call for what is kept, and nothing of the revoked one
        del asked[:]
        text.warm(self.host)
        self.assertEqual((asked, set(text._VECTORS)), ([], {hashlib.sha256(t.encode()).digest() for t in ("Old 1", "Old 2")}))
        for restart in (True, False):  # another model: its own vectors, after a restart and while it runs
            model[0] += " more"
            if restart:
                text._VECTORS.clear()
                text._MADE_BY[0] = ""
            del asked[:]
            text.warm(self.host)
            self.assertEqual(asked, ["Old 1", "Old 2"])
        self.host.memories = mock.Mock(side_effect=OSError)
        with self.assertRaises(OSError):
            text.warm(self.host)
        with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:  # a list that failed deletes nothing
            self.assertEqual(db.execute("SELECT model, count(*) FROM meant GROUP BY model").fetchall(), [(model[0], 2)])

    def test_kept_vectors_never_pass_their_limit_and_a_pass_that_stops_deletes_nothing_listed(self):
        text._VECTORS.clear()
        text._MADE_BY[0] = ""
        embed, down = self.host.embed, []

        def model(value, query):
            if value in down:
                raise OSError
            return embed(value, query)

        def kept():
            with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
                return {k for k, in db.execute("SELECT key FROM meant")}

        keys = lambda *names: {hashlib.sha256(n.encode()).digest() for n in names}
        self.host.embed, self.host.embed_model = model, lambda: "one"
        with mock.patch.object(text, "VECTORS", 6):
            self.host.memories = lambda: [f"Old {n}" for n in range(6)]
            text.warm(self.host)
            down[:] = [f"New {n}" for n in range(4)]
            self.host.memories = lambda: ["Fresh", *down, "Old 4", "Old 5"]  # it stops before the two old ones
            with self.assertRaises(OSError):
                text.warm(self.host)
            self.assertEqual((kept(), set(text._VECTORS)), (keys("Fresh", "Old 4", "Old 5"),) * 2)
            down.clear()
            self.host.memories = lambda: [f"More {n}" for n in range(5)] + ["Fresh", "Old 4", "Old 5"]  # more than the limit
            text.warm(self.host)
            self.assertEqual((len(kept()), len(text._VECTORS)), (6, 6))
        with mock.patch.object(text, "VECTORS", 2):  # a file above the limit: neither memory nor the file stays so
            text._VECTORS.clear()
            self.host.memories = mock.Mock(side_effect=OSError)
            with self.assertRaises(OSError):
                text.warm(self.host)
            self.assertEqual(len(text._VECTORS), 2)
            self.host.memories = lambda: [f"More {n}" for n in range(5)]
            text.warm(self.host)
            self.assertEqual((len(kept()), len(text._VECTORS)), (2, 2))

    def test_ten_cold_searches_with_a_slow_model_have_their_memories_or_name_them(self):
        embed, scale = self.host.embed, 0.1  # one second is 0.1 here: a call takes 3 of them

        def slow(query):
            def call(texts):
                calls.append((query, len(texts)))
                time.sleep(3 * scale)
                return [embed(t, query) for t in texts]
            return call

        self.host.embed_questions, self.host.embed_memories = slow(True), slow(False)
        self.host.embed = lambda value, query: slow(query)([value])[0]
        same = [{"text": f"Kite memory {n}", "source": "memory", "day": ""} for n in range(5)]
        own = lambda caller, question: [{**m, "text": f"{m['text']} of {question} " + "wind " * 60} for m in same]
        for memories in (lambda caller, question: same, own):
            text._VECTORS.clear()
            calls, self.host.memory = [], memories
            limits = {"TURN": text.TURN * scale, "END": text.END * scale, "CALL": text.CALL * scale}
            with mock.patch.multiple(text, **limits), ThreadPoolExecutor(10) as pool:
                found = list(pool.map(lambda n: text.brain_search(self.host, "pat", f"kite {n}", limit=20), range(10)))
            for got in found:
                whole = sum(p["source"] == "memory" for p in got["passages"]) == 5
                self.assertEqual((got["status"], got["could_not_read"]), ("ok", []) if whole else ("partial", ["memory"]))
                self.assertTrue(whole or memories is own)  # texts of 50 memories do not fit one call: what is missing is named
            self.assertEqual(sum(n for query, n in calls if query), 10)

    def test_a_memory_store_that_hangs_ends_at_the_deadline_of_the_search_and_is_named(self):
        hang = threading.Event()
        self.addCleanup(hang.set)
        self.host.memory = lambda caller, question: hang.wait(5) and []
        began = time.monotonic()
        with mock.patch.object(text, "END", 0.3):
            got = text.brain_search(self.host, "pat", "kite")
        self.assertLess(time.monotonic() - began, 1)
        self.assertEqual((got["status"], got["could_not_read"]), ("partial", ["memory"]))

    def test_after_background_warm_the_memories_are_there_or_named(self):
        embed, model, calls = self.host.embed, ["one"], []
        words = [f"Kite memory {n}" for n in range(25)]
        self.host.memories, self.host.embed_model = lambda: words, lambda: model[0]
        self.host.memory = lambda caller, question: [{"text": t, "source": "memory", "day": ""} for t in words[:5]]
        self.host.embed_questions = lambda texts: [embed(t, True) for t in texts]

        def memories(texts):
            calls.append(len(texts))
            if model[0] == "hangs":  # the client gives up by itself
                time.sleep(0.4)
                raise OSError
            time.sleep(0.05)
            return [embed(t, False) for t in texts]

        def start():
            text._VECTORS.clear()
            text._MADE_BY[0], state = "", {}
            began = time.monotonic()
            with mock.patch.object(text, "index", return_value={"status": "ok"}), mock.patch.object(text, "_recent"), \
                    mock.patch.object(server.graph, "warm"):
                server.wire(self.host, state)
                took = time.monotonic() - began
                self.addCleanup(state["stop"].set)
                with mock.patch.multiple(text, CALL=0.5, END=1.5):
                    if model[0] != "hangs":
                        self.assertTrue(state["warm"].wait(2))
                    return took, server.run("brain_search", {"_client": "pat", "question": "kite"}, state)

        self.host.embed_memories = memories
        for made in ([10, 10, 5], []):  # the first start makes them, ten in a call; the next finds them in the file
            calls.clear()
            took, got = start()
            self.assertEqual((calls, got["could_not_read"], sum(p["source"] == "memory" for p in got["passages"])), (made, [], 5))
        model[0] = "hangs"
        took, got = start()
        self.assertLess(took, 1)
        self.assertEqual((got["status"], got["could_not_read"]), ("partial", ["memory"]))

    def test_a_search_during_the_first_warm_up_waits_for_its_memories_and_none_is_sent_twice(self):
        embed, words = self.host.embed, [f"Kite memory {n}" for n in range(25)]

        def until(true):
            end = time.monotonic() + 5
            while not true() and time.monotonic() < end:
                time.sleep(0.001)

        def memories(texts):
            sent.extend(texts)
            if words[0] in texts:  # the question comes during the first call, the memories it needs during the second
                until(lambda: any(a.key is None for a in list(text._ASKING)))
            elif words[10] in texts:
                second.set()
                until(lambda: answered.is_set() if short else len(text._ASKING) == 5)
            return [embed(t, False) for t in texts]

        def listed(caller, question):
            second.wait(5)
            return [{"text": t, "source": "memory", "day": ""} for t in words[10:15]]

        def search():
            got = text.brain_search(self.host, "pat", "kite")
            return got["could_not_read"], sum(p["source"] == "memory" for p in got["passages"])

        self.host.memories, self.host.memory, self.host.embed_memories = lambda: words, listed, memories
        for short in (False, True):  # True: the wait of the search runs out before the model answers
            text._VECTORS.clear()
            sent, second, answered = [], threading.Event(), threading.Event()
            with ThreadPoolExecutor(1) as pool, mock.patch.object(text, "END", 0.5 if short else text.END):
                warm = pool.submit(text.warm, self.host)
                until(lambda: sent)
                began = time.monotonic()
                got = search()
                took = time.monotonic() - began
                answered.set()
                warm.result(5)
            self.assertEqual(got, (["memory"], 0) if short else ([], 5))
            self.assertLess(took, 2)
            self.assertEqual(search(), ([], 5))
            self.assertEqual(sorted(sent), sorted(words))

    def test_a_model_that_hangs_costs_its_own_call_only_and_what_is_missing_is_named(self):
        text._VECTORS.clear()
        embed, hang = self.host.embed, threading.Event()
        self.addCleanup(hang.set)
        self.host.memory = lambda caller, question: [{"text": t, "source": "memory", "day": ""} for t in ("Kite one", "Kite stuck")]
        self.host.embed = lambda value, query: embed(value, query) if value != "Kite stuck" else hang.wait() and None
        with mock.patch.object(text, "CALL", 0.1):
            got = text.brain_search(self.host, "pat", "kite")
            self.assertEqual((got["status"], got["could_not_read"]), ("partial", ["memory"]))
            self.assertEqual([p["text"] for p in got["passages"] if p["source"] == "memory"], ["Kite one"])
            began = time.monotonic()  # the call given up still runs: no second one beside it, and the search ends on time
            with mock.patch.object(text, "TURN", 0.05):
                got = text.brain_search(self.host, "pat", "kite")
            self.assertLess(time.monotonic() - began, 1)
        self.assertEqual((got["status"], got["could_not_read"]), ("partial", ["embedding"]))
        hang.set()
        self.host.memory = lambda caller, question: []
        self.assertEqual(text.brain_search(self.host, "pat", "kite")["status"], "ok")

    def test_the_held_vectors_rank_as_the_plain_sum_and_follow_the_index(self):
        numbers = random.Random(3)
        rows = [(n, bytes(numbers.randrange(256) for _ in range(768))) for n in range(300)] + [(300, b"\x80" * 768)]
        query = [numbers.uniform(-1, 1) for _ in range(768)]
        score = text._ranker(query)
        plain = sorted(rows, key=lambda r: -score(r[1][: text.SHORT]))[:40]
        near = [r[0] for _, r in text._Pile(rows).nearest(query, lambda r: True)]
        self.assertEqual(near[:40], [r[0] for r in plain])
        ask = lambda who: str(text.brain_search(self.host, who, "tail is blue")["passages"])
        self.assertIn("The tail is blue", ask("bea"))
        self.assertNotIn("The tail is blue", ask("pat"))  # the same held rows, another caller
        whole = ask("bea")
        os.utime(f"{self.host.folder}/text.sqlite", (1, 1))  # an index written this very moment is not kept
        with mock.patch.multiple(text, PART=2, ROWS=3):  # more than may be held: read in parts, the same answer
            text._KEPT.clear()
            self.assertEqual(ask("bea"), whole)
            self.assertIsNone(text._KEPT["v8"][1])
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE passage (id INTEGER, vector BLOB)")
            db.executemany("INSERT INTO passage VALUES (?, ?)", rows[:8])
            for most, held in ((8, 8), (7, 0)):  # just at the limit, and one row over it: never more made than may be held
                with mock.patch.multiple(text, PART=5, ROWS=most), mock.patch.object(text, "_Pile", side_effect=text._Pile) as made:
                    piles = text._piles("limit", most, db, "SELECT id, vector FROM passage")
                    self.assertLessEqual(sum(len(c.args[0]) for c in made.call_args_list), most)
                    self.assertEqual(sum(len(p.rows) for p in text._KEPT["limit"][1] or []), held)
                    self.assertEqual(sum(len(p.rows) for p in piles), 8)
        text._KEPT.clear()
        with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
            db.execute("DELETE FROM passage WHERE ref LIKE 'drive:%'")
        self.assertNotIn("The tail is blue", ask("bea"))

    def test_read_checks_the_workspace_first_and_gives_parent_sub_tasks_and_relative_days(self):
        for ref in ("jira:KITE-1", f"notion:{BELOW}"):
            with self.assertRaises(Refused) as no:
                text.brain_read(self.host, "pat", ref)
            self.assertEqual(no.exception.reason, "UNKNOWN_REF")
        got = text.brain_read(self.host, "bea", "jira:KITE-1")
        self.assertEqual([c["ref"] for c in got["children"]], ["jira:KITE-0", "jira:KITE-3", "jira:KITE-2"])  # finished ones too
        day = text.brain_read(self.host, "pat", "calendar:today..today+2")
        self.assertEqual((self.host.calls[-1], "(today+1)" in day["text"], "Hidden" in day["text"]), (("2027-03-10", "2027-03-12"), True, False))
        page = text.brain_read(self.host, "pat", f"notion:{GUIDE}")
        self.assertEqual(page["children"], [{"ref": f"notion:{KID}", "title": "Kite knots"}, {"ref": f"notion:{MAP}", "title": "Kite map"}])

    def change(self, statement, *values):
        with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
            db.execute(statement, values)

    def test_a_split_page_is_read_as_its_sections_and_a_hidden_one_is_said_to_be_missing(self):
        new = "c" * 32  # a section the brain does not hold yet
        parts = [{"type": "child", "page_id": KID}, {"type": "child", "page_id": new}]
        block = {"id": "d" * 32, "type": "code", "code": {"rich_text": rich(json.dumps({"schema": "reconstruction/v1", "segments": parts}))}}
        self.host.blocks[GUIDE] = [para("Source navigation: see below."), block,
                                   {"id": KID, "type": "child_page", "child_page": {"title": "Kite knots"}},
                                   {"id": new, "type": "child_page", "child_page": {"title": "Kite secrets"}}]  # fmt: skip
        self.change("UPDATE listed SET what = 'saturn' WHERE ref = ?", f"notion:{GUIDE}")
        got = text.brain_read(self.host, "pat", "saturn")
        self.assertIn("Tie a bowline.", got["text"])
        self.assertIn("[Section 2 of 2 is missing: it cannot be read]", got["text"])
        for never in ("reconstruction", "Source navigation", "secrets", new):
            self.assertNotIn(never, json.dumps(got))
        self.host.blocks[KID] = [para("For TGP only.")]
        got = text.brain_read(self.host, "pat", "saturn")
        self.assertIn("For TGP only.", got["text"])  # a text that names TGP walls nothing

    def test_recent_gives_the_changes_of_the_callers_workspaces_newest_first(self):
        self.change("UPDATE doc SET edited = '2027-03-07' WHERE ref = ?", f"notion:{GUIDE}")
        self.change("UPDATE doc SET edited = '2027-03-08' WHERE ref = ?", f"notion:{ROW}")
        self.change("UPDATE passage SET text = 'Decision Date: 2027-03-08\nStatus: Replaced' WHERE ref = ?", f"notion:{ROW}")
        moved = {"created": "2027-03-09T08:00", "items": [{"field": "duedate", "from": "2027-03-20", "to": "2027-04-01"}]}
        fields = {"summary": "Fly the kite", "status": {"statusCategory": {"key": "done"}}, "statuscategorychangedate": "2027-03-06T08:00"}
        found = {"issues": [{"key": "KITE-1", "fields": fields, "changelog": {"histories": [moved]}}], "isLast": True}
        self.host.jira = lambda path, params: found if path.endswith("/search/jql") else {"fields": fields}
        said = text.brain_read(self.host, "bea", "recent")["text"]
        order = ["due date changed, 2027-03-20 to 2027-04-01", "decision, Replaced", "page changed", "ticket done: KITE-1"]
        self.assertEqual(sorted(order, key=said.index), order)
        mine = text.brain_read(self.host, "pat", "recent")
        self.assertEqual((mine["ws"], "KITE" in mine["text"], "page changed" in mine["text"]), ("Personal", False, True))
        self.host.blocks[GUIDE] = [para("Now for TGP.")]  # since the index pass
        self.assertIn("page changed", text.brain_read(self.host, "pat", "recent")["text"])  # naming TGP hides nothing

    def test_recent_reads_the_text_of_a_page_again_only_when_it_was_edited(self):
        self.change("UPDATE doc SET edited = '2027-03-07' WHERE ref = ?", f"notion:{GUIDE}")
        notion, edited, paths = self.host.notion, ["2027-03-07T08:00:00.000Z"], []

        def live(path, body=None):
            paths.append(path)
            got = notion(path, body)
            return {**got, "last_edited_time": edited[0]} if path == f"pages/{GUIDE}" else got

        self.host.notion = live
        at = lambda minute: mock.patch.object(text.time, "time", return_value=1804406400.0 + 60 * minute)  # minutes after 08:00

        def ask(minute):
            del paths[:]
            with at(minute):
                said = text.brain_read(self.host, "pat", "recent")["text"]
            return "page changed" in said, any(p.startswith("blocks/") for p in paths)

        self.assertEqual([ask(1), ask(1)], [(True, True)] * 2)  # it may still change within the minute Notion gives
        self.assertEqual([ask(5), ask(6)], [(True, True), (True, False)])
        self.host.blocks[GUIDE], edited[0] = [para("Now for TGP.")], "2027-03-07T08:07:00.000Z"
        self.assertEqual([ask(12), ask(13)], [(True, True), (True, False)])

    def test_recent_checks_live_entries_in_parallel_and_keeps_other_results(self):
        for ref, day in ((GUIDE, "2027-03-09"), (KID, "2027-03-07")):
            self.change("UPDATE doc SET edited = ? WHERE ref = ?", day, f"notion:{ref}")
        self.host.broken.add(GUIDE)
        original, lock, active, most = text._original, threading.Lock(), [0], [0]

        def slow(host, *args):
            with lock:
                active[0] += 1
                most[0] = max(most[0], active[0])
            try:
                time.sleep(0.02)
                return original(host, *args)
            finally:
                with lock:
                    active[0] -= 1

        timed = text.Timed(self.host)
        with mock.patch.object(text, "_original", side_effect=slow):
            got = text.brain_read(timed, "bea", "recent")
        self.assertGreaterEqual(most[0], 2)
        self.assertIn("Some changes could not be checked.", got["text"])
        self.assertNotIn("For TGP only", got["text"])
        self.assertEqual(got["text"], "Changes since 2027-03-03. Pages and decisions as of the last index pass; only what the brain holds is listed.\n"
                         "Some changes could not be checked.\n2027-03-07 [Personal] page changed: Kite guide (notion:" + KID + ")")
        self.assertGreater(timed.requests, 0)
        self.assertEqual(timed.parallel_stages, {"page", "blocks"})

    def test_a_passage_that_names_an_employer_of_a_checked_record_is_marked(self):
        self.change("UPDATE passage SET text = 'Employer or client: Kite Works Ltd\nStatus: Reviewed' WHERE ref = ?", f"notion:{ROW}")
        self.change("UPDATE passage SET text = 'At Kite Works two people launch a kite.' WHERE ref = ?", f"notion:{GUIDE}")
        search = lambda: {p["ref"]: p for p in text.brain_search(self.host, "pat", "kite works")["passages"]}
        for what in ("kite guide", "career goals", "portfolio review", "CV review"):  # none of them names a career document
            self.change(f"UPDATE listed SET what = '{what}' WHERE ref = ?", f"notion:{GUIDE}")
            self.assertNotIn("checked", search()[f"notion:{GUIDE}"])
        self.change("UPDATE listed SET what = 'kite resume' WHERE ref = ?", f"notion:{GUIDE}")
        found = search()
        self.assertEqual([r["ref"] for r in found[f"notion:{GUIDE}"]["checked"]["refs"]], [f"notion:{ROW}"])
        self.assertNotIn("checked", found[f"notion:{ROW}"])

    def test_each_company_of_a_compound_employer_is_marked_and_a_general_word_is_not(self):
        self.change("UPDATE passage SET text = 'Employer or client: Kite Works — Loft / Sail Yard, a b, Digital\nStatus: Reviewed' WHERE ref = ?", f"notion:{ROW}")
        self.change("UPDATE listed SET what = 'kite resume' WHERE ref = ?", f"notion:{GUIDE}")
        for body, marked in (("At Sail Yard two people launch a kite.", True), ("Two people launch a digital kite, plan a b.", False)):
            self.change(f"UPDATE passage SET text = '{body}' WHERE ref = ?", f"notion:{GUIDE}")
            found = {p["ref"]: p for p in text.brain_search(self.host, "pat", "launch a kite")["passages"]}
            self.assertEqual("checked" in found[f"notion:{GUIDE}"], marked)

    def test_history_is_newest_first_and_never_shows_a_revoked_version(self):
        self.host.history = [
            {"status": "in force", "day": "2027-03-05", "source": "fixture", "text": "The current kite plan."},
            {"status": "replaced", "day": "2027-03-04", "source": "fixture", "text": "The older kite plan."},
            {"status": "revoked", "day": "2027-03-03", "source": "fixture", "text": "Synthetic revoked text."},
        ]
        got = text.brain_read(self.host, "pat", "history:kite plan")
        self.assertLess(got["text"].index("in force"), got["text"].index("replaced"))
        self.assertIn("2027-03-05 (fixture): The current kite plan.", got["text"])
        self.assertIn("2027-03-04 (fixture): The older kite plan.", got["text"])
        self.assertIn("A prior version is missing.", got["text"])
        self.assertNotIn("Synthetic revoked text.", got["text"])

    def test_normal_memory_ref_does_not_read_history(self):
        self.host.memory = lambda caller, what: [{"day": "2027-03-05", "source": "fixture", "text": "Only current."}]
        self.host.memory_history = lambda caller, what: (_ for _ in ()).throw(AssertionError("history called"))
        got = text.brain_read(self.host, "pat", "memory:kite plan")
        self.assertEqual(got["text"], "2027-03-05 (fixture): Only current.")

    def test_hidden_and_unknown_look_the_same_and_a_v7_page_opens_only_with_page_and_passage_rows(self):
        free = "a" * 32
        with sqlite3.connect(self.host.sections()) as db:
            db.execute("DELETE FROM page WHERE id = ?", (free,))
        self.assertNotIn("needs wind", str(text.brain_search(self.host, "pat", "a kite needs wind")))
        for ref in (f"notion:{free}", f"notion:{'f' * 32}", ):  # node only; unknown
            with self.assertRaises(Refused) as no:
                text.brain_read(self.host, "bea", ref)
            self.assertEqual(no.exception.reason, "UNKNOWN_REF")
        with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
            self.assertNotEqual(db.execute("SELECT ws FROM doc WHERE ref = 'jira:KITE-4'").fetchone(), ("TGP",))  # its comment names TGP
        with sqlite3.connect(self.host.sections()) as db:
            db.execute("INSERT INTO page VALUES (?, '2027-02-01', 1)", (free,))
        self.assertEqual(text.brain_read(self.host, "pat", f"notion:{free}")["ws"], "Personal")

    def test_a_meta_row_is_left_out_of_the_tree_and_read_gives_title_and_date_only(self):
        self.assertNotIn(f"notion:{MAP}", self.held())
        self.assertFalse([c for c in self.host.calls if f"blocks/{MAP}" in str(c)])
        got = text.brain_read(self.host, "pat", f"notion:{MAP}")
        self.assertEqual((got["text"], got["title"], got["edited"]), ("", "Kite guide", "2027-03-01"))

    def test_no_tool_opens_the_file_of_a_people_row(self):
        self.host.list([*self.host.cells, ["drive:people1", "kite people", "Personal", "people"]])
        with mock.patch("brain.sources.SOURCES_MARK", MARK), mock.patch.object(load, "workspaces", rule, create=True):
            text.index(self.host)
        self.assertNotIn("drive:people1", self.held())
        with self.assertRaisesRegex(Refused, "UNKNOWN_REF"):
            text.brain_read(self.host, "pat", "drive:people1")

    def test_a_page_below_a_newly_out_page_is_deleted_also_when_its_source_fails(self):
        self.host.list([*self.host.cells, [f"notion:{KID}", "knots", "Personal", "out"]])
        self.host.broken = {GUIDE}
        with mock.patch("brain.sources.SOURCES_MARK", MARK), mock.patch.object(load, "workspaces", rule, create=True):
            got = text.index(self.host)
        self.assertEqual((got["could_not_read"], f"notion:{KID}" in self.held(), f"notion:{GUIDE}" in self.held()), ([(1, "notion", "Personal")], False, True))
        self.assertEqual(got["failure"], "notion")

    def test_v8_decides_before_v7_mark_and_an_out_above_still_wins(self):
        parents, held = {"c": "d", "d": ""}, mock.Mock(listed={"notion:c": ("Bytalos", "text")}, docs={}, shut=set())
        self.assertEqual(text._owner(parents, {"c"}, "c", held), ("v8", "Bytalos", "text"))
        held.listed["notiondb:d"] = ("Personal", "out")  # the table form of a listed id counts too
        self.assertEqual(text._owner(parents, set(), "c", held)[0], "out")

    def v7_page(self, ident, parent, said=None):
        """A page (or, without text, a block) as V7's section file holds it."""
        with sqlite3.connect(self.host.sections()) as db:
            db.execute("INSERT OR REPLACE INTO node VALUES (?, 'page', ?, 0, '')", (ident, parent))
            if said:
                db.execute("INSERT INTO page VALUES (?, '2027-02-01', 1)", (ident,))
                n = db.execute("SELECT max(id) + 1 FROM passage").fetchone()[0]
                db.execute("INSERT INTO passage VALUES (?, ?, ?)", (n, ident, text._small(self.host.embed(said, False))))
                db.execute("INSERT INTO words (rowid, title, heading, text) VALUES (?, 'Sheet', 'Wind', ?)", (n, said))

    def reindex(self):
        with mock.patch("brain.sources.SOURCES_MARK", MARK), mock.patch.object(load, "workspaces", rule, create=True):
            return text.index(self.host)

    def test_no_page_below_an_out_page_is_found_or_read_also_two_levels_down_and_when_v7_holds_it(self):
        one, block, two, three = "c" * 32, "d" * 32, "e" * 32, "f" * 32
        self.v7_page(one, "page_id:" + OLD, "Made-up answer one: a kite needs rope.")
        self.v7_page(block, "page_id:" + one)  # a column or toggle between the two pages
        self.v7_page(two, "block_id:" + block, "Made-up answer two: a kite needs rope.")
        for listed in ((), (two,)):  # the second time the lower page has a row of its own as well
            self.host.list([*self.host.cells, *([f"notion:{i}", "sheet", "Personal", "text"] for i in listed)])
            self.host.blocks[two] = [para("Made-up answer two: a kite needs rope."), {"id": three, "type": "child_page", "child_page": {"title": "Deeper"}}]
            self.host.blocks[three] = [para("Made-up answer three: a kite needs rope.")]
            self.host.calls.clear()
            self.reindex()
            self.assertNotIn("answer", str(text.brain_search(self.host, "pat", "a kite needs rope")))
            self.assertFalse([c for c in self.host.calls if f"blocks/{two}" in str(c) or three in str(c)])
            for ref in (one, two, three):
                with self.assertRaisesRegex(Refused, "UNKNOWN_REF"):
                    text.brain_read(self.host, "pat", f"notion:{ref}")

    def test_a_listed_page_below_an_out_page_that_v7_does_not_know_is_asked_of_notion(self):
        one, block, two, kid = "c" * 32, "d" * 32, "e" * 32, "f" * 32
        self.host.list([*self.host.cells, [f"notion:{two}", "sheet", "Personal", "text"]])
        self.host.parents = {two: {"type": "block_id", "block_id": block}, block: {"type": "page_id", "page_id": one},
                             one: {"type": "page_id", "page_id": OLD}}  # fmt: skip
        self.host.blocks[two] = [para("Made-up answer: a kite needs rope."), {"id": kid, "type": "child_page", "child_page": {"title": "Deeper"}}]
        self.v7_page(kid, "page_id:" + two, "Made-up answer below: a kite needs rope.")

        def shut_out():
            self.assertNotIn("answer", str(text.brain_search(self.host, "pat", "a kite needs rope")))
            for ref in (two, kid):
                with self.assertRaisesRegex(Refused, "UNKNOWN_REF"):
                    text.brain_read(self.host, "pat", f"notion:{ref}")

        self.host.calls.clear()
        self.assertEqual(self.reindex()["status"], "ok")
        self.assertFalse([c for c in self.host.calls if f"blocks/{two}/children" in str(c)])
        self.assertEqual(self.host.calls.count(f"pages/{two}"), 1)
        self.host.calls.clear()
        shut_out()
        self.assertFalse(self.host.calls)  # brain_read uses what the refresh stored
        self.host.parents[one] = {"type": "workspace"}  # moved out from below the out page
        del self.host.parents[block]  # a step of the chain cannot be read: what is known to be out stays out
        self.assertEqual(self.reindex()["status"], "partial")
        shut_out()
        self.host.parents[block] = {"type": "page_id", "page_id": one}
        self.host.parents[one] = {"type": "workspace"}
        self.reindex()
        self.assertEqual(text.brain_read(self.host, "pat", f"notion:{two}")["status"], "ok")
        del self.host.parents[block]  # unreadable now: the last known result holds
        self.assertEqual(self.reindex()["status"], "partial")
        self.assertEqual(text.brain_read(self.host, "pat", f"notion:{two}")["status"], "ok")
        self.assertIn(f"notion:{two}", self.held())
        self.host.list([*self.host.cells, [f"notion:{two}", "sheet", "Personal", "text"], [f"notion:{one}", "box", "Personal", "out"]])
        self.host.parents[block] = {"type": "page_id", "page_id": one}
        self.reindex()
        shut_out()

    def test_one_page_below_the_top_that_cannot_be_checked_still_opens_and_out_stays_out(self):
        rules, below = "c" * 32, BELOW
        self.host.list([*self.host.cells, [f"notion:{rules}", "saturn", "Personal", "text"]])
        self.host.parents[rules] = {"type": "block_id", "block_id": "d" * 32}  # that block cannot be read
        self.host.blocks[rules] = [para("Weigh the wind first.")]
        self.v7_page(rules, "", "Weigh the wind first.")

        def opens():
            self.assertEqual(text.brain_read(self.host, "pat", "saturn")["status"], "ok")
            self.assertIn("Weigh the wind", str(text.brain_search(self.host, "pat", "weigh the wind first")))
            self.assertNotIn("Test answer", str(text.brain_search(self.host, "pat", "a kite needs rain")))
            for ref in (OLD, below):
                with self.assertRaisesRegex(Refused, "UNKNOWN_REF"):
                    text.brain_read(self.host, "pat", f"notion:{ref}")

        self.assertEqual(self.reindex()["status"], "partial")  # never checked: what V7 and V8 hold decides
        opens()
        self.host.broken = {"search"}  # the source list cannot be read at all
        with self.assertRaisesRegex(Refused, "SOURCE_UNAVAILABLE"):
            self.reindex()
        opens()

    def test_a_damaged_stored_chain_keeps_its_page_and_what_is_below_hidden_until_a_fresh_read(self):
        rules, under, box, free = "c" * 32, "e" * 32, "d" * 32, "f" * 32
        self.host.list([*self.host.cells, [f"notion:{rules}", "sheet", "Personal", "text"], [f"notion:{box}", "box", "Personal", "out"]])
        self.v7_page(rules, "", "Weigh the wind first.")
        self.v7_page(under, f"page:{rules}", "Mind the gust.")
        self.v7_page(free, "", "Fold the sail.")

        def read(ref):
            return text.brain_read(self.host, "pat", f"notion:{ref}")["status"]

        self.host.parents[rules] = {"type": "page_id", "page_id": box}
        self.reindex()
        self.host.parents[rules] = {"type": "block_id", "block_id": "12" * 16}  # no fresh chain: that block cannot be read
        for stored in ("[", "5", "[[]]", None):
            with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
                db.execute("UPDATE above SET chain = ? WHERE ref = ?", (stored, f"notion:{rules}"))
            for ref in (rules, under):
                with self.assertRaisesRegex(Refused, "UNKNOWN_REF"):
                    read(ref)
            self.assertEqual(read(free), "ok")
        self.assertEqual(self.reindex()["status"], "partial")
        with self.assertRaisesRegex(Refused, "UNKNOWN_REF"):
            read(rules)
        self.host.parents[rules] = {"type": "workspace"}
        self.reindex()
        self.assertEqual((read(rules), read(under)), ("ok", "ok"))

    def test_the_source_list_page_is_never_a_search_result_and_is_still_read_as_the_list(self):
        self.v7_page(LIST, "", "Made-up list: a kite needs a test page.")
        self.host.blocks[GUIDE] = [*self.host.blocks[GUIDE], {"id": LIST, "type": "child_page", "child_page": {"title": SOURCES_TITLE}}]
        self.host.blocks[LIST] = [*self.host.blocks[LIST], para("Made-up rule: a kite needs a test page.")]
        with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
            db.execute("DELETE FROM doc")  # read everything again
        self.assertEqual(self.reindex()["status"], "ok")
        with mock.patch("brain.sources.SOURCES_MARK", MARK):
            got = text.brain_search(self.host, "pat", "a kite needs a test page", limit=20)["passages"]
        self.assertNotIn(f"notion:{LIST}", [p["ref"] for p in got])
        self.assertNotIn("Made-up list", str(got))

    def test_his_nearest_listed_document_keeps_its_place_when_other_pages_score_higher(self):
        with sqlite3.connect(self.host.sections()) as db:
            for n in range(100, 130):
                line = f"how to fly a kite note {n}"
                db.execute("INSERT INTO node VALUES (?, 'page', '', 0, '')", (f"{n:032d}",))
                db.execute("INSERT INTO page VALUES (?, '2027-02-01', 1)", (f"{n:032d}",))
                db.execute("INSERT INTO passage VALUES (?, ?, ?)", (n, f"{n:032d}", text._small(self.host.embed(line, False))))
                db.execute("INSERT INTO words (rowid, title, heading, text) VALUES (?, 'Posting', ?, ?)", (n, str(n), line))
        got = text.brain_search(self.host, "pat", "how to fly a kite", limit=6)["passages"]
        self.assertEqual(len(got), 6)
        self.assertGreaterEqual(sum(f"notion:{GUIDE}" == p["ref"] or f"notion:{KID}" == p["ref"] or p["title"] == "Kite day" for p in got), 1)

    def _zebra(self, page, head, lines, first):
        with sqlite3.connect(self.host.sections()) as db:
            db.execute("INSERT INTO node VALUES (?, 'page', '', 0, '')", (page,))
            db.execute("INSERT INTO page VALUES (?, '2027-02-01', 1)", (page,))
            for n, line in enumerate(lines, first):
                db.execute("INSERT INTO passage VALUES (?, ?, ?)", (n, page, text._small(self.host.embed("unrelated filler " + str(n), False))))
                db.execute("INSERT INTO words (rowid, title, heading, text) VALUES (?, 'Zoo', ?, ?)", (n, head, line))

    def test_a_section_the_words_rank_first_and_the_meaning_low_comes_up_and_shows_the_passage_with_the_words_too(self):
        self._zebra("d" * 32, "Stripes", ["Notes on stripes.", "The quartz zebra has rare stripes."], 200)
        ask = "quartz zebra stripes"
        decoy = lambda n, shown, page=None: text._passage(f"notion:{n:032d}", "notion", "Personal", "Other", str(n), (shown, False), "", 0.9 - n / 100) | {"_id": (page or f"{n:032d}", str(n))}
        meaning = [decoy(n, "Decoy.") for n in range(1, 9)] + [decoy(9, "Notes on stripes.") | {"ref": f"notion:{'d' * 32}", "_id": ("d" * 32, "Stripes")}]
        with mock.patch.object(text, "_v7", lambda *a: [dict(p) for p in meaning]):
            got = text.brain_search(self.host, "pat", ask, limit=3)["passages"]
        refs = {p["ref"] for p in got}
        self.assertEqual(len(got), 3)
        self.assertIn(f"notion:{1:032d}", refs)  # the best meaning answer keeps its seat
        self.assertIn(f"notion:{'d' * 32}", refs)  # the words add their ninth meaning section
        word_passage = next(p for p in got if p["ref"] == f"notion:{'d' * 32}")
        self.assertIn("Notes on stripes.", word_passage["text"])
        self.assertIn("quartz zebra", word_passage["text"])
        self.assertTrue(all("_id" not in p for p in got))
        found = text._v7_words(self.host, ask, {"Personal"}, 5, time.monotonic() + 5)
        self.assertEqual([(p["heading"], p["score"]) for p in found], [("Stripes", 1.0)])  # 3 of 3 words, not 1 of 3 of the first passage

    def test_v7_word_candidate_cap_applies_after_workspace_ownership_filter(self):
        owned = ("1" * 32, "2" * 32)
        eligible = "3" * 32
        for page in owned:
            self.v7_page(page, "", "quartz zebra stripe quartz zebra stripe")
        self.v7_page(eligible, "", "quartz")
        held = mock.Mock(listed={f"notion:{page}": ("Personal", "text") for page in owned}, docs={}, shut=set())
        with mock.patch.object(text, "_held", return_value=held), mock.patch.object(text, "ROWS", 2):
            got = text._v7_words(self.host, "quartz zebra stripe", {"Personal"}, 1, time.monotonic() + 5)
        self.assertEqual([p["ref"] for p in got], [f"notion:{eligible}"])

    def test_words_that_fail_leave_the_meaning_ranking_and_name_the_lane_and_both_failing_raises(self):
        with mock.patch.object(text, "_v7_words", side_effect=OSError("down")):
            got = text.brain_search(self.host, "pat", "a kite needs wind")
        self.assertIn("A kite needs wind.", str(got))
        self.assertIn("notion sections", got["could_not_read"])

    def test_fuse_joins_two_rankings_by_section_shows_both_passages_weighs_meaning_over_words_and_keeps_the_scale_of_meaning(self):
        def p(key, score, shown):
            return text._passage(key, "notion", "Personal", "T", "H", (shown, False), "", score) | {"_id": (key, "H")}

        meaning = lambda: [p("a", 0.9, "a-meaning"), p("b", 0.8, "b"), p("c", 0.7, "c-meaning"), p("e", 0.6, "e")]
        words = lambda: [p("d", 1.0, "d"), p("c", 1.0, "c-words"), p("a", 0.5, "a-meaning")]
        got = text._fuse(meaning(), words(), 3)
        self.assertEqual([x["ref"] for x in got], ["a", "b", "c"])
        self.assertEqual([x["score"] for x in got], [0.9, 0.8, 0.7])
        self.assertEqual([x["text"] for x in got], ["a-meaning", "b", "c-meaning\n…\nc-words"])
        self.assertEqual([x["ref"] for x in text._turns([], got, 3)], ["a", "b", "c"])
        self.assertEqual([x["ref"] for x in text._fuse(meaning(), words(), 5)], ["a", "b", "c", "e", "d"])
        self.assertEqual(text._fuse(meaning(), words(), 5)[2]["text"], "c-meaning\n…\nc-words")
        four = text._fuse(meaning(), words(), 4)
        self.assertEqual([x["ref"] for x in text._turns([], four, 4)], ["a", "b", "c", "d"])
        self.assertEqual(next(x["score"] for x in four if x["ref"] == "d"), 0.6)
        many = [p(str(n), 1.0 - n / 100, f"meaning-{n}") for n in range(24)]
        result = text._fuse(many, [p("23", 1.0, "word-23"), p("0", 0.5, "meaning-0")], 24)
        self.assertEqual([x["ref"] for x in text._turns([], result, 8)[:8]], [str(n) for n in range(8)])
        self.assertIn("word-23", next(x["text"] for x in result if x["ref"] == "23"))
        only = text._fuse([], words(), 2)
        self.assertEqual([(x["ref"], x["score"]) for x in only], [("d", 1.0), ("c", 1.0)])

    def test_search_shows_a_v7_page_that_names_tgp(self):
        page = "c" * 32
        with sqlite3.connect(self.host.sections()) as db:
            db.execute("INSERT INTO node VALUES (?, 'page', '', 0, '')", (page,))
            db.execute("INSERT INTO page VALUES (?, '2027-02-01', 1)", (page,))
            for n, (head, line) in enumerate((("Wind", "A kite needs a long tail."), ("Owner", "Filed for TGP.")), 100):
                db.execute("INSERT INTO passage VALUES (?, ?, ?)", (n, page, text._small(self.host.embed(line, False))))
                db.execute("INSERT INTO words (rowid, title, heading, text) VALUES (?, 'Tails', ?, ?)", (n, head, line))
        got = text.brain_search(self.host, "pat", "a kite needs a long tail")["passages"]
        self.assertEqual({p["ws"] for p in got if p["title"] == "Tails"}, {"Personal"})

    def test_v7_out_mark_is_read_live(self):
        ask = "a kite needs wind"
        self.assertIn("A kite needs wind.", str(text.brain_search(self.host, "pat", ask)))
        with sqlite3.connect(self.host.sections()) as db:
            db.execute("UPDATE node SET out = 1 WHERE id = ?", ("a" * 32,))
        self.assertNotIn("A kite needs wind.", str(text.brain_search(self.host, "pat", ask)))

    def test_a_live_text_or_title_that_names_tgp_walls_nothing_and_a_changed_row_gives_its_new_workspace(self):
        self.host.blocks[KID] = [para("TGP pays late.")]
        self.host.blocks[GUIDE].append({"id": "c" * 32, "type": "child_page", "child_page": {"title": "TGP contract"}})
        self.assertIn("TGP pays late.", text.brain_read(self.host, "pat", f"notion:{KID}")["text"])
        self.host.list([[*r[:2], "Bytalos", r[3]] if r[0] == f"notion:{GUIDE}" else r for r in self.host.cells])
        with mock.patch("brain.sources.SOURCES_MARK", MARK), mock.patch.object(load, "workspaces", rule, create=True):
            text.index(self.host)
        self.assertEqual(text._where(self.host, f"notion:{GUIDE}")[0], "Bytalos")

    def test_a_v7_page_that_names_tgp_is_not_walled_off(self):
        with sqlite3.connect(self.host.sections()) as db:
            db.execute("INSERT INTO passage VALUES (9, ?, ?)", ("a" * 32, text._small(self.host.embed("TGP flies", False))))
            db.execute("INSERT INTO words (rowid, title, heading, text) VALUES (9, 'Field notes', 'Late', 'TGP flies')")
        self.assertIn("needs wind", str(text.brain_search(self.host, "pat", "a kite needs wind")))

    def test_a_number_that_is_no_account_stays_and_a_secret_is_hidden_with_all_of_its_text(self):
        self.assertEqual(text._adf({"type": "date", "attrs": {"timestamp": "1804896000000"}}), "2027-03-13")
        dash, name = "-" * 5, "PRIVATE" + " KEY"
        said = text._hide(f"see https://a.example/jobs/3791234567 or 1234567890\n{dash}BEGIN {name}{dash}\nabc\n{dash}END {name}{dash}\nend")
        self.assertEqual(said, "see https://a.example/jobs/3791234567 or [hidden]\n[hidden]\nend")
        self.assertEqual(text._clean("Kite", "Pass" + "word:", "blue-kite-7"), ("Pass" + "word:", "[hidden]"))
        self.assertEqual(text._clean("Kite", "Wind", "from behind"), ("Wind", "from behind"))

    def test_long_sections_go_in_pieces_shown_around_the_hit_and_ids_and_jira_text_keep_their_shape(self):
        long = "\n".join(f"line {n} " + "x" * 90 for n in range(80))
        pieces = text._pieces(long)
        self.assertTrue(len(pieces) > 3 and max(map(len, pieces)) <= text.PIECE and "\n".join(pieces) == long)
        shown, more = text._window(pieces, 2)
        self.assertTrue(pieces[2] in shown and len(shown) <= text.SHOWN and more)
        self.assertEqual((text._norm("drive:ab-cd"), text._norm("notion:ab-cd")), ("drive:ab-cd", "notion:abcd"))
        adf = {"type": "paragraph", "content": [{"type": "text", "text": "Ask "}, {"type": "mention", "attrs": {"text": "@Sam"}},
                                                {"type": "hardBreak"}, {"type": "text", "text": "today"}]}  # fmt: skip
        self.assertEqual(text._adf(adf), "Ask @Sam\ntoday")

    def test_a_near_memory_and_each_document_have_their_place(self):
        passage = lambda ref, score, source="notion": {"ref": ref, "source": source, "score": score}
        mem = lambda score: passage("memory:q", score, "memory")
        own = [passage("a", 0.9), passage("a", 0.89), passage("a", 0.88), passage("b", 0.6)]
        rest = [passage("c", 0.87), passage("d", 0.86), mem(0.7), mem(0.5)]
        shown = lambda rows, n: [(p["ref"], p["score"]) for p in rows[:n]]
        got = text._turns(own, rest, 3)  # one place for "a"; the memory is as near as "b" would be, not as "a" and "c"
        self.assertEqual(shown(got, 3), [("a", 0.9), ("c", 0.87), ("d", 0.86)])
        low = [passage("a", 0.5), passage("b", 0.4), passage("e", 0.3)]  # listed documents in turn would push it out
        got = text._turns(low, rest, 3)
        self.assertEqual(shown(got, 3), [("c", 0.87), ("a", 0.5), ("memory:q", 0.7)])
        self.assertEqual(len(got), 7)
        far = text._turns(own, [passage("c", 0.87), passage("d", 0.86), mem(0.1)], 3)
        self.assertNotIn("memory:q", [p["ref"] for p in far[:3]])
        self.assertEqual([p["ref"] for p in text._turns(own, [], 8)], ["a", "b", "a", "a"])  # room left: further sections

    def test_a_listed_document_far_from_the_question_takes_no_place_from_a_page_that_answers(self):
        row = lambda ref, score, source="notion", **more: {"ref": ref, "source": source, "score": score, **more}
        rest = [row(f"page{n}", 0.75 - n / 100) for n in range(4)]
        refs = lambda own, n: [p["ref"] for p in text._turns(own, rest, n)[:n]]
        self.assertEqual(refs([row("near", 0.71), row("far", 0.6), row("further", 0.59)], 5), ["page0", "near", "page1", "page2", "page3"])
        self.assertIn("equal", refs([row("near", 0.74), row("equal", 0.7)], 4))  # about as near as the last one: it keeps its turn
        self.assertEqual(refs([row("one", 0.5), row("two", 0.49)], 4)[:2], ["page0", "one"])  # the nearest is always there
        self.assertEqual(refs([row("one", 0.5), row("two", 0.49)], 7)[1:4:2], ["one", "two"])  # room left: in turn
        rest.append(row("memory:q", 0.7, "memory"))  # a memory about as near as the last one is there too
        self.assertEqual(refs([row("near", 0.74), row("far", 0.5)], 4)[-1], "memory:q")
        gone = row("near", 0.5, basis="superseded")
        self.assertIn(gone, text._turns([row("near", 0.71), gone], rest, 4))  # a replaced version is still told

    def test_a_listed_section_near_in_meaning_is_not_cut_as_far_for_the_place_the_words_gave_it(self):
        row = lambda ref, score: {"_id": ref, "ref": ref, "source": "notion", "score": score, "text": ref, "more": False}
        meaning = [row("answer", 0.95), row("second", 0.89), row("kite", 0.6), row("reel", 0.59)]
        own = text._fuse([dict(p) for p in meaning], [dict(p) for p in meaning[2:]], 24)  # the words give the two far ones
        got = text._turns(own, [row(f"page{n}", 0.88 - n / 1000) for n in range(10)], 8)
        self.assertTrue({"answer", "second"} <= {p["ref"] for p in got[:8]}, [p["ref"] for p in got[:8]])
        self.assertFalse([p for p in got if "_meant" in p])

    def test_old_values_take_no_place_and_a_record_keeps_its_own(self):
        row = lambda ref, score, source="jira", **more: {"ref": ref, "source": source, "score": score, **more}
        own = [row("a", 0.9, basis="superseded"), row("a", 0.8), row("b", 0.4)]
        rest = [row("a", 0.8, owner_current=True), row("c", 0.7), row("memory:q", 0.75, "memory")]
        got = text._turns(own, rest, 3)
        self.assertEqual([(p["ref"], p.get("owner_current", False)) for p in got[:3]], [("a", True), ("a", False), ("memory:q", False)])
        self.assertEqual(got[-1]["basis"], "superseded")
        # the record moves before what is older first; the near memory then still takes its place among the first three
        old = {"older_than": {"ref": "r", "date": "2027-01-01"}}
        own = [row("d1", 0.9, **old), row("x", 0.6), row("y", 0.55)]
        rest = [row("r", 0.5, owner_current=True), row("memory:q", 0.52, "memory")]
        self.assertEqual([p["ref"] for p in text._turns(own, rest, 3, {"r"})][:3], ["r", "d1", "memory:q"])

    def test_a_record_the_question_did_not_ask_for_takes_no_place_from_a_page(self):

        records = {f"Personal/Task:SYN-{i}": {"id": f"Personal/Task:SYN-{i}", "ws": "Personal", "kind": "Task", "key": f"SYN-{i}",
                                              "name": f"Varnish oar {i}", "source": "jira:synthetic", "source_version": "2027-12-30",
                                              "status": "To Do"} for i in range(1, 4)}
        page = lambda n, words, score: text._passage(f"notion:{n:032x}", "notion", "Personal", "Page", "", (words, False),
                                                     "2027-12-21", score)
        loose, close = page(1, "Loose ends: SYN-1 SYN-2 SYN-3", 0.9), page(2, "How the kite is folded", 0.8)
        with mock.patch.object(text.graph, "_graph", return_value=_held(records)):
            current, _, _ = text._truth(self.host, "pat", [loose, close], {"Personal"}, time.monotonic() + 1)
        got = lambda question: [p["ref"] for p in text._turns([loose, close], current, 8,
                                                              {p["ref"] for p in current if text._asked(question, p)})]
        pages = [loose["ref"], close["ref"]]
        self.assertEqual(got("how is the kite folded")[:2], pages)
        self.assertEqual(got("is SYN-2 open")[:3], ["jira:SYN-2", *pages])  # asked for by its key
        self.assertEqual(got("when do we varnish oar 3")[:2], ["jira:SYN-3", pages[0]])  # by its whole name, and no other
        # a page whose line the record corrects: the record stands right before it
        stale = page(3, "SYN-3 status: Done", 0.85)
        with mock.patch.object(text.graph, "_graph", return_value=_held(records)):
            current, _, _ = text._truth(self.host, "pat", [close, stale], {"Personal"}, time.monotonic() + 1)
        # the corrected page did not earn a place, so neither does the record; when it does, the record stands first
        self.assertEqual([p["ref"] for p in text._turns([close], current, 8)], [close["ref"], "jira:SYN-3"])
        self.assertEqual([p["ref"] for p in text._turns([close, stale], current, 8)][0], "jira:SYN-3")

    def test_a_ticket_the_question_means_by_its_everyday_name_is_shown_and_one_with_common_words_is_not(self):
        names = ("Oar Varnish Shed — plan and test the approved 9 steps", "Draft Harbour Charter (approved by all)", "Get Nell sailing letter", "LinkedIn Plan - 4/18",
                 "Move the boats to Harbour Town", "Declare harbour move window at the review", "Q1 Rowing goal: a plan for LinkedIn, five tests a week", "Shed",
                 *(f"LinkedIn plan {n}: harbour move test for Q1" for n in range(9)), *(f"Filler{n} chore{n}" for n in range(90)))
        held = _held({n: {"ws": "Personal", "kind": "Task", "key": f"SYN-{n}", "name": name, "source": "jira:synthetic", "source_version": "2027-12-30",
                          "status": "To Do"} for n, name in enumerate(names)})
        meant = lambda question: {r["ticket"] for r in held.records.values() if r["id"] in text._meant(question, list(held.records.values()))}
        for question, tickets in (
                ("How is the oar varnish shed?", {"SYN-0"}), ("What is the status of Oar Varnish?", {"SYN-0"}), ("Is the harbour charter done?", {"SYN-1"}),
                ("When is Nell's letter due?", {"SYN-2"}), ("When is my Q1 rowing goal due?", {"SYN-6"}), ("is syn-4 open", {"SYN-4"}),
                ("Tell me about oar varnish", set()), ("What is the status of the test plan?", set()), ("Which tasks are due in Q1?", set()),
                ("What is the status of my LinkedIn?", set()), ("How do I plan for LinkedIn?", set()), ("When do I move to the harbour?", set())):
            with self.subTest(question):
                self.assertEqual(meant(question), tickets)
        page = text._passage(f"notion:{1:032x}", "notion", "Personal", "Page", "", ("How the kite is folded", False), "2027-12-21", 0.9)
        pages = [{**page, "ref": f"notion:{n:032x}", "score": 0.9 - n / 100} for n in range(9)]
        with mock.patch.object(text.graph, "_graph", return_value=held), mock.patch.object(text, "_v8", side_effect=lambda *a: [] if a[-1] else [dict(p) for p in pages]):
            shown = text.brain_search(self.host, "pat", "What is the status of Oar Varnish?")["passages"]
            other = text.brain_search(self.host, "pat", "How is the kite folded?")["passages"]
        self.assertEqual((shown[0]["ref"], shown[0]["basis"], shown[0]["heading"]), ("jira:SYN-0", "inferred", "Current owner record"))  # no passage led to it, and the name is not whole
        self.assertNotIn("asked", shown[0])
        self.assertFalse([p for p in [*shown[1:], *other] if p.get("owner_current")])

    def test_of_two_pages_that_answer_about_equally_well_the_later_goes_first(self):
        row = lambda ref, score, edited, ws="Personal": {"ref": ref, "source": "notion", "ws": ws, "score": score, "edited": edited}
        order = lambda *rows: [p["ref"] for p in text._turns(list(rows), [], 8)]
        september, december = row("sep", 0.80, "2027-09-01"), row("dec", 0.78, "2027-12-01")
        self.assertEqual(order(september, december), ["dec", "sep"])
        self.assertEqual(order(september, row("dec", 0.76, "2027-12-01")), ["sep", "dec"])  # clearly the better match stays
        self.assertEqual(order(september, row("dec", 0.79, "2027-12-01", "TGP")), ["sep", "dec"])  # another workspace
        self.assertEqual(order(september, row("dec", 0.79, "")), ["sep", "dec"])  # no date, no move

    def test_a_memory_read_gives_the_nearest_of_all_memories_and_not_the_stores_first(self):
        texts = [f"Plain filler {n}" for n in range(30)] + ["zinc marmot lantern"]
        self.host.memory = lambda caller, question: [{"text": t, "source": "memory", "day": "2027-03-01"} for t in texts]
        got = text.brain_read(self.host, "pat", "memory:zinc marmot lantern")["text"].splitlines()
        self.assertEqual(len(got), text.READ_MEMORIES)
        self.assertIn("zinc marmot lantern", got[0])

    def test_the_nearest_memory_is_found_wherever_the_store_put_it(self):
        texts = [f"Plain filler {n}" for n in range(7)] + ["zinc marmot lantern"]
        self.host.memory = lambda caller, question: [{"text": t, "source": "memory", "day": "2027-03-01"} for t in texts]
        got = text.brain_search(self.host, "pat", "zinc marmot lantern")
        self.assertIn("zinc marmot lantern", [p["text"] for p in got["passages"]])

    def test_time_words_are_dated_by_the_gateway_before_the_search(self):
        table = (
            ("plan for this quarter", "Q1 2027"), ("what is due today?", "2027-03-10"), ("Today's list", "2027-03-10"),
            ("This week and this month", "2027-W10, from 2027-03-08; March 2027, 2027-03"), ("current year goals", "2027"),
            ("we may march on today.", "2027-03-10"),
            # a month name alone is a plain word
            ("May I still plan this quarter?", "Q1 2027"), ("March on with this week", "2027-W10, from 2027-03-08"),
            ("this month against April", "March 2027, 2027-03"), ("May versus this month", "March 2027, 2027-03"),
            # a name, a compound or a file name
            ("notes from Today Labs meeting", ""), ("Today Labs notes", ""), ("the Today show schedule", ""),
            ("Project Today-Tomorrow status", ""), ("read today.md", ""), ("open notes/today", ""), ("ask This week", ""),
            ("the today Show schedule", ""), ("plan for this weekend", ""), ("plan for the kite", ""),
            # the question names its own date, month or year
            ("what did I plan this week on 2027-02-01", ""), ("this week of March 2 2027", ""), ("the current year review 2025", ""),
            ("today versus 3/2", ""), ("this week, not 2 march", ""), ("this week, not March the 2nd", ""),
            ("In May, what did I plan this month?", ""), ("this week since March", ""), ("today's list of april", ""),
            ("what changed after Mar this year", ""),
        )  # fmt: skip
        for asked, means in table:
            self.assertEqual(text._dated(self.host, asked), f"{asked} ({means})" if means else asked, asked)
        seen, embed = [], self.host.embed
        self.host.embed = lambda value, query: seen.append((value, query)) or embed(value, query)
        text.brain_search(self.host, "pat", "kite plan this quarter")
        self.assertIn(("kite plan this quarter (Q1 2027)", True), seen)

    def test_passages_kept_from_an_earlier_read_say_so(self):
        self.host.list([[*r[:3], "load"] if r[0] == "jira:project KITE" else r for r in self.host.cells])
        result = f"{self.host.folder}/{os.path.basename(states.RESULT)}"
        self.host.memory = lambda caller, question: []

        def said():
            with mock.patch.object(states, "RESULT", result):
                got = text.brain_search(self.host, "bea", "Pack the kite", limit=20)
            self.assertIn("jira:KITE-3", [p["ref"] for p in got["passages"]])
            return [x for x in got["could_not_read"] if not x.startswith("jira:KITE-")]  # not the owners _truth missed

        def index():
            with mock.patch("brain.sources.SOURCES_MARK", MARK), mock.patch.object(load, "workspaces", rule, create=True):
                text.index(self.host)

        index()
        self.assertEqual(said(), ["refresh state unknown for 1 source: jira:KITE"])  # the refresh has left no result
        states.write({"source:jira:KITE": ("readable", None)}, self.host.folder)
        self.assertEqual(said(), [])
        self.host.jira = mock.Mock(side_effect=OSError("jira"))
        index()  # the refresh is well, the index pass is not: the ticket text is the one held before
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        self.assertEqual(said(), [f"jira:KITE rows are stale: the last good load was {today}"])

    def test_one_search_over_ten_thousand_passages_stays_under_three_seconds(self):
        rand = random.Random(7)
        with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
            rows = [("drive:many", "Personal", "t", "h", "x", "", bytes(rand.randrange(256) for _ in range(768))) for _ in range(10000)]
            db.executemany("INSERT INTO passage (ref, ws, title, heading, text, edited, vector) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        start = time.perf_counter()
        text.brain_search(self.host, "pat", "kite wind")
        self.assertLess(time.perf_counter() - start, 3.0)


    def test_ot01_exact_same_workspace_key_resolves_owner_before_search_cut(self):

        record = {"id": "Personal/Task:SYN-135", "ws": "Personal", "kind": "Task", "key": "SYN-135", "name": "Move date",
                  "source": "jira:jfm", "source_version": "2026-12-30", "status": "Open", "due": "2027-11-08"}
        old = text._passage(f"notion:{GUIDE}", "notion", "Personal", "Decision", "Dates",
                            ("SYN-135 | Due: 2026-10-10", False), "2026-12-21", 0.99)
        with mock.patch.object(text.graph, "_graph", return_value=_held({record["id"]: record})):
            current, failed, _ = text._truth(self.host, "pat", [old], {"Personal"}, time.monotonic() + 1)
        self.assertFalse(failed)
        self.assertEqual(current[0]["ref"], "jira:SYN-135")
        self.assertEqual((old["basis"], old["superseded_by"]), ("superseded", {"ref": "jira:SYN-135", "date": "2026-12-30"}))

    def test_ot02_owner_wins_a_seeded_conflict_and_keeps_both_sources(self):

        record = {"id": "Personal/Task:SYN-135", "ws": "Personal", "kind": "Task", "key": "SYN-135", "name": "Move date",
                  "source": "jira:jfm", "source_version": "2026-12-30", "status": "Done", "due": "2027-11-08",
                  "conflicts": [{"field": "due", "value": "2026-10-10", "source": f"notion:{GUIDE}", "date": "2026-12-21"}]}
        own = text._passage("jira:SYN-135", "jira", "Personal", "Move date", "", ("Status: Done\nDue: 2027-11-08", False),
                            "2026-12-30", 0.8)
        with mock.patch.object(text.graph, "_graph", return_value=_held({record["id"]: record})):
            current, failed, differ = text._truth(self.host, "pat", [own], {"Personal"}, time.monotonic() + 1)
        self.assertFalse(failed)
        self.assertIn("due: 2027-11-08", current[0]["text"])
        self.assertEqual(own["basis"], "confirmed")
        self.assertEqual(differ[0]["values"], [{"value": "2027-11-08", "source": "jira:SYN-135", "date": "2026-12-30"},
                                                {"value": "2026-10-10", "source": f"notion:{GUIDE}", "date": "2026-12-21"}])

        unowned = {"id": "Personal/Task:SYN-135", "ws": "Personal", "kind": "Task", "key": "SYN-135", "name": "Move date",
                   "source": "manual:task", "source_version": "2026-12-30"}
        first = text._passage(f"notion:{GUIDE}", "notion", "Personal", "Old", "", ("SYN-135 | Status: Open", False),
                              "2026-12-21", 0.7)
        second = text._passage(f"notion:{MAP}", "notion", "Personal", "New", "", ("SYN-135 | Status: Done", False),
                               "2026-12-22", 0.6)
        with mock.patch.object(text.graph, "_graph", return_value=_held({unowned["id"]: unowned})):
            _, failed, unowned_differ = text._truth(self.host, "pat", [first, second], {"Personal"}, time.monotonic() + 1)
        self.assertTrue(failed)
        self.assertEqual([p["basis"] for p in (first, second)], ["unknown", "unknown"])
        self.assertEqual([v["value"] for v in unowned_differ[0]["values"]], ["Open", "Done"])

    def test_a_record_of_a_kind_that_no_source_owns_leaves_the_answer_whole(self):
        records = {n: {"id": n, "ws": "Personal", "kind": kind, "key": n, "name": "Made-up Kite Summit", "source": "notion:career",
                       "source_version": "2026-12-30"} for n, kind in (("a1", "Page"), ("b2", "Company"), ("c3", "Evidence"))}
        page = text._passage(f"notion:{GUIDE}", "notion", "Personal", "Made-up Kite Summit", "", ("Made-up Kite Summit notes", False), "2026-12-31", 0.9)
        with mock.patch.object(text.graph, "_graph", return_value=_held(records)):
            current, failed, differ = text._truth(self.host, "pat", [page], {"Personal"}, time.monotonic() + 1)
        self.assertEqual((current, failed, differ), ([], [], []))
        self.assertEqual(page["basis"], "unverified")

    def test_ot03_indexed_replacement_text_keeps_old_value_as_superseded(self):

        record = {"id": "Personal/Goal:SYN-135", "ws": "Personal", "kind": "Task", "key": "SYN-135", "name": "Launch plan",
                  "source": "jira:jfm", "source_version": "2026-12-30", "status": "To Do"}
        old = text._passage(f"notion:{GUIDE}", "notion", "Personal", "Decision", "History",
                            ("SYN-135 Launch plan due: 2026-10-10", False), "2026-12-21", 0.7)
        with text._own(self.host) as db:
            text._put(self.host, db, "jira:jfm", "Personal", "jira:SYN-135", "Launch plan", "2026-12-30",
                      [("", "SYN-135 Replaces: 2026-10-10 with the current plan")])
        with mock.patch.object(text.graph, "_graph", return_value=_held({record["id"]: record})):
            current, failed, _ = text._truth(self.host, "pat", [old], {"Personal"}, time.monotonic() + 1)
        self.assertFalse(failed)
        self.assertEqual(current[0]["ref"], "jira:SYN-135")
        self.assertEqual(old["basis"], "superseded")
        self.assertEqual(old["superseded_by"], {"ref": "jira:SYN-135", "date": "2026-12-30"})

    def test_ot05_unavailable_owner_is_unknown_without_poisoning_other_sources(self):
        related = text._passage(f"notion:{GUIDE}", "notion", "Personal", "Record", "", ("SYN-135 date", False),
                               "2026-12-21", 0.8)
        unrelated = text._passage(f"notion:{MAP}", "notion", "Personal", "Unlinked note", "", ("A separate note", False),
                                  "2026-12-21", 0.4)
        with mock.patch.object(text.graph, "_graph", side_effect=TimeoutError):
            current, failed, _ = text._truth(self.host, "pat", [related, unrelated], {"Personal"}, time.monotonic() + 1)
        self.assertEqual((current, failed), ([], ["jira:SYN-135"]))
        self.assertEqual((related["basis"], related["owner"]), ("unknown", "unknown"))
        self.assertEqual(unrelated["basis"], "unverified")

    def test_a_lookalike_key_or_other_workspace_date_is_not_marked_superseded(self):

        records = {
            "Personal/Task:SYN-135": {"id": "Personal/Task:SYN-135", "ws": "Personal", "kind": "Task", "key": "SYN-135",
                                       "name": "Move date", "source": "jira:jfm", "source_version": "2026-12-30", "due": "2027-11-08"},
            "Personal/Task:SYN-136": {"id": "Personal/Task:SYN-136", "ws": "Personal", "kind": "Task", "key": "SYN-136",
                                       "name": "Other date", "source": "jira:jfm", "source_version": "2026-12-30", "due": "2026-10-10"},
        }
        other_ticket = text._passage(f"notion:{GUIDE}", "notion", "Personal", "Other", "", ("SYN-136 | Due: 2026-10-10", False),
                                     "2026-12-21", 0.8)
        other_workspace = text._passage(f"notion:{MAP}", "notion", "Bytalos", "Move date", "", ("SYN-135 | Due: 2026-10-10", False),
                                        "2026-12-21", 0.8)
        with mock.patch.object(text.graph, "_graph", return_value=_held(records)):
            text._truth(self.host, "pat", [other_ticket, other_workspace], {"Personal", "Bytalos"}, time.monotonic() + 1)
        self.assertNotEqual(other_ticket.get("basis"), "superseded")
        self.assertEqual(other_workspace["basis"], "unverified")

    def test_only_a_plain_line_about_one_record_is_superseded_everything_else_is_at_most_older(self):

        rows = [("Task", "SYN-7", "Kite trip", "In Progress", "2027-11-08"), ("Task", "SYN-8", "Kite repair", "To Do", "2027-12-01"),
                ("Task", "SYN-9", "Budget", "To Do", ""), ("Goal", "G-1", "Done right", "Active", "")]
        records = {f"Personal/{kind}:{key}": {"id": f"Personal/{kind}:{key}", "ws": "Personal", "kind": kind, "key": key, "name": name,
                                              "source": "jira:synthetic", "source_version": "2027-12-30", "status": status,
                                              **({"due": due} if due else {})} for kind, key, name, status, due in rows}
        table = {
            # "B": superseded. "A": only older than the record. "": no record is tied to it.
            "B": ["SYN-7 | due: 2027-05-25", "SYN-7 is due May 25, 2027", "SYN-7 deadline is 5/25/2027",
                  "SYN-7 due date: Tuesday May 25 2027", "SYN-7 is To Do", "SYN-7: Done.", "Status of SYN-7: To Do",
                  "SYN-7 due Nov 1-7 2027"],
            "A": ["SYN-7 done", "SYN-7 was finished on June 3, 2027", "When SYN-7 is done we celebrate", "SYN-7 is not Done",
                  "SYN-7 is possibly Done", "SYN-7: status Done?", "SYN-7 starts May 25, 2027", "SYN-7 moved May 25, 2027",
                  "SYN-7 meeting on May 25, 2027", "SYN-7 due May 25", "SYN-7 due May 25 (2027)", "SYN-7 due Nov 1-9 2027",
                  "SYN-7 on 2027-05-25", "SYN-7 has 2027-05-25", "SYN-7 kickoff 2027-05-25", "SYN-7 deadline 5/25/2027",
                  "Kite trip (move Tuesday May 25 2027: SYN-7)",
                  "SYN-7 created 2027-12-01, due Jan 7", "SYN-7 | Due: Jan 7 (planning 2027)", "G-1 Done right is the motto",
                  "SYN-7 kite plan\nVenue booking\nStatus: Done", "SYN-7 due May 25, 2027; SYN-8 due Oct 1, 2027",
                  "Kite trip and Kite repair SYN-7 due May 25, 2027", "SYN-7 and SYN-70 due May 25, 2027"],
            "": ["SYN-70 due May 25, 2027", "syn-7 is To Do", "The budget is Done and approved by finance.",
                 "Kite trip due May 25, 2027"],
        }
        with mock.patch.object(text.graph, "_graph", return_value=_held(records)):
            for level, wordings in table.items():
                for wording in wordings:
                    passage = text._passage(f"notion:{GUIDE}", "notion", "Personal", "Synthetic note", "", (wording, False),
                                            "2027-12-21", 0.8)
                    text._truth(self.host, "pat", [passage], {"Personal"}, time.monotonic() + 1)
                    got = (passage["basis"], bool(passage["record_claims"]), "older_than" in passage)
                    self.assertEqual(got, {"B": ("superseded", True, True), "A": ("unverified", False, True),
                                           "": ("unverified", False, False)}[level], wording)
            # the value is marked and named by its line; the passage around it stays where it is
            mixed = text._passage(f"notion:{MAP}", "notion", "Personal", "Synthetic note", "",
                                  ("SYN-7 status: To Do\nBring sunscreen", False), "2027-12-21", 0.8)
            newer = text._passage(f"notion:{MAP}", "notion", "Personal", "Synthetic note", "",
                                  ("SYN-7 status: To Do", False), "2027-12-31", 0.8)
            current, _, _ = text._truth(self.host, "pat", [mixed, newer], {"Personal"}, time.monotonic() + 1)
        self.assertEqual((mixed["basis"], [c["line"] for c in mixed["record_claims"]]), ("unverified", ["SYN-7 status: To Do"]))
        self.assertEqual((newer["basis"], newer["record_claims"], "older_than" in newer), ("unverified", [], False))
        self.assertEqual(mixed["older_than"], {"ref": "jira:SYN-7", "date": "2027-12-30"})
        self.assertIn("status: In Progress", current[0]["text"])
        self.assertEqual([p["ref"] for p in text._turns([mixed], current, 2)], ["jira:SYN-7", f"notion:{MAP}"])

    def test_the_tickets_own_newer_text_with_another_value_is_not_confirmed(self):
        record = {"id": "Personal/Task:SYN-7", "ws": "Personal", "kind": "Task", "key": "SYN-7", "name": "Kite trip",
                  "source": "jira:synthetic", "source_version": "2027-12-30", "status": "Done"}
        for status, basis, rows in (("To Do", "unverified", 1), ("Done", "confirmed", 0)):
            passage = text._passage("jira:SYN-7", "jira", "Personal", f"SYN-7 Kite trip [status: {status}]", "",
                                    ("Bring the kite.", False), "2027-12-30", 0.8)
            with mock.patch.object(text.graph, "_graph", return_value=_held({record["id"]: record})):
                current, _, differ = text._truth(self.host, "pat", [passage], {"Personal"}, time.monotonic() + 1)
            self.assertEqual((passage["basis"], len(differ), len(current[0]["conflicts"])), (basis, rows, rows), status)

    def test_the_owners_saying_it_replaces_a_date_marks_no_line_that_only_holds_that_date(self):

        record = {"id": "Personal/Task:SYN-7", "ws": "Personal", "kind": "Task", "key": "SYN-7", "name": "Kite trip",
                  "source": "jira:synthetic", "source_version": "2027-12-30", "due": "2027-11-08", "status": "In Progress"}
        with text._own(self.host) as db:
            text._put(self.host, db, "jira:synthetic", "Personal", "jira:SYN-7", "Kite trip", "2027-12-30",
                      [("", "SYN-7 Replaces: 2027-05-25 with the current plan")])
        passage = text._passage(f"notion:{GUIDE}", "notion", "Personal", "Note", "", ("SYN-7 kickoff 2027-05-25", False),
                                "2027-12-21", 0.8)
        with mock.patch.object(text.graph, "_graph", return_value=_held({record["id"]: record})):
            text._truth(self.host, "pat", [passage], {"Personal"}, time.monotonic() + 1)
        self.assertEqual((passage["basis"], passage["record_claims"], "older_than" in passage), ("unverified", [], True))

    def test_one_long_passage_keeps_each_records_history_separate(self):

        records = {}
        for key, date in (("SYN-7", "2027-11-08"), ("SYN-8", "2027-12-01")):
            records[f"Personal/Task:{key}"] = {"id": f"Personal/Task:{key}", "ws": "Personal", "kind": "Task", "key": key,
                                                  "name": f"Trip {key}", "source": "jira:synthetic", "source_version": "2027-12-30",
                                                  "due": date, "status": "In Progress"}
        passage = text._passage("notion:synthetic", "notion", "Personal", "Long note", "", (
            "SYN-7 due May 25, 2027\nSYN-8 due Oct 1, 2027\nUnrelated follow-up is still current.", False), "2027-12-21", 0.9)
        passage["more"] = True
        with mock.patch.object(text.graph, "_graph", return_value=_held(records)):
            text._truth(self.host, "pat", [passage], {"Personal"}, time.monotonic() + 1)
        self.assertEqual([claim["record_ref"] for claim in passage["record_claims"]], ["jira:SYN-7", "jira:SYN-8"])
        self.assertNotEqual(passage["basis"], "superseded")

    def test_newer_replacement_memory_is_shown_as_a_conflict_with_the_owner(self):

        record = {"id": "Personal/Task:SYN-7", "ws": "Personal", "kind": "Task", "key": "SYN-7", "name": "Kite trip",
                  "source": "jira:synthetic", "source_version": "2027-12-30", "due": "2027-11-08", "status": "In Progress"}
        memory = text._passage("memory:synthetic", "memory", "Personal", "Synthetic memory", "", (
            "SYN-7 replaces due: 2027-11-08 with 2027-11-10", False), "2028-01-01", 0.9)
        with mock.patch.object(text.graph, "_graph", return_value=_held({record["id"]: record})):
            current, failed, differ = text._truth(self.host, "pat", [memory], {"Personal"}, time.monotonic() + 1)
        self.assertFalse(failed)
        self.assertEqual(current[0]["ref"], "jira:SYN-7")
        self.assertEqual(current[0]["conflicts"][-1], {"field": "due", "value": "2027-11-10", "source": "memory:synthetic", "date": "2028-01-01"})
        self.assertEqual(differ[-1]["values"][-1]["value"], "2027-11-10")

    def test_brain_read_uses_the_same_record_resolver_as_search(self):

        record = {"id": "Personal/Task:SYN-7", "ws": "Personal", "kind": "Task", "key": "SYN-7", "name": "Kite trip",
                  "source": "jira:synthetic", "source_version": "2027-12-30", "due": "2027-11-08", "status": "In Progress"}
        with mock.patch.object(text, "_where", return_value=("Personal", False)), \
             mock.patch.object(text, "_original", return_value={"source": "jira", "title": "Kite trip", "edited": "2027-12-21",
                                                                   "text": "SYN-7 is due May 25, 2027"}), \
             mock.patch.object(text.graph, "_graph", return_value=_held({record["id"]: record})):
            got = text.brain_read(self.host, "pat", "jira:SYN-7")
        self.assertEqual(got["basis"], "superseded")
        self.assertEqual(got["superseded_by"], {"ref": "jira:SYN-7", "date": "2027-12-30"})
        checked = server._checked("brain_read", got, None, ref="jira:SYN-7")
        self.assertEqual(checked["check"]["superseded"]["count"], 1)

    def test_brain_read_runs_memory_through_the_same_record_resolver(self):

        record = {"id": "Personal/Task:SYN-7", "ws": "Personal", "kind": "Task", "key": "SYN-7", "name": "Kite trip",
                  "source": "jira:synthetic", "source_version": "2027-12-30", "due": "2027-11-08", "status": "In Progress"}
        with mock.patch.object(text, "_original", return_value={"source": "memory", "title": "Synthetic memory", "edited": "2027-12-21",
                                                                   "text": "SYN-7 is due May 25, 2027"}), \
             mock.patch.object(text.graph, "_graph", return_value=_held({record["id"]: record})) as graph_read:
            got = text.brain_read(self.host, "pat", "memory:synthetic")
        graph_read.assert_called_once()
        self.assertEqual(got["basis"], "superseded")
        self.assertEqual(got["record_claims"][0]["value"], "2027-05-25")


if __name__ == "__main__":
    unittest.main()
