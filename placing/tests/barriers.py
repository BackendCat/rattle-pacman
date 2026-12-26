"""Check the sync order even when dirty writes would survive a process kill."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cuts import (LOG, STAGE, WRITES, Calls, assert_tree, cut, intercept,
                  recover, scenario, snapshot)


def inode(fd):
    return os.fstat(fd).st_ino


class Barriers:
    """Conservatively count unsynced file data, metadata and directory entries."""
    def __init__(self, root):
        self.root = root.stat().st_ino
        self.stage = None
        self.dirty = set()
        self.phase = "preparing"

    def __getattr__(self, name):
        operation = getattr(os, name)
        if name not in WRITES:
            return operation

        def observe(*args, **kwargs):
            value = operation(*args, **kwargs)
            self.changed(name, args, kwargs, value)
            return value
        return observe

    def changed(self, name, args, kwargs, value):
        if name == "fsync":
            self.dirty.discard(inode(args[0]))
            if not self.dirty and self.phase == "publishing":
                self.phase = "published"
            return
        if name in ("write", "fchown", "fchmod", "setxattr") or (
                name == "utime" and isinstance(args[0], int)):
            self.dirty.add(inode(args[0]))
            return

        if name in ("rename", "link"):
            source, target = inode(kwargs["src_dir_fd"]), inode(kwargs["dst_dir_fd"])
            if name == "rename" and target == self.root and args[1] == LOG:
                assert source == self.stage and self.phase == "preparing"
                assert not self.dirty, "Unsynced files or names before publication"
                self.phase = "publishing"
            elif name == "rename":
                assert source == self.stage and self.phase == "published"
            else:
                assert self.phase == "preparing" and source == target == self.stage
            self.dirty.update((source, target))
            return

        parent = inode(kwargs["dir_fd"])
        if name == "mkdir" and args[0] == STAGE:
            assert self.phase == "preparing" and parent == self.root
            self.stage = os.stat(STAGE, dir_fd=kwargs["dir_fd"]).st_ino
        elif name == "rmdir" and args[0] == STAGE:
            assert self.phase == "published" and parent == self.root
            assert not self.dirty, "Unsynced payload or database before stage removal"
            self.phase = "retiring"
        elif name == "unlink" and args[0] == LOG:
            assert self.phase == "retiring" and parent == self.root
            assert not self.dirty, "Unsynced stage removal before log retirement"
            self.phase = "finished"
        elif parent == self.stage:
            assert self.phase == "preparing"
            if name == "open":
                self.dirty.add(inode(value))
        else:
            assert self.phase == "published", "Payload changed before synced publication"
        self.dirty.add(parent)


def check_order(base, name):
    action = scenario(base, name)
    root = base / "initial"
    barriers = Barriers(root)
    with intercept(barriers):
        action(root)
    assert barriers.phase == "finished" and not barriers.dirty, "Log retirement must be synced"
    print(name, "barriers passed")


def check_rotations(base):
    # Reconstruct a crash that persists an arbitrary subset of the four
    # backup renames and the unlink of the edited file. Replay must neither
    # lose the new edit nor rotate the older saved copies a second time.
    upgrade = scenario(base, "upgrade")
    initial, normal = base / "initial", base / "normal"
    shutil.copytree(initial, normal)
    calls = Calls()
    with intercept(calls):
        result = upgrade(normal)
    expected = snapshot(normal)
    publish = calls.events.index("rename") + 1
    moves = ("etc/drop.pacsave", "etc/drop.pacsave.1", "etc/drop.pacsave.2", "etc/conf.pacnew")
    for mask in range(32):
        with tempfile.TemporaryDirectory(dir=base) as case:
            root = Path(case) / "root"
            shutil.copytree(initial, root)
            cut(root, upgrade, publish, "kill")
            record = json.loads((root / LOG).read_bytes().partition(b"\n")[2])
            for i, path in enumerate(moves):
                if mask & (1 << i):
                    (root / STAGE / record["moves"][path][0]).rename(root / path)
            if mask & 16:
                assert "etc/drop" in record["unlink"]
                (root / "etc/drop").unlink()
            assert recover(root) == result
            assert_tree(root, expected)
    print("32 subsets of backup changes passed")


if __name__ == "__main__":
    for operation in ("install", "upgrade", "remove"):
        with tempfile.TemporaryDirectory() as temp:
            check_order(Path(temp), operation)
    with tempfile.TemporaryDirectory() as temp:
        check_rotations(Path(temp))
