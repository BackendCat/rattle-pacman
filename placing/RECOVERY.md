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
   files and try to remove empty obsolete directories. Finish directory
   metadata bottom up. Apply the database after the payload. Sync changed
   files and directories, including both parents of renames. No slot is
   reused. All destinations are distinct within their operation class.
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
the original request. After publication recovery needs no archives.

This argument assumes atomic rename on the same mount, stable inode numbers,
a filesystem honoring file and directory fsync and crash-atomic namespace
operations, and no media corruption. A process kill tests visibility. It
does not test the storage controller. This is roll-forward recovery. A
reader during replay can see a mixture of versions.
