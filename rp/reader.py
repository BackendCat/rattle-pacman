"""ALPM records. Adapted from rarchlib.records (MIT). No host defaults."""
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .engine import batch, relations

LIMIT = 64 << 20
TOTAL = 256 << 20


@dataclass(frozen=True, slots=True)
class Default:
    """A shipped file, with effective mtree attributes after /set and /unset."""
    folder: bool = False
    link: str | None = None
    sha256: str | None = None
    md5: str | None = None
    size: int = -1
    time: int = -1
    attributes: dict[str, str] = field(default_factory=dict)


@dataclass
class Package:
    name: str
    version: str
    files: tuple[str, ...]
    backup: dict[str, str | None] = field(default_factory=dict)
    defaults: dict[str, Default] = field(default_factory=dict)
    script: bool = False
    fields: dict[str, list[str]] = field(default_factory=dict)
    buildinfo: dict[str, list[str]] = field(default_factory=dict)


def _documents(data, *, sections=True):
    for response in batch(b"D" if sections else b"A", data):
        if not response.startswith(b"+"):
            raise ValueError("malformed section header or assignment")
        result = {}
        values = None
        for line in response[1:].decode().split("\n"):
            if not line:
                continue
            if not sections:
                key, value = line[1:].split("\t", 1)
                result.setdefault(key, []).append(value)
            elif line.startswith("H"):
                key = line[1:]
                if key in result:
                    raise ValueError(f"duplicate section {key!r}")
                result[key] = values = []
            elif values is not None:
                values.append(line[1:])
            else:
                raise ValueError("value outside section")
        yield result


def _one(fields, key):
    values = fields.get(key, [])
    if len(values) != 1 or not values[0]:
        raise ValueError(f"expected one nonempty {key}")
    return values[0]


def _identity(fields, archive=False):
    name = _one(fields, "pkgname" if archive else "NAME")
    version = _one(fields, "pkgver" if archive else "VERSION")
    if not re.fullmatch(r"[a-zA-Z0-9_@+][a-zA-Z0-9_@+.-]*", name):
        raise ValueError(f"invalid name {name!r}")
    if not re.fullmatch(r"(?:[0-9]+:)?[A-Za-z0-9_+.~]+-[0-9]+(?:\.[0-9]+)?", version):
        raise ValueError(f"invalid package version {version!r}")
    return name, version


def _validate(packages):
    expressions, paths = set(), []
    for p in packages:
        for key in ("DEPENDS", "MAKEDEPENDS", "CHECKDEPENDS", "OPTDEPENDS",
                    "CONFLICTS", "PROVIDES", "REPLACES", "depend", "makedepend",
                    "checkdepend", "optdepend", "conflict", "provides", "replaces"):
            for value in p.fields.get(key, []):
                expressions.add(value.partition(": ")[0] if key in ("OPTDEPENDS", "optdepend") else value)
        names = set()
        for entry in p.files:
            name = entry.removesuffix("/")
            if not name or "\n" in name or name in names:
                raise ValueError(f"empty or duplicate file name {entry!r}")
            names.add(name)
        for path in p.backup:
            if path not in names:
                raise ValueError(f"backup path absent from file list {path!r}")
        if names:
            paths.append("\n".join(names).encode())
    if any(value != b"1" for value in batch(b"P", paths)):
        raise ValueError("unsafe relative path in file list")
    relations(sorted(expressions))


def _decode(records):
    packages = {}
    docs = _documents([raw for desc, files, _ in records.values() for raw in (desc, files)])
    for folder, (_, _, script) in records.items():
        about, lists = next(docs), next(docs)
        name, version = _identity(about)
        if folder != f"{name}-{version}" or name in packages:
            raise ValueError(f"duplicate or mismatched package {folder!r}")
        files = tuple(lists.get("FILES", ()))
        backup = {}
        for line in lists.get("BACKUP", ()):
            path, _, digest = line.partition("\t")
            if path in backup or (digest and not re.fullmatch("[0-9a-f]{32}", digest)):
                raise ValueError(f"invalid backup entry {path!r}")
            backup[path] = digest or None
        packages[name] = Package(name, version, files, backup, script=script, fields=about)
    _validate(packages.values())
    return packages


@contextmanager
def _directory(path, parent=None):
    flags = os.O_RDONLY | os.O_DIRECTORY
    fd = os.open(path, flags if parent is None else flags | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _read(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > LIMIT:
            raise ValueError(f"unexpected type or size for {name}")
        data = stream.read(LIMIT + 1)
        if len(data) != st.st_size:
            raise ValueError(f"{name} changed length during read")
        return data


def local(db: Path) -> dict[str, Package]:
    """Read a version 9 database. Only the given base directory may be a symlink."""
    records = {}
    size = 0
    with _directory(db) as base, _directory("local", base) as root:
        if _read(root, "ALPM_DB_VERSION").strip() != b"9":
            raise ValueError("expected ALPM database version 9")
        for folder in sorted(os.listdir(root)):
            if folder == "ALPM_DB_VERSION":
                continue
            with _directory(folder, root) as fd:
                desc, files = _read(fd, "desc"), _read(fd, "files")
                size += len(desc) + len(files)
                if size > TOTAL:
                    raise ValueError("local database too large")
                records[folder] = desc, files, "install" in os.listdir(fd)
    return _decode(records)
