"""gateway/files/lifeos/platform/pdf_text.py with the pinned pypdf, on made-up PDFs, and what brain_host.py says of a file without text."""

import importlib.util
import pathlib
import re
import sys
import tempfile
import threading
import time
import types
import unittest
import zlib
from unittest import mock

from gateway import release

PLATFORM = release.ROOT / "gateway/files/lifeos/platform"


def made(content, pages=1, packed=b""):
    """A small PDF: every page shows the same content stream."""
    kids = " ".join(f"{n + 4} 0 R" for n in range(pages)).encode()
    page = b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Contents 3 0 R/Resources<</Font<</F<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>>>>>>>"
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[" + kids + b"]/Count %d>>" % pages]
    objects += [b"<</Length %d%s>>stream\n%s\nendstream" % (len(content), packed, content), *[page] * pages]
    out, at = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        at.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    table = b"".join(b"%010d 00000 n \n" % x for x in at)
    return out + b"xref\n0 %d\n0000000000 65535 f \n%strailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (
        len(at) + 1, table, len(at) + 1, len(out))  # fmt: skip


WORDS = b"BT /F 12 Tf 20 100 Td (The kite is blue) Tj ET"


def module(path):
    spec = importlib.util.spec_from_file_location("made_up_" + path.stem, path)
    found = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(found)
    return found


class Pdf(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = pathlib.Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        for path, data in release.packages((release.ROOT / release.PACKAGES).read_text()).items():
            (cls.root / path).parent.mkdir(parents=True, exist_ok=True)
            (cls.root / path).write_bytes(data)
        cls.pdf = cls.reader(cls.root)

    @staticmethod
    def reader(root, seconds=15):
        path = root / "lifeos/platform/pdf_text.py"
        path.parent.mkdir(parents=True)
        path.write_text(re.sub(r"(?m)^SECONDS = \d+", f"SECONDS = {seconds}", (PLATFORM / "pdf_text.py").read_text()))
        return module(path)

    def test_text_is_read_and_every_other_file_gives_its_reason(self):
        self.assertEqual(self.pdf.read(made(WORDS)), ("The kite is blue", None))
        bomb = zlib.compress(b" " * 200_000_000, 9)
        for name, data, why in (
            ("scan", made(b"0 0 200 200 re f"), "scan_no_text"),
            ("damaged", b"%PDF-1.4 torn", "unreadable"),
            ("pages", made(WORDS, self.pdf.PAGES + 1), "too_large"),
            ("bytes", b"x" * (self.pdf.BYTES + 1), "too_large"),
        ):
            self.assertEqual(self.pdf.read(data), (None, why), name)
        self.assertIsNone(self.pdf.read(made(bomb, packed=b"/Filter/FlateDecode"))[0])

    def test_a_parser_that_never_ends_is_stopped_and_one_that_is_missing_is_not_blamed_on_the_file(self):
        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        reader = self.reader(root, seconds=2)
        self.assertEqual(reader.read(made(WORDS)), (None, "failed"))
        (root / "vendor/pypdf").mkdir(parents=True)
        (root / "vendor/pypdf/__init__.py").write_text("while True:\n    pass\n")
        self.assertEqual(reader.read(made(WORDS)), (None, "too_large"))
        self.assertEqual(reader.read(made(WORDS), 0.5), (None, "late"))  # the caller's time ended, not the file's

    def test_the_gateway_says_why_a_file_gives_no_text(self):
        class GoogleError(ValueError):
            reason = property(lambda self: self.args[0])

        platform = mock.MagicMock()
        platform.pdf_text, platform.google_read.GoogleError, platform.google_read.ID = self.pdf, GoogleError, re.compile(r"\w+$")
        platform.drive_text.barred = lambda name: name == "barred"
        platform.drive_text.without_private = lambda text, *_, **__: (text, 0)
        names = ("", ".platform.clock", ".platform.gate", ".platform.graph", ".platform.notion", ".platform.notion.notion_adapter")
        with mock.patch.dict(sys.modules, {**{f"lifeos{n}": mock.MagicMock() for n in names}, "lifeos.platform": platform}):
            with mock.patch.object(pathlib.Path, "read_text", return_value='{"operations": []}'):
                host = module(PLATFORM / "brain_host.py")
        reader, place, dues = host.Readers("made up", {}, ("", "")), threading.Lock(), []
        platform.google_read.PARSE = place

        def drive(personal, other=GoogleError("not_found"), body=b"", note=None, mime="application/pdf"):
            def get(account, _service, _url, raw=False, due=None, **_):
                dues.append(due)
                name = {"personal": personal, "bytalos": other}[account]
                if isinstance(name, Exception):
                    raise name
                return body if raw else {"name": name, "mimeType": mime}

            google = types.SimpleNamespace(_get=get, _drive_text=lambda *_: (None, 0, [], note, None))
            with mock.patch.object(reader, "_client", return_value=google):
                try:
                    return reader.drive("made_up")["text"]
                except host.BrainError as error:
                    return error.reason, error.detail["file"]

        gone, off = GoogleError("not_found"), GoogleError("google_unavailable")
        self.assertEqual(drive(gone, "letter", made(WORDS)), "The kite is blue")
        for why, got in (
            ("scan_no_text", drive("letter", body=made(b""))),
            ("not_found", drive("barred", body=made(WORDS))),
            ("google_unavailable", drive(gone, off)),
            ("not_found", drive(gone)),
            ("file_type", drive("photo", note="not_a_text_file", mime="image/png")),
            ("empty", drive("note", mime="text/plain")),
        ):
            self.assertEqual(got, ("source_unavailable", why))

        self.assertNotIn(None, dues)  # the file's facts and its download both get the end of the read's time
        with place, mock.patch.object(host, "DRIVE_SECONDS", host.SCREENING + 0.3):  # another file is being parsed
            began = time.monotonic()
            self.assertEqual(drive("letter", body=made(WORDS)), ("source_unavailable", "google_unavailable"))
            self.assertLess(time.monotonic() - began, 2)


if __name__ == "__main__":
    unittest.main()
