"""Check the working directory before any build or test command runs."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class Tools(unittest.TestCase):
    def test_script_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            other = root / "other"
            for tree in (root, other):
                (tree / "tools").mkdir(parents=True)
                compiler = tree / ".cache/upstream/rattle/build/rattle"
                compiler.parent.mkdir(parents=True)
                compiler.touch(mode=0o755)
            (root / "dirname").symlink_to(shutil.which("dirname"))
            for command in ("bazel", "python3"):
                stub = root / command
                stub.write_text('#!/bin/sh\npwd > "$RESULT"\nexit 79\n')
                stub.chmod(0o755)
            for name in ("build.sh", "test.sh"):
                with self.subTest(name=name):
                    script = Path("tools") / name
                    shutil.copy(Path(__file__).resolve().parents[1] / script, root / script)
                    result = root / (name + ".result")
                    run = subprocess.run(["/bin/sh", script], cwd=root, capture_output=True, timeout=10,
                                         env={"PATH": str(root), "CDPATH": str(other), "RESULT": str(result)})
                    self.assertEqual(run.returncode, 79, run)
                    self.assertEqual(result.read_text().strip(), str(root))
