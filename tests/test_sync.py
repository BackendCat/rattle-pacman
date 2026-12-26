"""Formatting at the boundary between package records and print mode."""
from pathlib import Path
import sys
from contextlib import redirect_stderr
from io import StringIO
import warnings
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rp.reader import Package
from rp.sync import _information, _render, filename
from solving import Refusal, search


class Sync(unittest.TestCase):
    def test_keep_successes(self):
        p = Package("pen", "1-1", ())
        with redirect_stderr(StringIO()) as errors:
            self.assertEqual(_information({"extra": {"pen": p}}, ["gone", "pen", "unknown/x"]),
                             ([("extra", p)], 3))
        self.assertEqual(errors.getvalue(), "error: package 'gone' was not found\n"
                         "error: repository 'unknown' does not exist\n"
                         "error: package 'unknown/x' was not found\n")

    def test_search(self):
        p = Package("note+@_7", "1-1", ())
        repos = {"extra": {p.name: p}}
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            for term in (p.name, "e+@", "[[:digit:]]", "[[:punct:]]", "^NOTE", "[^[:digit:]]"):
                self.assertEqual(search(repos, [term]), [("extra", p)])
            self.assertEqual(search(repos, ["^[[:digit:]]"]), [])
            with self.assertRaises(Refusal):
                search(repos, ["[[:unknown:]]"])

    def test_format(self):
        name = "note+@_7-3!beta-1-any.pkg.tar.zst"
        p = Package("note+@_7", "3!beta-1", (), fields={
            "FILENAME": [name], "ARCH": ["any"], "DEPENDS": ["a", "b"],
            "PROVIDES": ["c"], "DESC": ["%n"]})
        args = SimpleNamespace(packages=None, print_format="%n %a %f %D%P %% %d %z")
        self.assertEqual(_render(p, "core", args), f"note+@_7 any {name} a bc %% %n %z")
        args.packages = Path("/tmp/with space")
        args.print_format = "%l"
        self.assertEqual(_render(p, "core", args), "file:///tmp/with%20space/" + name.replace("!", "%21"))
        for bad in ("../" + name, "a/b" + name, "a\n" + name, "a " + name):
            p.fields["FILENAME"] = [bad]
            with self.subTest(name=bad), self.assertRaises(ValueError):
                filename(p)


if __name__ == "__main__":
    unittest.main()
