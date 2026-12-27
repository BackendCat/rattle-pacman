"""Exercise the library example from docs/usage.md after a normal Bazel build."""
from pathlib import Path
import subprocess
import unittest

EXAMPLE = Path(__file__).resolve().parents[1] / "bazel-bin/examples/inspect"


class Example(unittest.TestCase):
    def test_name_is_required_even_with_matching_provision(self):
        data = b"pkgname = other\npkgver = 3-1\nprovides = reader=3\n"
        result = subprocess.run([EXAMPLE], input=data, capture_output=True, timeout=10)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, b"other 3-1 satisfies reader>=2: false\n", b""))

    def test_epoch_and_required_fields(self):
        for version, expected in ((b"1.9-1", b"false"), (b"1:1.9-1", b"true")):
            data = b"pkgname = reader\npkgver = " + version + b"\n"
            result = subprocess.run([EXAMPLE], input=data, capture_output=True, timeout=10)
            line = b"reader " + version + b" satisfies reader>=2: " + expected + b"\n"
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, line, b""))
        for bad in (b"", b"pkgname = reader\n", data * 2, b"invalid",
                    data + b"pkgname = reader\n", data + b"pkgver = 1:1.9-1\n"):
            result = subprocess.run([EXAMPLE], input=bad, capture_output=True, timeout=10)
            self.assertEqual((result.returncode, result.stdout), (1, b""))
            self.assertTrue(result.stderr)


if __name__ == "__main__":
    unittest.main()
