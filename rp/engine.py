"""Batch requests to the Rattle library. Each output belongs to one input."""
from pathlib import Path
from subprocess import run, PIPE, TimeoutExpired

KERNEL = Path(__file__).resolve().with_name("kernel")


def batch(command: bytes, rows: list[bytes]) -> list[bytes]:
    if not rows:
        return []
    if any(b"\0" in row for row in rows):
        raise ValueError("NUL in an input record")
    try:
        result = run([KERNEL], input=b"".join(command + row + b"\0" for row in rows),
                     stdout=PIPE, timeout=120)
    except FileNotFoundError:
        raise ValueError("missing rp/kernel. Build //cli:kernel and copy it to rp/kernel") from None
    except TimeoutExpired:
        raise ValueError("metadata processing timed out") from None
    replies = result.stdout.split(b"\0")
    if result.returncode or replies.pop() or len(replies) != len(rows):
        raise ValueError("incomplete response from the Rattle reader")
    return replies


def _words(words):
    encoded = []
    for word in words:
        if not word or not word.isascii() or not word.isprintable() or " " in word:
            raise ValueError("expected a nonempty ASCII package name, relation or version")
        encoded.append(word.encode())
    return b"\t".join(encoded)


def compare_many(pairs: list[tuple[str, str]]) -> list[int]:
    """Compare independently. An absent release can tie with two unequal releases."""
    return [int(value) for value in batch(b"C", [_words(pair) for pair in pairs])]


def satisfies_many(requests: list[tuple[str, str, str | None]]) -> list[bool]:
    """Match (dependency, provision name, provision version or None)."""
    rows = [_words((expr, name) if v is None else (expr, name, v)) for expr, name, v in requests]
    replies = batch(b"S", rows)
    if any(value not in (b"0", b"1") for value in replies):
        raise ValueError("invalid dependency expression")
    return [value == b"1" for value in replies]


def relations(expressions: list[str]) -> list[tuple[str, str, str]]:
    """Return name, operator and version. An empty operator means no bound."""
    values = batch(b"R", [_words([expr]) for expr in expressions])
    result = []
    for expression, value in zip(expressions, values, strict=True):
        if value == b"!":
            raise ValueError(f"invalid dependency expression {expression!r}")
        name, operator, version = value.decode().split("\t")
        result.append((name, operator, version))
    return result
