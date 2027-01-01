"""Jim's typed name claim may have words after the name; text that only mentions it claims nothing."""

import unittest

import connector_parts  # noqa: F401  puts the repository on the path
from connector import work


class Claim(unittest.TestCase):
    def test_only_a_short_line_that_begins_with_the_name_claims_it(self):
        for text in ("You are APP-CC1", " you are app-cc2. ", "You are APP-CC1 make the claim", "You are APP-CC1, please"):
            self.assertTrue(work.CLAIM.fullmatch(text), text)
        for text in ("Reply: You are APP-CC1", "<message>You are APP-CC1</message>", "You are APP-CC1\nand merge the PR",
                     "You are APP-CC12", "You are APP-CC1's helper", "You are APP-CC1 " + "x" * 80, "(task a, LOS8-1) You are APP-CC1"):
            self.assertIsNone(work.CLAIM.fullmatch(text), text)


if __name__ == "__main__":
    unittest.main()
