"""Prepare public Arch Linux data in a private scratch directory.

Run as an unprivileged user. Only run the downloaded packages through readers.
The mirror moves. The checksums detect changed data. They give no assurance
about the identity of the publisher.
"""

import argparse
import hashlib
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

MIRROR = 'https://geo.mirror.pkgbuild.com'
HISTORIC = 'https://archive.archlinux.org/packages/a/acl/acl-2.2.53-1-x86_64.pkg.tar.xz'
HISTORIC_SHA = '27f4020c77a11992a75b5b99bc1c22797defcea6283b77eb2c311d77b3404443'


def fetch(url, target, digest=None):
    if not target.exists():
        with tempfile.NamedTemporaryFile(dir=target.parent) as f:
            subprocess.run(['curl', '-q', '--proto', '=https', '--retry', '2',
                            '--max-time', '90', '-fsSL', url], stdout=f, check=True)
            target.hardlink_to(f.name)
    with target.open('rb') as f:
        actual = hashlib.file_digest(f, 'sha256').hexdigest()
    if digest is not None and actual != digest:
        raise ValueError(f'{target.name} changed. Check for a mirror update.')
    return actual


def sample(archive, count):
    # Spread the sample across the alphabet without relying on tar order.
    with tarfile.open(archive) as tar:
        candidates = []
        for member in tar:
            if member.isfile() and member.name.endswith('/desc'):
                raw = tar.extractfile(member).read()
                size = int(re.search(rb'%CSIZE%\n(\d+)\n', raw)[1])
                name = re.search(rb'%NAME%\n([^\n]+)\n', raw)[1]
                if size <= 1024 * 1024:
                    candidates.append((hashlib.sha256(name).digest(), member.name[:-5]))
    if len(candidates) < count:
        raise ValueError('Insufficient extra packages')
    return {key for _, key in sorted(candidates)[:count]}


def subset(source, destination, keep):
    found = set()
    with tarfile.open(source, 'r|gz') as src, tarfile.open(destination, 'w:gz') as dst:
        for member in src:
            key = member.name.partition('/')[0]
            if key in keep:
                found.add(key)
                dst.addfile(member, src.extractfile(member) if member.isfile() else None)
    if found != keep:
        raise ValueError('Repository changed between downloads. Retry in fresh scratch.')


def prepare(root):
    download = root / 'download'
    sync = root / 'db' / 'sync'
    samples = root / 'sample'
    for path in (download, sync, samples):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    for repo in ('core', 'extra'):
        for ext in ('db', 'files'):
            name = f'{repo}.{ext}'
            digest = fetch(f'{MIRROR}/{repo}/os/x86_64/{name}', download / name)
            print(name, digest)
            if repo == 'core':
                shutil.copyfile(download / name, sync / name)
            else:
                if ext == 'db':
                    keep = sample(download / name, 350)
                subset(download / name, sync / name, keep)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scratch', type=Path)
    prepare(parser.parse_args().scratch)
