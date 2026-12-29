import hashlib
import types
import unittest

from brain import load
from brain.contract import AREA_V8


def _h(*parts):
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


class Area:
    """A made-up area: what apply was given, and what the area held before."""

    def __init__(self, nodes=None, links=None):
        self.nodes, self.links, self.applied = nodes or {}, links or {}, None

    def read_area(self, ns):
        assert ns == AREA_V8
        return self.nodes, self.links, 0


def fake(area):
    def apply(client, ns, nodes, links):
        client.applied = (ns, nodes, links)
        return {"written": len(nodes)}

    return types.SimpleNamespace(
        record_id=lambda n: f"{n['ws']}/{n['kind']}:{n['key']}",
        link_id=lambda e: (
            f"{e['ws']}/{e['type']}|{e['src']}|{e['dst']}|{e['true_from']}|{e['source']}"
        ),
        apply=apply,
        area=lambda driver: area,
        id_key=lambda kind, ident: _h("id", kind, str(ident)),
        key=lambda kind, text: _h("key", kind, str(text).lower()),
        term=lambda text: text,
    )


def epic(key, active=True, own=False):
    return {
        "key": key,
        "type": "Epic",
        "summary": "Epic " + key,
        "status": "In Progress",
        "active": active,
        "own": own,
    }


def issue(key, epic_key, **kw):
    return {
        "key": key,
        "type": "Task",
        "summary": "Do " + key,
        "status": "To Do",
        "open": True,
        "epic": epic_key,
        **kw,
    }


READERS = {
    "companies": lambda: [
        {
            "name": "Acme Labs",
            "visa_route": "Sponsor; Global Talent",
            "search_tier": "1",
            "markets": "UK, DE",
            "industry": "Robotics",
        },
        {"name": "", "industry": "x"},
    ],
    "jira": lambda: [
        epic("BAD-1"),
        epic("BAD-2", own=True),
        epic("BAD-3", active=False),
        issue("BAD-10", "BAD-1", due="2026-12-30", blocks=["BAD-11"]),
        issue("BAD-11", "BAD-1"),
        issue("BAD-12", "BAD-2", type="Milestone", due="2027-01-05"),
        {**issue("BAD-13", "BAD-1"), "open": False},
        issue("BAD-14", "BAD-3"),
    ],
    "decisions": lambda: [
        {"id": "d1", "title": "Pick a vendor", "day": "2026-12-01", "text": "plain"},
        {"id": "d2", "title": "Pick TGP vendor", "day": "2026-12-02", "text": "plain"},
        {
            "id": "d3",
            "title": "Budget",
            "day": "2026-12-03",
            "text": "Spend $5,000 on tools",
        },
        {"id": "d4", "title": "Fee", "day": "2026-12-03", "text": "costs 300 USD"},
    ],
    "meetings": lambda: [
        {
            "id": "m1",
            "title": "Weekly sync",
            "day": "2026-12-04",
            "people": ["Ann Example", "Bo Example"],
        },
        {
            "id": "m2",
            "title": "TGP review",
            "day": "2026-12-05",
            "people": ["Ann Example"],
        },
        {"id": "m3", "title": "Bytalos planning", "day": "2026-12-06", "people": []},
    ],
}


class LoadTest(unittest.TestCase):
    def rows(self, readers=READERS):
        recs, links = load.rows(readers, "2026-12-29", fake(Area()))
        return {f"{r['ws']}/{r['kind']}:{r['key']}": r for r in recs}, links

    def test_companies(self):
        recs, links = self.rows()
        co = next(r for r in recs.values() if r["kind"] == "Company")
        self.assertEqual(
            (co["visa_route"], co["markets"], co["search_tier"]),
            (["Sponsor", "Global Talent"], ["UK", "DE"], "1"),
        )
        self.assertEqual(
            [e["basis"] for e in links if e["type"] == "IN_INDUSTRY"], ["inferred"]
        )

    def test_jira(self):
        recs, links = self.rows()
        kinds = lambda ws, kind: [
            r["ticket"] for r in recs.values() if r["ws"] == ws and r["kind"] == kind
        ]
        self.assertEqual(kinds("TGP", "Project"), ["BAD-1"])
        self.assertEqual(kinds("Bytalos", "Project"), ["BAD-2"])
        self.assertEqual(
            sorted(kinds("TGP", "Task")), ["BAD-10", "BAD-11"]
        )  # not the closed one, not the retired epic's
        self.assertEqual(kinds("Bytalos", "Commitment"), ["BAD-12"])
        self.assertEqual(
            sorted(e["type"] for e in links if e["source"] == "jira:bad"),
            ["BLOCKS", "PART_OF", "PART_OF", "PART_OF"],
        )

    def test_decisions_and_meetings(self):
        recs, _ = self.rows()
        decisions = {
            r["name"]: r["ws"] for r in recs.values() if r["kind"] == "Decision"
        }
        self.assertEqual(
            decisions, {"Pick a vendor": "Bytalos", "Pick TGP vendor": "TGP"}
        )  # the two with money are out
        meetings = {r["name"]: r["ws"] for r in recs.values() if r["kind"] == "Meeting"}
        self.assertEqual(
            meetings,
            {
                "Weekly sync": "Personal",
                "TGP review": "TGP",
                "Bytalos planning": "Bytalos",
            },
        )
        self.assertEqual(
            len([r for r in recs if "/Person:" in r]), 3
        )  # a person is one record in each workspace

    def test_links_stay_inside(self):
        recs, links = self.rows()
        self.assertTrue(all(e["src"] in recs and e["dst"] in recs for e in links))
        self.assertTrue(
            all(
                e["ws"] == e["src"].split("/")[0] == e["dst"].split("/")[0]
                for e in links
            )
        )

    def test_load_writes_only_v8(self):
        area = Area()
        counts = load.load(None, READERS, v7=fake(area), day="2026-12-29")
        self.assertEqual(area.applied[0], AREA_V8)
        self.assertEqual(counts["held"], [])

    def test_failed_source_keeps_its_rows(self):
        old = {
            "Personal/Company:" + _h("key", "company", "old co"): {
                "kind": "Company",
                "ws": "Personal",
                "key": _h("key", "company", "old co"),
                "source": load.LABELS["companies"],
                "source_version": "2026-12-28",
                "name": "Old Co",
            }
        }
        area = Area(nodes=old)

        def broken():
            raise RuntimeError("secret detail")

        counts = load.load(
            None, {**READERS, "companies": broken}, v7=fake(area), day="2026-12-29"
        )
        self.assertEqual(counts["held"], [load.LABELS["companies"]])
        self.assertEqual(
            counts["failed"], {load.LABELS["companies"]: "SOURCE_UNAVAILABLE"}
        )
        self.assertNotIn("secret", str(counts))
        self.assertIn(
            next(iter(old)),
            {f"{n['ws']}/{n['kind']}:{n['key']}" for n in area.applied[1]},
        )

    def test_caps(self):
        old, load.MAX_RECORDS = load.MAX_RECORDS, 3
        try:
            with self.assertRaises(ValueError):
                self.rows()
        finally:
            load.MAX_RECORDS = old

    def test_extra_failed_source_is_held(self):
        area = Area()
        counts = load.load(
            None,
            READERS,
            extra=[("drive:cv", None, [])],
            v7=fake(area),
            day="2026-12-29",
        )
        self.assertEqual(counts["held"], ["drive:cv"])


if __name__ == "__main__":
    unittest.main()
