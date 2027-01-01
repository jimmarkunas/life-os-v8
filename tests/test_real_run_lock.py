"""The real-data lock, on made-up release folders: what lets a switch through and what stops it."""

import contextlib
import importlib.util
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("real_run_lock", Path(__file__).resolve().parents[1] / "tools" / "real_run" / "lock.py")
lock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lock)
SET = [{"id": str(n), "tool": "brain_find", "args": {"text": f"question {n}"}, "expect": ["blue"], "forbid": ["red"], "page": "notion:a"} for n in range(8)]


class Lock(unittest.TestCase):
    def setUp(self):
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home, self.run = self.top / "home", self.top / "run"
        for folder in (self.home / "records", self.run / "out", self.run / "state" / "brain"):
            folder.mkdir(parents=True)
        (self.home / "questions.json").write_text(json.dumps(SET))
        with contextlib.closing(sqlite3.connect(self.run / "state" / "brain" / "text.sqlite")) as index, index:
            index.execute("CREATE TABLE doc (ref, ws)")
            index.execute("CREATE TABLE passage (ref, ws)")
            index.executemany("INSERT INTO passage VALUES (?, ?)", [("notion:a", "Personal"), ("notion:b", "TGP")])
        self.links = {place: self.top / place / "current" for place in ("gateway", "refresh")}
        for name, value in (("HOME", self.home), ("LINKS", self.links), ("roots", lambda path: path)):  # the owner cannot be root here
            self.enterContext(mock.patch.object(lock, name, value))
        self.old = self.release("gateway", "old")
        self.links["gateway"].symlink_to("releases/old")

    def release(self, place, name, **changed):
        folder = self.top / place / "releases" / name
        for path, text in {"vendor/brain/text.py": "A = 1", "lifeos/platform/brain_host.py": "def f():\n    from lifeos.platform import reader",
                           "lifeos/__init__.py": "", "lifeos/platform/reader.py": "B = 1", "lifeos/buzz/mail.py": "C = 1", **changed}.items():
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_text(text)
        return folder

    def real_run(self, folder, answer="blue", graph=5, starter="VSC-CC1", ids=range(8)):
        with contextlib.redirect_stdout(io.StringIO()):
            lock.prepare(self.run, folder, starter, "VSC-CX2")
            self.assertNotIn("blue", (self.run / "asked.json").read_text())
            (self.run / "out" / "answers.json").write_text(json.dumps({"rows": {"graph": graph, "memories": 2}, "answers": [
                {"id": str(n), "answer": {"status": "partial", "text": answer}} for n in ids for _ in "ab"]}))
            lock.record(self.run, folder)

    def switch(self, folder, place="gateway"):
        with contextlib.redirect_stdout(io.StringIO()):
            lock.switch(place, folder)
        self.assertEqual(self.links[place].resolve(), folder)

    def refused(self, why, call, *args, **more):
        with self.assertRaisesRegex(SystemExit, why):
            call(*args, **more)

    def test_only_a_change_of_what_the_brain_uses_needs_a_run(self):
        self.switch(self.release("gateway", "mail", **{"lifeos/buzz/mail.py": "C = 2"}))
        for name, path in (("brain", "vendor/brain/text.py"), ("package", "lifeos/__init__.py"), ("reader", "lifeos/platform/reader.py")):
            self.refused("no run on real data", self.switch, self.release("gateway", name, **{path: "X = 2"}))

    def test_a_good_last_run_of_exactly_this_folder_opens_it_and_the_way_back_stays_open(self):
        new = self.release("gateway", "new", **{"vendor/brain/text.py": "A = 2"})
        for bad in ({"answer": "grey"}, {"answer": "blue and red"}, {"graph": 0}, {"ids": range(7)}):
            self.real_run(new, **bad)
            self.refused("that run|last run", self.switch, new)
        self.real_run(new)
        (new / "lifeos/buzz/mail.py").write_text("C = 3")
        self.refused("exactly this folder", self.switch, new)
        (new / "lifeos/buzz/mail.py").write_text("C = 1")
        with mock.patch.object(lock, "own", lambda: "another"):
            self.refused("the lock changed", self.switch, new)
        self.switch(new)
        (self.old / "vendor/brain/__pycache__").mkdir()
        self.switch(self.old)
        self.real_run(new, answer="grey")  # a later failed run closes it again, but it ran before
        self.switch(new)
        (self.home / "questions.json").write_text(json.dumps(SET[::-1]))
        self.refused("no run|agreed questions", self.switch, self.release("gateway", "other", **{"vendor/brain/text.py": "A = 3"}))

    def test_the_refresh_needs_the_run_of_the_same_brain(self):
        self.release("refresh", "old")
        self.links["refresh"].symlink_to("releases/old")
        new = self.release("refresh", "new", **{"vendor/brain/text.py": "A = 2"})
        self.refused("exactly this brain", self.switch, new, "refresh")
        self.real_run(self.release("gateway", "new", **{"vendor/brain/text.py": "A = 2"}))
        self.switch(new, "refresh")
        self.refused("covers this file", self.switch, self.release("refresh", "host", **{"lifeos/platform/reader.py": "B = 2"}), "refresh")

    def test_a_run_refuses_its_author_and_a_bad_set(self):
        self.refused("no author", self.real_run, self.old, starter="vsc cx2")
        for wrong, why in (({"page": "notion:b"}, "TGP"), ({"page": "notion:c"}, "not in the index"), ({"expect": []}, "expected word"),
                           ({"expect": ["question"]}, "its own expected word"), ({"id": "1"}, "own id")):
            (self.home / "questions.json").write_text(json.dumps([{**SET[0], **wrong}, *SET[1:]]))
            self.refused(why, self.real_run, self.old)


if __name__ == "__main__":
    unittest.main()
