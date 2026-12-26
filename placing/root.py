"""Linux descriptor-relative operations. Never resolve a member through a link."""
import ctypes
import fcntl
import os
import platform
import stat
from contextlib import contextmanager

from .common import Refusal, check, require

_LIBC = ctypes.CDLL(None, use_errno=True)
_NO_XDEV, _NO_MAGICLINKS, _NO_SYMLINKS, _BENEATH = 1, 2, 4, 8
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY


def _open(base, name, flags, *, anchor=False):
    # Linux x86-64 openat2. O_PATH | O_NOFOLLOW permits examining a leaf link.
    resolve = _NO_MAGICLINKS | _NO_SYMLINKS
    if not anchor:
        resolve |= _BENEATH | _NO_XDEV
    how = (ctypes.c_uint64 * 3)(flags | os.O_CLOEXEC | os.O_NOFOLLOW, 0, resolve)
    fd = _LIBC.syscall(437, base, os.fsencode(name), ctypes.byref(how), ctypes.sizeof(how))
    if fd < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), name)
    return fd


@contextmanager
def locked(root):
    require(platform.system() == "Linux" and platform.machine() == "x86_64",
            "Placement requires Linux x86-64 with openat2")
    require(os.path.isabs(root) and b"\0" not in os.fsencode(root), "Give an absolute offline root")
    fd = _open(-100, root, _DIRECTORY, anchor=True)
    try:
        require(not os.path.samestat(os.fstat(fd), os.stat("/")), "Refusing the live root")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield Root(fd)
    finally:
        os.close(fd)


class Root:
    def __init__(self, fd):
        self.fd = fd

    def stat(self, path):
        try:
            fd = _open(self.fd, check(path), os.O_PATH)
        except FileNotFoundError:
            return None
        try:
            return os.fstat(fd)
        finally:
            os.close(fd)

    @contextmanager
    def directory(self, path):
        if not path:
            yield self.fd
            return
        fd = _open(self.fd, check(path), _DIRECTORY)
        try:
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def parent(self, path):
        folder, _, leaf = check(path).rpartition("/")
        with self.directory(folder) as fd:
            yield fd, leaf

    def writable(self, plan):
        # All missing parents will be created with private permissions.
        paths = plan.put.keys() | plan.dirs.keys() | plan.unlink | plan.prune
        parents = {p.rpartition("/")[0] for p in paths} - plan.dirs.keys()
        for p in parents | {""}:
            with self.directory(p) as fd:
                require("system.posix_acl_default" not in os.listxattr(fd),
                        f"Cannot ensure recoverable permissions under a default ACL at {p or '.'!r}")
                require(os.access(".", os.W_OK | os.X_OK, dir_fd=fd, effective_ids=True),
                        f"Cannot write in directory {p or '.'!r}")

    def names(self, path):
        with self.directory(path) as fd:
            return os.listdir(fd)

    @contextmanager
    def regular(self, path, limit=64 << 20):
        info = self.stat(path)
        require(info is not None and stat.S_ISREG(info.st_mode) and info.st_size <= limit,
                f"Expected a regular file of at most {limit} bytes at {path!r}")
        fd = _open(self.fd, path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            if not os.path.samestat(info, os.fstat(fd)):
                raise Refusal(f"File changed during observation at {path!r}")
            yield fd, info
        finally:
            os.close(fd)

    def read(self, path, limit=64 << 20):
        with self.regular(path, limit) as (fd, info):
            with os.fdopen(fd, "rb", closefd=False) as f:
                data = f.read(limit + 1)
            require(len(data) == info.st_size, f"Short or changing file at {path!r}")
            return data
