# What the proofs cover

In a build with proofs, Rattle checks total functions against AnTT definitions.
These claims concern the bytes, rows or records supplied to each named function.
They assume the compiler, logic, libraries and machine model, and sufficient memory.
The definitions are part of the review surface. A mistaken grammar can be implemented faithfully.

| Code and specification | Checked result |
| --- | --- |
| [Version](../reading/version/src/lib.rt) and [rules](../reading/version/specs/Lib.antt) | Comparison uses the numeric epoch prefix, runs of digits and letters with delimiter lengths, and the final release when both versions have one. |
| [Relations](../reading/version/src/lib.rt) and [rules](../reading/version/specs/Lib.antt) | The parser separates names and bounds, and matching requires the same name and the specified comparison sign for a versioned requirement. |
| [Documents](../reading/metadata/src/lib.rt) and [grammar](../reading/metadata/specs/Lib.antt) | The byte fold accepts exactly the specified headers or assignments, keeps values in order and processes the last line even without a final newline. |
| [Paths and escapes](../reading/metadata/specs/Lib.antt) | The path state machine rejects empty, dot and parent components and control bytes, and the escape decoder requires three octal digits encoding one byte. |
| [Fields](../reading/fields/src/lib.rt) and [mapping](../reading/fields/specs/Lib.antt) | Selection keeps repeated values in order, projects the first scalar and takes installed backups from the separate files document. |
| [Identity](../reading/fields/specs/Lib.antt) | The reader checks the package name alphabet and the printable version grammar with optional decimal epoch and required package release. |
| [Mtree](../reading/mtree/src/lib.rt) and [rules](../reading/mtree/specs/Lib.antt) | For a supplied attribute, the first equals sign separates key and value, and changes replace or remove the corresponding defaults. |
| [Plan checker](../solving/verify/specs/Lib.antt) | Accepted IDs meet the stated root, uniqueness, dependency, conflict, replacement and order conditions, including evidence for cycles. |
| [Placement](../placing/RECOVERY.md) | In the two-name model with one surviving name per slot and atomic rename, [replay_all](../placing/restart/proofs/Lib.antt) establishes that replay finishes the move and a second replay selects Done. |

The [ordering lemma](../placing/restart/proofs/Lib.antt) assumes preparation before
publication, publication before changes, completion before removal and removal
before retirement. In that model a changed, incomplete image selects replay.

## From data to answers

The byte-level specifications follow the applicable parts of the ALPM
[file formats](https://alpm.archlinux.page/specifications/file-formats.html),
[package names](https://alpm.archlinux.page/specifications/alpm-package-name.7.html),
[epochs](https://alpm.archlinux.page/specifications/alpm-epoch.7.html),
[version rules](https://alpm.archlinux.page/specifications/alpm-pkgver.7.html)
and [package release grammar](https://alpm.archlinux.page/specifications/alpm-pkgrel.7.html).
The comparison targets observed pacman behavior on ASCII inputs. The formal claims
do not imply that every ALPM implementation interprets a version the same way.

The [adapter](../cli/src/main.rt) uses the document parser, column selector for
file and backup lists, mtree functions, relative path check, escape decoder and
version functions. Python also preserves raw field dictionaries for display and
passes those to the planner. It checks the name and full version in each dictionary
against the typed [record](../reading/record/src/lib.rt) projection. A field mapping
error elsewhere in the Python dictionary can still change a plan.

## What can still go wrong

- The adapter could invert a sign, misframe a response or select the wrong section.
  The [comparison](testing.md) exercises it with real packages.
- A valid relative name says nothing about symlinks or mount points on disk.
  The filesystem walks, tar decoder, decompression and metadata assembly are outside the proofs.
- The planner could choose an unsatisfactory candidate and then refuse a solvable
  request. The final check concerns the records and IDs it receives.
- The trustworthiness of a keyring, the choice of snapshot, signature checking,
  unchanged inputs, directory ownership, permissions, sync and rename semantics
  are assumptions or runtime checks. A modeled rename rule cannot prove durability
  on a particular device.
- No proof covers the complete CLI, a boot, a live transaction or recovery after
  lost writes, arbitrary disk damage or outside edits.
