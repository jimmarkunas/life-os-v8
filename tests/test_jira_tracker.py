import unittest

from tools.jira_tracker import HEADERS, TrackerInputError, build_rows, sync


def issue(key, status="To Do", summary="private title must not be copied"):
    return {
        "key": key,
        "fields": {
            "summary": summary,
            "description": "private description must not be copied",
            "status": {"name": status},
            "assignee": {"displayName": "Owner"},
            "issuelinks": [],
            "comment": {
                "comments": [
                    {"id": "11", "created": "2027-01-01T10:00:00.000-0600", "body": "private proof text"},
                    {"id": "12", "created": "2027-01-01T11:00:00.000-0600", "body": "private proof text"},
                ]
            },
        },
    }


class TrackerTests(unittest.TestCase):
    def test_rows_are_stable_and_omit_private_issue_text(self):
        rows = build_rows([issue("LOS8-11"), issue("LOS8-3", "Done")])
        self.assertEqual(rows[0], list(HEADERS))
        self.assertEqual([row[0] for row in rows[1:]], ["LOS8-3", "LOS8-11"])
        self.assertEqual(rows[1][1:], ["DONE", "Owner", "", "jira:LOS8-3#comment/12"])
        self.assertNotIn("private", repr(rows))

    def test_status_is_always_one_of_the_standard_words_and_an_unknown_one_stops_the_run(self):
        said = {"To Do": "PLANNED", "Backlog": "PLANNED", "Selected for Development": "READY", "In Progress": "IN PROGRESS",
                "In Review": "IN REVIEW", "Done": "DONE", "your step": "YOUR STEP", "BLOCKED": "BLOCKED"}
        for jira, word in said.items():
            self.assertEqual(build_rows([issue("LOS8-3", jira)])[1][1], word, jira)
        for unknown in ("Cancelled", "Won't Do", "Testing"):
            with self.assertRaisesRegex(TrackerInputError, "unknown_jira_status"):
                build_rows([issue("LOS8-3", unknown)])

    def test_every_status_of_the_los8_workflow_has_a_word(self):
        workflow = {"Backlog": "PLANNED", "Ready": "READY", "Agent Go": "READY", "In Progress": "IN PROGRESS",
                    "Verification": "VERIFYING", "Done": "DONE"}
        for jira, word in workflow.items():
            self.assertEqual(build_rows([issue("LOS8-3", jira)])[1][1], word, jira)

    def test_done_without_any_proof_comment_is_not_written_as_done(self):
        row = issue("LOS8-3", "Done")
        row["fields"]["comment"] = {"comments": []}
        self.assertEqual(build_rows([row])[1][1], "VERIFYING")

    def test_dependencies_are_directional_and_stable(self):
        row = issue("LOS8-8")
        row["fields"]["issuelinks"] = [
            {"type": {"name": "Blocks"}, "inwardIssue": {"key": "LOS8-5"}},
            {"type": {"name": "Blocks"}, "outwardIssue": {"key": "LOS8-12"}},
        ]
        self.assertEqual(build_rows([row])[1][3], "blocked_by=LOS8-5;blocks=LOS8-12")

    def test_dependencies_sort_links_from_other_projects(self):
        row = issue("LOS8-8")
        row["fields"]["issuelinks"] = [
            {"type": {"name": "Blocks"}, "inwardIssue": {"key": "LIFE-5"}},
            {"type": {"name": "Blocks"}, "inwardIssue": {"key": "JFM-12"}},
            {"type": {"name": "Blocks"}, "outwardIssue": {"key": "LIFE-3"}},
            {"type": {"name": "Blocks"}, "outwardIssue": {"key": "LOS8-2"}},
        ]
        self.assertEqual(build_rows([row])[1][3], "blocked_by=JFM-12,LIFE-5;blocks=LIFE-3,LOS8-2")

    def test_hand_edit_is_reported_and_replaced(self):
        written = []
        current = [list(HEADERS), ["LOS8-3", "In Progress", "Owner", "", "jira:LOS8-3"]]
        result = sync([issue("LOS8-3", "Done")], current, written.append)
        self.assertEqual(result, {"tickets": 1, "drift_rows": 1, "rows_written": 2, "rewritten": True})
        self.assertEqual(written, [build_rows([issue("LOS8-3", "Done")])])

    def test_each_run_replaces_even_when_unchanged(self):
        expected = build_rows([issue("LOS8-3")])
        written = []
        result = sync([issue("LOS8-3")], expected, written.append)
        self.assertEqual(result, {"tickets": 1, "drift_rows": 0, "rows_written": 2, "rewritten": False})
        self.assertEqual(written, [expected])

    def test_empty_initial_tab_is_not_reported_as_a_hand_edit(self):
        written = []
        result = sync([issue("LOS8-3")], [], written.append)
        self.assertEqual(result["drift_rows"], 0)
        self.assertEqual(result["rewritten"], True)

    def test_bad_or_duplicate_source_stops_without_guessing(self):
        with self.assertRaisesRegex(TrackerInputError, "invalid_jira_record"):
            build_rows([issue("JFM-3")])
        with self.assertRaisesRegex(TrackerInputError, "duplicate_jira_record"):
            build_rows([issue("LOS8-3"), issue("LOS8-3")])


if __name__ == "__main__":
    unittest.main()
