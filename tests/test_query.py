"""Exercise the command line against small local databases in format 9."""

from contextlib import redirect_stdout
from io import StringIO
import os
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rp import query
from rp.reader import Package

CLI = Path(__file__).resolve().parents[1] / "rattle-pacman"


def _package(db, name, version, files, **extra):
    directory = db / f"{name}-{version}"
    directory.mkdir()
    fields = dict(NAME=name, VERSION=version, DESC="A test package", ARCH="any",
                  SIZE="2049", BUILDDATE="1", INSTALLDATE="2", VALIDATION="pgp")
    fields.update(extra)
    description = "".join(f"%{key}%\n{value}\n\n" for key, value in fields.items())
    (directory / "desc").write_text(description)
    (directory / "files").write_text("%FILES%\n" + "\n".join(files) + "\n\n")


class Display(unittest.TestCase):
    def test_archive_named_like_sync_option(self):
        args = query._arguments(["-Qip", "first", "-r", "dir", "--", "-Sfile", "--"])
        self.assertEqual(args.targets, ["first", "-Sfile", "--"])
        with tempfile.TemporaryDirectory() as folder:
            for name in ("-Sfile", "--sync"):
                reply = subprocess.run([CLI, "-Qip", "--", name], cwd=folder,
                                       capture_output=True, text=True, timeout=10)
                self.assertEqual(reply.returncode, 1, reply.stderr)
                self.assertIn(name, reply.stderr)
                self.assertNotIn("usage:", reply.stderr)

    def test_excessive_size(self):
        huge = "9" * 400
        for value, basis in ((huge, None), (huge, 1), (1, huge)):
            with self.subTest(basis=basis), self.assertRaisesRegex(ValueError, "size out of range"):
                query._size(value, basis)
        self.assertEqual(query._size("2049"), "2.00 KiB")
        self.assertEqual(query._size("2049", 1), "2049.00 B")

    def test_archive_fields(self):
        known = {"pkgdesc": ["demo"], "arch": ["any"], "depend": ["lib>=2"]}
        extra = {"desc": ["other"], "ARCH": ["other"], "depends": ["older"], "validation": ["pgp"]}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "demo.pkg.tar"
            path.touch()
            for fields in (known | extra, extra | known):
                p = Package("demo", "1-1", (), fields=fields)
                out = StringIO()
                with self.subTest(fields=list(fields)), patch.object(query, "read_archive", return_value=p):
                    with redirect_stdout(out):
                        self.assertEqual(query.main(["-Qip", str(path)]), 0)
                    rows = dict(line.split(": ", 1) for line in out.getvalue().splitlines() if line)
                    self.assertEqual(rows["Validated By    "], "None")
                    self.assertEqual(rows["Depends On      "], "lib>=2")
                    self.assertEqual(rows["Architecture    "], "any")
                    self.assertEqual(rows["Description     "], "demo")


class QueryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "root"
        db = self.root / "var/lib/pacman/local"
        db.mkdir(parents=True)
        (db / "ALPM_DB_VERSION").write_text("9\n")
        shared = ["usr/", "usr/bin/"]
        _package(db, "beta", "2-1", shared, DEPENDS="alpha\ntool>=1:2",
                 OPTDEPENDS="tool<1:3: extra support\ntool>=2:1: newer tool")
        _package(db, "alpha", "1-1", shared + ["usr/bin/tool"], PROVIDES="tool=1:2\nbeta=2-1")
        (self.root / "usr/bin").mkdir(parents=True)
        (self.root / "usr/bin/tool").symlink_to("not-installed")
        (self.root / "bin").symlink_to("usr/bin")

    def query(self, *args, status=0):
        result = subprocess.run(
            [CLI, "--root", self.root, *args],
            cwd=self.root, env=dict(os.environ, LC_ALL="C", TZ="UTC"),
            text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return result.stdout, result.stderr

    def test_closed_standard_output(self):
        def closed(*args):
            return subprocess.run([CLI, *args], capture_output=True, timeout=10,
                                  preexec_fn=lambda: os.close(1))

        for args in (("--help",), ("--root", self.root, "-Q")):
            with self.subTest(args=args):
                result = closed(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"standard output", result.stderr)
        self.assertEqual(closed("satisfies", "alpha", "alpha").returncode, 0)

    def test_vercmp_command(self):
        for a, b, sign in (("1:0", "2:0", -1), ("1:2.0-1", "9.0-4", 1),
                           ("1.0", "1.0-8", 0), ("1.0-3", "1.0-8", -1)):
            answer = subprocess.check_output([CLI, "vercmp", a, b], text=True, timeout=10)
            self.assertEqual(answer, f"{sign}\n")

    def test_query(self):
        self.assertEqual(self.query("-Q"), ("alpha 1-1\nbeta 2-1\n", ""))
        self.assertEqual(
            self.query("-Qq", "beta", "tool=1:2", "beta>=2", "local/alpha", "missing", status=1),
            ("beta\nalpha\nalpha\nalpha\n", "error: package 'missing' was not found\n"),
        )

    def test_info(self):
        info, warnings = self.query("-Qi", "alpha", "beta")
        self.assertEqual(warnings, "")
        self.assertIn("Required By     : beta\nOptional For    : beta\n", info)
        self.assertIn("Installed Size  : 2.00 KiB\n", info)
        self.assertIn("Build Date      : Thu Jan  1 00:00:01 1970\n", info)
        self.assertIn("Optional Deps   : tool<1:3: extra support [installed]\n"
                      "                  tool>=2:1: newer tool\n", info)

    def test_list(self):
        expected = (f"alpha {self.root}/usr/\nalpha {self.root}/usr/bin/\n"
                    f"alpha {self.root}/usr/bin/tool\n")
        self.assertEqual(self.query("-Ql", "alpha"), (expected, ""))

    def test_owners(self):
        self.assertEqual(self.query("-Qo", self.root / "bin/tool", self.root / "usr/bin"),
                         (f"{self.root}/usr/bin/tool is owned by alpha 1-1\n"
                          f"{self.root}/usr/bin/ is owned by alpha 1-1\n"
                          f"{self.root}/usr/bin/ is owned by beta 2-1\n", ""))
        (self.root / "usr/bin/tool").unlink()
        self.assertEqual(self.query("-Qqo", "usr/bin/tool"), ("alpha\n", ""))
        self.assertEqual(self.query("-Qo", "none/a", "none/b", status=2),
                         ("", "error: No package owns none/a\nerror: No package owns none/b\n"))

    def test_owner_with_root_alias(self):
        image = self.root
        self.root = image.with_name("view")
        self.root.symlink_to(image)
        self.assertEqual(self.query("-Qqo", self.root / "bin/tool", image / "usr/bin/tool"),
                         ("alpha\nalpha\n", ""))
        self.query("-Qqo", self.root / "../usr/bin/tool", status=1)

    def test_dangling_and_missing(self):
        self.assertEqual(self.query("-Qk", "alpha"), ("alpha: 3 total files, 0 missing files\n", ""))
        path = self.root / "usr/bin/tool"
        path.unlink()
        self.assertEqual(self.query("-Qk", "alpha", status=1),
                         ("alpha: 3 total files, 1 missing file\n",
                          f"warning: alpha: {path} (No such file or directory)\n"))

    def test_check_walks_each_sibling_group_once(self):
        files = ("usr/missing/b", "usr/bin/tool", "usr/bin/gone", "usr/missing/a")
        package = Package("demo", "1-1", files)
        root = os.open(self.root, os.O_DIRECTORY)
        self.addCleanup(os.close, root)
        output = StringIO()

        with patch.object(query, "_directory", wraps=query._directory) as walk, redirect_stdout(output):
            self.assertTrue(query._check(package, "/", root, quiet=True))

        self.assertEqual(output.getvalue(), "demo /usr/bin/gone\ndemo /usr/missing/a\ndemo /usr/missing/b\n")
        self.assertEqual(walk.call_count, 2)

    def test_parent_link(self):
        directory = self.root / "usr/bin"
        other = self.root.parent / "other"
        directory.rename(other)
        directory.symlink_to(other)
        self.assertEqual(self.query("-Qqk", "alpha", status=1),
                         (f"alpha {directory}/\nalpha {directory}/tool\n", ""))
        self.assertEqual(self.query("-Qo", directory / "tool", status=1),
                         ("", f"error: No package owns {directory}/tool\n"))

    def test_database_link(self):
        outside = self.root.parent / "outside"
        (self.root / "var").rename(outside)
        (self.root / "var").symlink_to(outside)
        out, err = self.query("-Q", status=1)
        self.assertEqual(out, "")
        self.assertTrue(err)
        self.assertEqual(self.query("--dbpath", outside / "lib/pacman", "-Q"),
                         ("alpha 1-1\nbeta 2-1\n", ""))


if __name__ == "__main__":
    unittest.main()
