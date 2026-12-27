"""Repository inspection and offline planning. No network access."""
import argparse
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit, unquote, quote

import solving
from . import query, reader


def _directory(value):
    if value.startswith("file:"):
        url = urlsplit(value)
        if url.netloc not in ("", "localhost") or url.query or url.fragment or not url.path.startswith("/"):
            raise argparse.ArgumentTypeError("expected a local file URL")
        value = unquote(url.path)
    if not value or "://" in value:
        raise argparse.ArgumentTypeError("expected a directory or a file URL")
    return Path(value).absolute()


def _arguments(argv, install):
    options, tail = query.split_options(argv)
    parser = argparse.ArgumentParser(prog="rattle-pacman" + (" install-empty" if install else ""),
                                     allow_abbrev=False)
    parser.add_argument("--repo", metavar="NAME=DB", action="append", required=True,
                        help="read a local sync database, in the order given")
    parser.add_argument("--packages", type=_directory, required=install, help="local archive directory")
    if install:
        parser.add_argument("destination", type=query._path, nargs="?" if tail else None)
        parser.add_argument("--resume", action="store_true",
                            help="retry an interrupted install in the same private, originally empty root")
        parser.add_argument("--keyring", type=Path, required=True, help="trusted public keys for gpgv")
    else:
        parser.add_argument("-S", "--sync", action="store_true", required=True)
        parser.add_argument("-r", "--root", type=query._path, help="installed state, default empty")
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("-i", "--info", action="store_true")
        action.add_argument("-s", "--search", action="store_true")
        action.add_argument("-p", "--print", action="store_true")
        parser.add_argument("-q", "--quiet", action="store_true")
        parser.add_argument("-u", "--sysupgrade", action="store_true")
        parser.add_argument("--print-format")
        parser.add_argument("--ignore", action="append", default=[])
        parser.add_argument("--ignoregroup", action="append", default=[])
        parser.add_argument("--needed", action="store_true")
    parser.add_argument("targets", nargs="+" if install and not tail else "*")
    args = parser.parse_intermixed_args(options)
    if install and args.destination is None:
        try:
            args.destination = query._path(tail[0])
        except argparse.ArgumentTypeError as exc:
            parser.error(str(exc))
        tail = tail[1:]
    args.targets.extend(tail)
    if install and not args.targets:
        parser.error("specify an installation target")
    if not install:
        if (args.sysupgrade or args.print_format or args.ignore or args.ignoregroup or args.needed) and not args.print:
            parser.error("use --print for planning options")
        if args.sysupgrade and not args.root:
            parser.error("--sysupgrade requires --root")
        if args.print and not args.sysupgrade and not args.targets:
            parser.error("specify a target or --sysupgrade")
        if args.quiet and not args.search:
            parser.error("--quiet requires --search")
    return args


def _repositories(specs):
    repos = {}
    for spec in specs:
        name, _, path = spec.partition("=")
        if not path or not re.fullmatch("[A-Za-z0-9_+.-]+", name) or name in repos:
            raise ValueError("use --repo NAME=DB with a unique name")
        repos[name] = reader.repository(Path(path))
    return repos


def filename(p):
    name = reader._one(p.fields, "FILENAME")
    if not re.fullmatch(r"[a-zA-Z0-9_@+][!-.0-~]*\.pkg\.tar\.(?:zst|xz)", name):
        raise ValueError(f"invalid archive file name {name!r}")
    return name


_PRINT_FIELDS = dict(zip("eaghmspuCDGHLMOPR",
    ("BASE", "ARCH", "PGPSIG", "SHA256SUM", "MD5SUM", "CSIZE", "PACKAGER", "URL",
     "CHECKDEPENDS", "DEPENDS", "GROUPS", "CONFLICTS", "LICENSE", "MAKEDEPENDS",
     "OPTDEPENDS", "PROVIDES", "REPLACES"), strict=True))
_PRINT_FIELDS["d"] = "DESC"


def _render(p, repo, args):
    location = name = filename(p)
    if args.packages:
        location = "file://" + quote(str(args.packages / name), safe="/:@+")
    values = {"n": p.name, "v": p.version, "r": repo, "l": location, "f": name}

    def expand(match):
        code = match[1]
        if code == "b":
            return query._date(reader._one(p.fields, "BUILDDATE"))
        if code in _PRINT_FIELDS:
            return " ".join(p.fields.get(_PRINT_FIELDS[code], ()))
        return values.get(code, match[0])

    # Unknown codes and %% pass through. Do not rescan package text as a format.
    return re.sub(r"%([%a-zA-Z])", expand, args.print_format or "%l")


def _installed(root):
    if root is None:
        return {}
    fd = os.open(root, query._DIR_FLAGS)
    try:
        with query._directory(fd, ("var", "lib", "pacman")) as (db_fd, _):
            return reader.local(Path(f"/proc/self/fd/{db_fd}"))
    finally:
        os.close(fd)


def _information(repos, targets):
    if not targets:
        return solving.info(repos), 0
    rows, errors = [], 0
    for target in targets:
        prefix, _, _ = target.rpartition("/")
        if prefix and prefix not in repos:
            print(f"error: repository '{prefix}' does not exist", file=sys.stderr)
            errors += 1
        try:
            rows.extend(solving.info(repos, [target]))
        except solving.Refusal:
            print(f"error: package '{target}' was not found", file=sys.stderr)
            errors += 1
    return rows, errors


def main(argv, *, install=False):
    args = _arguments(argv, install)
    repos = _repositories(args.repo)
    if install:
        from .install import install_empty
        plan = solving.solve(repos, {}, args.targets)
        return install_empty(plan, args.destination, args.packages, args.keyring, resume=args.resume)
    installed = _installed(args.root)
    if args.info:
        rows, errors = _information(repos, args.targets)
        expressions = {query._dependency(v) for _, p in rows for v in p.fields.get("OPTDEPENDS", ())}
        matches = query._matches(installed, expressions)
        for repo, p in rows:
            query._info(p, matches, repo=repo)
        return errors
    if args.search:
        rows = solving.search(repos, args.targets)
        for repo, p in rows:
            if args.quiet:
                print(p.name)
                continue
            label = f"{repo}/{p.name} {p.version}"
            groups = p.fields.get("GROUPS")
            if groups:
                label += " (" + " ".join(groups) + ")"
            if p.name in installed:
                old = installed[p.name].version
                label += " [installed]" if p.version == old else f" [installed: {old}]"
            print(label)
            print("    " + " ".join(p.fields.get("DESC", ())))
        return int(not rows)
    plan = solving.solve(repos, installed, args.targets, upgrade=args.sysupgrade,
                         ignore=args.ignore, ignore_groups=args.ignoregroup, needed=args.needed)
    for p, repo in zip(plan.install, plan.repositories, strict=True):
        print(_render(p, repo, args))
    return 0
