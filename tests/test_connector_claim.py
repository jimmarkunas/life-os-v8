"""Relayed prompt text cannot claim a chat name."""

import unittest

import connector_parts  # noqa: F401  puts the repository on the path
from connector import work


class Claim(unittest.TestCase):
    def test_prompt_claims_are_ignored(self):
        self.assertEqual(work.IDLE, 45 * 60)
        self.assertFalse(hasattr(work, "CLAIM"))


if __name__ == "__main__":
    unittest.main()
