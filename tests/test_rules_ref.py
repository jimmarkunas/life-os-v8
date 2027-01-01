"""The rules reference: a complete copy is judged by its canon revision; a cut or edited copy and a stale one say so."""

import importlib.util
import unittest
from pathlib import Path

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("rules_ref", root / "scripts" / "rules_ref.py")
rules_ref = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rules_ref)

BODY = "".join(f"{n}. rule\n" for n in rules_ref.RULES) + "\n<!-- BEGIN GENERATED CANON RULE: REQ-83 -->\nCanon revision: 4d162119\nx\n<!-- END GENERATED CANON RULE: REQ-83 -->\n"


SHA = rules_ref.digest(BODY)


class RulesReference(unittest.TestCase):
    def test_verdicts(self):
        text = rules_ref.build(BODY, "fd6c9a0aa57e", SHA)
        self.assertEqual(rules_ref.judge(text, SHA)[0], "CURRENT")
        self.assertEqual(rules_ref.judge(text, "")[0], "UNVERIFIED")
        self.assertEqual(rules_ref.judge(text, "0" * 64)[0], "STALE")  # the rules changed and the canon revision did not
        self.assertEqual(rules_ref.judge(text.replace("5. rule", "5. Rule"), SHA)[0], "INCOMPLETE")
        self.assertEqual(rules_ref.judge(text.split("---\nNot covered")[0], SHA)[0], "INCOMPLETE")

    def test_cut_or_altered_text_is_not_written(self):
        for body in (BODY.replace("11. rule\n", ""), BODY.replace("1. rule\n", "", 1), BODY.replace("5. rule", "5. reversed"), BODY.split("<!--")[0]):
            with self.assertRaises(SystemExit):
                rules_ref.build(body, "fd6c9a0aa57e", SHA)

    def test_committed_reference_is_whole(self):
        verdict, why = rules_ref.judge((root / "docs" / "assistant-rules.md").read_text(), "")
        self.assertEqual(verdict, "UNVERIFIED", why)


if __name__ == "__main__":
    unittest.main()
