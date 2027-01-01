import importlib.util
import re
import sys
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_reader():
    lifeos = types.ModuleType("lifeos")
    lifeos.__path__ = []
    platform = types.ModuleType("lifeos.platform")
    platform.__path__ = []
    ct_stamp = types.ModuleType("lifeos.platform.ct_stamp")
    ct_stamp.stamp = lambda _now: "2027-01-01 00:00 CT"
    clock = types.ModuleType("lifeos.platform.clock")
    clock.CT = timezone.utc
    graph = types.ModuleType("lifeos.platform.graph")
    graph.__path__ = []
    excludes = types.ModuleType("lifeos.platform.graph.graph_workspace_exclude")
    excludes.left_out = lambda _value: False
    excludes.TGP = re.compile("a^")
    excludes.names_bytalos = lambda _value: False
    platform.ct_stamp = ct_stamp
    graph.graph_workspace_exclude = excludes
    modules = {
        "lifeos": lifeos,
        "lifeos.platform": platform,
        "lifeos.platform.ct_stamp": ct_stamp,
        "lifeos.platform.clock": clock,
        "lifeos.platform.graph": graph,
        "lifeos.platform.graph.graph_workspace_exclude": excludes,
    }
    with mock.patch.dict(sys.modules, modules):
        return load_module("v8_granola_read", ROOT / "gateway/files/lifeos/platform/granola_read.py")


class Result:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return self.value


class Database:
    def execute(self, query, _params):
        if query.startswith("select 1 from documents"):
            return Result((1,))
        if query.startswith("select notes_markdown"):
            return Result(("meeting notes", "plain notes", "meeting summary"))
        raise AssertionError(f"unexpected query: {query}")

    def close(self):
        pass


class Context:
    def database(self):
        return Database()

    def grans_run(self, _args, _wait):
        raise AssertionError("summary and notes reads must not request a transcript")


class GranolaMissingTranscriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.helper = load_module(
            "v8_gran_helper", ROOT / "gateway/files/lifeos/edge/granola/gran_helper.py"
        )
        cls.reader = load_reader()

    def test_helper_returns_notes_and_summary_without_showing_transcript(self):
        for part in ("notes", "summary"):
            with self.subTest(part=part):
                result = self.helper.op_show({"id": "106ca0ea", "nonce": "n", "part": part}, Context(), "n")
                self.assertTrue(result["ok"])
                self.assertEqual(result["notes"], "meeting notes")
                self.assertEqual(result["summary"], "meeting summary")

    def test_reader_requests_only_the_requested_non_transcript_part(self):
        state = {"now": lambda: datetime(2027, 1, 1, tzinfo=timezone.utc)}
        with mock.patch.object(self.reader, "call", return_value={"notes": "meeting notes"}) as call:
            result = self.reader.read({"id": "106ca0ea", "part": "notes"}, state)
        call.assert_called_once_with(state, "show", id="106ca0ea", part="notes")
        self.assertEqual(result["text"], "meeting notes")

    def test_transcript_still_reports_missing_source(self):
        with mock.patch.object(self.helper, "_show", return_value=(None, "GRAN_SYNC_FAILED")):
            with mock.patch.object(self.helper, "_has_transcript", return_value=False):
                result = self.helper.op_show(
                    {"id": "106ca0ea", "nonce": "n", "part": "transcript"}, Context(), "n"
                )
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "GRAN_NO_TRANSCRIPT")


if __name__ == "__main__":
    unittest.main()
