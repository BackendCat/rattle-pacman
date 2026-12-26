"""Forward-only tar reader. Nothing here creates a file from an archive name."""
from contextlib import contextmanager
import os
import stat
import subprocess
import tarfile

BLOCK = 512
EXPANDED = 4 << 30
EXTENDED = 1 << 20
MEMBERS = 500_000


@contextmanager
def regular(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("expected a regular archive")
        yield stream


@contextmanager
def _stream(path):
    with regular(path) as source:
        magic = os.pread(source.fileno(), 6, 0)
        if magic.startswith(b"\x28\xb5\x2f\xfd"):
            cmd = ["zstd", "-dq", "-M256MiB"]
        elif magic.startswith(b"\xfd7zXZ\x00"):
            cmd = ["xz", "-dc", "--memlimit-decompress=256MiB"]
        elif magic.startswith(b"\x1f\x8b"):
            cmd = ["gzip", "-dc"]
        else:
            yield source
            return
        with subprocess.Popen(cmd, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env={"PATH": os.defpath, "LC_ALL": "C"}) as child:
            try:
                yield child.stdout
                if child.wait() != 0:
                    raise ValueError("archive decompression failed")
            finally:
                if child.poll() is None:
                    child.kill()


def _pax(data):
    fields, cursor = {}, 0
    while cursor < len(data):
        space = data.find(b" ", cursor, cursor + 9)
        count = data[cursor:space] if space >= 0 else b""
        if not count.isdigit():
            raise ValueError("invalid pax length")
        end = cursor + int(count)
        if not space + 3 < end <= len(data) or data[end - 1] != 10:
            raise ValueError("invalid pax record")
        key, sep, value = data[space + 1:end - 1].partition(b"=")
        if (not sep or not key or key in fields or b"\0" in key
                or key.startswith(b"GNU.sparse") or len(fields) >= 1024):
            raise ValueError("invalid or unsupported pax attribute")
        fields[key] = value
        cursor = end
    return fields


class Stream:
    def __init__(self, source):
        self.source, self.offset = source, 0

    def take(self, n):
        if n < 0 or self.offset + n > EXPANDED:
            raise ValueError("invalid or excessive archive size")
        data = self.source.read(n)
        if len(data) != n:
            raise ValueError("truncated archive")
        self.offset += n
        return data

    def skip(self, n):
        while n:
            size = min(n, 1 << 20)
            self.take(size)
            n -= size

    def finish(self):
        if any(self.take(BLOCK)):
            raise ValueError("missing second tar end block")
        while chunk := self.source.read(1 << 16):
            self.offset += len(chunk)
            if self.offset > EXPANDED or any(chunk):
                raise ValueError("unexpected bytes after tar end")
        if self.offset % BLOCK:
            raise ValueError("partial tar block")


def members(path, capture, limit, total):
    """Yield (tar header, bytes or None). Only regular metadata members are buffered."""
    pending = {}
    seen = set()
    with _stream(path) as source:
        stream = Stream(source)
        for _ in range(MEMBERS):
            block = stream.take(BLOCK)
            if not any(block):
                if pending:
                    raise ValueError("orphan extended tar header")
                stream.finish()
                return
            try:
                entry = tarfile.TarInfo.frombuf(block, "utf-8", "strict")
            except tarfile.HeaderError as e:
                raise ValueError(f"invalid tar header ({e})") from None
            if entry.size < 0:
                raise ValueError("negative member size")
            if entry.type in (b"x", b"L", b"K"):
                if entry.size > EXTENDED or not entry.size:
                    raise ValueError("invalid extended tar header size")
                raw = stream.take(entry.size)
                stream.skip(-entry.size % BLOCK)
                if entry.type == b"x":
                    extra = _pax(raw)
                else:
                    extra = {b"path" if entry.type == b"L" else b"linkpath": raw.removesuffix(b"\0")}
                if extra.keys() & pending.keys() or len(pending) > 1024:
                    raise ValueError("too many extended tar headers")
                pending.update(extra)
                continue
            if b"path" in pending:
                entry.name = pending[b"path"].decode()
            if b"linkpath" in pending:
                entry.linkname = pending[b"linkpath"].decode()
            if b"size" in pending:
                size = pending[b"size"]
                if not size.isdigit() or len(size) > 12:
                    raise ValueError("invalid pax size")
                entry.size = int(size)
            pending = {}
            if entry.isdir():
                entry.name = entry.name.removesuffix("/")
            name = entry.name
            if not name or name in seen or name.endswith("/") or "\x00" in name or "\n" in name:
                raise ValueError(f"invalid or duplicate member {name!r}")
            seen.add(name)
            if entry.type not in (b"0", b"\0", b"1", b"2", b"5") or (entry.size and not entry.isfile()):
                raise ValueError(f"unsupported tar member {name!r}")
            data = None
            if capture(entry):
                total -= entry.size
                if not entry.isfile() or entry.size > limit or total < 0:
                    raise ValueError(f"invalid type or oversized metadata member {name!r}")
                data = stream.take(entry.size)
            else:
                stream.skip(entry.size)
            stream.skip(-entry.size % BLOCK)
            yield entry, data
        raise ValueError("too many archive members")
