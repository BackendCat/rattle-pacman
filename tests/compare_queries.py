"""Compare a built CLI with pacman from a trusted x86-64 Arch bootstrap.

Run as an unprivileged user in a disposable environment. This executes the
loader and pacman from the supplied tree. No pacman configuration is needed.
"""

import argparse
import os
import subprocess
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="unpacked Arch bootstrap root")
    parser.add_argument("--cli", type=Path,
                        default=Path(__file__).resolve().parents[1] / "rattle-pacman")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if root == Path("/") or os.geteuid() == 0:
        parser.error("use an unpacked bootstrap as an unprivileged user")

    lib = root / "usr/lib"
    reference = [lib / "ld-linux-x86-64.so.2", "--library-path", lib,
                 root / "usr/bin/pacman", "--config", "/dev/null"]
    candidate = [args.cli.resolve(strict=True)]
    env = {"LC_ALL": "C", "TZ": "UTC", "PATH": "/usr/bin:/bin"}

    def compare(mode, targets=(), expected=0):
        query = ["--root", root, mode, *targets]
        results = [subprocess.run(command + query, env=env, timeout=30, capture_output=True)
                   for command in (reference, candidate)]
        ref, actual = results
        if ref.returncode != expected or actual.returncode != expected:
            raise SystemExit(f"{mode} expected exit {expected}, got {ref.returncode} "
                             f"from pacman and {actual.returncode} from the candidate")
        for stream in ("stdout", "stderr"):
            left, right = getattr(ref, stream), getattr(actual, stream)
            if left != right:
                first = next((i for i, (a, b) in enumerate(zip(left, right)) if a != b),
                             min(len(left), len(right)))
                raise SystemExit(f"{mode} differs on {stream} at byte {first} "
                                 f"for {len(targets)} targets")
        return ref.stdout.splitlines()

    for mode in ("-Q", "-Qi", "-Qk", "-Ql"):
        lines = compare(mode)
        print(f"{mode} matched {len(lines)} lines")
    paths = sorted({row.split(b" ", 1)[1] for row in lines})
    count = 0
    for start in range(0, len(paths), 1500):
        count += len(compare("-Qo", paths[start:start + 1500]))
    print(f"-Qo matched {count} lines for {len(paths)} distinct paths")
    compare("-Q", ["local/bash", "sh", "bash>=0", "bash>=999", "no-such-test-package"], 1)
    compare("-Qo", [root / "bin/sh", root / "usr/bin", root / "no-such-test-file"], 1)
    print("Mixed successful and failed lookups matched")


if __name__ == "__main__":
    main()
