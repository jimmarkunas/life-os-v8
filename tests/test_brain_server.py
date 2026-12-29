import unittest
from unittest import mock

from brain import server
from brain.contract import Refused


class Server(unittest.TestCase):
    def test_a_long_answer_says_it_is_cut(self):
        whole = {"status": "ok", "rows": [{"name": "x" * 900}] * 100, "total": 100}
        cut = server.fit(whole, "rows")
        self.assertTrue(0 < cut["shown"] == len(cut["rows"]) < 100 and cut["total"] == 100)
        self.assertEqual(server.fit({"rows": [1]}, "rows"), {"rows": [1]})

    def test_no_caller_and_a_broken_source_give_a_fixed_code_only(self):
        with self.assertRaisesRegex(Refused, "NOT_ALLOWED"):
            server.run("brain_map", {}, {"host": object()})
        with mock.patch.object(server.graph, "brain_map", side_effect=RuntimeError("Made-up Person")):
            with self.assertRaises(Refused) as caught:
                server.run("brain_map", {"_client": "made-up"}, {"host": object()})
        self.assertEqual(str(caught.exception), "SOURCE_UNAVAILABLE")
