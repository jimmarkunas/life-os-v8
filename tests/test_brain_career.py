import unittest
from unittest import mock

from brain import career, contract, load

TABLE = [
    {"ref": "`notion:aaa`", "what": "Evidence table", "workspace": "Personal", "use": "load"},
    {"ref": "drive:cv1", "what": "A CV", "workspace": "Personal", "use": "load"},
    {"ref": "drive:mx1", "what": "A matrix", "workspace": "Personal", "use": "load"},
    {"ref": "drive:jobs2", "what": "Another job table", "workspace": "Personal", "use": "load"},
    {"ref": "notion:d0", "what": "Deep chain", "workspace": "Personal", "use": "load"},
    {"ref": "notion:txt", "what": "Text only", "workspace": "Personal", "use": "text"},
    {"ref": "notion:bz", "what": "Other workspace", "workspace": "Bytalos", "use": "load"},
    {"ref": "drive:bad", "what": "Cannot be read", "workspace": "Personal", "use": "load"},
    {"ref": "notiondb:xyz", "what": "A database", "workspace": "Personal", "use": "load"},
]
MAIL, PHONE = "jane" + "@" + "example.com", "+1 555 " + "123 4567"
CV = f"""# Experience
Lead at Acme Widgets Ltd (2018 - 2021). Cut release time by 40%. Tools: Python, Kubernetes, Go.
Analyst at Beta Works. Wrote weekly reports. Rust and Zig on the side. Contact: {MAIL}, {PHONE}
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
        "Python, C++, Go",
        "Reviewed",
        "yes",
        "2019-2022",
        "Case note",
        "",
    ],
    ["Never reviewed", "Draft Co", "", "Draft work", "", "Draft", "yes", "", "", ""],
    [
        "Saved 5 million dollars",
        "Rich Co",
        "Head",
        "Big bet",
        "Rust",
        "Reviewed",
        "yes",
        "2015 2016 2017 2018",
        "",
        "9 people, budget owner",
    ],
]
SHEET = (
    "[Jobs, header] Company | Title | Dates | Outcome | Skills | Source links\n"
    "[Jobs, row 2] Acme Widgets Ltd | Lead |  | Trained a team | Kubernetes | Team note\n"  # same job: no dates, no program
    "[Jobs, row 3] Acme Widgets Ltd | Lead | 2010-2012 | Early work | | \n"  # other dates: another job
    "[Jobs, row 4] Beta Works | Analyst | 2015-2018 | Wrote weekly reports | | \n"
    "[Jobs, row 5] Gamma Labs | Analyst | 2016-2017 | Paid 150,000 a year, from Austin, TX 78701 | | \n"
)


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
    },
    "bbb": {
        "title": "Child",
        "edited": "2026-11-02T00:00:00Z",
        "blocks": [block("paragraph", "Zig, Go"), block("child_page", id="ccc")],
    },
    **{
        f"d{i}": {"title": "Chain", "edited": "2026-11-02", "blocks": [block("child_page", id=f"d{i + 1}")]}
        for i in range(4)
    },
}
TABLES = {"t1": [table_row(HEAD)] + [table_row(r) for r in JOBS]}
DRIVE = {
    "cv1": {"title": "CV six", "edited": "2026-12-20", "text": CV},
    "mx1": {"title": "Matrix", "text": "[Skills, header] Skill | Evidence\n[Skills, row 2] Rust | Public repo\n[Skills, row 3] Welding | "},
    "jobs2": {"title": "Jobs", "edited": "2026-12-22", "text": SHEET},
}  # fmt: skip


class Readers:
    def __init__(self):
        self.calls = []

    def today(self):
        return "2026-12-29"

    def notion(self, path, body=None):
        self.calls.append(path)
        kind, _, rest = path.partition("/")
        ident = rest.split("/")[0].split("?")[0]
        if kind == "data_sources":
            return {"properties": {}}  # a database that career.py does not know
        if kind == "pages":
            title = [{"plain_text": PAGES[ident]["title"]}]
            return {
                "last_edited_time": PAGES[ident]["edited"],
                "properties": {"Name": {"type": "title", "title": title}},
            }
        if ident in TABLES:  # a table's rows come in two pages
            first = "start_cursor" not in path
            return {
                "results": TABLES[ident][:2] if first else TABLES[ident][2:],
                "has_more": first,
                "next_cursor": "c2",
            }
        if ident not in PAGES:
            raise OSError("down")
        return {"results": PAGES[ident]["blocks"], "has_more": False}

    def drive(self, file_id):
        return DRIVE[file_id]


class CareerTest(unittest.TestCase):
    def setUp(self):
        self.readers = Readers()
        self.records, self.links, self.failed = career.rows(self.readers, TABLE)
        self.by_kind, self.ids = {}, {}
        for r in self.records:
            self.by_kind.setdefault(r["kind"], []).append(r)
            self.ids[f"{r['ws']}/{r['kind']}:{r['key']}"] = r

    def names(self, kind):
        return sorted(r.get("name", "") for r in self.by_kind.get(kind, []))

    def proofs(self, record):
        rid = next(i for i, r in self.ids.items() if r is record)
        return {self.ids[x["dst"]]["ref"] for x in self.links if x["src"] == rid and x["type"] == "SUPPORTED_BY"}

    def test_only_personal_load_rows_are_read_and_failures_are_named(self):
        sources = {r["source"] for r in self.records} | {x["source"] for x in self.links}
        self.assertEqual(sources, {"notion:aaa", "notion:bbb", "drive:cv1", "drive:mx1", "drive:jobs2"})
        self.assertEqual(
            sorted(self.failed), ["drive:bad", "notion:ccc", "notion:d4"]
        )  # unreadable, and cut off by the depth limit
        self.assertFalse([c for c in self.readers.calls if "txt" in c or "bz" in c or "xyz/" in c])

    def test_a_malformed_database_page_fails_the_source(self):
        class MalformedDatabase:
            def __init__(self):
                self.calls = []

            def today(self):
                return "2027-01-01"

            def notion(self, path, body=None):
                self.calls.append((path, body))
                if body and body.get("start_cursor"):
                    return {"results": [{"id": "page-2", "properties": {
                        "Name": {"type": "title", "title": [{"plain_text": "Later row"}]},
                        "Tag": {"type": "select", "select": {"name": "Skill"}},
                    }}], "has_more": False}
                return {"has_more": True, "next_cursor": "next"}

        readers = MalformedDatabase()
        with mock.patch.object(career.load, "_kind", return_value="skills"):
            skills, jobs, failed = career._databases(readers, listing("notiondb:skills"))

        self.assertEqual((skills, jobs), ([], []))
        self.assertEqual(failed, [career.load.CAREER["skills"]])
        self.assertEqual(len(readers.calls), 1)

    def test_facts_come_only_from_tables_never_from_prose(self):
        self.assertEqual(
            self.names("Skill"), ["C++", "Go", "Kubernetes", "Python", "Rust", "Welding"]
        )  # Zig is only in prose
        self.assertNotIn("Cut release time by 40%", self.names("Outcome"))
        self.assertEqual(self.names("Company"), ["Acme Widgets Ltd", "Beta Works", "Gamma Labs", "Rich Co"])

    def test_prose_is_one_evidence_that_supports_exact_names_only(self):
        evidence = [r for r in self.by_kind["Evidence"] if r["ref"] == "drive:cv1"]
        self.assertEqual([r["name"] for r in evidence], ["CV six"])
        by_name = {r["name"]: r for r in self.by_kind["Skill"]}
        self.assertIn("drive:cv1", self.proofs(by_name["Python"]))
        self.assertIn("drive:cv1", self.proofs(by_name["Kubernetes"]))
        self.assertNotIn("drive:cv1", self.proofs(by_name["C++"]))  # fewer than 3 letters, and not in the text
        self.assertNotIn("drive:cv1", self.proofs(by_name["Go"]))  # 2 letters
        self.assertNotIn("drive:cv1", self.proofs(by_name["Welding"]))
        acme = next(r for r in self.by_kind["Experience"] if r["name"] == "Platform move")
        self.assertIn("drive:cv1", self.proofs(acme))

    def test_same_job_merges_keeps_both_sides_and_different_dates_make_two(self):
        acme = [r for r in self.by_kind["Experience"] if "dates" in r and "2019" in r["dates"]]
        self.assertEqual(len(acme), 1)  # the sheet's row has no dates and no program: the same job
        self.assertEqual(
            (acme[0]["name"], acme[0]["dates"], acme[0]["source"]), ("Platform move", "2019-2022", "notion:aaa")
        )
        self.assertIn("Cut release time by half", self.names("Outcome"))
        self.assertIn("Trained a team", self.names("Outcome"))  # both sides' outcomes stay
        self.assertTrue({"Python", "Kubernetes"} <= set(self.names("Skill")))
        other = [r for r in self.by_kind["Experience"] if r.get("dates") == "2010-2012"]
        self.assertEqual(len(other), 1)  # other dates: another job
        self.assertEqual(len(self.by_kind["Experience"]), 5)

    def test_amounts_addresses_and_phones_are_skipped_but_dates_are_not_phones(self):
        text = repr((self.records, self.links)).lower()
        for word in ("draft co", "never reviewed", "5 million", "150,000", "austin", "jane@", "555"):
            self.assertNotIn(word, text)
        rich = next(r for r in self.by_kind["Experience"] if r["name"] == "Big bet")
        self.assertEqual(rich["dates"], "2015 2016 2017 2018")
        self.assertEqual(rich["scale"], "9 people, budget owner")  # the word budget alone stays
        self.assertEqual(career._ok("call +44 20 " + "7946 0958"), "")
        self.assertEqual(career._ok("paid 150,000 a year"), "")
        self.assertEqual(career._ok("lives in Austin, TX " + "78701"), "")
        self.assertEqual(career._ok("shipped 10 releases a month"), "shipped 10 releases a month")

    def test_records_have_no_id_and_a_date_is_always_known(self):
        for r in self.records:
            self.assertNotIn("id", r)
            self.assertIn(r["kind"], contract.KINDS)
            self.assertEqual(r["ws"], "Personal")
            self.assertRegex(r["source_version"], r"^\d{4}-\d\d-\d\d$")
        self.assertEqual(
            next(r for r in self.by_kind["Evidence"] if r["ref"] == "drive:mx1")["source_version"], "2026-12-29"
        )
        for x in self.links:
            self.assertIn(x["type"], contract.LINKS)
            self.assertTrue(x["src"] in self.ids and x["dst"] in self.ids)
            self.assertEqual(x["basis"], "confirmed")

    def test_same_hash_as_v7_when_it_is_installed(self):
        try:
            from lifeos.platform.graph import graph_life_key as v7
        except ImportError:
            self.skipTest("V7 is not installed here")
        for text in ("The Acme Widgets Ltd", "C++", "R&D Lab, Inc."):
            self.assertEqual(career._key("co", career._term(text)), v7.key("co", v7.term(text)))
        self.assertEqual(career._id_key("evidence", "AB-cd"), v7.id_key("evidence", "AB-cd"))


class Small:
    """Made-up readers: one Notion page per name, one sheet per file, all under one listing."""

    def __init__(self, blocks=None, sheets=None, pages=None):
        self.blocks, self.sheets, self.pages, self.calls = blocks or {}, sheets or {}, pages or {}, []

    def today(self):
        return "2026-12-29"

    def notion(self, path, body=None):
        self.calls.append(path)
        kind, _, rest = path.partition("/")
        ident = rest.split("/")[0].split("?")[0]
        if kind == "pages":
            title = [{"plain_text": self.pages.get(ident, "Page")}]
            return {"last_edited_time": "2026-12-01", "properties": {"Name": {"type": "title", "title": title}}}
        out = self.blocks[ident]
        return out(path) if callable(out) else {"results": out, "has_more": False}

    def drive(self, file_id):
        return {"title": "Sheet", "edited": "2026-12-20", "text": self.sheets[file_id]}


def listing(*refs):
    return [{"ref": r, "what": "x", "workspace": "Personal", "use": "load"} for r in refs]


def grid(kind, head, *rows):
    out = [{"id": "t", "type": "table", "table": {}, "has_children": True}]
    return out, {"t": [table_row(head)] + [table_row(r) for r in rows]}


class Tables(Small):
    def __init__(self, head, *rows, prose="", **more):
        blocks, tabs = grid("job", head, *rows)
        super().__init__(blocks={"p": blocks + ([block("paragraph", prose)] if prose else []), **tabs}, **more)


def run(readers, *refs):
    recs, links, failed = career.rows(readers, listing(*refs))
    by = {}
    for r in recs:
        by.setdefault(r["kind"], []).append(r)
    return by, links, failed


class FixTest(unittest.TestCase):
    def test_placeholders_are_empty_and_links_keep_scheme_host_path(self):
        by, _, _ = run(
            Tables(
                ["Employer", "Role", "Dates", "Outcome", "Skills"],
                ["N/A", "Lead", "2019", "Won", "Go Lang"],
                ["Acme Co", "Various", "TBD", "Self-employed", "Confidential, Tools"],
            ),
            "notion:p",
        )
        self.assertEqual([r["name"] for r in by["Company"]], ["Acme Co"])  # a placeholder employer is no job
        exp = by["Experience"][0]
        self.assertNotIn("dates", exp)
        self.assertEqual([r["name"] for r in by.get("Outcome", [])], [])
        self.assertEqual([r["name"] for r in by["Skill"]], ["Tools"])
        url = career._ok("see https://user:pw@Example.org:8080/a/b?token=1#frag ok")
        self.assertEqual(url, "see https://example.org:8080/a/b ok")

    def test_a_table_needs_an_employer_and_a_job_column_and_blank_employer_takes_the_row_above(self):
        clients = Tables(["Client", "Employer"], ["x", "Acme Co"], ["y", "Beta Co"])
        self.assertEqual(run(clients, "notion:p")[0].get("Experience"), None)
        only = Tables(["Employer", "Outcome"], ["Acme Co", "Won"])
        self.assertEqual(run(only, "notion:p")[0].get("Experience"), None)
        by, _, _ = run(
            Tables(
                ["Employer", "Role", "Program", "Skills"],
                ["Acme Co", "Lead", "A", "Go"],
                ["", "", "B", ""],
                ["", "", "", ""],
            ),
            "notion:p",
        )
        self.assertEqual(sorted(r["name"] for r in by["Experience"]), ["A", "B"])
        self.assertEqual([r["name"] for r in by["Company"]], ["Acme Co"])

    def test_prose_supports_an_outcome_by_its_own_text_and_an_experience_by_employer_and_role(self):
        head = ["Employer", "Role", "Outcome"]
        rows = [
            ["Acme Co", "Lead", "Cut cost by half"],
            ["Beta Co", "Analyst", "Grew sales"],
            ["Gamma Co", "Chief", "x"],
        ]
        prose = "Lead at Acme Co. Also cut cost by half. beta co lowercase. Analyst role. Gamma Co only."
        readers = Tables(head, *rows)
        readers.blocks["q"] = [block("paragraph", prose)]
        by, links, _ = run(readers, "notion:p", "notion:q")
        ids = {f"Personal/{r['kind']}:{r['key']}": r for r in sum(by.values(), [])}
        seen = {
            ids[x["src"]]["name"] for x in links if x["type"] == "SUPPORTED_BY" and ids[x["dst"]]["ref"] == "notion:q"
        }
        self.assertEqual(
            seen, {"Lead", "Cut cost by half"}
        )  # Beta: employer not case-exact; Gamma: no role; Grew sales not

    def test_a_sheet_with_a_title_line_and_a_tab_without_a_header(self):
        sheets = {
            "s": "[T, row 1] My jobs\n[T, row 2] Employer | Role | Dates\n[T, row 3] Acme Co | Lead | 2019\n"
            "[U, row 1] notes about Acme Co\n[U, row 2] more notes | here",
            "n": "[T, row 1] just words about Acme Co\n[T, row 2] more",
        }
        by, _, failed = run(Small(sheets=sheets), "drive:s", "drive:n")
        self.assertEqual([r["name"] for r in by["Company"]], ["Acme Co"])
        self.assertEqual(failed, [])
        self.assertEqual(sorted(r["ref"] for r in by["Evidence"]), ["drive:n", "drive:s"])

    def test_a_listing_with_more_pages_but_no_cursor_or_too_many_pages_or_deep_nesting_fails(self):
        def stuck(path):
            return {"results": [block("paragraph", "x")], "has_more": True}

        def endless(path):
            return {"results": [block("paragraph", "x")], "has_more": True, "next_cursor": "c"}

        deep = {"id": "e", "type": "toggle", "toggle": {"rich_text": []}, "has_children": True}
        nest = Small(blocks={"a": stuck, "b": endless, "c": [deep], "e": [deep]})
        _, _, failed = run(nest, "notion:a", "notion:b", "notion:c")
        self.assertEqual(sorted(failed), ["notion:a", "notion:b", "notion:c"])
        self.assertEqual(len([c for c in nest.calls if c.startswith("blocks/b")]), 50)

    def test_each_name_is_tested_once_per_text(self):
        rows = [["Acme Co", "Lead"], ["Acme Co", "Lead"], ["Acme Co", "Lead", "x"][:2]]
        readers = Tables(["Employer", "Role"], *rows)
        readers.blocks["q"] = [block("paragraph", "Lead at Acme Co.")]
        calls = []
        real = career._says
        career._says = lambda text, name, exact=False: calls.append((name, exact)) or real(text, name, exact)
        try:
            by, links, _ = run(readers, "notion:p", "notion:q")
        finally:
            career._says = real
        self.assertEqual(len(by["Experience"]), 1)
        self.assertTrue(calls)
        self.assertEqual(len(calls), len(set(calls)))


class RealSheetShapes(unittest.TestCase):
    def test_a_section_with_dates_is_an_employer_and_any_other_section_is_no_job(self):
        text = "\n".join((
            "[Work, header] Section | Engagement | Titles (T) | Scope (S) | Outcomes (O)",
            "[Work, row 2] Made Up Group (MUG), March 2023 to present | Kite | Lead | 13 teams | $10M; from 180 to 120 days",
            "[Work, row 3] Sail Shop, June 2016 to Sept 2018",
            "[Work, row 4] Other work | Boat | Captain | | won a cup",
            "[Work, row 5] Rope Co, 2011 to 2012 | Net | Maker | | see http://[abc/ and https://a.example:x/y",
            "[Work, row 6]  | Float | Maker",
            "[Skills List, header] Category | Term",
            "[Skills List, row 2] Tools | Knots",
        ))  # fmt: skip
        readers = mock.Mock(drive=lambda _: {"title": "T", "edited": "2026-12-27", "text": text}, today=lambda: "2026-12-29")
        got = career.rows(readers, [{"ref": "drive:abc", "workspace": "Personal", "use": "load", "what": ""}])[0]
        names = sorted((r["kind"], r.get("name", "")) for r in got if r["kind"] != "Evidence")
        self.assertEqual(names, [("Company", "Made Up Group"), ("Company", "Rope Co"), ("Company", "Sail Shop"),
                                 ("Experience", ""), ("Experience", "Float"), ("Experience", "Kite"), ("Experience", "Net"),
                                 ("Outcome", "from 180 to 120 days"), ("Outcome", "see and"), ("Skill", "Knots")])  # fmt: skip


def cell(kind, value):
    return {"type": kind, kind: {"name": value} if kind == "select" else [{"plain_text": value}]}


SKILLS = [("Kite & Rope Making", "Skill"), ("Sail Engineering", "Skill"), ("Boat Management", "Skill"), ("Kite Net", "Tools"),
          ("Rapid", "Tools"), ("Welding", "Skill"), ("Knots", "Skill"), ("My boat", "Project")]  # fmt: skip
EVIDENCE = [  # employer, role, program, outcomes, skills, may be used
    ("Acme Co", "Senior Boat Manager", "Harbour", "Built on KiteNet", "Jib; knots", True),
    ("Beta Co", "Solutions Engineer", "Mast", "Saw rapid growth. Welders hired", "", True),
    ("Draft Co", "Sail Engineer", "Secret", "", "", False),
]


class Databases(Small):
    down = ()

    def notion(self, path, body=None):
        ident = path.split("/")[1]
        if not path.startswith("data_sources/"):
            return super().notion(path, body)
        if ident in self.down:
            raise OSError("down")
        columns = load.SHAPES["skills" if ident == "s" else "evidence"]
        if not path.endswith("/query"):
            return {"properties": dict.fromkeys(columns, {})}
        if ident == "s":
            rows = [{"Name": cell("title", n), "Tag": cell("select", t)} for n, t in SKILLS]
        else:
            heads = ("Employer or client", "Role and level", "Programs delivered", "Outcomes", "Systems and tools")
            rows = [{**{h: cell("rich_text", v) for h, v in zip(heads, r, strict=False)}, "ok": r[5]} for r in EVIDENCE]
        return {"results": [{"id": f"{ident}-{n}", "last_edited_time": "2026-12-02T", "properties": {k: v for k, v in r.items() if k != "ok"},
                             "ok": r.get("ok")} for n, r in enumerate(rows)], "has_more": False}  # fmt: skip


class ClaimedSkills(unittest.TestCase):
    def rows(self, readers=None):
        head = ["Employer", "Role", "Dates", "Outcome", "Skills"]
        blocks, tabs = grid("job", head, ["Gamma Co", "Kite Lead", "2019", "Made ropes", "Welding"])
        readers = readers or Databases(blocks={"p": blocks, **tabs})
        with mock.patch.object(load, "vetted", lambda page, day: page["ok"]):
            return run(readers, "notion:p", "notiondb:s", "notiondb:e")

    def test_each_claimed_skill_is_linked_to_the_jobs_that_name_it(self):
        by, links, failed = self.rows()
        self.assertEqual(failed, [])
        ids = {f"Personal/{r['kind']}:{r['key']}": r.get("name") for r in sum(by.values(), [])}
        self.assertEqual({r["name"] for r in by["Skill"] if r.get("claimed") == "yes"}, {n for n, t in SKILLS if t != "Project"})
        self.assertNotIn("Draft Co", ids.values())
        self.assertIn(career._id_key("experience", "e-0"), [r["key"] for r in by["Experience"]])  # V7's id: one record in both areas
        found = {(ids[x["src"]], ids[x["dst"]], x["basis"]) for x in links if x["type"] == "DEMONSTRATES"}
        self.assertEqual(found, {
            ("Kite Lead", "Kite & Rope Making", "inferred"), ("Kite Lead", "Welding", "confirmed"),
            ("Harbour", "Boat Management", "inferred"), ("Harbour", "Kite Net", "inferred"), ("Harbour", "Knots", "confirmed"),
            ("Mast", "Welding", "inferred"),
        })  # no job for Sail Engineering (a Solutions Engineer is another job) nor for Rapid ("rapid growth")  # fmt: skip

    def test_names_match_by_part_spacing_and_ending_but_not_by_a_wide_or_other_word(self):
        same = [("Boat Management", "Boat Manager"), ("Kites & Ropes", "moved to a rope"), ("Kite Net", "KiteNet"),
                ("Team & Boat Management", "Team Manager, North"), ("Boat Strategy", "boat strategies"), ("QX & Robots", "QX pilots"),
                ("Harbour Automation", "saw harbour automated"),
                ("Rope & QXR’s", "a QXR plan"), ("Harbour Architecture", "Harbour Architect"), ("Founder", "co-founder")]  # fmt: skip
        other = [("Sales Engineering", "Solutions Engineer"), ("Team & Boat Management", "a team"), ("Marketing", "new markets"),
                 ("Boat Management", "Boat Marketing Manager"), ("Boat Sales", "a boat. Sales grew"), ("QX & Robots", "qx"), ("Founder", "found a boat")]  # fmt: skip
        for expected, pairs in ((True, same), (False, other)):
            for name, text in pairs:
                self.assertEqual(career._named(career._names(name), False, text), expected, (name, text))

    def test_a_table_that_cannot_be_read_is_named_and_the_claims_it_gave_stay(self):
        readers = Databases(blocks={"p": []})
        readers.down = ("s",)
        self.assertEqual(self.rows(readers)[2], ["notion:skills-and-tools"])
        held = {"kind": "Skill", "claimed": "yes", "source": "notion:skills-and-tools"}
        records, _ = load._merge({"drive:x": ({"a": {"kind": "Skill", "source": "drive:x"}}, {})}, ({"a": held}, {}))
        self.assertEqual(records["a"], held)


if __name__ == "__main__":
    unittest.main()
