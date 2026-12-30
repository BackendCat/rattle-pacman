"""Small, local fixtures. Run with a built rp/kernel and no network."""
import gzip
import hashlib
from io import BytesIO
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rp import engine, reader
from rp.archive import members

INFO = b"pkgname = demo\npkgver = 1:2-3\narch = any\nbackup = etc/demo\n"
BUILD = b"format = 2\npkgname = demo\npkgver = 1:2-3\npkgarch = any\n"
DESC = b"%NAME%\ndemo\n\n%VERSION%\n1:2-3\n\n%ARCH%\nany\n"


def archive(path, rows, mode="w"):
    with tarfile.open(path, mode) as tar:
        for name, data in rows:
            header = tarfile.TarInfo(name)
            header.size = len(data)
            tar.addfile(header, BytesIO(data))
    return path


class Reading(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "demo.pkg.tar.xz"

    def test_versions(self):
        pairs = [("1", "1-2"), ("1-2", "1-3"), ("1-3", "1"), ("01:1", "2"),
                 ("1a", "1"), ("1.0", "1."), ("1.0", "1.00"), ("2..1", "2.1")]
        self.assertEqual(engine.compare_many(pairs), [0, -1, 0, 1, -1, 1, 0, 1])
        self.assertEqual(engine.satisfies_many([
            ("demo>1", "demo", None), ("demo=1", "demo", "1-2"), ("demo", "demo", None),
            ("demo>=1:1", "demo", "9-1"), ("demo", "other", "1")
        ]), [False, True, True, False, False])
        for expr in ("", "a>=", "a<<1", "=a", "a==1", "a b", "a\0"):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                engine.relations([expr])

    def test_package_version_alphabet(self):
        for version in ("3@beta-1", "3!beta-1", "2:3+dev-7.1", "3%beta-1"):
            desc = DESC.replace(b"demo", b"note+@_7").replace(b"1:2-3", version.encode())
            for cmd in (b"D", b"I"):
                fields, = reader._documents([desc], cmd)
                self.assertEqual(reader._identity(fields), ("note+@_7", version))
        for version in ("1:3:4-1", "1/2-3", "3>-1", "1-2-3", "3=-1", "3 -1", "-1", "1-2."):
            with self.subTest(version=version), self.assertRaises(ValueError):
                list(reader._documents([DESC.replace(b"1:2-3", version.encode())], b"D"))

    def test_identity_recognition(self):
        for name in (b"", b".bad", b"-bad", b"lib:foo", b"b/a", b"b\t", b"x<y", b"x!"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                list(reader._documents([INFO.replace(b"demo", name)], b"A"))
        for version in (b"1", b":1-2", b"1:-2", b"0:1:1-2", b"2-1.2.3", b"2-.1", b"x:1-2"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                list(reader._documents([DESC.replace(b"1:2-3", version)], b"I"))
        for version in (b"1-1", b"012:01-02.03", b"0:1-2", b".-1", b"x-0"):
            fields, = reader._documents([INFO.replace(b"1:2-3", version)], b"A")
            self.assertEqual(fields["pkgver"], [version.decode()])

    def test_repeated_assignments_and_absent_backup(self):
        info = INFO + b"# comment\ndepend = lib>=1\ndepend = sh\npkgdesc = A = B"
        tree = gzip.compress(b"#mtree\n/set type=file\n/set mode=644\n./.PKGINFO sha256digest="
                             + hashlib.sha256(info).hexdigest().encode() + b"\n")
        p = reader.package(archive(self.path, [(".PKGINFO", info), (".BUILDINFO", BUILD),
                                              (".MTREE", tree), ("etc/demo.example", b"")], "w:xz"))
        self.assertEqual(p.fields["depend"], ["lib>=1", "sh"])
        self.assertEqual(p.fields["pkgdesc"], ["A = B"])
        self.assertEqual(p.backup, {"etc/demo": None})
        self.assertEqual(p.defaults[".PKGINFO"].attributes["type"], "file")

    def test_metadata_is_not_placed_as_payload(self):
        from placing.archive import package
        meta = {".PKGINFO": INFO + b"size = 1\n", ".BUILDINFO": BUILD,
                ".MTREE": gzip.compress(b"#mtree\n"), ".INSTALL": b"", ".CHANGELOG": b"text"}
        path = archive(self.path, [*meta.items(), ("etc/demo", b"x")])
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        staged, _ = package(path, digest, set(), 4096)
        self.assertEqual(reader.package(path).files, ("etc/demo",))
        self.assertEqual(set(staged.files), {"etc/demo"})
        self.assertEqual(set(staged.meta), set(meta))

    def test_invalid_metadata(self):
        self.assertEqual(reader.package(archive(self.path, [(".PKGINFO", INFO)])).name, "demo")
        rows = [
            [(".PKGINFO", INFO), (".PKGINFO", INFO)],
            [(".PKGINFO", INFO + b"pkgname = bad\n")],
            [(".PKGINFO", INFO + b"backup = ../demo\n")],
            [(".PKGINFO", INFO + b"broken\n")],
            [(".PKGINFO", INFO + b"pkgdesc = a\0b")],
            [(".PKGINFO", INFO), (".BUILDINFO", BUILD.replace(b"demo", b"other"))],
            [(".PKGINFO", INFO), (".MTREE", gzip.compress(b"#mtree\n./.PKGINFO type=file sha256digest=" + b"0"*64))],
            [(".PKGINFO", INFO), ("x", b""), ("x", b"")],
            [(".PKGINFO", INFO), ("./x", b"")],
            [(".PKGINFO", INFO), ("a/../b", b"")],
            [(".PKGINFO", INFO), ("/x", b"")],
        ]
        for i, members in enumerate(rows):
            with self.subTest(case=i), self.assertRaises(ValueError):
                reader.package(archive(self.path, members))

    def test_bad_stream(self):
        raw = archive(self.path, [(".PKGINFO", INFO)]).read_bytes()
        for i, data in enumerate((raw[:530], raw[:-1], raw + b"extra", raw + b"x" * 512, gzip.compress(raw)[:-4],
                                  raw[:3] + b"x" + raw[4:])):
            self.path.write_bytes(data)
            with self.subTest(case=i), self.assertRaises(ValueError):
                list(members(self.path, lambda e: True, reader.LIMIT, reader.TOTAL))

    def test_mtree_comment_limit(self):
        comment = b"#mtree\n#" + b"x" * 65535
        self.assertEqual(reader.mtree(gzip.compress(comment + b"\n")), {})
        with self.assertRaisesRegex(ValueError, "oversized mtree record"):
            reader.mtree(gzip.compress(comment + b"x\n"))

    def test_mtree_escapes_and_unset(self):
        raw = (b"#mtree\n/set type=file mode=600\n/unset mode\n"
               b"./a\\040b size=1\n./c type=link link=../a\\040b\n")
        tree = reader.mtree(gzip.compress(raw))
        self.assertEqual(tree["a b"].attributes, {"type": "file", "size": "1"})
        self.assertEqual(tree["c"].link, "../a b")
        for suffix in (b"./a\\400", b"./a\\02", b"./a\\000", b"./a\\040b", b"./..\\057b"):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                reader.mtree(gzip.compress(raw + suffix + b" size=0\n"))

    def test_mtree_inheritance(self):
        data = (b"#mtree\n/set mode=644 type=file\n/set uid=1\n"
                b"./first\tmode=600\n./second size=3\n/unset all\n"
                b"./third type=link link=a=b\n")
        tree = reader.mtree(gzip.compress(data))
        self.assertEqual(tree["first"].attributes, {"uid": "1", "mode": "600", "type": "file"})
        self.assertEqual(tree["second"].attributes["mode"], "644")
        self.assertEqual(tree["third"].attributes, {"type": "link", "link": "a=b"})
        for line in (b"./fourth type=file type=dir", b"/unset x=y", b"/set size", b"./f =f"):
            with self.subTest(line=line), self.assertRaises(ValueError):
                reader.mtree(gzip.compress(data + line))

    def test_sync_files(self):
        entry = ("demo-1:2-3/desc", DESC)
        f = "demo-1:2-3/files"
        p = reader.repository(archive(self.path, [entry, (f, b"%FILES%\n%a%\n")]))["demo"]
        self.assertEqual(p.files, ("%a%",))
        for rows in ([(f, b"")], [("wrong/desc", DESC)], [entry, (f, b"%FILES%\n/abs")],
                     [(entry[0], DESC + b"\n%NAME%\ndemo\n")]):
            with self.assertRaises(ValueError):
                reader.repository(archive(self.path, rows))

    def test_v9(self):
        base = self.root / "local"
        pkg = base / "demo-1:2-3"
        pkg.mkdir(parents=True)
        version = base / "ALPM_DB_VERSION"
        version.write_text("9\n")
        (pkg / "desc").write_bytes(DESC)
        (pkg / "files").write_bytes(b"%FILES%\na\n\n%BACKUP%\na\t(null)\n")
        self.assertEqual(reader.local(self.root)["demo"].backup, {"a": None})
        version.write_text("8\n")
        with self.assertRaises(ValueError):
            reader.local(self.root)
        version.write_text("9\n")
        (pkg / "files").unlink()
        (pkg / "files").symlink_to(pkg / "desc")
        with self.assertRaises(OSError):
            reader.local(self.root)

    def test_first_of_repeated_backup_records_counts(self):
        pkg = self.root / "local/demo-1:2-3"
        pkg.mkdir(parents=True)
        (pkg.parent / "ALPM_DB_VERSION").write_text("9\n")
        (pkg / "desc").write_bytes(DESC)
        digest = "0" * 32
        for first, second, expected in ((digest, "(null)", digest), ("(null)", digest, None)):
            (pkg / "files").write_text(f"%FILES%\na\n\n%BACKUP%\na\t{first}\na\t{second}\n")
            self.assertEqual(reader.local(self.root)["demo"].backup, {"a": expected})

        (pkg / "files").write_text(f"%FILES%\na\n\n%BACKUP%\na\t{digest}\na\tbroken\n")
        with self.assertRaises(ValueError):
            reader.local(self.root)


if __name__ == "__main__":
    unittest.main()
