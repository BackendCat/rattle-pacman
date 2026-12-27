"""The CLI authenticates the plan in private before handing anything to placement."""
import hashlib
from io import StringIO
import os
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rp import install
from rp.reader import Package


class Offline(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.directory = self.base / "empty"
        self.directory.mkdir()
        self.archive = self.base / "demo-1-1-any.pkg.tar.zst"
        self.archive.write_bytes(b"fixture")
        self.keyring = self.base / "public.gpg"
        self.keyring.write_bytes(b"invalid keyring")
        self.fields = {"FILENAME": [self.archive.name], "ARCH": ["any"], "CSIZE": ["7"],
                       "SHA256SUM": [hashlib.sha256(b"fixture").hexdigest()]}
        self.p = Package("demo", "1-1", (), fields=self.fields)
        self.plan = SimpleNamespace(install=(self.p,), remove=(), dependencies=())

    def refuse(self, pattern):
        with patch("placing.apply") as apply:
            with self.assertRaisesRegex(ValueError, pattern):
                install.install_empty(self.plan, self.directory, self.base, self.keyring)
            apply.assert_not_called()
        self.assertFalse(list(self.directory.iterdir()))

    def test_scratch_inside_image(self):
        alias = self.base / "scratch"
        alias.symlink_to(self.directory)
        for tmp in (self.directory, alias):
            with (self.subTest(tmp=tmp), patch.dict(os.environ, {"TMPDIR": str(tmp)}),
                  patch("tempfile.tempdir", None)):
                self.refuse("temporary directory")

    def test_resume_scratch_below_image(self):
        work = self.directory / "work"
        work.mkdir()
        with (patch.dict(os.environ, {"TMPDIR": str(work)}), patch("tempfile.tempdir", None),
              self.assertRaisesRegex(ValueError, "temporary directory")):
            install.install_empty(self.plan, self.directory, self.base, self.keyring, resume=True)

    def test_scratch_fallback(self):
        env = {"TMPDIR": str(self.base / "absent"), "TEMP": str(self.base), "TMP": str(self.directory)}
        with patch.dict(os.environ, env):
            self.assertEqual(install._scratch(self.directory), self.base.resolve())

    def test_bad_checksum(self):
        self.archive.write_bytes(b"changed")
        self.refuse("SHA-256")

    def test_no_signature(self):
        self.refuse("PGPSIG")

    def test_invalid_signature(self):
        Path(str(self.archive) + ".sig").write_bytes(b"invalid data")
        self.refuse("gpgv rejected")

    def test_no_keyring(self):
        self.keyring.unlink()
        self.refuse("keyring")

    def test_occupied(self):
        marker = self.directory / "present"
        marker.touch()
        with self.assertRaisesRegex(ValueError, "Preserve.*--resume.*original inputs"):
            install.install_empty(self.plan, self.directory, self.base, self.keyring)
        self.assertTrue(marker.exists())

    def test_resume_authenticates_before_recovery(self):
        (self.directory / ".rattle-place.log").touch()
        Path(str(self.archive) + ".sig").write_bytes(b"invalid data")
        with patch("placing.apply") as apply, patch("placing.recover_empty") as recover:
            with self.assertRaisesRegex(ValueError, "gpgv rejected"):
                install.install_empty(self.plan, self.directory, self.base, self.keyring, resume=True)
            recover.assert_not_called()
            apply.assert_not_called()

    def test_resume_uses_fresh_pairs_and_preserves_status(self):
        pair = self.archive, self.fields["SHA256SUM"][0]
        completed = SimpleNamespace(status=2, messages=())
        with (patch("rp.install._stage", return_value=pair),
              patch("placing.apply", return_value=completed) as apply,
              patch("placing.recover_empty", return_value=completed) as recover,
              patch("builtins.print")):
            def retry():
                status = install.install_empty(self.plan, self.directory, self.base,
                                               self.keyring, resume=True)
                self.assertEqual(2, status)
            retry()
            recover.assert_called_once_with(self.directory, [pair], dependencies=(), check_complete=True)
            apply.assert_not_called()
            recover.return_value = None
            retry()
            apply.assert_called_once_with(self.directory, [pair], dependencies=(), require_empty=True)

    def test_resume_command_preserves_completion_status(self):
        from placing.journal import result
        cli = str(Path(__file__).resolve().parents[1] / "rattle-pacman")
        argv = [cli, "install-empty", str(self.directory), "--resume", "--repo", "r=db",
                "--packages", str(self.base), "--keyring", str(self.keyring), "demo"]
        pair = self.archive, self.fields["SHA256SUM"][0]
        for expected, messages in ((0, set()), (2, {"Skipped scriptlet"})):
            with (self.subTest(status=expected), patch.object(sys, "argv", argv),
                  patch.object(sys, "path", sys.path.copy()), patch("sys.stdout", StringIO()),
                  patch("sys.stderr", StringIO()) as errors, patch("rp.sync._repositories", return_value={}),
                  patch("solving.solve", return_value=self.plan), patch("rp.install._stage", return_value=pair),
                  patch("placing.recover_empty", return_value=result(messages))):
                with self.assertRaises(SystemExit) as exit_code:
                    runpy.run_path(cli, run_name="__main__")
                self.assertEqual(exit_code.exception.code, expected)
                self.assertEqual("Skipped scriptlet" in errors.getvalue(), bool(messages))
                if messages:
                    self.assertEqual(errors.getvalue().splitlines()[0],
                                     "File changes committed. Some actions were skipped.")

    def test_staging_checks_the_archive_against_the_plan(self):
        Path(str(self.archive) + ".sig").write_bytes(b"fixture")
        archive = Package("demo", "1-1", (), fields={"arch": ["any"], "depend": ["lib"]})
        with patch("rp.install._verify_signature"), patch("rp.install.package", return_value=archive):
            self.refuse("disagrees with repository DEPENDS")

    def test_signed_metadata_must_match(self):
        q = Package("demo", "1-1", (), fields={"arch": ["any"]})
        install._check_fields(self.p, q)
        for key in ("DEPENDS", "PROVIDES", "CONFLICTS", "REPLACES", "GROUPS"):
            self.fields[key] = ["other"]
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                install._check_fields(self.p, q)
            self.fields.pop(key)
        q.name = "other"
        with self.assertRaisesRegex(ValueError, "identity"):
            install._check_fields(self.p, q)


if __name__ == "__main__":
    unittest.main()
