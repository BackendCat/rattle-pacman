"""Run with RP_SOURCE pointing to the checkout, RP_DECIDE to the binary,
and TMPDIR to private scratch. Use python3 -I -B /path/to/test_isolation.py.
"""
import ctypes
from contextlib import contextmanager
import gzip
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import stat
import struct
import sys
import tarfile
import tempfile
import unittest


def snapshot(base):
    """Do not follow even a dangling link. Reading a file may change atime."""
    result = {}

    def visit(path):
        st = path.lstat()
        data = None
        if stat.S_ISREG(st.st_mode):
            data = sha256(path.read_bytes()).digest()
        elif stat.S_ISLNK(st.st_mode):
            data = os.readlink(path)
        result[path] = (st.st_mode, st.st_dev, st.st_ino, st.st_nlink, st.st_uid,
                        st.st_gid, st.st_size, st.st_mtime_ns, st.st_ctime_ns, data)
        if stat.S_ISDIR(st.st_mode):
            for child in path.iterdir():
                visit(child)
    visit(base)
    return result


@contextmanager
def untouched(base):
    # A writer can restore file contents before failing. Record even short-lived
    # modifications, moves, creates, attribute changes and opens for writing.
    before = snapshot(base)
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "inotify_init1")
    watches = {}
    try:
        for path, value in before.items():
            if not stat.S_ISDIR(value[0]):
                continue
            mask = 0x0fce  # MODIFY, ATTRIB, CLOSE_WRITE, MOVEs, CREATE, DELETE, *_SELF
            if (base / "outside") in (path, *path.parents):
                mask |= 0x21  # ACCESS, OPEN on the outside sentinel or its directory
            wd = libc.inotify_add_watch(fd, os.fsencode(path), mask)
            if wd < 0:
                raise OSError(ctypes.get_errno(), str(path))
            watches[wd] = path.relative_to(base)
        try:
            yield
        finally:
            events = []
            while True:
                try:
                    buf = os.read(fd, 65536)
                except BlockingIOError:
                    break
                pos = 0
                while pos < len(buf):
                    wd, mask, _, size = struct.unpack_from("iIII", buf, pos)
                    pos += 16
                    name = os.fsdecode(buf[pos:pos + size].rstrip(b"\0"))
                    pos += size
                    events.append((str(watches.get(wd, "?")), name, hex(mask)))
            after = snapshot(base)
            changed = sorted(str(p.relative_to(base)) for p in before.keys() | after.keys()
                             if before.get(p) != after.get(p))
            if events or changed:
                raise AssertionError(f"events {events[:6]}, changed {changed[:10]}")
    finally:
        os.close(fd)


@contextmanager
def refused(case):
    """A broken decision program cannot demonstrate an input refusal."""
    from placing import common

    with case.assertRaises((common.Refusal, OSError)) as caught:
        yield
    error = caught.exception
    if isinstance(error, common.DecisionError):
        raise error
    if isinstance(error, OSError) and error.filename:
        program = os.environ.get("RP_DECIDE", Path(common.__file__).with_name("decide"))
        if Path(error.filename) == Path(program):
            raise error


def archive(path, entries, *, name="sample", version="1-1", extra="", directory_mode=0o755,
            file_mode=0o644):
    # Always choose the file name ourselves. Only the metadata is hostile.
    info = (f"pkgname = {name}\npkgbase = sample\npkgver = {version}\n"
            "pkgdesc = sample\nurl = https://example.org\nbuilddate = 1700000000\n"
            "packager = Nobody\nsize = 1\narch = any\n" + extra)
    members = []
    lines = ["#mtree", "/set type=file uid=0 gid=0 mode=644 time=1700000000.0"]
    for key, value in [(".PKGINFO", info), *entries]:
        t = tarfile.TarInfo(key)
        t.mtime = 1700000000
        data = b""
        escape = "".join(chr(c) if 33 <= c <= 126 and c not in (35, 92)
                         else f"\\{c:03o}" for c in key.rstrip("/").encode())
        if value is None:
            t.type, t.mode = tarfile.DIRTYPE, directory_mode
            fields = f"type=dir mode={directory_mode:o}"
        elif isinstance(value, tuple):
            t.type, t.linkname = value
            t.mode = 0o777
            fields = f"type=link mode=777 link={t.linkname}" if t.issym() else "type=file"
        else:
            if isinstance(value, dict):
                t.pax_headers = value
                value = "new"
            data = value.encode()
            t.size = len(data)
            if not key.startswith("."):
                t.mode = file_mode
            fields = f"mode={t.mode:o} size={t.size} sha256digest={sha256(data).hexdigest()}"
        lines.append(f"./{escape} {fields}")
        members.append((t, data))
    mtree = gzip.compress(("\n".join(lines) + "\n").encode(), mtime=0)
    t = tarfile.TarInfo(".MTREE")
    t.size, t.mtime = len(mtree), 1700000000
    with tarfile.open(path, "w", format=tarfile.PAX_FORMAT) as out:
        for t, data in [(t, mtree), *members]:
            out.addfile(t, BytesIO(data))
    return path, sha256(path.read_bytes()).hexdigest()


LINK = tarfile.SYMTYPE
HARD = tarfile.LNKTYPE
DB = "var/lib/pacman/local"
ITEM = DB + "/sample-1-1"
GOOD = [("safe", "first")]
TARGET = "../outside/guard"


class Isolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if "RP_SOURCE" in os.environ:
            sys.path.insert(0, os.environ["RP_SOURCE"])
        else:
            sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        import placing
        cls.placer = placing

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).absolute()
        self.root = self.base / "root"
        self.root.mkdir()
        self.outside = self.base / "outside"
        self.outside.mkdir()
        self.guard = self.outside / "guard"
        # On shared builders, closing a newly written file can trigger
        # unrelated opens. Finish the write now and close after all watches
        # for this test have been removed. Other readers still see the bytes.
        guard = self.guard.open("xb", buffering=0)
        self.addCleanup(guard.close)
        self.assertEqual(9, guard.write(b"unchanged"))

    def pkg(self, entries=GOOD, **meta):
        path = self.base / (str(len(list(self.base.glob("*.pkg.tar")))) + ".pkg.tar")
        return archive(path, entries, **meta)

    def deny(self, *packages, **kwargs):
        with untouched(self.base), refused(self):
            self.placer.apply(self.root, packages, **kwargs)

    def seed(self):
        source = self.pkg([("dir/", None), ("dir/guard", "old")], extra="backup = dir/guard\n")
        result = self.placer.apply(self.root, [source])
        self.assertIn(result.status, (0, 2))
        self.assertEqual((self.root / "dir/guard").read_text(), "old")
        self.assertTrue((self.root / ITEM / "files").is_file())
        self.assertIsNone(self.placer.recover(self.root))
        return self.root / "dir/guard"

    def test_control(self):
        self.seed()
        self.assertEqual(self.guard.read_text(), "unchanged")

    def test_watch_detects_guard_read(self):
        with self.assertRaisesRegex(AssertionError, "outside.*guard.*0x1"):
            with untouched(self.base):
                self.guard.read_bytes()

    def test_archive_paths(self):
        paths = [TARGET, str(self.guard), "dir/../../outside/guard", "./" + TARGET,
                 "dir/../safe", "dir/file\n%FILES%\n" + TARGET, "d" * 256,
                 ".rattle-place.stage/item", ".rattle-place.log", DB + "/x/files",
                 DB + "/ALPM_DB_VERSION", "var/lib/pacman/db.lck"]
        for path in paths:
            with self.subTest(path=path):
                self.deny(self.pkg(GOOD + [(path, "new")]))

    def test_metadata(self):
        for meta in ({"name": "../x"}, {"name": str(self.guard)}, {"version": "1/../../x-1"},
                     {"extra": "pkgname = ../x\n"}, {"extra": "pkgver = ../x\n"},
                     {"extra": "backup = " + TARGET + "\n"},
                     {"extra": f"backup = {self.guard}\n"}):
            with self.subTest(meta=meta):
                self.deny(self.pkg(**meta))

    def test_entry_order(self):
        pairs = [
            [("dir", (LINK, "../outside")), ("dir/guard", "new")],
            [("dir", (LINK, "safe")), ("dir/child", "new")],
            [("dir", "file"), ("dir/child", "new")],
            [("dir/", None), ("dir", (LINK, "../outside"))],
            [("dup", "first"), ("dup", "second")],
            [("dup", "first"), ("./dup", "second")],
            [("alias", (LINK, "../outside")), ("dir", (LINK, "alias")), ("dir/guard", "new")],
            [(".PKGINFO", "pkgname = second\n"), ("payload", "new")],
        ]
        for pair in pairs:
            for order in (pair, pair[::-1]):
                with self.subTest(entries=order):
                    self.deny(self.pkg(GOOD + order))

    def test_pax_override(self):
        self.deny(self.pkg(GOOD + [("payload", {"path": TARGET})]))

    def test_cross_archive(self):
        for directory in ("../outside", "internal"):
            for reverse in (False, True):
                with self.subTest(directory=directory, reverse=reverse):
                    pkgs = [self.pkg(GOOD + [("dir", (LINK, directory))]),
                            self.pkg([("dir/guard", "new")], name="other")]
                    self.deny(*(pkgs[::-1] if reverse else pkgs))

    def test_hardlinks(self):
        for target in (TARGET, str(self.guard), "link", "missing", "bad", ".PKGINFO", DB + "/x/files"):
            with self.subTest(target=target):
                self.deny(self.pkg(GOOD + [("link", (LINK, "safe")), ("bad", (HARD, target))]))

    def test_hardlink_parent(self):
        self.deny(self.pkg(GOOD + [("dir", (HARD, "safe")), ("dir/guard", "new")]))

    def test_existing_alias(self):
        for target in (self.outside, Path("../outside"), Path("internal")):
            with self.subTest(target=target):
                (self.root / "internal").mkdir(exist_ok=True)
                path = self.root / "dir"
                path.symlink_to(target)
                self.deny(self.pkg(GOOD + [("dir/guard", "new")]))
                path.unlink()

    def test_existing_hardlink(self):
        os.link(self.guard, self.root / "guard")
        self.deny(self.pkg(GOOD + [("guard", "new")]))

    def test_db_parent(self):
        for prefix in (DB, "var/lib/pacman", "var/lib", "var"):
            with self.subTest(prefix=prefix):
                path = self.root / prefix
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(self.outside)
                self.deny(self.pkg())
                path.unlink()
                while path.parent != self.root:
                    path = path.parent
                    path.rmdir()

    def test_db_links(self):
        self.seed()
        for suffix in (ITEM + "/desc", ITEM + "/files", ITEM, DB + "/ALPM_DB_VERSION"):
            with self.subTest(suffix=suffix):
                path = self.root / suffix
                moved = self.outside / "original"
                path.rename(moved)
                path.symlink_to(moved)
                self.deny(remove=("sample",))
                path.unlink()
                moved.rename(path)

    def test_local_files_injection(self):
        self.seed()
        files = self.root / ITEM / "files"
        original = files.read_text()
        for value in (TARGET, str(self.guard), ".rattle-place.log", DB + "/ALPM_DB_VERSION"):
            with self.subTest(value=value):
                files.write_text(original.replace("%FILES%\n", "%FILES%\n" + value + "\n"))
                self.deny(remove=("sample",))

    def test_upgrade_parent_alias(self):
        path = self.seed()
        path.parent.rename(self.root / "original")
        (self.root / "dir").symlink_to(self.outside)
        self.deny(self.pkg([("dir/", None), ("dir/guard", "new")], version="2-1"))
        self.deny(remove=("sample",))

    def test_upgrade_external_inode(self):
        path = self.seed()
        path.unlink()
        os.link(self.guard, path)
        self.deny(remove=("sample",))
        self.deny(self.pkg([("dir/", None), ("dir/guard", "new")], version="2-1"))

    def test_backup_alias(self):
        path = self.seed()
        path.write_text("local edits")
        for suffix in (".pacnew", ".pacsave"):
            with self.subTest(suffix=suffix):
                side = path.with_name(path.name + suffix)
                side.symlink_to(self.guard)
                if suffix == ".pacnew":
                    self.deny(self.pkg([("dir/", None), ("dir/guard", "new")],
                                       version="2-1", extra="backup = dir/guard\n"))
                else:
                    self.deny(remove=("sample",))
                side.unlink()


if __name__ == "__main__":
    unittest.main()
