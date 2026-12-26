"""Crash a child after each filesystem mutation or sync, then restart in the parent."""
from collections import Counter
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import shutil
import signal
import stat
import sys
import traceback
import tempfile
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from placing import apply, recover, recover_empty, journal, plan
from placing.common import STAGE, LOG
from test_isolation import archive, HARD, LINK

plan.time = SimpleNamespace(time_ns=lambda: 1700000100000000000)
WRITES = {"open", "mkdir", "write", "link", "symlink", "chown", "fchown", "fchmod",
          "setxattr", "utime", "rename", "unlink", "rmdir", "fsync"}


class Calls:
    """Journal uses raw, unbuffered os operations, including O_EXCL creates."""
    def __init__(self, stop=0, failure="kill"):
        self.stop = stop
        self.failure = failure
        self.events = []
        self.attempts = []
        self.partial = False

    def __getattr__(self, name):
        operation = getattr(os, name)
        if name not in WRITES:
            return operation

        def call(*args, **kwargs):
            if name == "open":
                assert args[1] & os.O_CREAT and args[1] & os.O_EXCL
            self.attempts.append(name)
            if self.failure == "full" and len(self.attempts) == self.stop:
                raise OSError(errno.ENOSPC, "Simulated full filesystem")
            if self.failure == "partial" and name == "write":
                if self.partial:
                    raise OSError(errno.ENOSPC, "Full during partial write")
                if self.attempts.count("write") == self.stop:
                    assert len(args[1]) > 1
                    self.partial = True
                    args = (args[0], args[1][:1])
            if self.failure == "short" and name == "write":
                args = (args[0], args[1][:17])
            value = operation(*args, **kwargs)
            self.events.append(name)
            if self.failure == "kill" and len(self.events) == self.stop:
                os.kill(os.getpid(), signal.SIGKILL)
            return value
        return call


@contextmanager
def intercept(calls):
    journal.os = calls
    try:
        yield
    finally:
        journal.os = os


def snapshot(root):
    tree, aliases = {}, {}
    for p in sorted(root.rglob("*")):
        name = str(p.relative_to(root))
        st = p.lstat()
        if stat.S_ISLNK(st.st_mode):
            payload = os.readlink(p)
        elif stat.S_ISREG(st.st_mode):
            payload = (p.read_bytes(), aliases.setdefault(st.st_ino, name))
        else:
            assert stat.S_ISDIR(st.st_mode)
            payload = None
        attrs = {key: os.getxattr(p, key, follow_symlinks=False)
                 for key in os.listxattr(p, follow_symlinks=False)}
        tree[name] = (st.st_mode, st.st_uid, st.st_gid, st.st_nlink, payload, attrs,
                      st.st_mtime_ns if payload is not None else 0)
    return tree


def assert_tree(root, expected):
    observed = snapshot(root)
    differences = {p for p in expected.keys() | observed.keys() if observed.get(p) != expected.get(p)}
    if differences:
        raise AssertionError(sorted(differences)[:10])


def scenario(base, name):
    old = archive(base / "old", [("etc/", None), ("etc/conf", "original"),
                                ("opt/", None), ("opt/retired", "retire"),
                                ("etc/drop", "older"), (".INSTALL", "exit 91")],
                  extra="backup = etc/conf\nbackup = etc/drop\n")
    new = archive(base / "new", [("etc/", None), ("etc/conf", "current"),
                                ("usr/", None), ("usr/f", "payload"),
                                ("usr/cap", {"LIBARCHIVE.xattr.security.capability":
                                             "AQAAAgAAAAAAAAAAAAAAAAAAAAA"}),
                                ("usr/l", (LINK, "f")), ("usr/h", (HARD, "usr/f")),
                                (".INSTALL", "exit 92")],
                  version="2-1", extra="backup = etc/conf\n")
    initial = base / "initial"
    initial.mkdir()
    if name != "install":
        apply(initial, [old])
        for file, data in (("conf", "edit"), ("drop", "save me"), ("drop.pacsave", "older"),
                           ("drop.pacsave.1", "oldest"), ("conf.pacnew", "pending")):
            path = initial / "etc" / file
            path.write_text(data)
            os.utime(path, (1700000001, 1700000001))
    if name == "remove":
        return lambda root: apply(root, [], remove=("sample",))
    return lambda root: apply(root, [new])


def cut(root, action, index, failure):
    pid = os.fork()
    if not pid:
        try:
            with intercept(Calls(index, failure)):
                action(root)
        except OSError as exc:
            if failure in ("full", "partial") and exc.errno == errno.ENOSPC:
                os._exit(73)
            traceback.print_exc()
            os._exit(99)
        except BaseException:
            traceback.print_exc()
            os._exit(99)
        os._exit(98)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == (-signal.SIGKILL if failure == "kill" else 73), (
        failure, index, status)


def boundaries(calls, failure):
    return range(1, 1 + len(calls.events if failure == "kill" else calls.attempts))


def repeat(base, name, action, at, expected, result):
    """Interrupt the recovery itself at each writing call."""
    initial = base / "initial"
    def restart(root):
        if name == "install":
            import hashlib
            pkg = base / "new"
            return recover_empty(root, [(pkg, hashlib.sha256(pkg.read_bytes()).hexdigest())])
        return recover(root)

    with tempfile.TemporaryDirectory(dir=base) as temp:
        normal = Path(temp) / "root"
        shutil.copytree(initial, normal)
        cut(normal, action, at, "kill")
        published = (normal / LOG).exists()
        calls = Calls()
        with intercept(calls):
            assert restart(normal) == (result if published else None)
    count = 0
    for failure in ("kill", "full"):
        for i in boundaries(calls, failure):
            with tempfile.TemporaryDirectory(dir=base) as temp:
                root = Path(temp) / "root"
                shutil.copytree(initial, root)
                cut(root, action, at, "kill")
                cut(root, restart, i, failure)
                if published:
                    pending = (root / LOG).exists()
                    assert restart(root) == (result if pending else None)
                else:
                    assert restart(root) is None
                    assert_tree(root, snapshot(initial))
                    assert action(root) == result
                assert_tree(root, expected)
                count += 1
    print(name, "second interruptions", "replay" if published else "discard", count, flush=True)


def check(base, name, failures):
    action = scenario(base, name)
    initial = base / "initial"
    original = snapshot(initial)
    with tempfile.TemporaryDirectory(dir=base) as temp:
        normal = Path(temp) / "root"
        shutil.copytree(initial, normal)
        calls = Calls()
        with intercept(calls):
            result = action(normal)
        assert result.status == 2
        expected = snapshot(normal)
        assert expected != original
        print(name, len(calls.events), "of", len(calls.attempts), dict(Counter(calls.events)), flush=True)
        if name != "remove" and "setxattr" not in calls.events:
            assert any("Capability skipped on 'usr/cap'" in m for m in result.messages)
    states = Counter()
    for failure in failures:
        for i in boundaries(calls, failure):
            with tempfile.TemporaryDirectory(dir=base) as temp:
                root = Path(temp) / "root"
                shutil.copytree(initial, root)
                cut(root, action, i, failure)
                state = ((root / LOG).exists(), (root / STAGE).exists())
                states[state] += 1
                if state[0]:
                    # No archives available for an already committed transaction.
                    assert recover(root) == result
                elif state[1] or failure == "full" and i == 1:
                    with_stage = snapshot(root)
                    assert {p: v for p, v in with_stage.items()
                            if p.split("/")[0] != STAGE} == original
                    assert action(root) == result
                else:
                    # No journal remains once the final unlink has succeeded.
                    assert recover(root) is None
                assert_tree(root, expected)
                assert recover(root) is None
    with tempfile.TemporaryDirectory(dir=base) as temp:
        root = Path(temp) / "root"
        shutil.copytree(initial, root)
        with intercept(Calls(failure="short")):
            assert action(root) == result
        assert_tree(root, expected)
    print(name, "restarts", sum(states.values()), dict(states), flush=True)
    writes = calls.events.count("write")
    for i in range(1, writes + 1):
        with tempfile.TemporaryDirectory(dir=base) as temp:
            root = Path(temp) / "root"
            shutil.copytree(initial, root)
            cut(root, action, i, "partial")
            assert recover(root) is None
            assert_tree(root, original)
            assert action(root) == result
            assert_tree(root, expected)
    print(name, "full after one byte", writes, flush=True)
    at = calls.events.index("rename") + 1
    repeat(base, name, action, at - 1, expected, result)
    repeat(base, name, action, at, expected, result)


if __name__ == "__main__":
    for name in ("install", "upgrade", "remove"):
        with tempfile.TemporaryDirectory() as temp:
            check(Path(temp), name, ("kill", "full"))
