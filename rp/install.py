"""Authenticate a local plan before the first write to an empty, private root."""
import base64
from collections import Counter
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from .archive import regular
from .reader import _one, package
from .sync import filename


def _scratch(root):
    # tempfile can write probes before it returns a directory. Check the
    # candidates without writing, then use the checked path explicitly.
    for folder in (os.getenv("TMPDIR"), os.getenv("TEMP"), os.getenv("TMP"),
                   "/tmp", "/var/tmp", "/usr/tmp", "."):
        if not folder or not os.path.isdir(folder) or not os.access(folder, os.W_OK | os.X_OK):
            continue
        tmp = Path(folder).resolve(strict=True)
        if any(root.samefile(parent) for parent in (tmp, *tmp.parents)):
            raise ValueError("Use a temporary directory outside the image")
        return tmp
    raise ValueError("No writable temporary directory")


def _verify_signature(path, signature, keyring):
    # gpgv trusts every key in the named keyring. No user configuration or network.
    with TemporaryDirectory(dir=path.parent) as home:
        try:
            result = subprocess.run(
                ["/usr/bin/gpgv", "--homedir", home, "--keyring", keyring, "--status-fd", "1",
                 "--", signature, path],
                env={"PATH": os.defpath, "LC_ALL": "C"}, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("gpgv timed out") from None
    if result.returncode or not any(line.startswith(b"[GNUPG:] VALIDSIG ")
                                    for line in result.stdout.splitlines()):
        raise ValueError(f"gpgv rejected {path.name}")


def _check_fields(planned, archive):
    if (planned.name, planned.version) != (archive.name, archive.version):
        raise ValueError(f"archive identity differs from plan for {planned.name}")
    if _one(archive.fields, "arch") not in ("any", "x86_64"):
        raise ValueError(f"unsupported architecture for {planned.name}")
    for key, field in (("ARCH", "arch"), ("DEPENDS", "depend"), ("PROVIDES", "provides"),
                       ("CONFLICTS", "conflict"), ("REPLACES", "replaces"), ("GROUPS", "group")):
        if Counter(planned.fields.get(key, ())) != Counter(archive.fields.get(field, ())):
            raise ValueError(f"{planned.name} disagrees with repository {key}")


def _stage(p, folder, stage, keyring):
    name = filename(p)
    dest = stage / name
    expected = _one(p.fields, "SHA256SUM")
    if not re.fullmatch("[0-9a-f]{64}", expected):
        raise ValueError(f"invalid SHA-256 for {name}")
    size = int(_one(p.fields, "CSIZE"))
    if not 0 < size <= 512 << 20:
        raise ValueError(f"unsupported compressed size for {name}")
    h = hashlib.sha256()
    with regular(folder / name) as source, dest.open("xb") as out:
        while data := source.read(1 << 20):
            size -= len(data)
            if size < 0:
                raise ValueError(f"archive exceeds recorded size for {name}")
            h.update(data)
            out.write(data)
    if size or h.hexdigest() != expected:
        raise ValueError(f"archive size or SHA-256 mismatch for {name}")
    sig = name + ".sig"
    try:
        with regular(folder / sig) as f:
            signature = f.read((1 << 20) + 1)
    except FileNotFoundError:
        signature = base64.b64decode(_one(p.fields, "PGPSIG"), validate=True)
    if not 0 < len(signature) <= 1 << 20:
        raise ValueError(f"unsupported signature size for {name}")
    with (stage / sig).open("xb") as out:
        out.write(signature)
    _verify_signature(dest, stage / sig, keyring)
    _check_fields(p, package(dest))
    return dest, expected


def install_empty(plan, destination, folder, keyring, *, resume=False):
    from placing import apply, recover_empty
    from placing.common import LOG
    root = destination.absolute()
    if root.is_symlink() or not root.is_dir() or root.samefile("/"):
        raise ValueError("give an existing private destination directory")
    if not resume and any(root.iterdir()):
        raise ValueError(
            "destination is not empty. Preserve its contents. For your own interrupted install "
            "in this private directory, retry with --resume and the original inputs. "
            "Otherwise use a new empty directory."
        )
    if not plan.install or plan.remove:
        raise ValueError("expected a nonempty install plan without removals")
    if not keyring.is_file() or not keyring.stat().st_size:
        raise ValueError("expected a nonempty trusted public keyring")
    action = "Placed"
    with TemporaryDirectory(dir=_scratch(root), prefix="rattle-pacman-") as work:
        stage = Path(work).resolve()
        archives = [_stage(p, folder, stage, keyring.resolve(strict=True)) for p in plan.install]
        result = None
        if resume:
            published = (root / LOG).exists()
            result = recover_empty(root, archives, dependencies=plan.dependencies, check_complete=True)
            if result is not None:
                action = "Resumed placement of" if published else "Verified completed placement of"
        if result is None:
            result = apply(root, archives, dependencies=plan.dependencies, require_empty=True)
    for message in result.messages:
        print(message, file=sys.stderr)
    print(f"{action} {len(archives)} packages in {root}")
    return result.status
