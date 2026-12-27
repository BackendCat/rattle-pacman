"""Synced preparation, roll-forward replay and cleanup. See RECOVERY.md."""
import errno
import hashlib
import json
import os
import re
import stat
from collections import Counter

from .common import DB, LOG, STAGE, Refusal, Result, check, decide, require

MANIFEST = "manifest"
MAX_LOG = 64 << 20
SLOT = re.compile(r"f[0-9]+")
LIMITED = {errno.EPERM, errno.EACCES, errno.ENOTSUP, errno.EINVAL}


def _write(fd, data):
    rest = memoryview(data)
    while rest:
        size = os.write(fd, rest)
        if not size:
            raise OSError(errno.EIO, "Short write")
        rest = rest[size:]


def _owner(messages, uid, gid, operation):
    try:
        operation()
    except OSError as exc:
        if exc.errno not in LIMITED:
            raise
        messages.add(f"Could not set ownership to {uid}:{gid}")


def _stage_file(fd, slot, path, entry, messages):
    if entry.kind == "link":
        os.symlink(entry.target, slot, dir_fd=fd)
        _owner(messages, entry.uid, entry.gid, lambda: os.chown(
            slot, entry.uid, entry.gid, dir_fd=fd, follow_symlinks=False))
        os.utime(slot, ns=(entry.ns, entry.ns), dir_fd=fd, follow_symlinks=False)
        return
    out = os.open(slot, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        _write(out, entry.data)
        _owner(messages, entry.uid, entry.gid, lambda: os.fchown(out, entry.uid, entry.gid))
        os.fchmod(out, entry.mode)
        require(stat.S_IMODE(os.fstat(out).st_mode) == entry.mode, f"Cannot set mode at {path!r}")
        for key, value in entry.attrs.items():
            os.setxattr(out, key, value)
        if entry.caps:
            try:
                os.setxattr(out, "security.capability", entry.caps)
            except OSError as exc:
                if exc.errno not in LIMITED:
                    raise
                messages.add(f"Capability skipped on {path!r} ({entry.caps.hex()})")
        expected = set(entry.attrs)
        if entry.caps:
            expected.add("security.capability")
        require(set(os.listxattr(out)) <= expected, f"Unexpected inherited attributes at {path!r}")
        os.utime(out, ns=(entry.ns, entry.ns))
        os.fsync(out)
    finally:
        os.close(out)


def ordered(plan):
    # Hard links may precede the file they name in the input.
    return sorted(plan.put.items(), key=lambda row: row[1].kind == "hard")


def directory_values(plan):
    return {p: [e.mode, e.uid, e.gid, e.ns] for p, e in plan.dirs.items()}


def publish(root, plan, request):
    root.writable(plan)
    os.mkdir(STAGE, 0o700, dir_fd=root.fd)
    os.fsync(root.fd)
    with root.directory(STAGE) as stage:
        slots = {}
        moves = {}
        for path, e in ordered(plan):
            slot = f"f{len(slots)}"
            if e.kind == "hard":
                os.link(slots[e.target], slot, src_dir_fd=stage, dst_dir_fd=stage,
                        follow_symlinks=False)
            else:
                _stage_file(stage, slot, path, e, plan.messages)
            slots[path] = slot
            moves[path] = [slot, os.stat(slot, dir_fd=stage, follow_symlinks=False).st_ino]
        dirs = directory_values(plan)
        for e in plan.dirs.values():
            if os.geteuid() and (e.uid != os.geteuid() or e.gid not in {os.getegid(), *os.getgroups()}):
                plan.messages.add(f"Could not set ownership to {e.uid}:{e.gid}")
        body = json.dumps(dict(version=1, request=request, messages=sorted(plan.messages),
                               moves=moves, dirs=dirs, unlink=sorted(plan.unlink),
                               prune=sorted(plan.prune)), separators=(",", ":")).encode("ascii")
        data = hashlib.sha256(body).hexdigest().encode() + b"\n" + body
        require(len(data) <= MAX_LOG, "The recovery log exceeds 64 MiB")
        out = os.open(MANIFEST, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                      0o600, dir_fd=stage)
        try:
            _write(out, data)
            os.fsync(out)
        finally:
            os.close(out)
        os.fsync(stage)
        os.rename(MANIFEST, LOG, src_dir_fd=stage, dst_dir_fd=root.fd)
        os.fsync(root.fd)
        os.fsync(stage)


def _load(root):
    digest, _, body = root.read(LOG, MAX_LOG).partition(b"\n")
    require(hashlib.sha256(body).hexdigest().encode() == digest, "Damaged transaction log")
    record = json.loads(body)
    require(type(record) is dict and record["version"] == 1, "Unknown transaction version")
    require(type(record["moves"]) is dict and type(record["dirs"]) is dict and
            all(type(record[k]) is list for k in ("messages", "unlink", "prune")) and
            all(type(s) is str for s in record["messages"]), "Invalid transaction fields")
    for attrs in record["dirs"].values():
        require(type(attrs) is list and len(attrs) == 4 and all(type(i) is int for i in attrs)
                and 0 <= attrs[0] <= 0o7777 and 0 <= attrs[1] < 2**32 - 1
                and 0 <= attrs[2] < 2**32 - 1 and 0 <= attrs[3] < 2**63,
                "Invalid directory metadata")
    names = set()
    for key in ("moves", "dirs", "unlink", "prune"):
        for path in record[key]:
            require(type(path) is str, "Invalid journal path")
            check(path)
            require(path.split("/")[0] not in (STAGE, LOG) and path not in names,
                    "Overlapping journal paths")
            names.add(path)
    slots = set()
    for slot, ino in record["moves"].values():
        require(SLOT.fullmatch(slot) and slot not in slots and type(ino) is int and ino > 0,
                "Invalid stage slot")
        slots.add(slot)
    return record


def _discard(root):
    # Only flat, reserved transaction entries. No recursive deletion.
    with root.directory(STAGE) as fd:
        names = os.listdir(fd)
        require(all(name == MANIFEST or SLOT.fullmatch(name) for name in names),
                "Unrecognized staging directory")
        files = [root.stat(STAGE + "/" + name) for name in names]
        counts = Counter(st.st_ino for st in files)
        require(all((stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)) and
                    st.st_nlink == counts[st.st_ino] for st in files), "Unsafe stage contents")
        for name in names:
            os.unlink(name, dir_fd=fd)
        os.fsync(fd)
    os.rmdir(STAGE, dir_fd=root.fd)
    os.fsync(root.fd)


def _pending(root, stage, moves):
    names = set(os.listdir(stage))
    observations = []
    for path, (slot, ino) in moves.items():
        source = slot in names
        if source:
            names.remove(slot)
            require(os.stat(slot, dir_fd=stage, follow_symlinks=False).st_ino == ino,
                    f"Staged inode changed at {path!r}")
        st = root.stat(path)
        observations.append(("slot", source, st is not None and st.st_ino == ino))
    require(not names, "Unexpected staged data")
    answers = decide(observations)
    require(all(a in ("Move", "Done") for a in answers), "Missing or ambiguous staged inode")
    return {p for p, a in zip(moves, answers, strict=True) if a == "Move"}


def _sync(root, paths):
    for path in sorted(paths, key=lambda p: p.count("/"), reverse=True):
        with root.directory(path) as fd:
            os.fsync(fd)


def _phase(root, record, stage, pending, db):
    def belongs(path):
        return (path == DB or path.startswith(DB + "/")) == db

    directories = sorted((p for p in record["dirs"] if belongs(p)), key=lambda p: p.count("/"))
    for path in directories:
        with root.parent(path) as (parent, leaf):
            if root.stat(path) is None:
                os.mkdir(leaf, 0o700, dir_fd=parent)
            os.fsync(parent)
    changed = set()
    for path, (slot, _) in record["moves"].items():
        if belongs(path):
            if path in pending:
                with root.parent(path) as (parent, leaf):
                    os.rename(slot, leaf, src_dir_fd=stage, dst_dir_fd=parent)
            changed.add(path.rpartition("/")[0])
    for path in record["unlink"]:
        if belongs(path):
            if root.stat(path):
                with root.parent(path) as (parent, leaf):
                    os.unlink(leaf, dir_fd=parent)
            folder = path.rpartition("/")[0]
            if not folder or root.stat(folder):
                changed.add(folder)
    _sync(root, changed)
    os.fsync(stage)
    for path in sorted(record["prune"], key=lambda p: p.count("/"), reverse=True):
        if belongs(path):
            try:
                with root.parent(path) as (parent, leaf):
                    try:
                        os.rmdir(leaf, dir_fd=parent)
                    except OSError as exc:
                        if exc.errno != errno.ENOENT and (db or exc.errno != errno.ENOTEMPTY):
                            raise
                    os.fsync(parent)
            except FileNotFoundError:
                pass


def _finish_directories(root, record, messages):
    # A read-only payload parent can also be an ancestor of the database.
    for path in sorted(record["dirs"], key=lambda p: p.count("/"), reverse=True):
        mode, uid, gid, ns = record["dirs"][path]
        with root.directory(path) as fd:
            _owner(messages, uid, gid, lambda: os.fchown(fd, uid, gid))
            os.fchmod(fd, mode)
            os.utime(fd, ns=(ns, ns))
            os.fsync(fd)


def resume(root, request=None, validate=None):
    stage, log = root.stat(STAGE), root.stat(LOG)
    if stage:
        require(stat.S_ISDIR(stage.st_mode) and stage.st_mode & 0o777 == 0o700,
                "Unsafe staging directory")
    record = None
    if log:
        require(stat.S_ISREG(log.st_mode) and log.st_nlink == 1, "Unsafe recovery log")
        try:
            record = _load(root)
        except (KeyError, ValueError, TypeError, RecursionError):
            pass
    action, = decide([("log", bool(log), record is not None, bool(stage))])
    if action == "Idle":
        # The last writer may have stopped after unlinking the log, before syncing it.
        os.fsync(root.fd)
        return None
    if action == "Discard":
        if validate:
            validate.unpublished()
        _discard(root)
        return None
    require(action in ("Replay", "Retire") and record is not None,
            "Invalid transaction evidence. Preserve the root for inspection")
    require(request is None or record["request"] == request,
            "A different transaction needs recovery first")
    messages = validate.published(record, bool(stage)) if validate else set(record["messages"])
    if action == "Retire":
        for path, (_, ino) in record["moves"].items():
            st = root.stat(path)
            require(st and st.st_ino == ino, f"Missing installed inode at {path!r}")
        for path in record["unlink"]:
            require(root.stat(path) is None, f"File still present at {path!r}")
        for path, (_, uid, gid, _) in record["dirs"].items():
            st = root.stat(path)
            require(st and stat.S_ISDIR(st.st_mode), f"Missing installed directory at {path!r}")
            if (st.st_uid, st.st_gid) != (uid, gid):
                messages.add(f"Could not set ownership to {uid}:{gid}")
    if action == "Replay":
        # A previous caller may have died just after publishing the name.
        os.fsync(root.fd)
        with root.directory(STAGE) as fd:
            os.fsync(fd)
            pending = _pending(root, fd, record["moves"])
            for db in (False, True):
                _phase(root, record, fd, pending, db)
            _finish_directories(root, record, messages)
        os.rmdir(STAGE, dir_fd=root.fd)
    os.fsync(root.fd)
    os.unlink(LOG, dir_fd=root.fd)
    os.fsync(root.fd)
    return result(messages)


def result(messages):
    if messages:
        return Result(2, ("File changes committed. Some actions were skipped.", *sorted(messages)))
    return Result(0, ())
