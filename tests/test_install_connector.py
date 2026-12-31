"""What could break every agent at once: an unmerged, red or broken connector on the Mac, or no way back."""

import importlib.machinery
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

path = str(Path(__file__).resolve().parents[1] / "connector" / "install-connector")
spec = importlib.util.spec_from_loader("install", importlib.machinery.SourceFileLoader("install", path))
install = importlib.util.module_from_spec(spec)
spec.loader.exec_module(install)


class Install(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bin, self.checks, self.works = Path(folder.name), ["success", "skipped"], True
        (self.bin / "v8_agents.py").write_bytes(b"old")
        for name, value in (("BIN", self.bin), ("github", self.github), ("works", lambda path: self.works and path.read_bytes() in (b"new", b"old"))):
            patch = mock.patch.object(install, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def github(self, asked, *_):
        if asked == "git/ref/heads/main":
            return json.dumps({"object": {"sha": "c1"}})
        return json.dumps({"check_runs": [{"conclusion": one} for one in self.checks]}) if "check-runs" in asked else b"new"

    def files(self):
        return {one.name: one.read_bytes() for one in self.bin.iterdir() if not one.name.endswith(".lock")}

    def test_a_green_main_is_installed_and_can_be_taken_back(self):
        self.assertEqual(install.main([]), 0)
        self.assertEqual(self.files(), {"v8_agents.py": b"new", "v8_agents.py.previous": b"old"})
        self.assertEqual(install.main([]), 0)  # again: the way back is still the old one
        self.assertEqual(self.files()["v8_agents.py.previous"], b"old")
        self.assertEqual(install.main(["--rollback"]), 0)
        self.assertEqual(self.files()["v8_agents.py"], b"old")

    def test_a_red_unfinished_or_broken_one_changes_nothing(self):
        for checks, works, argv in ((["success", "failure"], True, []), (["success", None], True, []), ([], True, []), (["skipped"], True, []), (["success"], True, ["c2"]),
                                    (["success"], True, ["--rollback"])):
            self.checks, self.works = checks, works
            self.assertEqual((install.main(argv), self.files()), (2, {"v8_agents.py": b"old"}))
        self.checks, self.works = ["success"], False
        (self.bin / "v8_agents.py.previous").write_bytes(b"older")
        self.assertEqual((install.main([]), self.files()), (2, {"v8_agents.py": b"old", "v8_agents.py.previous": b"older"}))


if __name__ == "__main__":
    unittest.main()
