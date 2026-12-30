"""Read-only queries on a local package database, with C locale output in UTC."""

import argparse
from dataclasses import replace
import os
import re
import stat
import sys
from collections import defaultdict
from contextlib import contextmanager
from itertools import groupby
from pathlib import Path
from time import gmtime, strftime

from .engine import satisfies_many
from .reader import local, package as read_archive


def _path(value):
    if not value:
        raise argparse.ArgumentTypeError("expected a directory")
    return Path(value)


def split_options(argv):
    # Python 3.12 parse_intermixed_args can interpret the first word after
    # -- as an option. Keep that entire suffix out of both parsing passes.
    if "--" not in argv:
        return argv, []
    end = argv.index("--")
    return argv[:end], argv[end + 1:]


def _arguments(argv):
    parser = argparse.ArgumentParser(prog="rattle-pacman", allow_abbrev=False)
    parser.add_argument("-Q", "--query", action="store_true", required=True)
    parser.add_argument("-p", "--file", action="store_true")
    parser.add_argument("-i", "--info", action="count", default=0)
    parser.add_argument("-l", "--list", action="store_true")
    parser.add_argument("-k", "--check", action="count", default=0)
    parser.add_argument("-o", "--owns", action="store_true")
    parser.add_argument("-q", "--quiet", action="store_true")
    parser.add_argument("-r", "--root", type=_path)
    parser.add_argument("-b", "--dbpath", type=_path)
    parser.add_argument("targets", nargs="*")
    options, tail = split_options(argv)
    args = parser.parse_intermixed_args(options)
    args.targets.extend(tail)
    if args.file:
        if args.check or args.owns or args.dbpath or not args.targets:
            raise ValueError("archive queries need file arguments and support -Qp, -Qip and -Qlp")
    elif args.root is None:
        raise ValueError("local queries require --root DIR")
    if args.info > 1 or args.check > 1:
        raise ValueError("only single -i and -k checks are supported")
    if args.owns and (args.info or args.list or args.check):
        raise ValueError("--owns cannot be combined with --info, --list or --check")
    return args


def _dependency(value):
    # A colon inside an epoch is part of the version.
    return value.partition(": ")[0]


def _matches(packages, expressions):
    """Map each expression to all installed packages that satisfy it."""
    providers = defaultdict(list)
    for name, package in packages.items():
        providers[name].append((name, package.version))
        for provided in package.fields.get("PROVIDES", ()):
            alias, _, version = provided.partition("=")
            providers[alias].append((name, version or None))

    matches = defaultdict(set)
    pending = []
    for expr in sorted(expressions):
        name = re.split(r"[<>=]", expr, maxsplit=1)[0]
        for package, version in providers.get(name, ()):
            if name == expr:
                matches[expr].add(package)
            else:
                pending.append((package, (expr, name, version)))
    if pending:
        results = satisfies_many([request for _, request in pending])
        for (package, (expr, _, _)), ok in zip(pending, results, strict=True):
            if ok:
                matches[expr].add(package)
    return matches


def _reverse(packages, matches, field):
    reverse = defaultdict(set)
    for name, package in packages.items():
        for value in package.fields.get(field, ()):
            for provider in matches[_dependency(value)]:
                reverse[provider].add(name)
    return reverse


def _size(value, basis=None):
    # The reference switches units only above 2048 of the smaller unit.
    size = int(value)
    basis = size if basis is None else int(basis)
    if not (0 <= size <= 2048 << 60 and 0 <= basis <= 2048 << 60):
        raise ValueError("installed size out of range")
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB"):
        if basis <= 2048:
            return f"{size:.2f} {unit}"
        size /= 1024
        basis /= 1024
    raise ValueError("installed size out of range")


def _date(value):
    try:
        return strftime("%a %b %e %H:%M:%S %Y", gmtime(int(value)))
    except OverflowError as error:
        raise ValueError("package date out of range") from error


def _validation(values):
    if "none" in values:
        return "None"
    labels = (("md5", "MD5 Sum"), ("sha256", "SHA-256 Sum"), ("pgp", "Signature"))
    return "  ".join(label for key, label in labels if key in values) or "Unknown"


def _info(package, matches, required=(), optional=(), *, repo=None, archive=None):
    fields = package.fields

    def field(key, default="None"):
        return "  ".join(fields.get(key, ())) or default

    def row(label, value):
        print(f"{label:<16}: {value or 'None'}")

    options = []
    for value in fields.get("OPTDEPENDS", ()):
        status = " [installed]" if matches[_dependency(value)] else ""
        options.append(value + status)
    reasons = {"0": "Explicitly installed", "1": "Installed as a dependency for another package"}
    if repo is not None:
        row("Repository", repo)
    row("Name", package.name)
    row("Version", package.version)
    row("Description", field("DESC"))
    row("Architecture", field("ARCH"))
    row("URL", field("URL"))
    row("Licenses", field("LICENSE"))
    row("Groups", field("GROUPS"))
    row("Provides", field("PROVIDES"))
    row("Depends On", field("DEPENDS"))
    row("Optional Deps", "\n                  ".join(options))
    if repo is None and archive is None:
        row("Required By", "  ".join(sorted(required)))
        row("Optional For", "  ".join(sorted(optional)))
    row("Conflicts With", field("CONFLICTS"))
    row("Replaces", field("REPLACES"))
    basis = None
    if repo is not None:
        basis = field("CSIZE", "0")
        row("Download Size", _size(basis))
    if archive is not None:
        basis = archive.stat().st_size
        row("Compressed Size", _size(basis))
    row("Installed Size", _size(field("ISIZE" if repo is not None else "SIZE", "0"), basis))
    row("Packager", field("PACKAGER"))
    row("Build Date", _date(field("BUILDDATE", "0")))
    if repo is None:
        if archive is None:
            row("Install Date", _date(field("INSTALLDATE", "0")))
            row("Install Reason", reasons.get(field("REASON", "0"), "Unknown"))
        row("Install Script", "Yes" if package.script else "No")
        row("Validated By", _validation(fields.get("VALIDATION", ("none",) if archive else ())))
        if archive is not None:
            row("Signatures", "Not checked" if Path(str(archive) + ".sig").exists() else "None")
    else:
        methods = [k for k in ("md5", "sha256") if k.upper() + "SUM" in fields]
        if "PGPSIG" in fields:
            methods.append("pgp")
        row("Validated By", _validation(methods))
    print()


_DIR_FLAGS = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def _directory(root_fd, parts, *, resolve_links=False):
    """Walk one component at a time. Never pass a multi-part name to openat."""
    fd = os.dup(root_fd)
    try:
        resolved = []
        pending = list(reversed(parts))
        links = 0
        while pending:
            name = pending.pop()
            if resolve_links and name == "..":
                if not resolved:
                    raise PermissionError("path leaves the query root")
                # Reopen from the anchor. An actual openat("..") could escape
                # if somebody renames the current directory during the walk.
                pending.extend(reversed(resolved[:-1]))
                resolved.clear()
                restart = os.dup(root_fd)
                os.close(fd)
                fd = restart
                continue
            if name in ("", ".", "..") or "/" in name:
                raise ValueError("invalid path component")
            try:
                child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            except NotADirectoryError:
                # -Qo accepts aliases like bin -> usr/bin. Interpret relative
                # targets here so the kernel never follows a host link.
                if not resolve_links or links >= 40:
                    raise
                target = Path(os.readlink(name, dir_fd=fd))
                if target.is_absolute():
                    raise
                links += 1
                pending.extend(reversed(target.parts))
                continue
            resolved.append(name)
            os.close(fd)
            fd = child
        yield fd, resolved
    finally:
        os.close(fd)


def _problem(parent, entry):
    name = os.path.basename(entry.removesuffix("/"))
    if name in ("", ".", ".."):
        raise ValueError("invalid file name")
    try:
        mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
    except OSError as error:
        return error.strerror
    if stat.S_ISDIR(mode) != entry.endswith("/"):
        return "File type mismatch"
    return None


def _problems(root_fd, files):
    def folder(entry):
        return os.path.dirname(entry.removesuffix("/"))

    # Group only adjacent siblings so warnings stay in file list order.
    for path, entries in groupby(sorted(files), folder):
        parts = path.split("/") if path else ()
        try:
            with _directory(root_fd, parts) as (parent, _):
                for entry in entries:
                    problem = _problem(parent, entry)
                    if problem:
                        yield entry, problem
        except OSError as error:
            for entry in entries:
                yield entry, error.strerror


def _check(package, prefix, root_fd, quiet):
    missing = 0
    for entry, problem in _problems(root_fd, package.files):
        missing += 1
        if quiet:
            print(f"{package.name} {prefix}{entry}")
        else:
            print(f"warning: {package.name}: {prefix}{entry} ({problem})", file=sys.stderr)
    if not quiet:
        total = len(package.files)
        print(f"{package.name}: {total} total file{'s' if total != 1 else ''}, "
              f"{missing} missing file{'s' if missing != 1 else ''}")
    return bool(missing)


def _owner_key(root, root_fd, target, supplied_root):
    path = Path(target).absolute()
    # Strip the spelling supplied by the caller. Only walk the remainder
    # from the open image root, without dereferencing the final link.
    if path.is_relative_to(supplied_root):
        path = root / path.relative_to(supplied_root)
    if not path.is_relative_to(root):
        path = Path(os.path.abspath(path))
    if not path.is_relative_to(root) or path == root:
        return None
    parts = path.relative_to(root).parts
    if parts[-1] == "..":
        return None
    try:
        with _directory(root_fd, parts[:-1], resolve_links=True) as (parent, resolved):
            try:
                mode = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False).st_mode
                directory = stat.S_ISDIR(mode)
            except FileNotFoundError:
                # A missing file may still have an owner in the database.
                directory = target.endswith("/")
            return "/".join([*resolved, parts[-1]]) + ("/" if directory else "")
    except FileNotFoundError:
        if os.path.isabs(target) and ".." not in parts:
            return "/".join(parts) + ("/" if target.endswith("/") else "")
        return None
    except OSError:
        return None


def _owners(args, packages, root, root_fd, prefix):
    if not args.targets:
        print("error: no targets specified (use -h for help)", file=sys.stderr)
        return 1
    supplied_root = args.root.absolute()
    keys = [_owner_key(root, root_fd, path, supplied_root) for path in args.targets]
    owners = {key: [] for key in keys}
    for package in packages.values():
        for entry in package.files:
            if entry in owners and (entry.endswith("/") or not owners[entry]):
                owners[entry].append(package)
    failures = 0
    for target, key in zip(args.targets, keys):
        if not owners[key]:
            print(f"error: No package owns {target.rstrip('/') or '/'}", file=sys.stderr)
            failures += 1
        for package in owners[key]:
            if args.quiet:
                print(package.name)
            else:
                print(f"{prefix}{key} is owned by {package.name} {package.version}")
    return failures


def _query(args, packages, root, root_fd):
    prefix = os.path.join(str(root), "")
    if args.owns:
        return _owners(args, packages, root, root_fd, prefix)

    targets = [name.removeprefix("local/") for name in args.targets]
    expressions = {_dependency(name) for name in targets if name not in packages}
    if args.info:
        for package in packages.values():
            for field in ("DEPENDS", "OPTDEPENDS"):
                expressions.update(map(_dependency, package.fields.get(field, ())))
    matches = _matches(packages, expressions) if expressions else {}
    if args.info:
        required = _reverse(packages, matches, "DEPENDS")
        optional = _reverse(packages, matches, "OPTDEPENDS")

    failed = not packages
    for target in targets or packages:
        if target in packages:
            package = packages[target]
        else:
            candidates = matches[_dependency(target)]
            if not candidates:
                print(f"error: package '{target}' was not found", file=sys.stderr)
                failed = True
                continue
            # For a dependency expression, even a real package of that name
            # competes with virtual providers in alphabetical order.
            package = packages[min(candidates)]
        if args.info:
            _info(package, matches, required[package.name], optional[package.name])
        if args.list:
            label = "" if args.quiet else package.name + " "
            for entry in sorted(package.files):
                print(label + prefix + entry)
        if args.check:
            failed |= _check(package, prefix, root_fd, args.quiet)
        if not (args.info or args.list or args.check):
            print(package.name if args.quiet else f"{package.name} {package.version}")
    return int(failed)


def _archives(args):
    # Unknown PKGINFO keys must not supply local database fields such as VALIDATION.
    aliases = {"pkgdesc": "DESC", "arch": "ARCH", "url": "URL", "license": "LICENSE",
               "group": "GROUPS", "depend": "DEPENDS", "optdepend": "OPTDEPENDS",
               "conflict": "CONFLICTS", "provides": "PROVIDES", "replaces": "REPLACES",
               "size": "SIZE", "packager": "PACKAGER", "builddate": "BUILDDATE"}
    prefix = os.path.join(str(args.root.resolve()), "") if args.root else "/"
    for filename in args.targets:
        path = Path(filename)
        p = read_archive(path)
        if args.info:
            fields = {aliases[k]: v for k, v in p.fields.items() if k in aliases}
            _info(replace(p, fields=fields), defaultdict(set), archive=path)
        if args.list:
            label = "" if args.quiet else p.name + " "
            for entry in p.files:
                print(label + prefix + entry)
        if not (args.info or args.list):
            print(p.name if args.quiet else f"{p.name} {p.version}")
    return 0


def main(argv: list[str]) -> int:
    args = _arguments(argv)
    if args.file:
        return _archives(args)
    root = args.root.resolve(strict=True)
    root_fd = os.open(root, _DIR_FLAGS)
    try:
        if args.dbpath is None:
            with _directory(root_fd, ("var", "lib", "pacman")) as (db_fd, _):
                packages = local(Path(f"/proc/self/fd/{db_fd}"))
        else:
            packages = local(args.dbpath)
        return _query(args, dict(sorted(packages.items())), root, root_fd)
    finally:
        os.close(root_fd)
