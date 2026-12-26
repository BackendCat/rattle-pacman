"""Build a new disposable root from signed local inputs and check it with pacman.

Use an unprivileged Linux account. Run this whole test in one fakeroot session
for file ownership checks. The output directory must be new. The loader and
pacman from the explicitly supplied, trusted bootstrap are executed.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
CLI = SOURCE / "rattle-pacman"


def stop_after_publish(args):
    """Simulate a stop at the first durable point before file placement."""
    sys.path.insert(0, str(SOURCE))
    import placing
    from rp import sync

    class Stopped(Exception):
        pass

    publish = placing.publish

    def stop(*a, **kw):
        publish(*a, **kw)
        raise Stopped

    with patch("placing.publish", stop):
        try:
            sync.main(args, install=True)
        except Stopped:
            return
    raise AssertionError("did not reach journal publication")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bootstrap", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--packages", required=True)
    parser.add_argument("--keyring", required=True)
    parser.add_argument("--repo", action="append", required=True)
    parser.add_argument("--interrupt", action="store_true")
    parser.add_argument("targets", nargs="+")
    args = parser.parse_args()
    # fakeroot changes getuid(). The kernel still reports the actual account.
    uid = next(line for line in Path("/proc/self/status").read_text().splitlines()
               if line.startswith("Uid:"))
    if "0" in uid.split()[1:]:
        parser.error("run under an unprivileged account")
    os.environ.update(LC_ALL="C", TZ="UTC")
    arch = args.bootstrap.resolve(strict=True)
    if arch == Path("/"):
        parser.error("give an unpacked bootstrap")
    lib = arch / "usr/lib"
    root = args.root.absolute()
    oracle = [lib / "ld-linux-x86-64.so.2", "--library-path", lib,
              arch / "usr/bin/pacman", "--config", "/dev/null", "--root", root]
    repos = [part for spec in args.repo for part in ("--repo", spec)]
    flags = [*repos, "--packages", args.packages, *args.targets]
    plan = subprocess.check_output([CLI, "-Sp", "--print-format", "%n %v", *flags],
                                   timeout=180).splitlines(keepends=True)
    if not plan:
        raise AssertionError("empty plan")
    root.mkdir(mode=0o700)
    install = [str(root), "--keyring", args.keyring, *flags]
    if args.interrupt:
        stop_after_publish(install)
        install.append("--resume")
    def run_install(action):
        result = subprocess.run([CLI, "install-empty", *install], stdout=subprocess.PIPE, timeout=600)
        expected = f"{action} {len(plan)} packages in {root}\n".encode()
        if result.returncode not in (0, 2) or result.stdout != expected:
            raise AssertionError(f"expected {action}, got {result.returncode} {result.stdout!r}")
        print(result.stdout.decode(), end="")
        return result.returncode

    status = run_install("Resumed placement of" if args.interrupt else "Placed")
    print(f"Placement status {status}")
    if args.interrupt:
        if run_install("Verified completed placement of") != status:
            raise AssertionError("lost completion status on a second --resume")
    query = subprocess.check_output([*oracle, "-Q"], timeout=120)
    planned = b"".join(sorted(plan, key=lambda line: line.split(b" ", 1)[0]))
    if query != planned or query != subprocess.check_output([CLI, "--root", root, "-Q"], timeout=120):
        raise AssertionError("different packages or versions")
    for mode in ("-Qkk", "-Dk"):
        checked = subprocess.run([*oracle, mode], capture_output=True, timeout=180)
        if checked.returncode or checked.stderr:
            raise AssertionError(f"pacman {mode} failed: {checked.stderr[:512]!r}")
        if mode == "-Qkk" and len(checked.stdout.splitlines()) != len(plan):
            raise AssertionError("incomplete file checks")
    print(f"Plan, both inventories, pacman -Qkk and -Dk agree for {len(plan)} packages")


if __name__ == "__main__":
    main()
