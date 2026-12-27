"""Exercise the independent snapshot checks without a network or an Arch root."""
from io import BytesIO
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest

import compare_arch


class Comparison(unittest.TestCase):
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
