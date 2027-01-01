import unittest

from brain.context import CONTEXT_VERSION, account, context, unknown_evidence


class ContextContractTests(unittest.TestCase):
    def test_context_has_fixed_versioned_evidence_slots(self):
        evidence = {
            "claim": "A synthetic claim",
            "source": "fixture:source",
            "revision": "r2",
            "date": "2026-12-30",
            "basis": "confirmed",
            "owner": "fixture-owner",
            "conflicts": [{"field": "status", "value": "old", "source": "fixture:other", "date": "2026-12-29"}],
            "missing": ["scope detail"],
            "why_it_matters": "The question depends on scope.",
            "superseded_by": None,
        }

        got = context([evidence], [evidence], [evidence])

        self.assertEqual(got["version"], CONTEXT_VERSION)
        self.assertEqual(set(got), {"version", "claims", "current_goals", "saturn"})
        self.assertEqual(got["claims"][0], evidence)
        self.assertEqual(got["current_goals"][0], evidence)
        self.assertEqual(got["saturn"][0], evidence)

    def test_unknown_is_explicit_and_never_filled_in(self):
        got = unknown_evidence("goal")

        self.assertEqual(got, {
            "claim": "unknown",
            "source": "unknown",
            "revision": "unknown",
            "date": "unknown",
            "basis": "unknown",
            "owner": "unknown",
            "conflicts": [],
            "missing": ["evidence for goal"],
            "why_it_matters": "unknown",
            "superseded_by": None,
        })
        self.assertEqual(context([], [got], [unknown_evidence("Saturn")])["current_goals"], [got])

    def test_rejects_non_contract_fields_and_invalid_basis(self):
        bad = unknown_evidence("claim") | {"undeclared_field": "hidden"}
        with self.assertRaises(ValueError):
            context([bad], [], [])

        bad = unknown_evidence("claim") | {"basis": "probably"}
        with self.assertRaises(ValueError):
            context([bad], [], [])

    def test_date_must_use_exact_year_month_day_format(self):
        bad = unknown_evidence("claim") | {"date": "2026-W01-1"}
        with self.assertRaises(ValueError):
            context([bad], [unknown_evidence("goal")], [unknown_evidence("Saturn")])

    def test_confirmed_basis_requires_known_claim_source_revision_and_date(self):
        bad = unknown_evidence("claim") | {"basis": "confirmed"}
        with self.assertRaises(ValueError):
            context([bad], [unknown_evidence("goal")], [unknown_evidence("Saturn")])

    def test_conflicts_keep_the_d01_07_shape(self):
        bad = unknown_evidence("claim") | {"conflicts": [{"field": "x", "value": "y", "source": "s"}]}
        with self.assertRaises(ValueError):
            context([bad], [], [])

    def test_goals_and_saturn_cannot_be_silently_omitted(self):
        with self.assertRaises(ValueError):
            context([], [], [unknown_evidence("Saturn")])
        with self.assertRaises(ValueError):
            context([], [unknown_evidence("goal")], [])

    def test_superseded_evidence_names_its_replacement(self):
        evidence = {
            "claim": "An older value",
            "source": "fixture:old",
            "revision": "2026-12-21",
            "date": "2026-12-21",
            "basis": "superseded",
            "owner": "fixture:current",
            "conflicts": [],
            "missing": [],
            "why_it_matters": "History remains visible.",
            "superseded_by": {"ref": "fixture:current", "date": "2026-12-30"},
        }
        got = context([evidence], [unknown_evidence("goals")], [unknown_evidence("Saturn")])
        self.assertEqual(got["claims"], [evidence])

    def test_unverified_evidence_is_not_current_confirmation(self):
        evidence = unknown_evidence("uncertain fact") | {"claim": "A passage without an exact record id", "basis": "unverified"}
        got = context([evidence], [unknown_evidence("goals")], [unknown_evidence("Saturn")])
        self.assertEqual(got["claims"], [evidence])

    def test_cut_history_is_still_named_with_its_replacement(self):
        history = [{"ref": f"fixture:old-{n}", "date": "2026-12-21", "superseded_by": {"ref": "fixture:current", "date": "2026-12-30"}}
                   for n in range(7)]
        got = account("brain_search", {"passages": [], "superseded_history": history}, {"passages": []})
        self.assertEqual(got["check"]["superseded"], {"count": 7, "first": [
            {"ref": f"fixture:old-{n}", "date": "2026-12-21", "superseded_by": {"ref": "fixture:current", "date": "2026-12-30"}}
            for n in range(5)
        ]})
        self.assertEqual(got["passages"], [])


if __name__ == "__main__":
    unittest.main()
