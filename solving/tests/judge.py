"""Run only as tester on the builder. See solving/README.md."""
from collections import defaultdict
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace


def repository(path):
    packages = {}
    with tarfile.open(path, "r|gz") as tar:
        for member in tar:
            if member.name.endswith("/desc"):
                data = tar.extractfile(member).read().decode("utf8")
                fields = {}
                for part in data.strip().split("\n\n"):
                    key, *values = part.splitlines()
                    fields[key.strip("%")] = values
                name = fields["NAME"][0]
                assert name not in packages
                packages[name] = SimpleNamespace(name=name, version=fields["VERSION"][0],
                                                 fields=fields)
    return dict(sorted(packages.items()))


def cases(repos, count, seed):
    rng = random.Random(seed)
    names = [list(repo) for repo in repos.values()]
    allpkgs = {**repos["extra"], **repos["core"]}
    groups = defaultdict(list)
    virtual = set()
    for p in allpkgs.values():
        for g in p.fields.get("GROUPS", []):
            groups[g].append(p.name)
        for v in p.fields.get("PROVIDES", []):
            virtual.add(v.partition("=")[0])
    virtual = sorted(virtual - allpkgs.keys())
    groups = sorted(k for k, g in groups.items() if 2 <= len(g) <= 20)
    for i in range(count):
        # Stand-alone synthetic old packages. Some supply real virtual names.
        upgrade = i % 4 == 0
        targets, ignore, installed = [], [], {}
        for n in rng.sample(names[0], rng.randrange(1, 6)) + rng.sample(names[1], rng.randrange(1, 6)):
            p = allpkgs[n]
            version = rng.choice(["0.1-1", "0.2-1", p.version, "99999:1-1"])
            fields = dict(NAME=[n], VERSION=[version], ARCH=["x86_64"])
            if version == p.version and "PROVIDES" in p.fields:
                fields.update(PROVIDES=p.fields["PROVIDES"])
            installed[n] = SimpleNamespace(name=n, version=version, fields=fields)
        if upgrade:
            if rng.randrange(2):
                ignore = rng.sample(list(installed), 1)
        else:
            n = rng.choice(names[0 if rng.randrange(3) == 0 else 1])
            mode = rng.randrange(20)
            if mode == 0:
                targets = [rng.choice(groups)]
            elif mode == 1:
                targets = [rng.choice(virtual)]
            elif mode == 2:
                targets = [n + ">999999:99"]
            elif mode == 3:
                targets = [n + "=" + allpkgs[n].version]
            elif mode < 8:
                targets = [n, rng.choice(names[rng.randrange(2)])]
            else:
                targets = [n]
            if mode == 8:
                ignore = [n]
        yield installed, dict(upgrade=upgrade, targets=targets, ignore=ignore)


def oracle(arch, db, installed, request):
    with tempfile.TemporaryDirectory(dir=db) as tmp:
        root = Path(tmp)
        (root / "sync").symlink_to(db / "sync")
        local = root / "local"
        local.mkdir()
        (local / "ALPM_DB_VERSION").write_text("9\n")
        for p in installed.values():
            key = f"{p.name}-{p.version}"
            assert re.fullmatch(r"[a-zA-Z0-9@+_.:~-]+", key)
            d = local / key
            d.mkdir()
            (d / "desc").write_text("".join(
                f"%{k}%\n" + "\n".join(v) + "\n\n" for k, v in p.fields.items()))
            (d / "files").touch()
        config = root / "pacman.conf"
        config.write_text(f"""[options]
Architecture = x86_64
SigLevel = Never
RootDir = {root}
DBPath = {root}
CacheDir = {root}
LogFile = {root}/test.log
GPGDir = {root}
[core]
Server = file:///invalid
[extra]
Server = file:///invalid
""")
        lib = arch / "usr/lib"
        cmd = [lib / "ld-linux-x86-64.so.2", "--library-path", lib,
               arch / "usr/bin/pacman", "--config", config, "--noconfirm",
               "-Su" if request["upgrade"] else "-S", "--print", "--print-format", "%r/%n %v"]
        if request["ignore"]:
            cmd += ["--ignore", ",".join(request["ignore"])]
        run = subprocess.run(cmd + request["targets"], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL, timeout=30, env={"LC_ALL": "C"})
        if run.returncode and not any(reason in run.stderr for reason in (
                "target not found:", "could not satisfy dependencies", "conflicting dependencies",
                "conflicting packages", "invalid architecture")):
            raise RuntimeError(run.stderr)
        if run.returncode not in (0, 1) or (run.returncode and "error:" not in run.stderr):
            raise RuntimeError(run.stderr)
        if not run.returncode and ("error:" in run.stderr or any(
                not line.startswith(("core/", "extra/")) for line in run.stdout.splitlines())):
            raise RuntimeError((run.stderr, run.stdout[:300]))
        return dict(status=run.returncode, plan=run.stdout.splitlines(), error=run.stderr)


def compare(path, header, repos, stream):
    from collections import Counter
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from solving import Refusal, _batch
    with path.open() as f:
        assert json.loads(next(f)) == header
        answers = [json.loads(line) for line in f]
    requests = list(stream)
    assert len(answers) == len(requests)
    results = _batch(repos, requests)
    counts = Counter()
    for i, ((state, request), (names, previous, pac), got) in enumerate(
            zip(requests, answers, results, strict=True)):
        assert names == list(state) and request == previous
        error = str(got) if isinstance(got, Refusal) else ""
        expected = pac["plan"] if not pac["status"] else []
        plan = [] if error else [f"{r}/{p.name} {p.version}"
                                 for r, p in zip(got.repositories, got.install, strict=True)]
        if error and pac["status"]:
            why = "refused"
        elif error:
            why = "ours refused"
        elif pac["status"]:
            why = "pacman refused"
        elif sorted(plan) != sorted(expected):
            why = "packages"
        elif plan != expected:
            why = "order"
        else:
            why = "equal"
        counts["-Su" if request["upgrade"] else "-S", why] += 1
        if why not in ("equal", "refused"):
            first = next((k for k in range(min(len(plan),len(expected)))
                          if expected[k] != plan[k]), min(len(plan),len(expected)))
            print(json.dumps(dict(case=i, request=request, state=names, why=why, error=error,
                                  pac=pac["error"][:200], first=first, expected=expected[first:first+4],
                                  actual=plan[first:first+4], extra=sorted(set(plan)-set(expected))[:5],
                                  missing=sorted(set(expected)-set(plan))[:5])))
    print(counts, file=sys.stderr)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("db", type=Path)
    parser.add_argument("results", type=Path)
    parser.add_argument("--arch", type=Path, help="collect fresh pacman answers in a new file")
    parser.add_argument("--count", type=int, default=2048)
    parser.add_argument("--seed", type=int, default=2612)
    a = parser.parse_args()
    db = a.db.resolve()
    repos, hashes = {}, {}
    for r in ("core", "extra"):
        path = db / "sync" / (r + ".db")
        hashes[r] = hashlib.sha256(path.read_bytes()).hexdigest()
        repos[r] = repository(path)
        print(r, len(repos[r]), hashes[r], flush=True)
    header = dict(seed=a.seed, count=a.count, hashes=hashes)
    stream = cases(repos, a.count, a.seed)
    if a.arch:
        import getpass
        if getpass.getuser() != "tester" or os.getuid() == 0 or db == Path("/var/lib/pacman"):
            raise SystemExit("Use the unprivileged tester account on the builder with a private db")
        with a.results.open("x") as f:
            print(json.dumps(header), file=f)
            for i, (state, request) in enumerate(stream):
                actual = oracle(a.arch.resolve(), db, state, request)
                print(json.dumps([list(state), request, actual]), file=f, flush=True)
                if i % 100 == 0:
                    print(i, flush=True)
    else:
        compare(a.results, header, repos, stream)


if __name__ == "__main__":
    main()
