"""ALPM local database version 9, read under the root lock and written last."""
import os
import re
import stat
from dataclasses import dataclass

from .archive import identity
from .common import DB, VERSION, Entry, md5, payload, require


@dataclass
class Installed:
    folder: str
    files: dict[str, bool]   # True for directories
    backups: dict[str, str]
    dependency: bool
    records: set[str]


def sections(data):
    found = {}
    for part in data.decode("utf-8", "surrogateescape").rstrip("\n").split("\n\n"):
        if not part:
            continue
        head, *values = part.split("\n")
        require(re.fullmatch("%[A-Z0-9_]+%", head) and head[1:-1] not in found,
                "Malformed local database section")
        found[head[1:-1]] = values
    return found


def local(root):
    require(root.stat("var/lib/pacman/db.lck") is None, "The pacman database is locked")
    if root.stat(DB) is None or not root.names(DB):
        return {}
    version = root.stat(VERSION)
    require(version and version.st_nlink == 1 and root.read(VERSION) == b"9\n",
            "Expected local database version 9")
    packages = {}
    for leaf in sorted(root.names(DB)):
        if leaf == "ALPM_DB_VERSION":
            continue
        folder = DB + "/" + leaf
        records = set(root.names(folder))
        require({"desc", "files"} <= records <= {"desc", "files", "install", "mtree", "changelog"},
                f"Unexpected local database entries at {folder!r}")
        for record in records:
            st = root.stat(folder + "/" + record)
            require(st and stat.S_ISREG(st.st_mode) and st.st_nlink == 1,
                    f"Unsafe database file at {folder!r}")
        fields = sections(root.read(folder + "/desc"))
        require(len(fields.get("NAME", [])) == len(fields.get("VERSION", [])) == 1,
                f"Missing package identity at {folder!r}")
        name = fields["NAME"][0]
        require(leaf == identity(name, fields["VERSION"][0]) and name not in packages,
                f"Ambiguous local record {leaf!r}")
        raw = root.read(folder + "/files")
        content = sections(raw)
        # A cut path or an empty BACKUP header can turn an edit into a plain removal.
        require(not raw or raw.endswith(b"\n") and all(content.values()),
                f"Incomplete file list at {folder!r}")
        require(set(content) <= {"FILES", "BACKUP"}, f"Unknown file list at {folder!r}")
        files = {}
        for item in content.get("FILES", []):
            path = payload(item.removesuffix("/"))
            require(path not in files, f"Duplicate local path {path!r}")
            files[path] = item.endswith("/")
        backups = {}
        for row in content.get("BACKUP", []):
            path, _, digest = row.partition("\t")
            payload(path)
            require(path not in backups and
                    (digest == "(null)" or files.get(path) is False and re.fullmatch("[a-f0-9]{32}", digest)),
                    f"Invalid backup record at {path!r}")
            backups[path] = digest
        packages[name] = Installed(folder, files, backups, fields.get("REASON") == ["1"], records)
    return packages


def encode(fields):
    return "".join("%" + key + "%\n" + "\n".join(values) + "\n\n"
                   for key, values in fields.items() if values).encode("utf-8", "surrogateescape")


def records(pkg, dependency, now, skip):
    keys = {
        "NAME": "pkgname", "VERSION": "pkgver", "BASE": "pkgbase", "DESC": "pkgdesc",
        "GROUPS": "group", "URL": "url", "ARCH": "arch", "BUILDDATE": "builddate",
        "INSTALLDATE": "", "PACKAGER": "packager", "REASON": "", "SIZE": "size",
        "LICENSE": "license", "VALIDATION": "", "REPLACES": "replaces",
        "DEPENDS": "depend", "OPTDEPENDS": "optdepend", "CONFLICTS": "conflict",
        "PROVIDES": "provides", "XDATA": "xdata",
    }
    fields = {key: pkg.fields.get(source, []) for key, source in keys.items()}
    fields["INSTALLDATE"] = [str(now // 10**9)]
    fields["REASON"] = ["1"] if dependency else []
    if fields["SIZE"] == ["0"]:
        fields["SIZE"] = []
    # Signature verification is external, as with pacman -U after separate gpgv.
    fields["VALIDATION"] = ["none"]
    names = sorted((p + "/" if e.kind == "dir" else p for p, e in pkg.files.items()), key=os.fsencode)
    backups = []
    for p in pkg.fields.get("backup", []):
        digest = md5(pkg.files[p].data) if p in pkg.files and p not in skip else "(null)"
        backups.append(p + "\t" + digest)
    yield "desc", Entry(data=encode(fields), ns=now)
    yield "files", Entry(data=encode({"FILES": names, "BACKUP": backups}), ns=now)
    for key in (".MTREE", ".INSTALL", ".CHANGELOG"):
        if key in pkg.meta:
            yield key[1:].lower(), pkg.meta[key]


def database(root, plan, old, retired, incoming, dependencies, now, skip):
    if root.stat(VERSION) is None:
        plan.put[VERSION] = Entry(data=b"9\n", ns=now)
    for name in retired:
        item = old[name]
        if "install" in item.records:
            plan.messages.add(f"Installed scriptlet skipped for {name}")
        plan.prune.add(item.folder)
        plan.unlink.update(item.folder + "/" + f for f in item.records)
    for pkg in incoming.values():
        folder = DB + "/" + identity(pkg.name, pkg.version)
        plan.prune.discard(folder)
        dependency = pkg.name in dependencies or (pkg.name in old and old[pkg.name].dependency)
        for record, entry in records(pkg, dependency, now, skip):
            path = folder + "/" + record
            require(len(entry.data) <= 64 << 20, f"Local record exceeds 64 MiB at {path!r}")
            require(path in plan.unlink or root.stat(path) is None, f"Database conflict at {path!r}")
            plan.unlink.discard(path)
            plan.put[path] = entry
        if ".INSTALL" in pkg.meta:
            plan.messages.add(f"Incoming scriptlet skipped for {pkg.name}")
