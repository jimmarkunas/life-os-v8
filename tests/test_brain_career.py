import unittest

from brain import career, contract

LISTING = [
    {"ref": "`notion:aaa`", "what": "Evidence table", "workspace": "Personal", "use": "load"},
    {"ref": "drive:cv1", "what": "A CV", "workspace": "Personal", "use": "load"},
    {"ref": "drive:mx1", "what": "A matrix", "workspace": "Personal", "use": "load"},
    {"ref": "notion:txt", "what": "Text only", "workspace": "Personal", "use": "text"},
    {"ref": "notion:bz", "what": "Other workspace", "workspace": "Bytalos", "use": "load"},
    {"ref": "drive:bad", "what": "Cannot be read", "workspace": "Personal", "use": "load"},
    {"ref": "notiondb:xyz", "what": "A database", "workspace": "Personal", "use": "load"},
]
MAIL, PHONE = "jane" + "@" + "example.com", "+1 555 " + "123 4567"
CV = f"""# Skills
- Languages: Python, Rust
Contact: {MAIL}, {PHONE}

# Experience
## Lead at Acme Widgets, Inc. (2018 - 2021)
- Cut release time by 40%
- Tools: Python, Kubernetes

## Analyst | Beta Works | 2015-2018
- Wrote weekly reports
- Led a budget review for 5 people
- Lives at 12 Oak Street
- Won $2M of work

## Intern
- Unclear employer, so nothing is made
"""
HEAD = [
    "Outcomes",
    "Employer or client",
    "Role and level",
    "Programs delivered",
    "Systems and tools",
    "Status",
    "On resume",
]
HEAD += ["Dates (start and end)", "Source links", "Scale (team size, budget, users)"]
JOBS = [
    [
        "Cut release time by half",
        "Acme Widgets Ltd",
        "Lead",
        "Platform move",
        "Python, C++",
        "Reviewed",
        "yes",
        "2019-2022",
        "Case note",
        "",
    ],
    ["Never reviewed", "Draft Co", "", "Draft work", "", "Draft", "yes", "", "", ""],
    ["Saved $2M a year", "Rich Co", "Head", "Big bet", "Go", "Reviewed", "yes", "", "", "9 people, budget owner"],
]


def block(kind, text="", **more):
    return {"id": more.pop("id", "b"), "type": kind, kind: {"rich_text": [{"plain_text": text}]}, **more}


def table_row(cells):
    return {"id": "r", "type": "table_row", "table_row": {"cells": [[{"plain_text": c}] for c in cells]}}


PAGES = {
    "aaa": {
        "title": "Evidence table",
        "edited": "2026-12-01T10:00:00Z",
        "blocks": [
            block("heading_1", "Jobs"),
            {"id": "t1", "type": "table", "table": {}, "has_children": True},
            block("child_page", id="bbb"),
        ],
    },  # fmt: skip
    "bbb": {
        "title": "Child",
        "edited": "2026-11-02T00:00:00Z",
        "blocks": [
            block("heading_1", "Skills"),
            block("paragraph", "Go, Zig"),
            block("child_page", id="ccc"),
        ],
    },  # fmt: skip
}
TABLES = {"t1": [table_row(HEAD)] + [table_row(r) for r in JOBS]}
DRIVE = {
    "cv1": {"title": "CV six", "edited": "2026-12-20", "text": CV},
    "mx1": {
        "title": "Matrix",
        "edited": "2026-12-21",
        "text": "[Skills, header] Skill | Evidence\n[Skills, row 2] Rust | Public repo\n[Skills, row 3] Welding | ",
    },  # fmt: skip
}


class Readers:
    def __init__(self):
        self.calls = []

    def notion(self, path, body=None):
        self.calls.append(path)
        kind, _, rest = path.partition("/")
        ident = rest.split("/")[0].split("?")[0]
        if kind == "pages":
            title = [{"plain_text": PAGES[ident]["title"]}]
            return {
                "last_edited_time": PAGES[ident]["edited"],
                "properties": {"Name": {"type": "title", "title": title}},
            }
        if ident in TABLES:  # a table's rows come in two pages
            first = "start_cursor" not in path
            rows = TABLES[ident]
            return {"results": rows[:2] if first else rows[2:], "has_more": first, "next_cursor": "c2"}
        if ident not in PAGES:
            raise OSError("down")
        return {"results": PAGES[ident]["blocks"], "has_more": False}

    def drive(self, file_id):
        return DRIVE[file_id]


class CareerTest(unittest.TestCase):
    def setUp(self):
        self.readers = Readers()
        self.records, self.links, self.failed = career.rows(self.readers, LISTING)
        self.by_kind = {}
        for r in self.records:
            self.by_kind.setdefault(r["kind"], []).append(r)

    def names(self, kind):
        return sorted(r.get("name", "") for r in self.by_kind.get(kind, []))

    def test_only_personal_load_rows_are_read_and_failures_are_named(self):
        sources = {r["source"] for r in self.records} | {link["source"] for link in self.links}
        self.assertEqual(sources, {"notion:aaa", "notion:bbb", "drive:cv1", "drive:mx1"})
        self.assertEqual(
            sorted(self.failed), ["drive:bad", "notion:ccc"]
        )  # pages below a page are read; unreadable ones named
        self.assertFalse([c for c in self.readers.calls if "txt" in c or "bz" in c or "xyz" in c])

    def test_ids_are_v7s_and_one_employer_is_one_record(self):
        company = career._key("co", "Acme Widgets")
        self.assertEqual(career._key("co", "Acme Widgets Ltd"), company)
        ids = [r["id"] for r in self.by_kind["Company"]]
        self.assertEqual(ids.count(f"Personal/Company:{company}"), 1)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(career._key("skill", career._term("C++")), career._key("skill", "c plus plus"))

    def test_one_job_is_one_experience_and_career_evidence_wins(self):
        lead = [r for r in self.by_kind["Experience"] if r["name"] == "Platform move"]
        self.assertEqual(len(lead), 1)  # the CV's "Lead" at the same company names no program: the same job
        self.assertEqual((lead[0]["dates"], lead[0]["source"]), ("2019-2022", "notion:aaa"))
        self.assertEqual(lead[0]["source_version"], "2026-12-01")
        proofs = {link["dst"] for link in self.links if link["type"] == "SUPPORTED_BY" and link["src"] == lead[0]["id"]}
        self.assertEqual(len(proofs), 2)  # its own evidence and the CV's
        self.assertNotIn("Cut release time by 40%", self.names("Outcome"))  # no second fact from the weaker source
        self.assertEqual(len(self.by_kind["Experience"]), 3)

    def test_tables_blocks_and_cv_sections(self):
        self.assertIn("Cut release time by half", self.names("Outcome"))
        self.assertIn("Wrote weekly reports", self.names("Outcome"))
        self.assertIn("Led a budget review for 5 people", self.names("Outcome"))  # the word budget alone stays
        self.assertEqual(self.names("Company"), ["Acme Widgets Ltd", "Beta Works", "Rich Co"])
        self.assertEqual({link["type"] for link in self.links}, {"AT", "DEMONSTRATES", "LED_TO", "SUPPORTED_BY"})
        rich = next(r for r in self.by_kind["Experience"] if r["name"] == "Big bet")
        self.assertEqual(rich["scale"], "9 people, budget owner")

    def test_only_stated_skills_and_matrix_evidence(self):
        self.assertEqual(self.names("Skill"), ["C++", "Go", "Python", "Rust", "Welding", "Zig"])
        rust = next(r for r in self.by_kind["Skill"] if r["name"] == "Rust")
        self.assertEqual(len([x for x in self.links if x["src"] == rust["id"] and x["type"] == "SUPPORTED_BY"]), 1)
        welding = next(r for r in self.by_kind["Skill"] if r["name"] == "Welding")
        self.assertEqual([x for x in self.links if x["src"] == welding["id"]], [])

    def test_unreviewed_rows_unclear_jobs_and_actual_private_values_are_left_out(self):
        text = repr((self.records, self.links)).lower()
        for word in ("draft co", "never reviewed", "unclear employer", "$2m", "oak street", "jane@", "555"):
            self.assertNotIn(word, text)
        self.assertEqual(career._ok("call +44 20 " + "7946 0958"), "")
        self.assertEqual(career._ok("fee of £" + "500"), "")
        self.assertEqual(career._ok("passport no " + "X1234567"), "")
        same = "budget and revenue for 5 people to drive"
        self.assertEqual(career._ok(same), same)
        self.assertEqual(career._ok("passport office liaison"), "passport office liaison")

    def test_shapes_follow_the_contract(self):
        for r in self.records:
            self.assertIn(r["kind"], contract.KINDS)
            self.assertEqual((r["ws"], r["id"]), ("Personal", f"Personal/{r['kind']}:{r['key']}"))
            self.assertTrue(r["source"] and r["source_version"])
        ids = {r["id"] for r in self.records}
        for link in self.links:
            self.assertIn(link["type"], contract.LINKS)
            self.assertTrue(link["src"] in ids and link["dst"] in ids)

    def test_same_hash_as_v7_when_it_is_installed(self):
        try:
            from lifeos.platform.graph import graph_life_key as v7
        except ImportError:
            self.skipTest("V7 is not installed here")
        for text in ("The Acme Widgets Ltd", "C++", "R&D Lab, Inc."):
            self.assertEqual(career._key("co", career._term(text)), v7.key("co", v7.term(text)))
        self.assertEqual(career._id_key("experience", "AB-cd"), v7.id_key("experience", "AB-cd"))


if __name__ == "__main__":
    unittest.main()
