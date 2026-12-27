"""Check that the archive and its recorded file list describe the same payload."""
import bz2
import gzip
import hashlib
import lzma
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from placing import Refusal
from placing.archive import package
from placing.database import records
from test_isolation import archive


class Payload(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "pkg"
        archive(self.path, [("one", "A"), ("two", "B")])
        self.raw = self.path.read_bytes()

    def read(self, raw):
        self.path.write_bytes(raw)
        pkg, _ = package(self.path, hashlib.sha256(raw).hexdigest(), set(), 4096)
        return pkg

    def test_split_streams(self):
        # Split after one complete payload and within its successor.
        for encode in (gzip.compress, lzma.compress, bz2.compress):
            for cut in (3072, 3280):
                with self.subTest(codec=encode.__module__, cut=cut):
                    pkg = self.read(encode(self.raw[:cut]) + encode(self.raw[cut:]))
                    self.assertEqual({x: e.data for x, e in pkg.files.items()}, {"one": b"A", "two": b"B"})
                    record = dict(records(pkg, False, 0, set()))["files"]
                    self.assertEqual(record.data, b"%FILES%\none\ntwo\n\n")

    def test_late_errors(self):
        for encode in (gzip.compress, lzma.compress):
            with self.subTest(codec=encode.__module__), self.assertRaises(Refusal):
                self.read(encode(self.raw)[:-1])
