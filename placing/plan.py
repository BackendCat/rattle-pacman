"""Turn one decided transaction into disjoint final names before the first write."""
import os
import re
import stat
import time
from collections import Counter

from .archive import MAX_BYTES, package
from .common import DB, Entry, Plan, decide, md5, parents, payload, require
from .database import database, local


def classify(root, paths):
    disk = {path: root.stat(path) for path in paths}
    aliases = Counter(st.st_ino for st in disk.values() if st is not None)
    for path, st in disk.items():
        if st is not None:
            require(stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode),
                    f"Not a replaceable file at {path!r}")
            require(st.st_nlink == aliases[st.st_ino], f"Unaccounted hard link at {path!r}")
    return disk


def side(root, path, claimed):
    payload(path)
    require(path not in claimed, f"Package owns a backup destination at {path!r}")
    st = root.stat(path)
    require(st is None or stat.S_ISREG(st.st_mode) and st.st_nlink == 1,
            f"Unsafe backup destination at {path!r}")
    return st


def copy(root, path, st):
    with root.regular(path) as (fd, _):
        attrs = os.listxattr(fd)
        require(all(key.startswith("user.") for key in attrs),
                f"Cannot preserve system attributes on saved file at {path!r}")
        values = {key: os.getxattr(fd, key) for key in attrs}
    return Entry(data=root.read(path), mode=stat.S_IMODE(st.st_mode),
                 uid=st.st_uid, gid=st.st_gid, ns=st.st_mtime_ns, attrs=values)


def rotate(root, plan, path, claimed, saved):
    base = path + ".pacsave"
    folder, _, leaf = base.rpartition("/")
    if saved:
        numbers = sorted((int(p[len(leaf)+1:]) for p in root.names(folder)
                          if re.fullmatch(re.escape(leaf) + r"\.[1-9][0-9]*", p)), reverse=True)
        for n in numbers + [0]:
            src = base + (f".{n}" if n else "")
            dst = base + f".{n+1}"
            side(root, dst, claimed)
            plan.put[dst] = copy(root, src, side(root, src, claimed))
            plan.unlink.discard(dst)
            if n:
                plan.unlink.add(src)


def files(root, plan, old, incoming, outgoing, added, claimed, hold, skip):
    paths = sorted(outgoing.keys() | added.keys())
    disk = classify(root, paths)
    steps = {name: i for i, name in enumerate(incoming, 1)}
    rows, context = [], []
    for path in paths:
        a, b, st = outgoing.get(path), added.get(path), disk[path]
        before = old[a].backups.get(path) if a else None
        e = incoming[b].files[path] if b else None
        backup = b and path in incoming[b].backups
        require(a or not st or backup, f"Unowned file already present at {path!r}")
        pending = saved = None
        if before or backup or path in hold:
            require(not st or stat.S_ISREG(st.st_mode), f"Expected regular backup at {path!r}")
            require(not e or e.kind == "file", f"Expected incoming file at {path!r}")
            if backup or path in hold:
                pending = side(root, path + ".pacnew", claimed)
            if before:
                saved = side(root, path + ".pacsave", claimed)
        # Only the equality of old, new and active bytes matters. P and S
        # are never compared by rule(). Mark their provenance separately so
        # even rotating identical copies preserves the right metadata.
        prior = before or "plain"
        current = md5(root.read(path)) if st and (before or backup) else "disk"
        new = md5(e.data) if b and (backup or before) else "new"
        value = 1 if current == prior else 2 if current == new else 3
        new_id = 1 if new == prior else 2
        rows.append(("file", int(bool(a)), steps.get(a, 0), bool(before), int(bool(a)),
                     0 if not b else 1 if a == b else 2, steps.get(b, 0), bool(backup),
                     new_id if b else 0, path in hold, path in skip, value if st else 0,
                     4 if pending else 0, 5 if saved else 0))
        context.append((path, e, st, pending, saved, new_id))

    for (path, e, st, pending, saved, new_id), answer in zip(context, decide(rows), strict=True):
        active, p, s, rotated = map(int, answer.split())
        if not active:
            if st:
                plan.unlink.add(path)
        elif e and active == new_id and path not in skip and not (st and path in hold):
            plan.put[path] = e
        if p == new_id:
            plan.put[path + ".pacnew"] = e
        elif not p and pending:
            plan.unlink.add(path + ".pacnew")
        if s and s != 5:
            require(bool(rotated) == bool(saved), "Invalid backup rotation")
            rotate(root, plan, path, claimed, saved)
            plan.put[path + ".pacsave"] = copy(root, path, st) if st else e


def hooks(root, plan):
    for folder in ("usr/share/libalpm/hooks", "etc/pacman.d/hooks"):
        if root.stat(folder) is not None:
            for name in root.names(folder):
                if name.endswith(".hook"):
                    plan.messages.add(f"Hook not evaluated or run at {folder}/{name}")
        for path in plan.put:
            if path.rpartition("/")[0] == folder and path.endswith(".hook"):
                plan.messages.add(f"Hook not evaluated or run at {path}")


def prepare(root, archives, remove, dependencies, hold, skip, *, now=None):
    plan = Plan()
    old, incoming = local(root), {}
    remaining = MAX_BYTES
    for path, digest in archives:
        pkg, remaining = package(path, digest, plan.messages, remaining)
        require(pkg.name not in incoming, f"Duplicate package {pkg.name!r}")
        incoming[pkg.name] = pkg
    require(remove <= old.keys(), f"Not installed: {sorted(remove - old.keys())!r}")
    retired = remove | (old.keys() & incoming.keys())
    require(retired or incoming, "Empty transaction")
    require(dependencies <= incoming.keys(), "Dependency flag without an incoming package")
    keep, outgoing, added, dirs = set(), {}, {}, {}
    old_dirs, kept_dirs = set(), set()
    for name, pkg in old.items():
        for path, directory in pkg.files.items():
            if directory:
                (old_dirs if name in retired else kept_dirs).add(path)
            else:
                require(path not in keep and path not in outgoing, f"Duplicate owner of {path!r}")
                if name in retired:
                    outgoing[path] = name
                else:
                    keep.add(path)
    for name, pkg in incoming.items():
        for path, entry in pkg.files.items():
            if entry.kind == "dir":
                dirs.setdefault(path, entry)
            else:
                require(path not in keep and path not in added, f"File conflict at {path!r}")
                added[path] = name

    # Include implicit parents. A later child of a symlink is invalid in
    # either archive order, even if the target would be beneath this root.
    names = keep | outgoing.keys() | added.keys()
    folders = kept_dirs | old_dirs | dirs.keys() | {DB} | set(parents(DB))
    folders.update(p for path in names | folders for p in parents(path))
    overlap = names & folders
    require(not overlap, f"File and directory conflict at {min(overlap, default='')!r}")
    files(root, plan, old, incoming, outgoing, added, names | folders, hold, skip)
    if now is None:
        now = time.time_ns()
    database(root, plan, old, retired, incoming, dependencies, now, skip)

    needed = {x for x in dirs if x not in skip}
    needed.update(p for x in needed | plan.put.keys() for p in parents(x))
    retired_dirs = old_dirs - kept_dirs
    existing_modes = {}
    for path in needed | old_dirs:
        st = root.stat(path)
        require(not st or stat.S_ISDIR(st.st_mode), f"Directory conflict at {path!r}")
        if st and path in dirs:
            existing_modes[path] = stat.S_IMODE(st.st_mode)
        if not st and path in needed:
            entry = dirs.get(path, Entry("dir", mode=0o755, ns=now))
            require(entry.mode & 0o500 == 0o500, f"Inaccessible directory at {path!r}")
            plan.dirs[path] = entry
        if st and path in retired_dirs and path not in needed and path not in parents(DB):
            plan.prune.add(path)
    for name, pkg in incoming.items():
        for path, entry in pkg.files.items():
            if entry.kind != "dir" or path in skip:
                continue
            mode = existing_modes.get(path, dirs[path].mode)
            if mode != entry.mode:
                source = "existing" if path in existing_modes else "first package's"
                plan.messages.add(f"Directory {path!r} keeps the {source} mode {mode:04o}. "
                                  f"{name} requested {entry.mode:04o}.")
    for path, entry in plan.put.items():
        if entry.kind == "hard":
            target = plan.put.get(entry.target)
            require(target and target.kind == "file" and target is incoming[added[path]].files[entry.target],
                    f"Hard link without an installed source at {path!r}")
        if entry.kind == "link" and entry.target.startswith("/"):
            target = entry.target[1:]
            if target in plan.put or target in needed:
                continue
            # An ownership record survives no_extract, even for a missing
            # file. Inspect the retained entry without following links.
            # An upgrade can also leave the active backup in place.
            retained = target in keep or target in kept_dirs or (target in added and target not in plan.unlink)
            st = root.stat(target) if retained else None
            require(st and (stat.S_ISDIR(st.st_mode) if target in kept_dirs else
                            stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)),
                    f"Absolute link has no image target at {path!r}")
    require(not (plan.unlink & plan.put.keys() or plan.put.keys() & needed),
            "Overlapping output paths")
    hooks(root, plan)
    return plan
