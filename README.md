# rattle-pacman

Read Arch Linux packages, query offline roots and plan installs with a Rattle library.<br>
The experimental writer targets an empty directory and skips hooks and scriptlets. Live upgrades and removals are unsupported.
AI agents Claude and Codex wrote this project.

On the 2026-12-26 x86-64 Arch snapshot, all **422,500 pairwise version comparisons** across 650 package records agreed with libalpm 16.0.1.

[![Rattle commit 3237c14](https://img.shields.io/badge/Rattle-3237c14-24756c?style=flat)](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56)
[![x86-64 Linux with AVX2](https://img.shields.io/badge/Linux-x86--64%20AVX2-36454f?style=flat)](#install)
[![MIT license](https://img.shields.io/badge/license-MIT-24756c?style=flat)](LICENSE)

[Rattle](https://github.com/anthropics/rattle) is a language whose compiler checks proofs against written specifications.
Building its compiler takes [four to six hours on 12 cores with 32 GiB](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle#building-from-source).
An existing build works too. See [Install](#install).

## Example

An epoch takes precedence over the upstream version. A missing package release ties with a specified release.
Compare one pair at a time.

```sh
./rattle-pacman vercmp \
  1:2.0-1 9.0-4
./rattle-pacman vercmp \
  1.0 1.0-8
./rattle-pacman vercmp \
  1.0-3 1.0-8
```

```text
1
0
-1
```

The sign says whether the first version is newer, tied or older. All three commands exit 0.

## Install

Start in this checkout on x86-64 Linux with AVX2. Install Git, gcc, Bash 4.4+, GNU coreutils 8.31+,
rustup and [Bazelisk](https://bazel.build/install/bazelisk) as `bazel`. The build uses Bazel 9.3.1,
network access and about 10 GB for the toolchain. Use Python 3.12+, zstd, xz and gzip at runtime.
The writer and its tests also need `/usr/bin/gpgv`.

```sh
git clone https://github.com/anthropics/rattle .cache/upstream
git -C .cache/upstream checkout --detach 3237c1496bb7566637d2bacf51c67d8c984d4e56
(cd .cache/upstream/antt && rustup target add x86_64-unknown-linux-musl)
(cd .cache/upstream/rattle && ./bootstrap.sh)
```

If that exact toolchain is already built, link its checkout at `.cache/upstream` instead.
It must contain `antt/`, `x86-model/` and `rattle/build/rattle`.
Then build the executables, run the local tests and try the [example](#example).
The default build checks the Rattle library proofs.

```sh
./tools/build.sh
./tools/test.sh
./rattle-pacman vercmp 1:2.0-1 9.0-4
```

The last line prints `1`. The executables run without a compiler. There is no prebuilt distribution.

## Inspect an image

Use `./rattle-pacman` with these arguments. Supply local data explicitly.
Queries and plans print to standard output without changing the image.

| Arguments | Result |
| --- | --- |
| `--root DIR -Q` | Installed names and versions |
| `--root DIR -Qi NAME` | Metadata, requirements and dependent packages |
| `--root DIR -Ql NAME` | File list |
| `--root DIR -Qo PATH` | Owners of a path including the DIR prefix |
| `--root DIR -Qk` | Presence and directory checks |
| `-Qip ARCHIVE` | Package metadata. Use `-Qlp` for files |
| `--repo core=core.db -Si NAME` | Repository record. Use `-Ss TERM` to search |
| `--repo core=core.db -Sp NAME` | Proposed package files. Add `--root DIR` for installed state |
| `--repo core=core.db --root DIR -Sup` | Proposed upgrade files |

A missing query root gives `rattle-pacman: local queries require --root DIR`.
Success returns 0. Most lookup and check failures return 1. Like pacman, `-Qo` counts failed paths
and `-Si` counts lookup errors. Shell exit codes wrap at 256. Use small batches and check stderr.
Invalid command syntax can return 2.

## Build a disposable image

[The offline procedure](docs/usage.md#empty-install) requires a trusted snapshot, a private empty root,
local archives and a trusted public keyring. It verifies SHA-256 and calls `gpgv`.
Exit 2 after placement means actions were skipped. Keep the image offline.
An interrupted write can leave a partial tree and temporary copies.

## Security

A query reads metadata without authenticating it. Use an unprivileged account and
resource limits for unfamiliar archives. Output can contain terminal control characters.
The writer trusts every key in the supplied keyring. It checks the packages but relies
on the caller for repository authenticity and freshness.

## Guarantees

In a build with proofs, the Rattle reader follows the specified line grammars, field selection,
mtree inheritance and pairwise version rules. See the [contracts and assumptions](docs/guarantees.md).
For example, the [version specification](reading/version/specs/Lib.antt) decides ties.
A caller can still print the opposite sign.

## Limits

Builds without proof checking provide no such assurance. File I/O, Python, codecs, the compiler,
signature verification and command output remain trusted. Large inputs can exhaust memory.
Use Arch's pacman for live transactions and pacstrap for system images that need installation actions.
The [ALPM project](https://alpm.archlinux.page/) offers Rust libraries for Arch formats.

## Documentation

- [Usage](docs/usage.md) covers commands, input limits, recovery and a runnable Rattle example.
- [Guarantees](docs/guarantees.md) separates proved properties from tests.
- [Comparison](docs/testing.md) explains how to repeat the measurements.
- [Planning](solving/README.md) describes providers, cycles and refusals.
- [rarch](docs/rarch.md) identifies shared code and possible reuse.

## License

[MIT](LICENSE)
