"""Compare a built CLI with pacman from a trusted x86-64 Arch bootstrap.

Run as an unprivileged user in a disposable environment. This executes the
loader and pacman from the supplied bootstrap. No pacman configuration is needed.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path


def compare_records(db, checkout):
    # Decode the raw files separately so even undisplayed fields are checked.
    sys.path[:0] = [str(checkout), str(Path(__file__).resolve().parent)]
    from rp import reader
    from compare_arch import check_fields, check_tree, equal

    def sections(path):
        fields = {}
        data = path.read_bytes().rstrip(b"\n")
        for block in data.split(b"\n\n") if data else ():
            tag, *values = block.decode().split("\n")
            key = tag[1:-1]
            equal("section", tag, f"%{key}%")
            equal("duplicate", key in fields, False)
            fields[key] = values
        return fields

    packages = reader.local(db)
    fields = values = files = backups = scripts = mtree = 0
    local = db / "local"
    equal("database version", (local / "ALPM_DB_VERSION").read_bytes().strip(), b"9")
    folders = {f"{p.name}-{p.version}" for p in packages.values()}
    equal("folder names", folders, {d.name for d in local.iterdir()} - {"ALPM_DB_VERSION"})
    for p in packages.values():
        directory = local / f"{p.name}-{p.version}"
        raw = sections(directory / "desc")
        check_fields(p.name, p.fields, raw)
        equal(p.name, [p.name], raw["NAME"])
        equal(p.name, [p.version], raw["VERSION"])
        fields += len(raw)
        values += sum(map(len, raw.values()))
        listing = sections(directory / "files")
        equal(p.name, list(p.files), listing.pop("FILES", []))
        expected = {}
        for row in listing.pop("BACKUP", []):
            name, digest = row.split("\t")
            equal("duplicate backup", name in expected, False)
            expected[name] = None if digest == "(null)" else digest
        equal(p.name, listing, {})
        equal(p.name, p.backup, expected)
        files += len(p.files)
        backups += len(p.backup)
        equal(p.name, p.script, (directory / "install").is_file())
        scripts += p.script
        rows = reader.installed_defaults(db, p)
        if (directory / "mtree").exists():
            mtree += check_tree((directory / "mtree").read_bytes(), rows)
        else:
            equal(p.name, rows, {})
    print(f"v9 matched {fields} desc fields, {values} values, {files} files, "
          f"{backups} backup rows, {scripts} script markers, {mtree} mtree entries")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="unpacked Arch bootstrap root")
    parser.add_argument("--bootstrap", type=Path,
                        help="run pacman from this trusted bootstrap when root is a new image")
    parser.add_argument("--cli", type=Path,
                        default=Path(__file__).resolve().parents[1] / "rattle-pacman")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    arch = args.bootstrap.resolve(strict=True) if args.bootstrap else root
    if Path("/") in (root, arch) or os.geteuid() == 0:
        parser.error("use an unpacked bootstrap as an unprivileged user")

    lib = arch / "usr/lib"
    reference = [lib / "ld-linux-x86-64.so.2", "--library-path", lib,
                 arch / "usr/bin/pacman", "--config", "/dev/null"]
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

    compare_records(root / "var/lib/pacman", candidate[0].parent)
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
