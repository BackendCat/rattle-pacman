"""Compare three trusted offline test images while fakeroot metadata is live."""
import hashlib
import os
from pathlib import Path
import re
import stat
import sys

DB = "var/lib/pacman/local/"
DATE = re.compile(rb"(?m)^%INSTALLDATE%\n[0-9]+$")


def capture(root):
    if not root.is_absolute() or root.resolve() != root or root.samefile("/"):
        raise ValueError("Use an absolute, private test directory")
    if (root / DB).resolve() != root / DB or (root / DB / "ALPM_DB_VERSION").read_bytes() != b"9\n":
        raise ValueError("Expected an offline version 9 installation")
    seen, rows = {}, {}
    pending = [root]
    while pending:
        path = pending.pop()
        name = str(path.relative_to(root))
        st = path.lstat()
        kind = stat.filemode(st.st_mode)[0]
        attrs = {k: os.getxattr(path, k, follow_symlinks=False)
                 for k in os.listxattr(path, follow_symlinks=False)}
        row = dict(kind=kind, mode=stat.S_IMODE(st.st_mode), uid=st.st_uid, gid=st.st_gid,
                   mtime=st.st_mtime_ns, attrs=attrs)
        rows[name] = row
        if kind == "d":
            pending.extend(sorted(path.iterdir(), reverse=True))
            continue
        row["nlink"] = st.st_nlink
        if st.st_nlink > 1:
            row["group"] = seen.setdefault((st.st_dev, st.st_ino), name)
        if kind == "l":
            row["target"] = os.readlink(path)
        elif kind == "-":
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
                if name.startswith(DB) and path.name == "desc":
                    raw, substitutions = DATE.subn(b"%INSTALLDATE%\nTIME", stream.read())
                    if substitutions != 1:
                        raise ValueError(f"Missing or repeated install date at {name!r}")
                    row["sha256"] = hashlib.sha256(raw).digest()
                else:
                    row["size"] = st.st_size
                    row["sha256"] = hashlib.file_digest(stream, "sha256").digest()
        else:
            raise ValueError(f"Unexpected file type at {name!r}")
    print(root.name, len(rows), "entries including root,", len(seen), "hard link groups,",
          sum(bool(r["attrs"]) for r in rows.values()), "entries with extended attributes")
    return rows


def compare(ref, repeat, candidate):
    differences = []
    variable = 0
    for path in sorted(ref.keys() | repeat.keys() | candidate.keys()):
        if path not in ref or path not in repeat or path not in candidate:
            differences.append((path, "presence"))
            continue
        a, b, c = (tree[path] for tree in (ref, repeat, candidate))
        for key in sorted(a.keys() | b.keys() | c.keys()):
            if key == "mtime" and a[key] != b[key] and (
                a["kind"] == "d" or path.startswith(DB)
                and path.rsplit("/", 1)[1] in ("ALPM_DB_VERSION", "desc", "files")
            ):
                variable += 1
                continue
            if not a.get(key) == b.get(key) == c.get(key):
                differences.append((path, key))
    print(variable, "variable mtimes,", len(differences), "other differences")
    for path, key in differences[:20]:
        print(key, repr(path))
    return int(bool(differences))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit("usage: trees.py REFERENCE REPEATED_REFERENCE CANDIDATE")
    sys.exit(compare(*(capture(Path(p)) for p in sys.argv[1:])))
