"""Quarterly goals with made-up goals only: the list is kept once, the score cannot be moved, one writer."""

import copy
import importlib.util
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

PATH = Path(__file__).parents[1] / "gateway/files/lifeos/platform/goals.py"
spec = importlib.util.spec_from_file_location("goals", PATH)
goals = importlib.util.module_from_spec(spec)
spec.loader.exec_module(goals)


def issue(key, parent, done="", resolution=None):
    return {
        "key": key,
        "fields": {
            "parent": {"key": parent},
            "status": {"statusCategory": {"key": "done" if done else "new"}},
            "resolution": {"name": resolution or "Done"} if done else None,
            "resolutiondate": done,
            "labels": [],
            "issuetype": {"name": "Task"},
            "created": "2026-10-10T10:00:00.000-0500",
        },
    }


class Jira:
    def __init__(self, tasks, changes=None):
        self.tasks, self.changes, self.lanes = {t["key"]: t for t in tasks}, changes or {}, {}
        self.epics = {"goals-2026-q4": [("X-1", "Alpha Q4 2026")], "goals-2027-q1": [("X-2", "Alpha Q1 2027")]}

    def __call__(self, path, params):
        if path.endswith("/status"):
            return [{"id": "1", "statusCategory": {"key": "new"}}, {"id": "9", "statusCategory": {"key": "done"}}]
        if path.endswith("/changelog"):
            return {"values": self.changes.get(path.split("/")[-2], []), "isLast": True}
        if "/issue/" in path:
            return self.tasks[path.split("/")[-1]]
        jql = params["jql"]
        if "issuetype = Epic ORDER" in jql:
            return {"issues": [{"key": k, "fields": {"labels": v}} for k, v in self.lanes.items()]}
        if "labels" in jql:
            name = jql.split('labels = "')[1].split('"')[0]
            return {"issues": [{"key": k, "fields": {"summary": s}} for k, s in self.epics.get(name, [])]}
        if jql.startswith("parent in"):
            keys = jql.split("(")[1].split(")")[0].split(", ")
            return {"issues": [t for t in self.tasks.values() if t["fields"]["parent"]["key"] in keys]}
        return {"issues": list(self.tasks.values())}


RECORD = {"goals": [{"key": "X-1", "name": "Alpha", "tasks": ["X-10", "X-11", "X-12", "X-13"]}]}


class Score(unittest.TestCase):
    def test_moved_and_cancelled_stay_in_all_and_later_tasks_count_once_finished(self):
        jira = Jira(
            [
                issue("X-10", "X-1", "2026-11-01"),
                issue("X-11", "X-2", "2027-01-02"),  # moved to the next quarter, then finished
                issue("X-12", "X-1", "2026-11-01", "Won't Do"),
                issue("X-13", "X-1"),
                issue("X-14", "X-1"),  # put under the goal after approval, not finished
                issue("X-15", "X-1", "2026-12-01"),  # the same, finished
                issue("X-16", "X-7", "2026-12-01"),  # finished under a project epic of the goal's lane
                issue("X-17", "X-7", "2026-12-01", "Won't Do"),
                issue("X-18", "X-8", "2026-12-01"),  # two lanes: in none
            ]
        )
        jira.lanes = {"X-7": ["lane-alpha"], "X-8": ["lane-alpha", "lane-beta"]}
        [row] = goals.score(jira, "X", 2026, 4, RECORD, date(2027, 1, 3))
        self.assertEqual((row["done"], row["all"], row["dropped"], row["added"]), (3, 6, 1, 2))
        self.assertEqual(row["open"], ["X-11", "X-13"])
        [counted] = goals.live(jira, "X", 2026, 4, date(2027, 1, 3))
        self.assertEqual((counted["done"], counted["all"]), (3, 5))

    def test_from_2027_a_project_task_counts_in_one_quarter(self):
        jira = Jira(
            [
                issue("X-20", "X-2"),
                issue("X-21", "X-7", "2027-01-02"),  # on the list, finished before the quarter began
                issue("X-22", "X-7"),  # not on the list, unfinished
                issue("X-23", "X-7", "2027-02-01"),
                issue("X-24", "X-7", "2027-02-01", "Won't Do"),
                issue("X-25", "X-8"),  # two lanes: in none
                issue("X-26", "X-2"),  # put under the quarter epic after approval, unfinished: as before
            ]
        )
        jira.lanes = {"X-7": ["lane-alpha"], "X-8": ["lane-alpha", "lane-beta"]}
        record = {"goals": [{"key": "X-2", "name": "Alpha", "tasks": ["X-20", "X-21"]}]}
        saved = copy.deepcopy(record)
        count = lambda rows: [(r["done"], r["all"]) for r in rows]
        [row] = goals.score(jira, "X", 2027, 1, record, date(2027, 2, 2))
        self.assertEqual((row["done"], row["all"], row["added"], row["open"]), (1, 3, 2, ["X-20", "X-22"]))
        self.assertEqual(count(goals.live(jira, "X", 2027, 1, date(2027, 2, 2))), [(1, 4)])
        [row] = goals.score(jira, "X", 2027, 1, record, date(2027, 4, 8))  # over: the unfinished one moves on
        self.assertEqual((row["done"], row["all"], row["open"]), (1, 2, ["X-20", "X-22"]))
        self.assertEqual(count(goals.live(jira, "X", 2027, 1, date(2027, 4, 8))), [(1, 3)])
        jira.epics["goals-2027-q2"] = [("X-3", "Alpha Q2 2027")]
        self.assertEqual(count(goals.live(jira, "X", 2027, 2, date(2027, 4, 8))), [(0, 1)])
        self.assertEqual(record, saved)

    def test_a_finished_quarter_never_changes(self):
        jira = Jira([issue("X-10", "X-1", "2026-11-01"), *(issue(f"X-{n}", "X-1") for n in (11, 12, 13))])
        with tempfile.TemporaryDirectory() as folder:
            goals.save(folder, "X", 2026, 4, RECORD["goals"], "2026-10-10", "approved")
            first = goals.figures(folder, jira, "X", 2026, 4, date(2027, 1, 6))
            jira.tasks["X-11"] = issue("X-11", "X-1", "2026-12-01")
            self.assertEqual(goals.figures(folder, jira, "X", 2026, 4, date(2027, 2, 1)), first)
            with self.assertRaises(goals.Refused):
                goals.save(folder, "X", 2026, 4, [], "2027-02-01", "again")
            self.assertEqual(Path(folder, goals.RECORD).stat().st_mode & 0o777, 0o600)

    def test_rebuild_undoes_what_happened_after_the_moment(self):
        later = "2026-12-29T16:46:00.000-0600"
        jira = Jira(
            [issue("X-10", "X-1", "2026-11-01"), issue("X-11", "X-2", "2026-12-31")],
            {
                "X-11": [
                    {"created": later, "items": [{"field": "IssueParentAssociation", "fromString": "X-1"}]},
                    {"created": later, "items": [{"field": "status", "from": "1"}]},
                ]
            },
        )
        found, then = goals.rebuild(jira, "X", 2026, 4, "2026-12-29T16:14:00-06:00")
        self.assertEqual((found[0]["tasks"], then["X-1"]), (["X-10", "X-11"], [1, 2]))


def block(kind, identity, content=""):
    return {"id": identity, "type": kind, kind: {"rich_text": [goals.piece(content)]}}


class Page:
    def __init__(self):
        line = {"id": "r", "type": "table_row", "table_row": {"cells": [[goals.piece("Alpha")], [], [], []]}}
        self.kids = {
            "c": [
                block("heading_3", "h", "Quarterly Goals & Review · Q4 2026"),
                block("paragraph", "s"),
                {"id": "t", "type": "table"},
                block("paragraph", "n"),
                block("toggle", "g"),
            ],
            "t": [line, copy.deepcopy(line)],
        }
        self.writes = []

    def __call__(self, method, path, body):
        if method == "GET":
            return {"results": self.kids[path.split("/")[2]]}
        self.writes.append((method, path.split("/")[2], body))


class Block(unittest.TestCase):
    ROWS = [goals.row("X-1", "Alpha", 1, 4, "At risk")]

    def paint(self, page):
        return goals.paint(page, "c", 2027, 1, self.ROWS, "note", datetime(2027, 1, 7, 13, 5), "https://jira.example")

    def test_only_words_change_and_nothing_is_made_or_removed(self):
        page = Page()
        self.paint(page)
        self.assertEqual({(m, b) for m, b, _ in page.writes}, {("PATCH", b) for b in "hsrn"})
        self.assertIn("Q1 2027", str(page.writes[0]))

    def test_a_lane_keeps_its_name_for_the_same_goal_and_the_setting_wins(self):
        def lane(shown, lanes=""):
            page = Page()
            page.kids["t"][1]["table_row"]["cells"][0] = [goals.piece(shown)]
            goals.paint(page, "c", 2027, 1, self.ROWS, "note", datetime(2027, 1, 7, 13, 5), "https://jira.example", lanes=lanes)
            cell = next(b for _, i, b in page.writes if i == "r")["table_row"]["cells"][0]
            return goals.shown(cell)[0][:2]

        link = "https://jira.example/browse/X-1"
        self.assertEqual(lane("Alpha and its long made-up name"), ("Alpha and its long made-up name", link))
        self.assertEqual(lane("Gamma lane"), ("Alpha", link))  # a row matched to another goal
        for shown in ("Alpha", "Gamma lane"):
            self.assertEqual(lane(shown, "X-2=Other; X-1 = Alpha, set by hand")[0], "Alpha, set by hand")

    def test_a_row_without_a_goal_is_removed_and_a_refused_person_does_not_stop_the_next(self):
        page = Page()
        page.kids["t"].append({**copy.deepcopy(page.kids["t"][1]), "id": "extra"})
        self.paint(page)
        self.assertEqual([(m, b) for m, b, _ in page.writes if m == "DELETE"], [("DELETE", "extra")])
        page = Page()
        page.kids["d"] = [*page.kids["c"][:4]]  # the first person's block has another shape
        jira, environ = Jira([]), {"GOALS_BLOCK": "on", "GOALS_CALLOUTS": "Y=d,X=c", "JIRA_BASE_URL": "https://j.example"}

        def notion(method, path, body):
            return {"results": []} if path == "/search" else page(method, path, body)

        with tempfile.TemporaryDirectory() as folder:
            day = datetime(2026, 11, 2, 9, 0)
            out = goals.publish(folder, jira, notion, lambda url: "", environ, day, people=("Y", "X"))
        self.assertEqual((out["Y"], out["block"]), ("block_shape", "partly"))
        self.assertTrue(out["X"])

    def test_another_shape_is_refused_before_any_write(self):
        page = Page()
        page.kids["c"].pop()
        with self.assertRaises(goals.Refused):
            self.paint(page)
        self.assertEqual(page.writes, [])

    def test_a_set_index_page_is_read_by_id_and_still_needs_its_title(self):
        def notion(title):
            def call(method, path, body):
                self.assertNotEqual(path, "/search")
                if path.startswith("/pages/"):
                    return {"id": "i", "properties": {"t": {"type": "title", "title": [{"plain_text": title}]}}}
                return {"results": []}

            return call

        self.assertEqual(goals.review_index(notion(goals.INDEX_TITLE), "i"), [])
        self.assertIsNone(goals.review_index(notion("Another page"), "i"))

    def test_off_by_default_and_refused_while_v7_writes(self):
        jira, page = Jira([]), Page()
        jira.epics = {}
        with tempfile.TemporaryDirectory() as folder:
            day = datetime(2026, 11, 2, 9, 0)
            self.assertEqual(goals.tick(folder, jira, page, None, {}, day), {"block": "off"})
            on = {"GOALS_BLOCK": "on"}
            for fetch in (lambda url: "run accountability-goals --live", None):
                self.assertEqual(goals.tick(folder, jira, page, fetch, on, day), {"block": "v7_still_writes"})
        self.assertEqual(page.writes, [])


class Words(unittest.TestCase):
    def test_a_saved_list_changes_only_when_the_words_say_replace_and_the_old_one_stays(self):
        jira, now = Jira([issue("X-10", "X-1")]), datetime(2026, 11, 2, 9, 0)
        goals.PEOPLE, people = ("X",), goals.PEOPLE
        self.addCleanup(setattr, goals, "PEOPLE", people)
        with tempfile.TemporaryDirectory() as folder:
            say = lambda words: goals.approve(folder, jira, "X", 2026, 4, words, "chat", now)
            self.assertEqual(say("approved")["goals"], [{"name": "Alpha", "tasks": 1}])
            for words in ("approved again", "do not replace the list"):
                with self.assertRaises(goals.Refused):
                    say(words)
            self.assertTrue(say("this replaces the old list")["replaced"])
            record = goals.load(folder)[goals.name_of("X", 2026, 4)]
            self.assertEqual([(v["words"], v["caller"]) for v in [*record["earlier"], record]],
                             [("approved", "chat"), ("this replaces the old list", "chat")])

    def test_a_saved_list_for_the_next_quarter_is_shown_as_approved_and_not_as_a_draft(self):
        jira = Jira([issue("X-5", "X-1")])
        jira.epics = {}
        saved = {"approved": "2026-12-20T09:00-06:00", "goals": [{"key": "X-1", "name": "Alpha", "tasks": ["X-5", "X-6"]}]}
        text = goals.review(jira, "X", 2026, 4, [], True, saved)
        self.assertIn("Q1 2027 list (approved 2026-12-20)\nAlpha:\n- X-5", text)
        self.assertIn("- X-6", text)
        self.assertNotIn("not approved", text)
        self.assertIn("Draft for Q1 2027 (not approved)", goals.review(jira, "X", 2026, 4, [], True))

    def test_review_section_is_added_once_and_an_edit_inside_it_is_kept(self):
        kids, writes = {"p": [block("paragraph", "a", "their page")]}, []

        def notion(method, path, body):
            name = path.split("/")[2]
            if method == "GET":
                return {"results": kids.get(name, [])}
            writes.append(name)
            if "children" in body:
                kids["p"].append(block("toggle", "s", goals.SECTION))
                kids["s"] = [block("paragraph", "i", "one")]
            else:
                kids["s"] = [{"id": name, "type": "paragraph", **body}]

        with tempfile.TemporaryDirectory() as folder:
            write = lambda text: goals.write_section(folder, notion, notion, "p", text)
            self.assertEqual([write("one"), write("one"), write("two")], ["added", "same", "written"])
            kids["s"] = [block("paragraph", "i", "two, and my own note")]
            self.assertEqual(write("three"), "edited")
        self.assertEqual(writes, ["p", "i"])


if __name__ == "__main__":
    unittest.main()
