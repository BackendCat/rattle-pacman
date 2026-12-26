"""Formatting at the boundary between package records and print mode."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rp.reader import Package
from rp.sync import _render, filename


class Sync(unittest.TestCase):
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
