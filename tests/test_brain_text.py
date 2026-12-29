"""brain/text.py against a made-up host: scope first and last, whole sections, out and secret text never held, V8 owns
what the list names, table rows by their properties, a workspace per ticket from load.py, sub-tasks."""

import hashlib
import random
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

from brain import load, text
from brain.contract import SOURCES_TITLE, Refused

LIST, TABLE, GUIDE, OLD, KID, BELOW, DB, ROW = (str(n) * 32 for n in range(1, 9))
MARK = hashlib.sha256(LIST.encode()).hexdigest()[:16]


def rich(s):
    return [{"plain_text": s}]


def para(s, kind="paragraph"):
    return {"id": s[:8], "type": kind, kind: {"rich_text": rich(s)}}


class Host:
    def __init__(self, folder):
        self.folder, self.calls, self.grants = folder, [], {"pat": {"Personal"}, "bea": {"Personal", "Bytalos"}}
        cells = [["Ref", "What", "Workspace", "Use"], [f"notion:{GUIDE}", "kite guide", "Personal", "text"],
                 [f"notion:{OLD}", "old notes", "Personal", "out"], ["drive:file1", "kite file", "Bytalos", "text"],
                 ["jira:project KITE", "kite tickets", "Bytalos", "text"], [f"notiondb:{DB}", "kite log", "Personal", "text"]]  # fmt: skip
        rows = [{"type": "table_row", "table_row": {"cells": [rich(c) for c in r]}} for r in cells]
        guide = [para("Launch", "heading_2"), para("Two people launch a kite."), para("One holds the line."),
                 {"id": KID, "type": "child_page", "child_page": {"title": "Kite knots"}}]  # fmt: skip
        self.blocks = {LIST: [{"id": TABLE, "type": "table"}], TABLE: rows, GUIDE: guide, KID: [para("Tie a bowline.")]}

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
        if part[0] == "search":
            return {"results": [{"id": LIST, "properties": {"t": {"type": "title", "title": rich(SOURCES_TITLE)}}}]}
        if part[0] == "pages":
            return {"id": part[1], "last_edited_time": "2027-03-01", "properties": {"t": {"type": "title", "title": rich("Kite guide")}}}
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
        if path.endswith("/issue/KITE-1"):
            subs = [{"key": "KITE-2"}, {"key": "KITE-3"}]
            return {"fields": {"summary": "Fly the kite", "parent": {"key": "KITE-0"}, "subtasks": subs, "status": {"name": "To Do"}}}
        if params["jql"].startswith("key in"):
            return {"issues": [{"key": "KITE-2", "fields": {"duedate": "2027-04-02"}}, {"key": "KITE-3", "fields": {"duedate": "2027-04-01"}}]}
        if "nextPageToken" not in params:
            return {"issues": [{"key": "KITE-9", "fields": {"summary": "Old kite", "updated": "2027-01-01"}}], "nextPageToken": "p2"}
        comment = {"created": "2027-03-03", "body": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Wind is up"}]}]}}
        return {"issues": [{"key": "KITE-1", "fields": {"summary": "Fly the kite", "updated": "2027-03-03", "comment": {"comments": [comment]}}}], "isLast": True}

    def calendar(self, start, end):
        self.calls.append((start, end))
        return [{"title": "Kite club", "start": "2027-03-11T10:00", "end": "2027-03-11T11:00", "ws": "Personal"},
                {"title": "Hidden", "start": "2027-03-11T12:00", "end": "2027-03-11T13:00", "ws": "TGP"}]  # fmt: skip

    def memory(self, caller, what):
        raise OSError("down")

    def sections(self):
        return f"{self.folder}/v7.sqlite"

    def state_dir(self):
        return self.folder

    def today(self):
        return "2027-03-10"


def rule(host, ref, rules):  # load.py's rule, as made up here: KITE-9 is TGP, KITE-1 Bytalos
    return {"KITE-9": "TGP", "KITE-1": "Bytalos"} if ref.startswith("jira:") else {}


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
        self.assertEqual((self.first["status"], self.first["documents"]), ("ok", 6))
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

    def test_without_load_rule_tickets_are_not_guessed_and_the_row_is_named(self):
        with mock.patch("brain.sources.SOURCES_MARK", MARK), mock.patch.object(load, "workspaces", None, create=True):
            got = text.index(self.host)
        self.assertEqual(got["could_not_read"], ["source list row 4 (no workspace rule in load.py)"])

    def test_search_skips_out_pages_and_v7_copies_of_what_v8_holds(self):
        got = text.brain_search(self.host, "pat", "how many people launch a kite in the wind")
        said = " ".join(p["text"] for p in got["passages"])
        self.assertIn("A kite needs wind.\nWind from behind.", said)
        for never in ("storm", "rain", "Old copy", "blue", "Fly the kite"):
            self.assertNotIn(never, said)
        self.assertEqual((got["status"], got["could_not_read"]), ("partial", ["memory"]))
        with self.assertRaises(Refused):
            text.brain_search(self.host, "pat", "kite", workspace="TGP")

    def test_read_checks_the_workspace_first_and_gives_parent_sub_tasks_and_relative_days(self):
        for ref in ("jira:KITE-1", f"notion:{BELOW}"):
            with self.assertRaises(Refused) as no:
                text.brain_read(self.host, "pat", ref)
            self.assertEqual(no.exception.reason, "NOT_ALLOWED")
        got = text.brain_read(self.host, "bea", "jira:KITE-1")
        self.assertEqual([c["ref"] for c in got["children"]], ["jira:KITE-0", "jira:KITE-3", "jira:KITE-2"])
        day = text.brain_read(self.host, "pat", "calendar:today..today+2")
        self.assertEqual((self.host.calls[-1], "(today+1)" in day["text"], "Hidden" in day["text"]), (("2027-03-10", "2027-03-12"), True, False))
        page = text.brain_read(self.host, "pat", f"notion:{GUIDE}")
        self.assertEqual(page["children"], [{"ref": f"notion:{KID}", "title": "Kite knots"}])

    def test_one_search_over_ten_thousand_passages_stays_under_three_seconds(self):
        rand = random.Random(7)
        with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
            rows = [("drive:many", "Personal", "t", "h", "x", "", bytes(rand.randrange(256) for _ in range(768))) for _ in range(10000)]
            db.executemany("INSERT INTO passage (ref, ws, title, heading, text, edited, vector) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        start = time.perf_counter()
        text.brain_search(self.host, "pat", "kite wind")
        self.assertLess(time.perf_counter() - start, 3.0)


if __name__ == "__main__":
    unittest.main()
