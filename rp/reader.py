"""ALPM records. Adapted from rarchlib.records (MIT). No host defaults."""
import hashlib
import zlib
from io import BytesIO
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .archive import members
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


def _documents(data, *, sections=True, lists=False):
    for response in batch(b"L" if lists else b"D" if sections else b"A", data):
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
            # Some packages declare backups for files absent from the archive.
            if not path or "\n" in path:
                raise ValueError("empty or multiline backup path")
            names.add(path)
        if names:
            paths.append("\n".join(names).encode())
    if any(value != b"1" for value in batch(b"P", paths)):
        raise ValueError("unsafe relative path in file list")
    relations(sorted(expressions))


def _decode(records):
    packages = {}
    docs = _documents([desc for desc, _, _ in records.values()])
    entries = _documents([files for _, files, _ in records.values()], lists=True)
    for folder, (_, _, script) in records.items():
        about, lists = next(docs), next(entries)
        name, version = _identity(about)
        if folder != f"{name}-{version}" or name in packages:
            raise ValueError(f"duplicate or mismatched package {folder!r}")
        files = tuple(lists.get("FILES", ()))
        backup = {}
        for line in lists.get("BACKUP", ()):
            path, _, digest = line.partition("\t")
            if digest == "(null)":
                digest = ""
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


def repository(path: Path) -> dict[str, Package]:
    """Read a complete sync database, preserving the order of values in each section."""
    records = {}
    dirs = set()
    for entry, data in members(path, lambda e: not e.isdir(), LIMIT, TOTAL):
        directory, sep, kind = entry.name.partition("/")
        if not directory or directory in (".", ".."):
            raise ValueError("invalid repository directory")
        if not sep and entry.isdir():
            dirs.add(directory)
        elif kind in ("desc", "files") and data is not None:
            records.setdefault(directory, {})[kind] = data
        else:
            raise ValueError(f"unexpected repository member {entry.name!r}")
    listing = any("files" in r for r in records.values()) or path.name.endswith(".files")
    if dirs - records.keys() or any("desc" not in r or (listing and "files" not in r)
                                   for r in records.values()):
        raise ValueError("incomplete repository")
    return _decode({d: (r["desc"], r.get("files", b""), False) for d, r in records.items()})


def _tokens(text):
    # Batch only tokens containing a backslash, including /set link defaults.
    tokens = set()
    for line in BytesIO(text):
        if line.startswith(b"#") or b"\\" not in line:
            continue
        for word in line.split():
            if b"\\" in word and word.startswith((b"./", b"link=")):
                tokens.add(word[2:] if word.startswith(b"./") else word[5:])
    values = list(tokens)
    result = {}
    for key, value in zip(values, batch(b"E", values), strict=True):
        if not value.startswith(b"+"):
            raise ValueError("invalid mtree escape")
        result[key.decode()] = value[1:].decode()
    return result


def mtree(raw: bytes) -> dict[str, Default]:
    """Decode the gzip mtree used in Arch packages, with cumulative defaults."""
    engine = zlib.decompressobj(wbits=31)
    try:
        text = engine.decompress(raw, LIMIT + 1)
    except zlib.error as exc:
        raise ValueError("invalid compressed mtree") from exc
    if not engine.eof or engine.unused_data or len(text) > LIMIT or not text.startswith(b"#mtree\n"):
        raise ValueError("invalid, truncated or oversized mtree")

    words_by_token = _tokens(text) if b"\\" in text else {}

    def plain(word):
        if "\\" in word and word not in words_by_token:
            raise ValueError("invalid mtree token")
        return words_by_token.get(word, word)

    common, found = {}, {}
    for raw_line in BytesIO(text):
        line = raw_line.decode().removesuffix("\n")
        if not line or line.startswith("#"):
            continue
        name, *parts = re.split(r"[ \t]+", line)
        if name == "/unset":
            for key in parts:
                if key == "all":
                    common.clear()
                else:
                    common.pop(key, None)
            continue
        attrs = {}
        for part in parts:
            key, sep, value = part.partition("=")
            if not sep or not key or key in attrs:
                raise ValueError("invalid mtree attribute")
            attrs[key] = value
        if name == "/set":
            common.update(attrs)
            if len(common) > 64:
                raise ValueError("too many mtree defaults")
            continue
        if not name.startswith("./"):
            raise ValueError("expected relative mtree entry")
        path = plain(name[2:])
        if path in found or not path or "\n" in path:
            raise ValueError(f"invalid or duplicate mtree path {path!r}")
        words = common | attrs
        kind = words.get("type")
        if kind not in ("dir", "file", "link") or (kind == "link") != ("link" in words):
            raise ValueError(f"invalid mtree type for {path!r}")
        for key, length in (("sha256digest", 64), ("md5digest", 32)):
            if key in words and not re.fullmatch("[a-f0-9]{" + str(length) + "}", words[key]):
                raise ValueError(f"bad {key}")
        found[path] = Default(
            folder=kind == "dir",
            link=plain(words["link"]) if kind == "link" else None,
            sha256=words.get("sha256digest"),
            md5=words.get("md5digest"),
            size=int(words.get("size", -1)),
            time=int(words.get("time", "-1").partition(".")[0]),
            attributes=words,
        )
    if found and batch(b"P", ["\n".join(found).encode()]) != [b"1"]:
        raise ValueError("unsafe mtree path")
    return found


def installed_defaults(db: Path, package: Package) -> dict[str, Default]:
    folder = f"{package.name}-{package.version}"
    if "/" in folder or folder in (".", ".."):
        raise ValueError("invalid database entry")
    with _directory(db) as base, _directory("local", base) as root, _directory(folder, root) as fd:
        return mtree(_read(fd, "mtree")) if "mtree" in os.listdir(fd) else {}


_METADATA = {".PKGINFO", ".BUILDINFO", ".INSTALL", ".CHANGELOG", ".MTREE"}


def package(path: Path) -> Package:
    """Read archive names and metadata. Payload content and signatures are outside this check."""
    parts, files = {}, []
    for entry, data in members(path, lambda e: e.name in _METADATA, LIMIT, TOTAL):
        if data is not None:
            parts[entry.name] = data
        else:
            files.append(entry.name + ("/" if entry.isdir() else ""))
    if ".PKGINFO" not in parts:
        raise ValueError("missing .PKGINFO")
    fields, build = _documents([parts[".PKGINFO"], parts.get(".BUILDINFO", b"")], sections=False)
    name, version = _identity(fields, archive=True)
    arch = _one(fields, "arch")
    if ".BUILDINFO" in parts:
        if _one(build, "format") not in ("1", "2"):
            raise ValueError("unsupported .BUILDINFO format")
        if [_one(build, k) for k in ("pkgname", "pkgver", "pkgarch")] != [name, version, arch]:
            raise ValueError("package identity differs from .BUILDINFO")
    defaults = mtree(parts[".MTREE"]) if ".MTREE" in parts else {}
    for key in (".PKGINFO", ".BUILDINFO"):
        digest = defaults.get(key, Default()).sha256
        if digest and (key not in parts or hashlib.sha256(parts[key]).hexdigest() != digest):
            raise ValueError(f"{key} differs from mtree digest")
    result = Package(name, version, tuple(sorted(files)), dict.fromkeys(fields.get("backup", ())),
                     defaults, ".INSTALL" in parts, fields, build)
    _validate([result])
    return result
