"""Read-only sync queries and package plans on decoded packages."""
from dataclasses import dataclass
from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
import subprocess


class Refusal(ValueError):
    """A request or an input cannot be used for this plan."""


@dataclass(frozen=True)
class Plan:
    install: tuple
    remove: tuple
    repositories: tuple[str, ...]
    cycles: tuple[tuple[str, ...], ...]
    dependencies: tuple[str, ...]


def _word(value):
    if not isinstance(value, str) or not value or not value.isascii() or any(
            not 33 <= ord(c) <= 126 for c in value):
        raise Refusal("expected a nonempty ASCII name, version or expression")
    return value


def _words(values):
    if isinstance(values, (str, bytes)):
        raise Refusal("expected a sequence of separate names or expressions")
    return " ".join(map(_word, values))


def _ignored(patterns, sync, local, *, groups=False):
    """Expand wildcard policy once over the names visible in this request."""
    values = [part for value in _words(patterns).split() for part in value.split(",") if part]
    if not any(c in value for value in values for c in "*?["):
        return _words(values)
    packages = [p for _, p in sync] + local
    if groups:
        pool = {g for p in packages for g in p.fields.get("GROUPS", p.fields.get("group", ()))}
    else:
        pool = {p.name for p in packages}
    return _words(sorted(n for n in pool if any(fnmatchcase(n, pat) for pat in values)))


def _rows(packages):
    for name in sorted(packages):
        p = packages[name]
        if name != p.name or not re.fullmatch(r"[a-zA-Z0-9_@+][a-zA-Z0-9_@+.\-]*", name):
            raise Refusal(f"invalid package key {name!r}")
        yield p


_FIELDS = (("PROVIDES", "provides"), ("DEPENDS", "depend"), ("CONFLICTS", "conflict"),
           ("REPLACES", "replaces"), ("GROUPS", "group"))


def _row(repo, p):
    fields = [_words(p.fields.get(key, p.fields.get(alt, ()))) for key, alt in _FIELDS]
    return "\t".join(["S" if repo else "L", repo, _word(p.name), _word(p.version), *fields])


def _ids(field, n):
    ids = tuple(int(v) for v in field.split())
    if any(i < 0 or i >= n for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("invalid package references in planner reply")
    return ids


def _read(line, sync, local):
    if line.startswith("NO\t"):
        return Refusal(line[3:])
    status, added, removed, cycles, roots = line.split("\t")
    if status != "OK":
        raise ValueError("malformed planner reply")
    n = len(sync)
    incoming = _ids(added, n)
    outgoing = _ids(removed, n + len(local))
    explicit = set(_ids(roots, n))
    paths = tuple(_ids(path, n) for path in cycles.split(",")) if cycles else ()
    if (any(k < n for k in outgoing) or not explicit.issubset(incoming)
            or any(not path or not set(path).issubset(incoming) for path in paths)):
        raise ValueError("inconsistent planner reply")
    return Plan(tuple(sync[k][1] for k in incoming), tuple(local[k-n] for k in outgoing),
                tuple(sync[k][0] for k in incoming),
                tuple(tuple(sync[k][1].name for k in path) for path in paths),
                tuple(sync[k][1].name for k in incoming if k not in explicit))


def _batch(repos, requests):
    sync = [(_word(repo), p) for repo, rows in repos.items() for p in _rows(rows)]
    lines = [_row(repo, p) for repo, p in sync]
    lines.append(".")
    states = []
    for installed, options in requests:
        local = list(_rows(installed))
        states.append(local)
        lines.extend(_row("", p) for p in local)
        flags = "".join(v for k, v in (("upgrade", "u"), ("needed", "n"),
                                        ("strict_providers", "s")) if options.get(k))
        lines.append("\t".join(["Q", flags, _ignored(options.get("ignore", ()), sync, local),
                               _ignored(options.get("ignore_groups", ()), sync, local, groups=True),
                               _words(options.get("targets", ()))]))
    planner = Path(os.environ.get("RP_PLANNER", Path(__file__).resolve().with_name("planner")))
    if not planner.is_absolute():
        raise ValueError("RP_PLANNER must be an absolute path")
    try:
        proc = subprocess.run([planner], input=("\n".join(lines) + "\n").encode("ascii"),
                              stdout=subprocess.PIPE, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"cannot run the package planner: {exc}") from exc
    if proc.returncode:
        raise ValueError("the package planner failed")
    if not proc.stdout.endswith(b"\n"):
        raise ValueError("unterminated response from the package planner")
    replies = proc.stdout.decode("ascii")[:-1].split("\n")
    if len(replies) == 1 and replies[0].startswith("INVALID\t"):
        raise Refusal(replies[0][8:])
    if len(replies) != len(states):
        raise ValueError("incomplete response from the package planner")
    return [_read(reply, sync, local) for reply, local in zip(replies, states)]


def solve(repos, installed, targets=(), *, upgrade=False, ignore=(), ignore_groups=(),
          needed=False, strict_providers=False):
    """Return a checked plan, or raise Refusal. Explicit targets override ignore."""
    request = dict(targets=targets, upgrade=upgrade, ignore=ignore, ignore_groups=ignore_groups,
                   needed=needed, strict_providers=strict_providers)
    result, = _batch(repos, [(installed, request)])
    if isinstance(result, Refusal):
        raise result
    return result


def info(repos, targets=()):
    """Look up repository records by exact name, optionally qualified by repo/."""
    if not targets:
        return [(repo, p) for repo, rows in repos.items() for p in _rows(rows)]
    result = []
    for target in targets:
        prefix, _, name = target.rpartition("/")
        matches = [(repo, rows[name]) for repo, rows in repos.items()
                   if (not prefix or prefix == repo) and name in rows]
        if not matches:
            raise Refusal(f"target not found: {target}")
        result.extend(matches)
    return result


_CLASSES = {
    'alnum': 'a-z0-9', 'alpha': 'a-z', 'blank': r' \t', 'cntrl': r'\x00-\x1f\x7f',
    'digit': '0-9', 'graph': '!-~', 'lower': 'a-z', 'print': ' -~',
    'punct': r'!-/:-@\x5b-\x60{-~', 'space': r'\s', 'upper': 'a-z', 'xdigit': '0-9a-f',
}


def _pattern(term):
    # Translate standalone bracket classes such as [[:digit:]] in the C locale.
    def bracket(match):
        chars = _CLASSES.get(match[2])
        if chars is None:
            raise Refusal(f"unknown character class: {match[2]}")
        return "[" + match[1] + chars + "]"

    expr = re.sub(r"\[(\^?)\[:([a-z]+):\]\]", bracket, term)
    if '[[:' in expr or '[^[:' in expr:
        raise Refusal("use a standalone character class")
    try:
        return re.compile(expr, re.I | re.ASCII)
    except re.error:
        # Some literal name fragments, such as ++, are not expressions.
        if re.fullmatch(r"[a-zA-Z0-9_@+.\-]+", term):
            return None
        raise


def search(repos, terms=()):
    """Case-insensitive regular expressions. All terms must match."""
    try:
        patterns = [(t, _pattern(t)) for t in terms]
    except (re.error, OverflowError, RecursionError) as exc:
        raise Refusal(f"invalid search expression: {exc}") from exc
    result = []
    for repo, p in info(repos):
        values = [p.name, *p.fields.get("DESC", ()), *(v.partition("=")[0] for v in p.fields.get("PROVIDES", ())),
                  *p.fields.get("GROUPS", ())]
        if all(t in p.name or (pat is not None and any(pat.search(v) for v in values))
               for t, pat in patterns):
            result.append((repo, p))
    return result
