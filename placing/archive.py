"""Read authenticated archive bytes. No tar extraction API is used."""
import base64
import bz2
import hashlib
import io
import os
import posixpath
import re
import subprocess
import tarfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Context, Decimal, DecimalException, ROUND_DOWN
from pathlib import Path

from .common import Entry, Refusal, check, payload, require

META = {".PKGINFO", ".BUILDINFO", ".INSTALL", ".CHANGELOG", ".MTREE"}
MAX_BYTES = 1536 << 20


@dataclass
class Package:
    name: str
    version: str
    fields: dict[str, list[str]]
    files: dict[str, Entry]
    meta: dict[str, Entry]
    backups: set[str]


def identity(name, version):
    require(re.fullmatch(r"[a-zA-Z0-9_@+][a-zA-Z0-9._@+-]*", name)
            and re.fullmatch(r"(?:[0-9]+:)?(?:(?![:/<>\-=])[!-~])+-[0-9]+(?:\.[0-9]+)?", version),
            f"Invalid package identity {name!r} {version!r}")
    return check(name + "-" + version)


def parse(data):
    fields = {}
    for line in data.decode("utf-8").split("\n"):
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition(" = ")
        require(sep and re.fullmatch("[a-z0-9_]+", key) and value and
                not any(c in value for c in "\r\0") and (key == "pkgver" or not value.startswith("%")),
                "Invalid .PKGINFO record")
        fields.setdefault(key, []).append(value)
    for key in ("pkgname", "pkgver", "arch", "size"):
        require(len(fields.get(key, [])) == 1, f"Expected one {key}")
    for key in ("pkgbase", "pkgdesc", "url", "builddate", "packager"):
        require(len(fields.get(key, [])) <= 1, f"Duplicate {key}")
    for key in ("size", "builddate"):
        require(re.fullmatch("[0-9]+", fields.get(key, ["0"])[0]), f"Invalid {key}")
    return fields


@contextmanager
def stream(raw):
    # tarfile's streaming decompressor can stop after the first compressed
    # stream, even in the middle of a valid tar. Decode the checked bytes
    # once and drain the decoder before accepting the inventory.
    if raw.startswith(b"\x28\xb5\x2f\xfd"):
        cmd = ["/usr/bin/zstd", "-dcq", "--memory=128MB"]
    elif raw.startswith(b"\xfd7zXZ\x00"):
        cmd = ["/usr/bin/xz", "-dcq"]
    elif raw.startswith(b"\x1f\x8b"):
        cmd = ["/usr/bin/gzip", "-dcq"]
    elif raw.startswith(b"BZh"):
        with bz2.BZ2File(io.BytesIO(raw)) as source:
            yield source
            while source.read(1 << 20):
                pass
        return
    else:
        yield io.BytesIO(raw)
        return
    with subprocess.Popen(cmd,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          env={"PATH": "/usr/bin:/bin"}) as proc:
        def feed():
            try:
                with proc.stdin:
                    proc.stdin.write(raw)
            except BrokenPipeError:
                pass

        writer = threading.Thread(target=feed)
        writer.start()
        try:
            yield proc.stdout
            while proc.stdout.read(1 << 20):
                pass
            require(proc.wait(timeout=30) == 0, "The compressed stream is incomplete")
        finally:
            if proc.poll() is None:
                proc.kill()
            writer.join()


def member(tar, m, messages):
    try:
        # tarfile converts decimal PAX times to float. All permitted times
        # fit in 19 decimal digits of nanoseconds. Drop only finer digits.
        stamp = Decimal(m.pax_headers.get("mtime", m.mtime))
        require(0 <= m.uid < 2**32 - 1 and 0 <= m.gid < 2**32 - 1 and
                stamp.is_finite() and 0 <= stamp < 2**33, f"Invalid owner or time at {m.name!r}")
        ns = int(stamp.scaleb(9, context=Context(prec=19, rounding=ROUND_DOWN)))
    except DecimalException as exc:
        raise Refusal(f"Invalid time at {m.name!r}") from exc
    entry = Entry(mode=m.mode & 0o7777, uid=m.uid, gid=m.gid, ns=ns)
    if m.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and m.sparse is None:
        entry.data = tar.extractfile(m).read()
        require(len(entry.data) == m.size, "Truncated file")
    elif m.isdir():
        entry.kind = "dir"
    elif m.islnk():
        entry.kind, entry.target = "hard", payload(m.linkname)
    elif m.issym():
        target = m.linkname
        require(target and len(os.fsencode(target)) < 4096 and not re.search(r"[\x00-\x1f\x7f]", target),
                f"Invalid link at {m.name!r}")
        if target.startswith("/"):
            payload(target[1:])  # also check final ownership in the plan
        else:
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(m.name), target))
            require(resolved != ".." and not resolved.startswith("../"), f"Escaping link at {m.name!r}")
        entry.kind, entry.target = "link", target
    else:
        raise Refusal(f"Unsupported tar entry at {m.name!r}")
    for key, value in m.pax_headers.items():
        if key == "SCHILY.xattr.security.capability":
            entry.caps = os.fsencode(value)
        elif key == "LIBARCHIVE.xattr.security.capability":
            entry.caps = base64.b64decode(value + "===")
        elif ".xattr." in key or ".acl." in key:
            messages.add(f"Attribute skipped on {m.name!r} ({key!r})")
    if entry.caps and entry.kind != "file":
        messages.add(f"Capability skipped on {m.name!r} ({entry.caps.hex()})")
    return entry


def _hardlinks(files):
    # Look up archive entries only. Flatten each chain once, even if the
    # final regular file comes last. Never ask the host to resolve a target.
    for name, entry in files.items():
        if entry.kind != "hard":
            continue
        chain = set()
        target = name
        while target in files and files[target].kind == "hard":
            require(target not in chain, f"Cyclic hard link at {name!r}")
            chain.add(target)
            target = files[target].target
        require(target in files and files[target].kind == "file",
                f"Hard link {name!r} needs a regular target in the same package")
        for link in chain:
            files[link].target = target


def package(path, expected, messages, remaining):
    with Path(path).open("rb") as f:
        require(os.fstat(f.fileno()).st_size <= 512 << 20, "Compressed archive exceeds 512 MiB")
        raw = f.read((512 << 20) + 1)
    require(hashlib.sha256(raw).hexdigest() == expected, "Archive differs from the verified SHA-256")
    files, meta = {}, {}
    try:
        with stream(raw) as data, tarfile.open(fileobj=data, mode="r|") as tar:
            for m in tar:
                key = payload(m.name)
                require(key not in files and key not in meta, f"Duplicate archive member {key!r}")
                require(0 <= m.size <= remaining and len(files) < 500000, "Package plan exceeds limits")
                remaining -= m.size
                e = member(tar, m, messages)
                if key in META:
                    require(e.kind == "file", f"Expected regular metadata at {key!r}")
                    meta[key] = e
                else:
                    files[key] = e
    except (tarfile.TarError, EOFError, UnicodeError, OverflowError) as exc:
        raise Refusal("Invalid package archive") from exc
    fields = parse(meta.get(".PKGINFO", Entry()).data)
    name, version = fields["pkgname"][0], fields["pkgver"][0]
    identity(name, version)
    backups = {payload(x) for x in fields.get("backup", ())}
    require(len(backups) == len(fields.get("backup", ())), "Duplicate backup declaration")
    for x in backups:
        require(x not in files or files[x].kind == "file", f"Non-regular backup {x!r}")
    _hardlinks(files)
    return Package(name, version, fields, files, meta, backups), remaining
