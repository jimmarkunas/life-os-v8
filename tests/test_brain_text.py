"""brain/text.py against a made-up host: scope first and last, whole sections, out and secret text never held, sub-tasks."""

import hashlib
import sqlite3
import tempfile
import unittest
from unittest import mock

from brain import text
from brain.contract import SOURCES_TITLE, Refused

LIST, TABLE, GUIDE, OLD, KID = "1" * 32, "2" * 32, "3" * 32, "4" * 32, "5" * 32


def rich(s):
    return [{"plain_text": s}]


def para(s, kind="paragraph"):
    return {"id": s[:8], "type": kind, kind: {"rich_text": rich(s)}}


class Host:
    def __init__(self, folder):
        self.folder, self.calls, self.grants = folder, [], {"pat": {"Personal"}, "bea": {"Personal", "Bytalos"}}
        cells = [["Ref", "What", "Workspace", "Use"], [f"notion:{GUIDE}", "kite guide", "Personal", "text"],
                 [f"notion:{OLD}", "old notes", "Personal", "out"], ["drive:file1", "kite file", "Bytalos", "text"],
                 ["jira:project KITE", "kite tickets", "Bytalos", "text"]]  # fmt: skip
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
        if path == "/v1/search":
            return {"results": [{"id": LIST, "properties": {"t": {"type": "title", "title": rich(SOURCES_TITLE)}}}]}
        ident = path.split("/")[3]
        if path.startswith("/v1/pages/"):
            return {"id": ident, "last_edited_time": "2027-03-01", "properties": {"t": {"type": "title", "title": rich("Kite guide")}}}
        return {"results": self.blocks.get(ident, [])}

    def drive(self, file_id):
        return {"title": "Kite file", "edited": "2027-03-02", "text": "# Colors\nThe tail is blue.\n# Keys\npassword: hunter22x"}

    def jira(self, path, params):
        if path.endswith("/issue/KITE-1"):
            subs = [{"key": "KITE-2"}, {"key": "KITE-3"}]
            return {"fields": {"summary": "Fly the kite", "parent": {"key": "KITE-0"}, "subtasks": subs, "status": {"name": "To Do"}}}
        if params["jql"].startswith("key in"):
            return {"issues": [{"key": "KITE-2", "fields": {"duedate": "2027-04-02"}}, {"key": "KITE-3", "fields": {"duedate": "2027-04-01"}}]}
        return {"issues": []}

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


class Text(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        self.host = Host(folder)
        with sqlite3.connect(self.host.sections()) as db:
            db.executescript("CREATE TABLE node (id, kind, parent, out, edited); CREATE TABLE page (id, edited, final);"
                             "CREATE TABLE passage (id INTEGER PRIMARY KEY, page, vector);"
                             "CREATE VIRTUAL TABLE words USING fts5 (title, heading, text);")  # fmt: skip
            db.executemany("INSERT INTO node VALUES (?, 'page', ?, ?, '')", [("a" * 32, "", 0), ("b" * 32, "", 1), ("c" * 32, "page_id:" + "b" * 32, 0)])
            lines = [("a" * 32, "Wind", "A kite needs wind."), ("a" * 32, "Wind", "Wind from behind."), ("c" * 32, "Wind", "A kite needs a storm.")]
            for n, (page, heading, s) in enumerate(lines, 1):
                db.execute("INSERT INTO passage VALUES (?, ?, ?)", (n, page, text._small(self.host.embed(s, False))))
                db.execute("INSERT INTO words (rowid, title, heading, text) VALUES (?, 'Field notes', ?, ?)", (n, heading, s))
        with mock.patch.object(text, "SOURCES_MARK", hashlib.sha256(LIST.encode()).hexdigest()[:16]):
            self.first = text.index(self.host)

    def test_index_never_reads_an_out_row_skips_secrets_and_refreshes_only_what_changed(self):
        self.assertEqual((self.first["status"], self.first["documents"]), ("ok", 3))
        self.assertFalse(any(OLD in str(c) for c in self.host.calls))
        with sqlite3.connect(f"{self.host.folder}/text.sqlite") as db:
            said = " ".join(t for (t,) in db.execute("SELECT text FROM passage"))
        self.assertIn("Two people launch a kite.\nOne holds the line.", said)
        self.assertNotIn("hunter", said)
        self.host.calls.clear()
        with mock.patch.object(text, "SOURCES_MARK", hashlib.sha256(LIST.encode()).hexdigest()[:16]):
            text.index(self.host)
        self.assertFalse([c for c in self.host.calls if GUIDE in c and "blocks" in c])

    def test_search_gives_whole_sections_of_the_callers_workspaces_and_names_what_failed(self):
        got = text.brain_search(self.host, "pat", "how many people launch a kite in the wind")
        said = [p["text"] for p in got["passages"]]
        self.assertIn("A kite needs wind.\nWind from behind.", said)
        self.assertFalse(any("storm" in s or "blue" in s for s in said))  # below an out page; another workspace
        self.assertEqual((got["status"], got["could_not_read"]), ("partial", ["memory"]))
        with self.assertRaises(Refused):
            text.brain_search(self.host, "pat", "kite", workspace="TGP")

    def test_read_checks_the_workspace_first_and_gives_parent_sub_tasks_and_relative_days(self):
        with self.assertRaises(Refused) as no:
            text.brain_read(self.host, "pat", "jira:KITE-1")
        self.assertEqual(no.exception.reason, "NOT_ALLOWED")
        got = text.brain_read(self.host, "bea", "jira:KITE-1")
        self.assertEqual([c["ref"] for c in got["children"]], ["jira:KITE-0", "jira:KITE-3", "jira:KITE-2"])
        day = text.brain_read(self.host, "pat", "calendar:today..today+2")
        self.assertEqual((self.host.calls[-1], "(today+1)" in day["text"], "Hidden" in day["text"]), (("2027-03-10", "2027-03-12"), True, False))
        page = text.brain_read(self.host, "pat", f"notion:{GUIDE}")
        self.assertEqual(page["children"], [{"ref": f"notion:{KID}", "title": "Kite knots"}])
        with self.assertRaises(Refused):
            text.brain_read(self.host, "pat", f"notion:{OLD}")


if __name__ == "__main__":
    unittest.main()
