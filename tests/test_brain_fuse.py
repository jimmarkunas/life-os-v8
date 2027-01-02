"""Made-up rows for preserving semantic answers while admitting a lexical match."""

import unittest

from brain import text


def passage(ref, score, body=None):
    return {
        "_id": (ref, "section"),
        "ref": ref,
        "title": ref,
        "heading": "",
        "text": body or ref,
        "more": False,
        "score": score,
    }


class BlendSafety(unittest.TestCase):
    def test_word_rank_overlap_does_not_eject_the_best_meaning_answers(self):
        meaning = [passage("best", 0.95), passage("next", 0.93), passage("third", 0.80),
                   passage("fourth", 0.79), passage("fifth", 0.78), passage("sixth", 0.77),
                   passage("seventh", 0.76)]
        words = [passage("third", 1.0), passage("fifth", 1.0), passage("sixth", 1.0),
                 passage("seventh", 1.0)]

        found = text._fuse(meaning, words, 4)

        self.assertTrue({"best", "next", "third"}.issubset({p["ref"] for p in found}))

    def test_word_only_match_can_add_a_passage_without_ejecting_top_meaning(self):
        meaning = [passage("best", 0.95), passage("next", 0.85), passage("third", 0.65),
                   passage("fourth", 0.50)]
        words = [passage("word-match", 1.0)]

        found = text._fuse(meaning, words, 4)

        refs = {p["ref"] for p in found}
        self.assertTrue({"best", "next", "third", "word-match"}.issubset(refs))


if __name__ == "__main__":
    unittest.main()
