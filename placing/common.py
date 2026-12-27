"""Shared types and the wire to the Rattle decisions."""
import hashlib
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

STAGE = ".rattle-place.stage"
LOG = ".rattle-place.log"
DB = "var/lib/pacman/local"
VERSION = DB + "/ALPM_DB_VERSION"


class Refusal(ValueError):
    """The operation cannot continue safely."""


class DecisionError(Refusal):
    """The decision program did not supply a usable reply."""


def require(condition, message):
    if not condition:
        raise Refusal(message)


def check(path):
    parts = path.split("/")
    require(all(p not in ("", ".", "..") and len(os.fsencode(p)) <= 255 for p in parts)
            and len(os.fsencode(path)) < 4096 and not re.search(r"[\x00-\x1f\x7f]", path)
            and os.fsdecode(os.fsencode(path)) == path, f"Unsafe relative path {path!r}")
    return path


def payload(path):
    check(path)
    require(path.split("/")[0] not in (LOG, STAGE) and path != DB
            and not path.startswith(DB + "/") and path != "var/lib/pacman/db.lck",
            f"Reserved path {path!r}")
    return path


def parents(path):
    while "/" in path:
        path = path.rpartition("/")[0]
        yield path


def md5(data):
    # Version 9 stores this comparison value even for signed packages.
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


@dataclass
class Entry:
    kind: str = "file"
    data: bytes = b""
    target: str = ""
    mode: int = 0o644
    uid: int = 0
    gid: int = 0
    ns: int = 0
    caps: bytes = b""
    attrs: dict[str, bytes] = field(default_factory=dict)


@dataclass
class Plan:
    put: dict[str, Entry] = field(default_factory=dict)
    dirs: dict[str, Entry] = field(default_factory=dict)
    unlink: set[str] = field(default_factory=set)
    prune: set[str] = field(default_factory=set)
    messages: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Result:
    status: int
    messages: tuple[str, ...]


def decide(rows):
    program = Path(os.environ.get("RP_DECIDE", Path(__file__).with_name("decide")))
    if not program.is_absolute():
        raise DecisionError("Set RP_DECIDE to an absolute path")
    text = "".join(op + " " + " ".join(str(int(n)) for n in numbers) + "\n"
                   for op, *numbers in rows)
    try:
        result = subprocess.run([program], input=text + ".\n", capture_output=True,
                                encoding="ascii", timeout=60)
    except subprocess.TimeoutExpired as exc:
        raise DecisionError("The placement decision timed out") from exc
    lines = result.stdout.splitlines()
    if result.returncode or len(lines) != len(rows) + 1 or lines[-1] != ".":
        raise DecisionError("The placement decision failed or returned an incomplete answer")
    return lines[:-1]
