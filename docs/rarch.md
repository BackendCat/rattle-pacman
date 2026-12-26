# Sharing readers with rarch

The Python record types, local database reader, mtree decoding and archive metadata
handling adapt [rarchlib](https://github.com/BackendCat/rarch/tree/bc19f5b961efd50e8c84cce4c3d9eb05739de45e/rarchlib),
especially `records.py` and `heads.py`. Both use the [MIT license](../LICENSE).
The libraries have separate entry points. Installing this project changes nothing in rarch.

| rarch task | Candidate for reuse | Keep in rarch |
| --- | --- | --- |
| Read the installed state | `rp.reader.local(db)`, `installed_defaults(db, package)` | Progress, selective retention and packed file lists |
| Inspect cached packages | `package(path)`, `mtree(raw)` and `Package.backup` | Partial archive downloads, mirror choice and cache policy |
| Read sync records | `repository(path)` and `fields::sync` | Target selection and preview warnings |
| Check paths and owners | `metadata::relative` and `fields::values` | Live symlink walks, multiple directory owners and collision decisions |
| Resolve requirements | `version::relation`, `version::compare`, `version::satisfies` | Decisions about the user's upgrade |
| Review configuration files | Installed backup digests, shipped defaults and lookup by path | Edit classification and handling of .pacnew and .pacsave |

Before switching, compare both readers on identical cached archives and local records.
Convert directory markers, missing backup hashes and ordering explicitly.
The public snapshot includes declared backups without payload files.
It also includes three path spellings that differ between the repository file list
and the archive. Use the archive to describe the payload.
An early-terminating archive preview needs its own contract. The full reader requires
a complete, clean end of stream.
