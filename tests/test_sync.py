"""Formatting at the boundary between package records and print mode."""
from pathlib import Path
import sys
from contextlib import redirect_stderr
from io import BytesIO, StringIO
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import warnings
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rp.reader import Package
from rp.sync import _arguments, _information, _render, filename
from solving import Refusal, search


class Sync(unittest.TestCase):
    def test_end_of_options(self):
        common = ["--repo", "test=db"]
        args = _arguments(common + ["-Ss", "--", "-q", "--"], False)
        self.assertEqual((args.quiet, args.targets), (False, ["-q", "--"]))
        setup = common + ["--packages", "pkg", "--keyring", "ring"]
        args = _arguments(setup + ["--", "--resume", "app", "b"], True)
        self.assertEqual((args.resume, args.destination, args.targets),
                         (False, Path("--resume"), ["app", "b"]))
        args = _arguments(["out", "a"] + setup + ["--", "b"], True)
        self.assertEqual((args.destination, args.targets), (Path("out"), ["a", "b"]))
        for tail in (["--", "", "app"], ["--", "out"]):
            with self.subTest(tail=tail), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                _arguments(setup + tail, True)

    def test_empty_directory_arguments(self):
        common = ["--repo", "test=db"]
        for install, args in ((False, ["--root", "", "-Sup"]),
                              (True, ["", "--packages", "pkg", "--keyring", "ring", "app"])):
            with self.subTest(install=install), redirect_stderr(StringIO()) as errors:
                with self.assertRaises(SystemExit):
                    _arguments(common + args, install)
                self.assertIn("expected a directory", errors.getvalue())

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

    def test_literal_name_with_leading_plus(self):
        a, b = Package("+app", "1-1", ()), Package("c++", "1-1", ())
        repos = {"core": {a.name: a, b.name: b}}
        self.assertEqual(search(repos, ["+app"]), [("core", a)])
        self.assertEqual(search(repos, ["++", "^c"]), [("core", b)])
        with self.assertRaises(Refusal):
            search(repos, ["["])

    def test_plan_punctuation_through_cli(self):
        cli = Path(__file__).resolve().parents[1] / "rattle-pacman"
        name, version = "note+@_7", "3!beta-1"
        filename = f"{name}-{version}-any.pkg.tar.xz"
        data = (f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n%ARCH%\nany\n\n"
                f"%FILENAME%\n{filename}\n").encode()
        with TemporaryDirectory() as folder:
            db = Path(folder) / "local.db"
            with tarfile.open(db, "w:gz") as output:
                header = tarfile.TarInfo(f"{name}-{version}/desc")
                header.size = len(data)
                output.addfile(header, BytesIO(data))
            for options, expected in ((["-Sp", name], filename),
                                      (["-Sp", "--print-format", "%r/%n %v", "test/" + name],
                                       "test/" + name + " " + version),
                                      (["-Ssq", name], name), (["-Ssq", "[[:digit:]]"], name)):
                cmd = [cli, "--repo", f"test={db}", *options]
                got = subprocess.run(cmd, capture_output=True, timeout=10)
                self.assertEqual((got.returncode, got.stdout, got.stderr),
                                 (0, (expected + "\n").encode(), b""), options)

    def test_format(self):
        name = "note+@_7-3!beta-1-any.pkg.tar.zst"
        p = Package("note+@_7", "3!beta-1", (), fields={
            "FILENAME": [name], "ARCH": ["any"], "DEPENDS": ["a", "b"],
            "PROVIDES": ["c"], "DESC": ["%n"]})
        args = SimpleNamespace(packages=None, print_format="%n %a %f %D%P %% %d %z")
        self.assertEqual(_render(p, "core", args), f"note+@_7 any {name} a bc %% %n %z")
        args.print_format = "%%n %%%n"
        self.assertEqual(_render(p, "core", args), "%%n %%note+@_7")
        args.packages = Path("/tmp/with space")
        args.print_format = "%l"
        self.assertEqual(_render(p, "core", args), "file:///tmp/with%20space/" + name.replace("!", "%21"))
        for bad in ("../" + name, "a/b" + name, "a\n" + name, "a " + name):
            p.fields["FILENAME"] = [bad]
            with self.subTest(name=bad), self.assertRaises(ValueError):
                filename(p)


if __name__ == "__main__":
    unittest.main()
