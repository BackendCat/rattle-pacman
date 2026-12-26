# Restarting an offline installation

Use a private, unmounted image directory on one Linux filesystem. Nobody may
run it, mount over it, write to it or edit the transaction files during a
transaction or between retries. The caller supplies the trusted root and
authenticates the archives. A lock on the root serializes other instances of
this writer. It cannot exclude pacman or a directory moved by another process.
Reserve .rattle-place.stage and .rattle-place.log at the top of the image.
Do not run recovery on a tree with untrusted transaction records.

## Order of writes

1. Under the lock, inspect any previous transaction first. Before starting a
   new one, check the archives, all owners, ancestors, side names, hard link
   targets and database paths. Compute final destinations once. No creates
   or writes in the image during this check.
2. Make the private stage and sync its parent. Give each output a unique
   slot. Prepare regular files with their final metadata, sync them and
   make links in the stage. Save copies for rotations before replacing any
   originals. Write the complete manifest with its checksum and request
   identity to the stage, sync that file and sync the stage.
3. Rename the manifest to the log at the root. Sync both directories
   before touching the payload. This commits the decision to go forward.
4. Make directories, rename slots to their destinations, unlink retired
   files and try to remove empty obsolete directories. Apply the database
   after the payload. Sync changed files and directories, including both
   parents of renames. Finish new directory metadata bottom up after both
   phases, so a read-only parent cannot block its own database updates.
   No slot is reused. Destinations are disjoint.
5. Remove the empty stage only after those syncs, then sync the root.
   Unlink the log last and sync the root again.

## What to do on the next start

| Log | Stage | Decision |
| --- | --- | --- |
| absent | absent | Idle. Nothing to replay. |
| absent | present | Discard private preparation. The installed tree is unchanged. |
| valid | present | Replay the manifest. Never plan again from a partial root. |
| valid | absent | All work is durable. Retire the log and return its recorded status. |
| invalid | either | Stop and preserve evidence. |

The only transition to a changed payload requires a durable log. Its
removal requires the complete durable tree. Between them every slot exists
in exactly one place after atomic rename. A slot still in the stage has
work left. A missing slot must have its recorded inode at the destination.
A mismatch stops recovery. Other operations set a final value or ensure
absence, so repeating them cannot rotate or append anything. A repeated
crash during recovery preserves the same alternatives. A full disk can
require more space before progress resumes. Before publication retry with
the original request. After publication a caller that
has kept exclusive control of the log can use the library function
`recover(root)` without archives. The command-line retry always needs
the original signed archives.

This argument assumes atomic rename on the same mount, stable inode numbers,
a filesystem honoring file and directory fsync and crash-atomic namespace
operations, including persistence of staged symlink metadata on directory
sync, and no media corruption. A process kill tests visibility. It
does not test the storage controller. This is roll-forward recovery. A
reader during replay can see a mixture of versions.

## Calling the writer

Build `//placing:decide`. Put the executable at `placing/decide` or set
`RP_DECIDE` to its absolute path. The Python adapter needs Linux x86-64
with openat2, Python 3.11 or newer and /usr/bin/zstd for zstd input.
Use a normal umask such as 022 or 077. Keep the same filesystem, user and
permission context throughout recovery, including the same fakeroot session
if testing with fakeroot.

The caller verifies signatures before passing the ordered list of
`(archive_path, sha256_hex)` pairs. The writer checks the digest again
and unpacks those exact bytes. The local database records external
validation like pacman -U with its own checks disabled. The value of
%VALIDATION% is none. It does not attest to the caller's signature check.

For an empty installation and its retries, use the same authenticated
archives and dependency names each time.

```python
from placing import apply, recover_empty

archives = list(archives)
dependencies = set(dependencies)
result = recover_empty(root, archives, dependencies=dependencies, check_complete=True)
if result is None:
    result = apply(root, archives, dependencies=dependencies, require_empty=True)
for message in result.messages:
    print(message)
raise SystemExit(result.status)
```

The absolute root must already exist. The empty check runs under lock,
before any cleanup. With no published log, recovery only discards the
reserved stage if it is the only item in the root and contains only
recognized private scratch names. It returns None for a fresh attempt.
With a log, recover_empty rejects deletions and rebuilds the desired image
from the original packages. It checks the recorded paths, every file or
staged slot, hard link groups, file contents and metadata. Messages come
from the fresh inputs. It refuses unexpected paths. A stop after the last
unlink may lose the return status. With check_complete, recovery verifies
the entire finished image again in that case and returns the status without
installing anything. This takes read access to every file. An unprivileged
caller using require_empty gets a refusal before staging any file whose
mode lacks owner read permission. This includes mode 04110 in the base
package set. Use a suitable namespace or fakeroot from the start.

For an exclusive trusted offline image, apply also accepts remove (installed
names), no_upgrade and no_extract (literal relative paths). A same-name
archive upgrades the installed package. On a retry, apply checks the pending
request before replay. Use recover(root) to finish a committed transaction
without starting a new one. None means no commitment remains. Inspect the
local database before resubmitting an already completed removal. Never use
plain recover or unrestricted apply on an image supplied by someone else.
The log checksum detects damage. It cannot authenticate a log.

Status 2 means some work remains. The messages name skipped scriptlets,
candidate hooks, ownership, capability or attribute omissions and directory
mode disagreements. Hooks are listed conservatively without evaluating
triggers. No scriptlet, hook or ldconfig runs. Status 0 means the placement
had no such omissions. Neither status promises a bootable image. On a
refusal or I/O error the caller must report failure and preserve any
published transaction for recovery.

## Boundaries

The package version body uses printable ASCII except spaces and
`:`, `/`, `-`, `<`, `>` and `=`. A numeric epoch is optional. The numeric
release can have one decimal part.

Every archive name and implicit parent is checked before staging. Resolution
uses openat2 beneath the root with no symlinks, magic links or mount
crossings. Leaf links can be inspected and replaced without following them.
Absolute member names, parent components, devices and a child beneath any
link are refused. Absolute symlink targets in Arch packages are preserved
as text only when they name a path in the image. Never follow image links
from the host. Hard link chains must end at an ordinary file in the same
archive. A forward reference is resolved even where pacman would omit
that name with a warning. A cycle or hard link to a symlink is refused.
Unaccounted links to files being replaced stop the transaction.

New directories must grant their owner read and search permission. Replay
has to open them, check their contents and sync them. A mode such as 0111
or 0400 is refused even where pacman accepts it. Use a private root with
no default POSIX ACL. The writer rejects default ACLs on existing parent
directories before staging and checks for unexpected inherited file
attributes before publishing the log.

Existing directory permissions win. Otherwise the first package naming a
directory sets its permissions. New directories receive the archive mtime
after their children. Pacman can instead leave the time of child creation.
Backup decisions use the MIT rarch files library at b6cd26c. The Python
adapter maps digest comparisons to equality classes, saves old edits and
rotates existing .pacsave files. Saved copies preserve user attributes.
An unsupported system attribute on a saved copy stops planning.

The memory budget for member bytes is 1536 MiB per request. The compressed
input limit is 512 MiB per package. The file count limit is 500,000 per
package. Individual local records, existing backup files read into memory
and the transaction log are limited to 64 MiB each. There is no streaming
fallback for a larger plan. Staging needs room for all new files and saved
copies while the old versions still exist.

## Evidence

The total Rattle functions in restart implement the log and slot tables.
In [the AnTT model](restart/proofs/Lib.antt), `ordered_cut` assumes that
publication follows preparation, changes follow publication, removing a
published stage follows full sync, and retirement of the log follows
removal of the stage. Under this order, an incomplete changed tree always
selects replay. Discard implies no change to the installed tree. Retirement
requires completion. A changed tree that selects idle must be complete.

The `replay_all` theorem assumes each recorded inode survives under exactly
one of its two assigned names. In that model, replay finishes every slot
and a second replay has nothing to move. This includes arbitrary subsets
of surviving renames.
The files crate implements the rarch backup rule. The caller, archive
parser, classification, protocol, filesystem calls and persistence
assumptions are outside those proofs.

With a private TMPDIR and a built decision executable, run each script with
`python3 -I -B` from the repository root.

| Script under placing/tests | Check |
| --- | --- |
| test_isolation.py | Malformed archives, owners and paths, with snapshots and inotify on synthetic sentinels. |
| test_recovery.py | Request matching, independent revalidation, damaged journals and subsets of surviving renames. |
| outcomes.py | Disk contents for the 8,076 cases from rarch. |
| cuts.py | SIGKILL after each successful raw mutating call or sync, ENOSPC before each attempt, short writes, interrupted replay and cleanup. |
| barriers.py | Sync order on install, upgrade and removal, plus all 32 surviving subsets of four backup renames and a deletion. |
| trees.py REF1 REF2 CANDIDATE | Compare three trusted absolute test roots in a single permission context. |

For a real comparison, make two independent pacman installations of the
same verified archives into fresh private roots in a disposable builder
environment. Disable scripts and mask hooks. Use the same explicit or
dependency reasons and validation policy. Keep logs and caches outside the
images. Compare pacman --root DIR -Qkk, -Dk and -Q on each, including exit
codes and both streams. The tree check compares payloads, the database,
ownership, modes, links, xattrs and nanosecond times. It normalizes numeric
installation dates and only ignores directory or generated record times
that varied between the two references. Run the entire comparison within
one fakeroot session if the ownership and capabilities are simulated.
