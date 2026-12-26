# Comparing with pacman

Use an unprivileged account on a disposable x86-64 Linux builder.
[Build](../README.md#install) first. The local test suite uses temporary synthetic data.
No ordinary query invokes pacman. These comparison tools execute the loader, pacman
and libalpm from a **trusted unpacked Arch bootstrap**. Supply a clean bootstrap
at the absolute path in `ARCH`. Never point a test at the live root.
Use Python 3.12+, GNU tar, a C compiler, curl, gzip, xz and zstd.

## Queries and archives

Start in the checkout with a new private scratch directory. The preparation script
downloads public repository data. The archive comparison uses about 2 GB of downloads
and checks archive hashes against those databases. Use `--packages sample` for a short run.
The mirror changes over time. If the database pair or archives disagree, keep the
failure and repeat with a consistent snapshot.

```sh
export LC_ALL=C TZ=UTC
./tools/test.sh
python3 -IB tests/compare_queries.py "$ARCH"
scratch=$(mktemp -d)
python3 -IB tests/prepare_arch.py "$scratch"
python3 -IB tests/compare_arch.py "$scratch" "$ARCH" --packages all
```

Add `--edge-versions` to the last command to compare another 1,048,576 generated
pairs. These include changes of character class, leading zeroes and repeated delimiters.

The reference runs against isolated databases with temporary configuration.
It uses print mode for archive fields and makes no transaction.
The [ABI probe](../tests/arch_oracle.c) calls the installed binary library for
unrounded sizes, version comparisons and provider availability. Its declarations
are for this test and require a compatible library.
GNU tar and independent text decoders supply fields absent from pacman display.
The [driver](../tests/compare_arch.py) compares each of those values, including
repeated fields in order, list entries and effective mtree attributes.
No signature sidecars are beside these archive samples.

## Reference measurements

On 2026-12-26, x86-64, pacman 7.1.0, libalpm 16.0.1, C locale and UTC.
The installed query fixture was the public 2026-12-01 Arch bootstrap.
The five query modes agreed on bytes and exit statuses. The ownership test covered
32,121 different paths. File listing and ownership each printed 35,727 lines.
The independent database check matched 2,202 description fields with 2,898 values,
113 backup rows, nine script markers and 36,012 mtree entries.

The sync fixture used all 300 core packages and 350 extra packages no larger than
1 MiB compressed, sorted by the SHA-256 of the name before selection. Snapshot digests follow.

```text
core.db     0afbb43cfc04b4d676e626015756d2f7af6dc87c418e4f00c5d622859e9396c2
core.files  e97d3803e78793a62052e1911a2d23281b0635062744d83579a510d532317d80
extra.db    4aed213cfbd31c2eb27d94eb5708a1c2fab2b31faaa3d61b19daa67804f06beb
extra.files 384e8a5e03b2fd6f1f7f79071d5cab87b37dde13af75693906c9aeb8acadfa8a
```

- 10,804 desc fields, 17,255 values and 300,544 repository file entries agreed.
  The info and search displays matched on 12,490 and 1,300 lines respectively.
- 422,500 ordered version pairs agreed, with 502 distinct versions.
  For 7,665 relation occurrences the comparison tested 3,938 distinct
  expression and repository combinations. The port made 2,171,807 provider
  comparisons to answer those questions. The reference judges availability.
- 650 current archives plus one historical xz archive gave 300,641 file entries,
  15,500 PKGINFO values, 134,683 BUILDINFO values and 301,965 mtree entries.
  The three archive query displays matched. Three systemd paths have different
  backslash spelling across pacman's own repository and archive views.
  Each view is checked against its own reference.
- The [planner comparison](../solving/tests/comparison.md) records its separate
  sample and three additional refusals for conflicting plans.

## Signed placement

Provide a pinned public keyring and a complete package folder with matching
signatures. Use one fakeroot session, a private temporary directory and a fresh
destination. The test retains the resulting image for inspection. It is disposable.
The directory named by `ROOT` must not exist when the test begins.

```sh
fakeroot -- python3 -IB tests/compare_install.py --bootstrap "$ARCH" \
  --root "$ROOT" --repo "core=$scratch/download/core.db" \
  --repo "extra=$scratch/download/extra.db" --packages "$PACKAGES" \
  --keyring "$KEYRING" --interrupt base
```

Leave out `--interrupt` to test a single pass. With it the test stops after journal
publication, resumes the same plan, then requests the status again after journal removal.
It compares the selected versions with both inventories and checks pacman's
`-Qkk` and `-Dk`. On the same snapshot, base and 50 additional targets
placed 177 signed archives. The result returned 2 for skipped actions.
The reference checks passed. No boot was attempted.

For a base image containing bash and its standard path aliases, use
`python3 -IB tests/compare_queries.py "$ROOT" --bootstrap "$ARCH"` to check it
against the separately supplied reference. On that generated 177-package image
the five query modes also agreed byte for byte. The listing covered 37,398
entries. Ownership covered 33,332 distinct paths.
