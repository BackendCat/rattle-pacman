"""Check recovery of an empty install against independently verified archives."""
import os
import stat
from collections import Counter, defaultdict

from .common import LOG, STAGE, VERSION, require
from .journal import MANIFEST, directory_values, ordered
from .plan import prepare


class _Empty:
    @staticmethod
    def stat(path):
        return None


def _owner(st, entry, messages):
    if (st.st_uid, st.st_gid) != (entry.uid, entry.gid):
        require(os.geteuid() and st.st_uid == os.geteuid() and
                st.st_gid in {os.getegid(), *os.getgroups()}, "Unexpected file ownership")
        messages.add(f"Could not set ownership to {entry.uid}:{entry.gid}")


def _content(root, name, path, entry, messages):
    if entry.kind == "link":
        with root.parent(name) as (fd, leaf):
            require(os.readlink(leaf, dir_fd=fd) == entry.target, f"Changed link at {path!r}")
        return
    with root.regular(name, len(entry.data)) as (fd, st):
        require(st.st_size == len(entry.data) and stat.S_IMODE(st.st_mode) == entry.mode,
                f"Changed size or mode at {path!r}")
        data = memoryview(entry.data)
        while data:
            piece = os.read(fd, 1 << 20)
            require(piece and piece == data[:len(piece)], f"Changed content at {path!r}")
            data = data[len(piece):]
        attrs = set(os.listxattr(fd))
        if "security.capability" in attrs:
            attrs.remove("security.capability")
            require(entry.caps and os.getxattr(fd, "security.capability") == entry.caps,
                    f"Changed capability at {path!r}")
        elif entry.caps:
            messages.add(f"Capability skipped on {path!r} ({entry.caps.hex()})")
        require(not attrs, f"Unrecognized attributes at {path!r}")


class EmptyInstall:
    def __init__(self, root, archives, options):
        self.root = root
        self.archives = archives
        self.options = options

    def unpublished(self):
        # No published manifest means no authority to touch the image. Only
        # the reserved, flat, private scratch area may exist or be discarded.
        require(self.root.names("") == [STAGE], "Unpublished install in a nonempty image")
        plan = prepare(_Empty(), self.archives, *self.options)
        names = {f"f{i}" for i in range(len(plan.put))}
        require(set(self.root.names(STAGE)) <= names | {MANIFEST}, "Unexpected staging files")

    def complete(self):
        # A stop can lose the return status after the last unlink. Check
        # every expected name independently before reporting completion.
        marker = self.root.stat(VERSION)
        require(marker and stat.S_ISREG(marker.st_mode), "No complete offline installation")
        plan = prepare(_Empty(), self.archives, *self.options, now=marker.st_mtime_ns)
        return self._verify(plan, None, False, set())

    def published(self, record, stage):
        root, moves = self.root, record["moves"]
        require(not record["unlink"] and not record["prune"] and VERSION in moves,
                "Expected an installation into an empty directory")

        # The only input to an empty plan besides the authenticated request
        # is its timestamp. Read it from the version marker, then check the
        # same value against every generated record.
        slots = set(root.names(STAGE)) if stage else set()
        slot = moves[VERSION][0]
        marker = root.stat(STAGE + "/" + slot if slot in slots else VERSION)
        require(marker and stat.S_ISREG(marker.st_mode), "Missing database version marker")
        plan = prepare(_Empty(), self.archives, *self.options, now=marker.st_mtime_ns)
        require(directory_values(plan) == record["dirs"] and plan.put.keys() == moves.keys(),
                "Journal differs from the verified installation")
        return self._verify(plan, moves, stage, slots)

    def _verify(self, plan, moves, stage, slots):
        root = self.root
        children = defaultdict(set)
        if moves is not None:
            children[""].add(LOG)
        if stage:
            children[""].add(STAGE)
        for path in plan.dirs.keys() | plan.put.keys():
            parent, _, leaf = path.rpartition("/")
            children[parent].add(leaf)
        for folder in ["", *plan.dirs]:
            if folder:
                st = root.stat(folder)
                if st is None:
                    require(stage, f"Missing installed directory at {folder!r}")
                    continue
                require(stat.S_ISDIR(st.st_mode), f"Changed directory at {folder!r}")
                entry = plan.dirs[folder]
                if not stage:
                    require(stat.S_IMODE(st.st_mode) == entry.mode and st.st_mtime_ns == entry.ns,
                            f"Changed directory metadata at {folder!r}")
                    _owner(st, entry, plan.messages)
            require(set(root.names(folder)) <= children[folder], f"Unexpected files in {folder!r}")

        counts = Counter(e.target if e.kind == "hard" else path for path, e in plan.put.items())
        inodes = {}
        for i, (path, entry) in enumerate(ordered(plan)):
            slot = f"f{i}"
            name = STAGE + "/" + slot if slot in slots else path
            if name != path:
                require(root.stat(path) is None, f"Occupied destination at {path!r}")
            st = root.stat(name)
            source = entry.target if entry.kind == "hard" else path
            origin = plan.put[source]
            require(st and st.st_nlink == counts[source] and st.st_mtime_ns == origin.ns,
                    f"Changed metadata at {path!r}")
            if moves is not None:
                require(moves[path] == [slot, st.st_ino], f"Changed slot or inode at {path!r}")
            inodes[path] = st.st_ino
            require(inodes[path] == inodes[source], f"Changed hard link at {path!r}")
            if source == path:
                _owner(st, entry, plan.messages)
                _content(root, name, path, entry, plan.messages)
        # Never use log text as a source of messages to display.
        return plan.messages
