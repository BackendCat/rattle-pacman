# Using rattle-pacman

[Read](#read-an-archive-or-a-database) | [Compare](#compare-versions-and-requirements) | [Plan](#plan-without-installing) | [Place](#empty-install) | [Library](#library-entry-points)

Use the [build instructions](../README.md#install) first. Run from the checkout.
Use a stable snapshot and an unprivileged account. No command downloads packages.
The CLI uses C-style labels and UTC. Set `LC_ALL=C TZ=UTC` for comparisons.
Use explicit paths. Keep inputs separate from the image and the temporary directory.

## Read an archive or a database

`./rattle-pacman -Qp FILE` prints name and version. Add `i` for metadata or `l` for
the payload paths. The default path prefix is `/`. Use `--root DIR` to change it.
These queries skip signature verification. A sidecar signature is reported as unchecked.
A metadata digest in the mtree guards against inconsistency within the same archive.
It cannot establish who supplied the archive.

Local queries require `--root DIR`. The default database lives under
`DIR/var/lib/pacman`. An explicit `--dbpath DB` points to the directory containing
`local/` and may be outside the image. The reader requires database version 9.
Use `-Q`, `-Qi`, `-Ql` or `-Qk` with zero or more package names. No names means
the complete database. Use `-Qo` with paths under DIR, including the root prefix.
Relative paths start at the working directory. There is no executable search in PATH.
Parent directory aliases for ownership must be relative and stay inside DIR.
The presence check rejects symlink parents and accepts dangling leaf symlinks.
It checks directory versus non-directory. It skips contents, permissions, times and digests.
Use pacman's `-Qkk` for detailed verification. Use `-q` for quiet output.

## Compare versions and requirements

`vercmp A B` returns a signed comparison on standard output.
For example, `1` ties with both `1-1` and `1-2`, but the first release is older than the second.
Do not use the comparison as an ordering for a sorted collection.

`satisfies 'lib>=2' lib 2-1` returns status 0, with no output. Omit the last argument
to test a provision with no version. A failed match returns 1. Invalid input gives
a diagnostic and a nonzero status. Quote operators to avoid shell redirection.

## Plan without installing

Pass `--repo NAME=PATH` for each local database in priority order.
For example, `./rattle-pacman --repo core=core.db -Sp base` starts from an empty state.
Without a package directory, it displays filenames. Add `--packages DIR` for local
file URLs. A local `file:///absolute/path` also works for the package directory.
This output says nothing about the presence or authenticity of the archives.

- `-Si` prints repository information. `-Ss` searches metadata. `-Ssq` prints names.
  When a name is missing, `-Si` still prints the found records. Each missing package and
  each unknown repository contributes one error. Keep batches small to avoid status wraparound.
  See [search syntax](../solving/README.md) for literal names and ASCII regular expressions.
- `-Sp` plans explicit targets, groups and dependencies. Give `--root DIR` for installed state.
  Add `--needed` to skip ties. `-Sup` requires an installed root and includes upgrades.
  Use `--ignore` or `--ignoregroup` for comma-separated patterns.
- Print mode lists incoming packages. See [Plan.remove](../solving/README.md) for
  retirements. Unattended provider selection can refuse a request with a different
  viable choice. Name the desired provider explicitly.
- `--print-format '%r/%n %v'` selects repository, name and version. Also available are
  `%a` architecture, `%b` build date, `%d` description, `%e` base, `%f` filename,
  `%g` signature data, `%h` SHA-256, `%l` location, `%m` MD5, `%p` packager,
  `%s` compressed size and `%u` URL. The list codes `%C %D %G %H %L %M %O %P %R`
  select check dependencies, dependencies, groups, conflicts, licenses, build dependencies,
  optional dependencies, provisions and replacements. Unknown codes and `%%` pass through.
  Size is independent of cache contents. Pacman can report zero when a cached package
  needs no download. Text from records is inserted once. Do not feed the result to a shell.

## Empty install

Use a **private, disposable directory** on one filesystem. It must already exist and
be empty and have no default POSIX ACL. Keep exclusive control through completion and recovery.
No outside writers, mounts under the root or concurrent package managers.
Use an unprivileged account.
For ownership and capabilities use one persistent fakeroot session during a test.
Fakeroot simulates metadata. It cannot transfer the simulated ownership to a bootable system.

Supply a trusted, pinned repository snapshot, its complete set of needed archives
and a public keyring in a format accepted by `gpgv`. All keys in that file are trusted.
The tool cannot decide whether a key is authorized for Arch, up to date or revoked.
Repository databases themselves receive no signature or freshness check. The caller
is responsible for obtaining and pinning them. Plan selection can be influenced
by missing or stale records even with authentic archives.

With those inputs in the working directory, start a single shell with `fakeroot -- /bin/bash`.
Stay in that shell for the command, any retry and the final check. Choose a new
directory for each build.
The following writes to `image/` and `work/`. Keep space for the compressed archives,
staged payload and generated database. Hooks, scriptlets and ldconfig do not run.

```sh
mkdir -m 700 image work
TMPDIR="$PWD/work" ./rattle-pacman install-empty image \
  --repo core=core.db --packages packages --keyring trusted.gpg base
```

For each archive, the writer checks compressed size and SHA-256 on a private copy.
It uses a detached `.sig` next to the archive, falling back to the database's base64
PGPSIG when absent. It calls `/usr/bin/gpgv` in a new home with the given keyring.
It checks name, version, architecture, dependencies, provisions, conflicts, replacements
and groups against the signed archive. It accepts x86_64 and architecture-independent
packages. Placement starts after verification of the whole plan.
The installed database uses the local archive convention `%VALIDATION% none`.
The earlier external checks are absent from that field. Retain verification evidence separately.

- Status 0 means placement completed without reported omissions. This gives no boot guarantee.
- Status 2 with a placement summary means files were placed and actions skipped. Inspect stderr.
  Argument errors can also return 2 before placement.
- Status 1 means failure. A failure during placement can leave partial files.

### Resume

After a stop, repeat the same command with `--resume` after `install-empty`.
Keep the original inputs, order, filesystem, access rights and fakeroot state.
It rechecks the inputs, then checks the image under lock. Unpublished preparation
can be discarded. A published transaction resumes. If the final reply was lost,
the writer rechecks the completed tree before returning the status. The summary
distinguishes these outcomes. See [write ordering](../placing/RECOVERY.md).

Preserve the root if checks fail. Recovery requires read access to installed files,
including staged copies. The writer refuses execute-only
files up front when an ordinary account would be unable to reread them.
Hard links must resolve within their archive to a regular file. Forward references
work here even when pacman skips them. Directories require owner read and search access.
If access cannot be retained, use a new empty destination and rebuild. Never edit
a journal to force acceptance or run recovery on someone else's tree.
A forced stop can leave copies in `work/rattle-pacman-*`. Inspect that private
directory after the process exits and discard its leftovers separately.

## Library entry points

Use Rattle targets `//reading/version`, `//reading/metadata`, `//reading/fields`,
`//reading/record` and `//reading/mtree`. The library takes byte slices.
`fields::parse(bytes, false)` selects a package record from decompressed PKGINFO.
Pass true for a sync desc. `fields::installed(desc, files)` joins local metadata.
These projections use the first scalar value, or empty bytes when absent.
Use `fields::package_name` and `fields::package_version` for the two identity fields.
Check uniqueness and required fields separately before use. The complete version format
is `[epoch:]pkgver-pkgrel`. The upstream part uses printable non-space ASCII except
`:`, `/`, `-`, `<`, `>` and `=`. A relation can have a shorter comparison value.
`metadata::document` retains repeated assignments and unknown keys.
See [proof scope](guarantees.md) for the byte grammars and source files.

The [Rattle example](../examples/src/main.rt) tests the actual package name against
`reader>=2`. It checks for exactly one name and version. It ignores aliases and other
package requirements. The example reads the whole input, so give it a small,
already decompressed document. After the default build, try two releases.

```sh
printf 'pkgname = reader\npkgver = 1.9-1\n' | ./bazel-bin/examples/inspect
printf 'pkgname = reader\npkgver = 1:1.9-1\n' | ./bazel-bin/examples/inspect
```

```text
reader 1.9-1 satisfies reader>=2: false
reader 1:1.9-1 satisfies reader>=2: true
```

The epoch in the second record changes the answer. A false comparison prints
`false` and exits successfully. A malformed document exits 1.

The Python adapters expect a built checkout on the import path.

- `rp.reader.package(path)` returns a Package. `repository(path)` and `local(db)`
  return dictionaries keyed by name. Use pathlib paths. Keep fields unchanged.
  A repository .db has no file list. Use .files for payload names.
- `Package.fields` maps original keys to ordered string lists. Archive keys are
  lower case. Database keys omit percent markers. `files` is a tuple, directories
  end with a slash. `backup` maps names to recorded hashes or None. `script` marks
  a scriptlet. `buildinfo` and `defaults` describe archive build fields and mtree.
  `installed_defaults(db, package)` loads the installed mtree separately.
- `rp.engine.compare_many([(a, b)])`, `relations([expr])` and
  `satisfies_many([(expr, name, version_or_none)])` return lists in input order.
  Use printable ASCII words without spaces. Strip optional dependency descriptions.
- Expect ValueError for malformed data or a refused decision, OSError for I/O failures.
  Callers should check a command's status before consuming output. An earlier target
  can have produced output when a later one fails.

## Input bounds

UTF-8 text, no NUL, LF line endings, single-line fields, relative payload paths.
The assignment separator is a space, an equals sign and a space. The reader accepts
missing optional metadata and retains unfamiliar fields. It does not perform full
schema validation. The local database and selected tar metadata have a 256 MiB
budget and a 64 MiB limit per document. Expanded tar streams are limited to
4 GiB and fewer than 500,000 headers. The reader rejects sparse files and special
devices. The expanded mtree limit is 64 MiB with 64 KiB per line, 256 attributes
per line, 64 active defaults and 128 MiB after inheritance. Archive staging accepts
up to 512 MiB compressed per file and signatures up to 1 MiB. Placement has additional
limits. These bounds do not guarantee a memory cap. Process untrusted inputs in
a resource-limited environment. Metadata and diagnostics may contain terminal control bytes.
