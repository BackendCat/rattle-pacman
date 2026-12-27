"""Compare a prepared public snapshot against pacman, libalpm and raw tar data.

On an unprivileged x86_64 Linux builder with Python 3.12+, GNU tar and zstd,
supply a scratch directory from prepare_arch.py and an unpacked Arch root.
Use --packages all for about 2 GB of additional downloads, one at a time.
No packages are installed. Signatures and extended attributes are outside this
comparison. The check needs an existing engine build.

Run prepare_arch.py with a fresh scratch directory, then run e.g.
    python3 tests/compare_arch.py SCRATCH ARCH_ROOT --packages sample
"""

import argparse
import gzip
import itertools
import os
import re
import random
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
CLI = HERE.parent / 'rattle-pacman'
sys.path[:0] = [str(HERE), str(HERE.parent)]
from prepare_arch import HISTORIC, HISTORIC_SHA, MIRROR, fetch

# pacman --print-format, in the same order as the corresponding DB fields.
FORMAT = 'nvefaghmspubdCDGHLMOPR'
KEYS = ('NAME VERSION BASE FILENAME ARCH PGPSIG SHA256SUM MD5SUM CSIZE PACKAGER '
        'URL BUILDDATE DESC CHECKDEPENDS DEPENDS GROUPS CONFLICTS LICENSE '
        'MAKEDEPENDS OPTDEPENDS PROVIDES REPLACES').split()


def equal(what, got, expected):
    if got != expected:
        raise AssertionError(f'{what}: got {str(got)[:120]!r}, expected {str(expected)[:120]!r}')


def check_fields(label, got, raw):
    equal(label, got.keys(), raw.keys())
    for key, values in raw.items():
        equal(f'{label} {key}', got[key], values)


def run(*command, data=None):
    return subprocess.check_output(command, input=data, timeout=120)


def database(path):
    result, lists = {}, {}
    with tarfile.open(path) as tar:
        for member in tar:
            if not member.isfile():
                continue
            directory, kind = member.name.split('/')
            raw = tar.extractfile(member).read()
            if kind == 'desc':
                fields = {}
                for block in raw.rstrip(b'\n').split(b'\n\n'):
                    tag, *values = block.decode().split('\n')
                    key = tag[1:-1]
                    equal(tag, tag, f'%{key}%')
                    equal(tag, key in fields, False)
                    fields[key] = values
                name, = fields['NAME']
                equal(name, name in result, False)
                result[name] = fields
                equal(directory, directory, name + '-' + fields['VERSION'][0])
            else:
                equal(directory, kind, 'files')
                equal(directory, raw[:8], b'%FILES%\n')
                equal(directory, directory in lists, False)
                values = raw[8:].decode().removesuffix('\n')
                lists[directory] = values.split('\n') if values else []
    for directory, values in lists.items():
        name = directory.rsplit('-', 2)[0]
        equal(directory, name in result, True)
        equal(directory, directory, name + '-' + result[name]['VERSION'][0])
        equal(name, 'FILES' in result[name], False)
        result[name]['FILES'] = values
    return result


def compare_repo(path, raw, reader):
    packages = reader.repository(path)
    equal(path, packages.keys(), raw.keys())
    for name, row in raw.items():
        pkg = packages[name]
        equal(name, pkg.name, name)
        equal(name, pkg.version, row['VERSION'][0])
        check_fields(name, pkg.fields, {k: v for k, v in row.items() if k != 'FILES'})
        equal(name, pkg.files, tuple(row.get('FILES', [])))


def check_snapshot(root, pacman, oracle, reader):
    versions, targets, rows, lists = [], [], {}, {}
    if reader:
        from rp.sync import _render
        rendered = {}
        render_args = argparse.Namespace(packages=None, print_format='\t'.join('%' + c for c in FORMAT))
    for repo in ('core', 'extra'):
        sync = root / 'db' / 'sync'
        path = sync / f'{repo}.db'
        raw = database(path)
        if reader:
            compare_repo(path, raw, reader)
            for name, record in reader.repository(path).items():
                rendered[name] = _render(record, repo, render_args).encode()
        path = sync / f'{repo}.files'
        full = database(path)
        equal(repo, raw.keys(), full.keys())
        if reader:
            compare_repo(path, full, reader)
        sizes = run(*oracle, root, root / 'db', repo,
                    data=''.join(n + '\n' for n in raw).encode()).splitlines()
        for (name, row), size in zip(raw.items(), sizes, strict=True):
            lists[name] = full[name].pop('FILES')
            check_fields(name, full[name], row)
            equal(name, size, row['ISIZE'][0].encode())
            equal(name, set(row) - set(KEYS), {'ISIZE'})
            versions.append(row['VERSION'][0])
            targets.append(f'{repo}/{name}')
            rows[name] = row
        print(repo, len(raw), 'packages,', sum(map(len, raw.values())), 'fields,',
              sum(len(v) for row in raw.values() for v in row.values()), 'values,',
              sum(len(lists[n]) for n in raw), 'file entries')
    equal('unique package names', len(rows), len(targets))
    output = run(*pacman, '--sync', '--print', '--nodeps', '--nodeps',
                 '--print-format', '\t'.join('%' + c for c in FORMAT), *targets)
    seen = set()
    for line in output.splitlines():
        name = line.split(b'\t', 1)[0].decode()
        equal(name, name in seen, False)
        seen.add(name)
        if reader:
            equal(f'{name} --print-format', rendered[name], line)
        for key, value in zip(KEYS, line.split(b'\t'), strict=True):
            expected = ' '.join(rows[name].get(key, []))
            if key == 'BUILDDATE':
                expected = time.asctime(time.gmtime(int(expected)))
            equal(f'{name} {key}', value, expected.encode())
    equal('pacman names', seen, rows.keys())
    listing = run(*pacman, '-Fl')
    sorted_names = [target.split('/')[1] for target in sorted(targets)]
    expected = (f'{name} {item}'.encode() for name in sorted_names for item in lists[name])
    for got, want in zip(listing.splitlines(), expected, strict=True):
        equal('pacman -Fl', got, want)
    if reader:
        repos = [part for repo in ('core', 'extra')
                 for part in ('--repo', f'{repo}={sync}/{repo}.db')]
        for mode in ('-Si', '-Ss'):
            answer = run(CLI, mode, *repos)
            equal(mode, answer, run(*pacman, mode))
            print(mode, len(answer.splitlines()), 'lines matched')
        for args in (('-Si', targets[0], 'missing-target', 'no-such-repo/x', targets[-1]),
                     ('-Ssq', '[[:digit:]]'), ('-Ssq', 'libstdc++'), ('-Ssq', 'libc++')):
            ref, actual = (subprocess.run([*cmd, *args], timeout=30, capture_output=True)
                           for cmd in (pacman, [CLI, *repos]))
            for key in ('returncode', 'stdout', 'stderr'):
                equal((args, key), getattr(actual, key), getattr(ref, key))
        print('Mixed sync targets and three searches matched')
    return targets, rows, lists, versions


def check_versions(versions, oracle, engine):
    total = 0
    for pairs in itertools.batched(itertools.product(versions, repeat=2), 10000):
        data = ''.join(f'{a}\t{b}\n' for a, b in pairs).encode()
        expected = list(map(int, run(*oracle, data=data).splitlines()))
        equal('pair count', len(expected), len(pairs))
        if engine:
            got = engine.compare_many(list(pairs))
            for pair, result, want in zip(pairs, got, expected, strict=True):
                equal(pair, result, want)
        total += len(pairs)
    print(len(set(versions)), 'distinct versions,', total, 'ordered pairs')


def edge_versions(oracle, engine):
    # Delimiters, zero runs and last alphabetic runs interact in comparisons.
    generator = random.Random(26)
    for _ in range(16):
        versions = [''.join(generator.choices('ab01._+', k=generator.randrange(1, 10)))
                    for _ in range(256)]
        check_versions(versions, oracle, engine)


def relation(expression):
    match = re.fullmatch(r'([^<>= ]+)(?:(<=|>=|=|<|>)([^<>= ]+))?', expression)
    if not match:
        raise ValueError(f'Unexpected public dependency {expression!r}')
    return match.groups('')


def check_dependencies(root, targets, rows, oracle, engine):
    keys = ('DEPENDS', 'CHECKDEPENDS', 'MAKEDEPENDS', 'OPTDEPENDS',
            'PROVIDES', 'CONFLICTS', 'REPLACES')
    expressions = [value.partition(': ')[0] if key == 'OPTDEPENDS' else value
                   for row in rows.values() for key in keys for value in row.get(key, [])]
    if engine:
        parsed = engine.relations(expressions)
        for expr, result in zip(expressions, parsed, strict=True):
            equal(expr, result, relation(expr))
    unique = sorted(set(expressions))
    data = ''.join(expr + '\n' for expr in unique).encode()
    matches = count = 0
    for repo in ('core', 'extra'):
        expected = run(*oracle, root, root / 'db', repo, 'depends', data=data).splitlines()
        providers = []
        for target in targets:
            source, name = target.split('/')
            if source != repo:
                continue
            row = rows[name]
            providers.append((name, row['VERSION'][0]))
            for provision in row.get('PROVIDES', []):
                provided, op, version = relation(provision)
                if op not in ('', '='):
                    raise ValueError(f'Unexpected provision {provision!r}')
                providers.append((provided, version or None))
        if engine:
            requests = ((expr, name, version) for expr in unique for name, version in providers)
            found = set()
            for batch in itertools.batched(requests, 10000):
                results = engine.satisfies_many(list(batch))
                found.update(req[0] for req, ok in zip(batch, results, strict=True) if ok)
                count += len(batch)
            for expr, want in zip(unique, expected, strict=True):
                equal(f'{repo} {expr}', int(expr in found), int(want))
        equal(repo, len(expected), len(unique))
        matches += expected.count(b'1')
    print(len(expressions), 'dependency expressions,', len(unique) * 2,
          'repository lookups,', matches, 'satisfied,', count, 'provider comparisons')


# Package fields not represented by the DB include backup and xdata.
PKG_KEYS = ('pkgname pkgver pkgbase arch packager url builddate pkgdesc '
            'checkdepend depend group conflict license makedepend optdepend '
            'provides replaces').split()
PKG_FORMAT = 'nveapubdCDGHLMOPR'
SAMPLES = {'acl', 'filesystem', 'linux-firmware', 'fakeroot', 'pacman',
           'systemd', 'linux-firmware-broadcom', 'abletonlink', 'devtools'}


def metadata(path, member):
    return run('tar', '--warning=no-unknown-keyword', '-xOf', path, member)


def key_values(data):
    result = {}
    for line in data.decode().splitlines():
        if line and not line.startswith('#'):
            key, value = line.split(' = ', 1)
            result.setdefault(key, []).append(value)
    return result


def unescape(value):
    return re.sub(rb'\\([0-7]{3})', lambda m: bytes([int(m[1], 8)]),
                  value.encode()).decode()


def check_tree(raw, actual):
    count, defaults = 0, {}
    for line in gzip.decompress(raw).decode().splitlines():
        if not line or line.startswith('#'):
            continue
        name, *parts = line.split()
        if name == '/unset':
            for key in parts:
                if key == 'all':
                    defaults.clear()
                else:
                    defaults.pop(key, None)
            continue
        attrs = dict(pair.split('=', 1) for pair in parts)
        if name == '/set':
            defaults.update(attrs)
            continue
        equal('mtree prefix', name[:2], './')
        count += 1
        if actual is None:
            continue
        path = unescape(name[2:])
        row = actual[path]
        attrs = {**defaults, **attrs}
        equal(path, row.attributes, attrs)
        equal(path, row.folder, attrs['type'] == 'dir')
        equal(path, row.link, unescape(attrs['link']) if 'link' in attrs else None)
        equal(path, row.sha256, attrs.get('sha256digest'))
        equal(path, row.md5, attrs.get('md5digest'))
        equal(path, row.size, int(attrs.get('size', '-1')))
        equal(path, row.time, int(attrs.get('time', '-1').split('.')[0]))
    if actual is not None:
        equal('mtree count', len(actual), count)
    return count


def check_archive(root, path, pacman, reader, reference=None, *, identity=None):
    fields = key_values(metadata(path, '.PKGINFO'))
    build = key_values(metadata(path, '.BUILDINFO'))
    name, = fields['pkgname']
    version, = fields['pkgver']
    if identity is not None:
        equal('snapshot identity', (name, version), identity)
    output = run(*pacman, '--upgrade', '--print', '--nodeps', '--nodeps',
                 '--print-format', '\t'.join('%' + c for c in PKG_FORMAT), path)
    for key, value in zip(PKG_KEYS, output.rstrip(b'\n').split(b'\t'), strict=True):
        expected = ' '.join(fields.get(key, []))
        if key == 'builddate':
            expected = time.asctime(time.gmtime(int(expected)))
        equal(f'{name} {key}', value, expected.encode())
    prefix = f'{name} {root}/'.encode()
    listing = run(*pacman, '-Qlp', path)
    files = tuple(line.removeprefix(prefix).decode() for line in listing.splitlines())
    members = run('tar', '--quoting-style=literal', '-tf', path).decode().splitlines()
    metadata_names = {'.PKGINFO', '.BUILDINFO', '.INSTALL', '.CHANGELOG', '.MTREE'}
    payload = tuple(sorted(m for m in members if m not in metadata_names))
    equal(f'{name} pacman -Qlp', files, payload)
    if reference is not None and tuple(reference) != files:
        # The repository can escape literal backslashes in unit names.
        diff = sum(a != b for a, b in itertools.zip_longest(reference, files))
        print(name, diff, 'different file rows between pacman -Fl and -Qlp')
    pkg = None
    if reader:
        for mode in ('-Qp', '-Qip', '-Qlp'):
            expected = listing if mode == '-Qlp' else run(*pacman, mode, path)
            answer = run(CLI, '--root', root, mode, path)
            if expected != answer:
                for i, (a, b) in enumerate(itertools.zip_longest(
                        answer.splitlines(keepends=True), expected.splitlines(keepends=True)), 1):
                    equal(f'{name} {mode} line {i}', a, b)
        pkg = reader.package(path)
        equal(name, pkg.name, name)
        equal(name, pkg.version, version)
        equal(name, pkg.files, files)
        equal(name, pkg.script, '.INSTALL' in members)
        equal(name, list(pkg.backup), fields.get('backup', []))
        check_fields(f'{name} .PKGINFO', pkg.fields, fields)
        check_fields(f'{name} .BUILDINFO', pkg.buildinfo, build)
    tree = check_tree(metadata(path, '.MTREE'), pkg.defaults if pkg else None)
    return len(files), sum(map(len, fields.values())), sum(map(len, build.values())), tree


def check_packages(mode, root, pacman, reader, targets, rows, lists):
    sample = root / 'sample'
    old = sample / HISTORIC.rsplit('/', 1)[1]
    fetch(HISTORIC, old, HISTORIC_SHA)
    results = [check_archive(root, old, pacman, reader)]
    for target in targets:
        repo, name = target.split('/')
        if mode == 'sample' and name not in SAMPLES:
            continue
        row = rows[name]
        filename, = row['FILENAME']
        if not re.fullmatch(r'[a-zA-Z0-9_@+][!-.0-~]*\.pkg\.tar\.(?:zst|xz)', filename):
            raise ValueError(f'Unexpected package filename {filename!r}')
        with tempfile.TemporaryDirectory(dir=root) as temp:
            directory = sample if name in SAMPLES else Path(temp)
            if (root / 'cache' / filename).is_file():
                directory = root / 'cache'
            path = directory / filename
            try:
                part = quote(filename, safe=':@+')
                fetch(f'{MIRROR}/{repo}/os/x86_64/{part}', path, row['SHA256SUM'][0])
                results.append(check_archive(root, path, pacman, reader, lists[name],
                                             identity=(name, row['VERSION'][0])))
            except Exception as exc:
                exc.add_note(f'While comparing {target} ({filename})')
                raise
        if len(results) % 50 == 0:
            print('Checked', len(results), 'archives')
    print(len(results), 'archives incl. historical xz, totals for file entries, '
          'PKGINFO values, BUILDINFO values, mtree entries:', *map(sum, zip(*results)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scratch', type=Path)
    parser.add_argument('arch', type=Path)
    parser.add_argument('--edge-versions', action='store_true',
                        help='also compare 16 deterministic batches of 256 squared pairs')
    parser.add_argument('--oracle-only', action='store_true')
    parser.add_argument('--packages', choices=['none', 'sample', 'all'], default='none')
    args = parser.parse_args()
    root = args.scratch.resolve()
    arch = args.arch.resolve()
    os.environ.update(LC_ALL='C', TZ='UTC', HOME=str(root), TMPDIR=str(root))
    lib = arch / 'usr/lib'
    loader = [lib / 'ld-linux-x86-64.so.2', '--library-path', lib]
    reader = engine = None
    if args.oracle_only:
        print('Oracle self-check only. No comparison with the port.')
    else:
        from rp import reader, engine
    with tempfile.TemporaryDirectory(dir=root) as temp:
        conf = Path(temp) / 'pacman.conf'
        conf.write_text(f"""[options]
Architecture = x86_64
RootDir = {root}
DBPath = {root}/db
CacheDir = {temp}
LogFile = {temp}/test.log
GPGDir = {temp}
SigLevel = Never
[core]
Server = file:///invalid
[extra]
Server = file:///invalid
""")
        executable = Path(temp) / 'arch_oracle'
        run('cc', '-std=c11', '-O2', '-Wl,--allow-shlib-undefined',
            HERE / 'arch_oracle.c', lib / 'libalpm.so', '-o', executable)
        pacman = [*loader, arch / 'usr/bin/pacman', '--config', conf]
        oracle = [*loader, executable]
        targets, rows, lists, versions = check_snapshot(root, pacman, oracle, reader)
        check_versions(versions, oracle, engine)
        if args.edge_versions:
            edge_versions(oracle, engine)
        check_dependencies(root, targets, rows, oracle, engine)
        if args.packages != 'none':
            check_packages(args.packages, root, pacman, reader, targets, rows, lists)


if __name__ == '__main__':
    main()
