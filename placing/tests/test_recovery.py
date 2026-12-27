"""Checks at the boundary between the journal, the root and the caller."""
import hashlib
import json
import lzma
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from placing import apply, recover, recover_empty, Refusal, _identity
from placing.common import DecisionError, LOG, STAGE, VERSION
from placing.database import local
from placing.journal import publish
from placing.plan import prepare
from placing.root import locked
from test_isolation import archive, HARD, LINK, ITEM, refused, untouched


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "root"
        self.root.mkdir()
        self.entries = [("lib/", None), ("lib/p", "payload"), ("lib/h", (HARD, "lib/p")),
                        ("lib/l", (LINK, "p")), ("s", "data"), (".INSTALL", "exit 49"),
                        ("usr/share/libalpm/hooks/example.hook", "skip me")]
        self.pkgs = [archive(self.base / "package", self.entries)]
        self.stage = self.root / STAGE
        self.log = self.root / LOG

    def commit(self):
        options = set(), set(), set(), set()
        with locked(self.root) as tree:
            plan = prepare(tree, self.pkgs, *options)
            publish(tree, plan, _identity(self.pkgs, options))
        return json.loads(self.log.read_bytes().partition(b"\n")[2])

    def rewrite(self, record):
        body = json.dumps(record).encode()
        self.log.write_bytes(hashlib.sha256(body).hexdigest().encode() + b"\n" + body)

    def deny(self, function=recover_empty, *args, **kwargs):
        with untouched(self.base), refused(self):
            function(self.root, *args, **kwargs)

    def check(self, result):
        self.assertEqual(2, result.status)
        self.assertTrue(any("scriptlet" in s for s in result.messages))
        self.assertTrue(any("example.hook" in s for s in result.messages))
        self.assertEqual(b"9\n", (self.root / VERSION).read_bytes())
        self.assertEqual("payload", (self.root / "lib/p").read_text())
        self.assertTrue((self.root / "lib/p").samefile(self.root / "lib/h"))
        self.assertEqual("p", os.readlink(self.root / "lib/l"))
        self.assertFalse(self.log.exists() or self.stage.exists())

    def test_missing_decision_program(self):
        for custom in (False, True):
            with self.subTest(custom=custom), patch.dict(os.environ):
                os.environ.pop("RP_DECIDE", None)
                program = Path(__file__).resolve().parents[1] / "decide"
                if custom:
                    program = self.base / "missing"
                    os.environ["RP_DECIDE"] = str(program)
                error = FileNotFoundError(2, "Missing decision program", program)
                with patch("placing.common.subprocess.run", side_effect=error):
                    with self.assertRaises(FileNotFoundError):
                        self.deny(recover)

    def test_decision_timeout(self):
        with patch("placing.common.subprocess.run", side_effect=subprocess.TimeoutExpired("decide", 60)):
            with self.assertRaisesRegex(DecisionError, "decision timed out"):
                self.deny(recover)
        self.assertFalse(list(self.root.iterdir()))

    def test_decision_failure_is_not_an_input_refusal(self):
        for code, output in ((1, "Idle\n.\n"), (0, "Idle\n")):
            result = subprocess.CompletedProcess(["decide"], code, output)
            with patch("placing.common.subprocess.run", return_value=result):
                with self.assertRaisesRegex(DecisionError, "decision failed"):
                    self.deny(recover)

    def test_absolute_links_to_retained_names(self):
        entries = [("missing", "skip")]
        apply(self.root, [archive(self.base / "first", entries)], no_extract=["missing"])
        self.assertFalse((self.root / "missing").exists())

        link = [archive(self.base / "more", [("ref", (LINK, "/missing"))], name="more")]
        self.deny(apply, link)
        (self.root / "missing").mkdir()
        self.deny(apply, link)

    def test_absolute_links_to_existing_targets(self):
        apply(self.root, [archive(self.base / "first", [("x/", None), ("y", "keep")])])
        links = [("dir", (LINK, "/x")), ("file", (LINK, "/y"))]
        apply(self.root, [archive(self.base / "more", links, name="more")])
        self.assertEqual(os.readlink(self.root / "dir"), "/x")
        self.assertEqual(os.readlink(self.root / "file"), "/y")

    def test_absolute_link_to_edited_backup(self):
        backup = "backup = cfg\n"
        apply(self.root, [archive(self.base / "first", [("cfg", "old")], extra=backup)])
        (self.root / "cfg").write_text("edited")
        entries = [("cfg", "new"), ("ref", (LINK, "/cfg"))]
        apply(self.root, [archive(self.base / "second", entries, version="2-1", extra=backup)])
        self.assertEqual((self.root / "cfg").read_text(), "edited")
        self.assertEqual((self.root / "cfg.pacnew").read_text(), "new")
        self.assertEqual(os.readlink(self.root / "ref"), "/cfg")

    def test_absolute_link_to_file_being_removed(self):
        apply(self.root, [archive(self.base / "first", [("file", "old")])])
        entries = [("file", "new"), ("ref", (LINK, "/file"))]
        update = archive(self.base / "second", entries, version="2-1")
        self.deny(apply, [update], no_extract=["file"])

    def test_unpublished(self):
        self.commit()
        self.log.rename(self.stage / "manifest")
        self.deny(apply, self.pkgs, require_empty=True)
        self.assertIsNone(recover_empty(self.root, self.pkgs))
        self.assertEqual([], list(self.root.iterdir()))
        self.check(apply(self.root, self.pkgs, require_empty=True))

    def test_retry_final_sync(self):
        sync = os.fsync

        def fail_after_unlink(fd):
            if (os.path.samestat(os.fstat(fd), self.root.stat()) and (self.root / VERSION).exists()
                    and not self.stage.exists() and not self.log.exists()):
                raise OSError(5, "final root sync failed")
            return sync(fd)

        with patch("os.fsync", side_effect=fail_after_unlink):
            with self.assertRaisesRegex(OSError, "final root sync"):
                apply(self.root, self.pkgs, require_empty=True)
            with self.assertRaisesRegex(OSError, "final root sync"):
                recover_empty(self.root, self.pkgs, check_complete=True)
            for retry, args in ((recover, ()), (recover_empty, (self.pkgs,))):
                with self.subTest(retry=retry.__name__), self.assertRaisesRegex(OSError, "final root sync"):
                    retry(self.root, *args)
        self.check(recover_empty(self.root, self.pkgs, check_complete=True))

    def test_lost_final_status(self):
        expected = apply(self.root, self.pkgs, require_empty=True)
        self.assertIsNone(recover_empty(self.root, self.pkgs))
        with untouched(self.base):
            actual = recover_empty(self.root, self.pkgs, check_complete=True)
        self.assertEqual(expected, actual)
        self.deny(recover_empty, self.pkgs, dependencies=["sample"], check_complete=True)
        (self.root / "extra").touch()
        self.deny(recover_empty, self.pkgs, check_complete=True)
        (self.root / "extra").unlink()
        (self.root / "s").write_text("edit")
        self.deny(recover_empty, self.pkgs, check_complete=True)

    def test_bad_request(self):
        self.commit()
        self.deny(apply, self.pkgs, require_empty=True)
        self.deny(apply, [], remove=["sample"])
        self.deny(recover_empty, self.pkgs, dependencies=["sample"])
        self.pkgs[0][0].write_bytes(b"changed")
        self.deny(recover_empty, self.pkgs)
        self.check(recover(self.root))

    def test_checksum(self):
        self.commit()
        self.log.write_bytes(self.log.read_bytes()[:-1])
        self.deny(recover)
        self.deny(recover_empty, self.pkgs)

    def test_unplanned_deletion(self):
        record = self.commit()
        record["unlink"] = ["other"]
        self.rewrite(record)
        self.deny(recover_empty, self.pkgs)

    def test_directory_metadata(self):
        record = self.commit()
        record["dirs"]["lib"][0] = 0o777
        self.rewrite(record)
        self.deny(recover_empty, self.pkgs)

    def test_unrelated_file(self):
        self.commit()
        (self.root / "extra").touch()
        self.deny(recover_empty, self.pkgs)

    def test_missing_inode(self):
        record = self.commit()
        (self.stage / record["moves"]["s"][0]).unlink()
        self.deny(recover)
        self.deny(recover_empty, self.pkgs)

    def test_changed_bytes(self):
        record = self.commit()
        slot = self.stage / record["moves"]["s"][0]
        timestamp = slot.stat().st_mtime_ns
        slot.write_text("xxxx")
        os.utime(slot, ns=(timestamp, timestamp))
        self.deny(recover_empty, self.pkgs)

    def test_changed_links(self):
        record = self.commit()
        slot = self.stage / record["moves"]["lib/l"][0]
        timestamp = slot.lstat().st_mtime_ns
        slot.unlink()
        slot.symlink_to("other")
        os.utime(slot, ns=(timestamp, timestamp), follow_symlinks=False)
        record["moves"]["lib/l"][1] = slot.lstat().st_ino
        self.rewrite(record)
        self.deny(recover_empty, self.pkgs)

    def test_messages_come_from_archives(self):
        record = self.commit()
        record["messages"] = ["forged"]
        self.rewrite(record)
        result = recover_empty(self.root, self.pkgs)
        self.check(result)
        self.assertNotIn("forged", result.messages)

    def test_conflicts_and_lock(self):
        other = [archive(self.base / "other", [("s", "different")], name="other")]
        self.deny(apply, self.pkgs + other)
        with locked(self.root):
            self.deny(apply, self.pkgs)
        file = self.root / "s"
        file.touch()
        self.deny(apply, self.pkgs)
        file.unlink()
        apply(self.root, other)
        self.deny(apply, self.pkgs)
        file.unlink()
        self.deny(apply, self.pkgs)  # still owned in the database

    def test_incomplete_file_list(self):
        folder = self.root / ITEM
        folder.mkdir(parents=True)
        (self.root / VERSION).write_bytes(b"9\n")
        (folder / "desc").write_bytes(b"%NAME%\nsample\n\n%VERSION%\n1-1\n\n")
        files = folder / "files"
        (self.root / "conf").write_bytes(b"edited")
        with locked(self.root) as tree:
            for data in (b"%FILES%\nconf", b"%FILES%\n", b"%FILES%\nconf\n\n%BACKUP%\n"):
                files.write_bytes(data)
                with self.subTest(data=data), self.assertRaisesRegex(Refusal, "Incomplete file list"):
                    local(tree)
            files.write_bytes(b"")
            self.assertEqual(local(tree)["sample"].files, {})
            files.write_bytes(b"%FILES%\nconf\n\n%BACKUP%\nconf\t(null)\n\n")
            self.assertEqual(local(tree)["sample"].backups, {"conf": "(null)"})

    def test_version(self):
        for version in ("3@beta-1", "3!beta-1", "0:2+git~2-1.2", "%rc-1"):
            pkg = archive(self.base / "sample", [], version=version)
            apply(self.root, [pkg])
            self.assertTrue((self.root / "var/lib/pacman/local" / ("sample-" + version)).is_dir())
        for version in ("a:b-1", "3-rc-1", "3=5-1", "3<beta-1", "3>rc-1", "3/rc-1",
                        "3 rc-1", "3-1.2.3"):
            pkg = archive(self.base / "sample", [], version=version)
            self.deny(apply, [pkg])

    def test_missing_backup(self):
        pkg = archive(self.base / "backup", [("s", "default")], extra="backup = s\nbackup = absent\n")
        apply(self.root, [pkg], no_extract=["s"])
        text = (self.root / ITEM / "files").read_text()
        self.assertIn("s\t(null)\nabsent\t(null)\n", text)
        apply(self.root, [], remove=["sample"])
        self.assertFalse((self.root / ITEM).exists())

    def test_shared_mode(self):
        first = archive(self.base / "first", [("shared/", None)])
        second = archive(self.base / "second", [("shared/", None)], name="other", directory_mode=0o751)
        result = apply(self.root, [first, second])
        self.assertTrue(any("first package's mode 0755" in m and "0751" in m for m in result.messages))
        result = apply(self.root, [second])
        self.assertTrue(any("existing mode 0755" in m and "0751" in m for m in result.messages))
        self.assertEqual(0o755, (self.root / "shared").stat().st_mode & 0o7777)

    def test_hard_link_chain(self):
        for order in (1, -1):
            self.root = self.base / str(order)
            self.root.mkdir()
            entries = [("one", "payload"), ("two", (HARD, "one")), ("three", (HARD, "two"))]
            pkg = archive(self.base / "chain", entries[::order])
            result = apply(self.root, [pkg], require_empty=True)
            self.assertEqual(result, recover_empty(self.root, [pkg], check_complete=True))
            origin = self.root / "one"
            self.assertEqual("payload", origin.read_text())
            self.assertTrue(all(origin.samefile(self.root / link) for link in ("two", "three")))
            apply(self.root, [], remove=["sample"])
            self.assertFalse(origin.exists())
        cycle = [("a", (HARD, "b")), ("b", (HARD, "a"))]
        self.deny(apply, [archive(self.base / "cycle", cycle)])

    def test_bad_backup_or_directory(self):
        self.deny(apply, [archive(self.base / "duplicate", [("p", "data")],
                                  extra="backup = p\nbackup = p\n")])
        for mode in (0o111, 0o400):
            self.deny(apply, [archive(self.base / "badmode", [("opt/", None)], directory_mode=mode)])

    def test_default_acl(self):
        # Linux POSIX ACL version 2. Owner rwx, group, mask and other empty.
        entries = [(1, 7), (4, 0), (16, 0), (32, 0)]
        acl = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", t, p, 0xffffffff)
                                              for t, p in entries)
        try:
            os.setxattr(self.root, "system.posix_acl_default", acl)
        except OSError as exc:
            import errno
            if exc.errno == errno.ENOTSUP:
                self.skipTest("Filesystem lacks POSIX ACLs")
            raise
        with self.assertRaisesRegex(Refusal, "default ACL"):
            apply(self.root, self.pkgs, require_empty=True)
        self.assertEqual([], list(self.root.iterdir()))

    def test_unreadable_file(self):
        pkg = archive(self.base / "exec", [("runner", "payload")], file_mode=0o111)
        if os.geteuid():
            with untouched(self.base), self.assertRaisesRegex(Refusal, "runner.*0111"):
                apply(self.root, [pkg], require_empty=True)
            # Exclusive offline callers can still recover a trusted journal.
            self.pkgs = [pkg]
            self.commit()
            self.assertIsNotNone(recover(self.root))
        else:
            result = apply(self.root, [pkg], require_empty=True)
            self.assertEqual(result, recover_empty(self.root, [pkg], check_complete=True))
        self.assertEqual(0o111, (self.root / "runner").stat().st_mode & 0o7777)

    def test_read_only_parent(self):
        if not os.geteuid():
            self.skipTest("Needs unprivileged permissions")
        folder = self.root / "lib"
        folder.mkdir(mode=0o555)
        self.deny(apply, self.pkgs)

    def test_saved_attributes(self):
        pkg = archive(self.base / "backup", [("s", "default")], extra="backup = s\n")
        apply(self.root, [pkg])
        active = self.root / "s"
        saved = self.root / "s.pacsave"
        active.write_text("local change")
        saved.write_text("old copy")
        os.setxattr(active, "user.note", b"local")
        os.setxattr(saved, "user.note", b"old")
        active.chmod(0o600)
        apply(self.root, [], remove=["sample"])
        self.assertEqual("local change", saved.read_text())
        self.assertEqual(0o600, saved.stat().st_mode & 0o7777)
        self.assertEqual(b"local", os.getxattr(saved, "user.note"))
        self.assertEqual(b"old", os.getxattr(self.root / "s.pacsave.1", "user.note"))

    def test_incomplete_retirement(self):
        self.commit()
        self.stage.rename(self.base / "lost-stage")
        self.deny(recover)
        self.deny(recover_empty, self.pkgs)

    def test_xz(self):
        path, _ = self.pkgs[0]
        path.write_bytes(lzma.compress(path.read_bytes()))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.deny(apply, self.pkgs)
        self.check(apply(self.root, [(path, digest)], require_empty=True))

    def test_surviving_renames(self):
        # Simulate arbitrary durable subsets after a crash, including a
        # published hard link whose regular source is still in the stage.
        for mask in range(16):
            with self.subTest(mask=mask):
                self.root = self.base / str(mask)
                self.root.mkdir()
                self.stage, self.log = self.root / STAGE, self.root / LOG
                record = self.commit()
                (self.root / "lib").mkdir()
                for bit, path in enumerate(("lib/h", "lib/l", "s", "lib/p")):
                    if mask & (1 << bit):
                        (self.stage / record["moves"][path][0]).rename(self.root / path)
                self.check(recover_empty(self.root, self.pkgs))


if __name__ == "__main__":
    unittest.main()
