import unittest


class NegativeProof(unittest.TestCase):
    def test_required_check_must_fail(self):
        self.assertTrue(False)
