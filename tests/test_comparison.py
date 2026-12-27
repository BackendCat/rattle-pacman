"""Exercise the independent snapshot checks without a network or an Arch root."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compare_arch


class Comparison(unittest.TestCase):
    def test_snapshot_archive_identity(self):
        with patch.object(compare_arch, "metadata", side_effect=[b"pkgname = q\npkgver = 1-1\n", b""]):
            with self.assertRaisesRegex(AssertionError, "snapshot identity"):
                compare_arch.check_archive(None, None, None, None, identity=("p", "1-1"))

    def test_snapshot_filename_and_identity(self):
        name, version = "note+@_7", "3!beta-1"
        filename = f"{name}-{version}-any.pkg.tar.zst"
        row = {"FILENAME": [filename], "VERSION": [version], "SHA256SUM": ["fake"]}
        with (TemporaryDirectory() as folder, redirect_stdout(StringIO()),
              patch.object(compare_arch, "fetch") as fetch,
              patch.object(compare_arch, "check_archive", return_value=(0, 0, 0, 0)) as check):
            compare_arch.check_packages("all", Path(folder), None, None, ["core/" + name],
                                        {name: row}, {name: []})
            self.assertTrue(fetch.call_args.args[0].endswith("note+@_7-3%21beta-1-any.pkg.tar.zst"))
            self.assertEqual(check.call_args.kwargs["identity"], (name, version))
            row["FILENAME"] = ["a/" + filename]
            with self.assertRaisesRegex(ValueError, "Unexpected package filename"):
                compare_arch.check_packages("all", Path(folder), None, None, ["core/" + name],
                                            {name: row}, {name: []})

    def test_file_list_before_description(self):
        desc = b"%NAME%\np\n\n%VERSION%\n1-1\n\n"
        with TemporaryDirectory() as folder:
            path = Path(folder) / "test.files"
            for directory in ("p-1-1", "p-2-1"):
                with tarfile.open(path, "w") as tar:
                    for name, data in ((directory + "/files", b"%FILES%\na\n"), ("p-1-1/desc", desc)):
                        item = tarfile.TarInfo(name)
                        item.size = len(data)
                        tar.addfile(item, BytesIO(data))
                if directory == "p-1-1":
                    self.assertEqual(compare_arch.database(path)["p"]["FILES"], ["a"])
                else:
                    with self.assertRaisesRegex(AssertionError, "p-2-1"):
                        compare_arch.database(path)


if __name__ == "__main__":
    unittest.main()
