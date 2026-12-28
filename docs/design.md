# ManGO Sync: design

A Windows app for lab members to move data between a PC, ManGO (iRODS) and the
scratch drive. Upload, Download, Scratch copy and Clean up run separately; they
share only settings, the ManGO login and the local hash cache.

## Rules the code must keep

1. **Nothing on ManGO is replaced without a person choosing it.** A local file
   that differs from the server's is a *conflict*: listed, never overwritten.
   An approved replacement moves the old copy to the iRODS trash.
2. **The real name never holds half a file.** Data goes to
   `<name>.<id>.mango-part` and is renamed after verification.
3. **Verified means:** the server recomputed the checksum from the bytes it stores
   now, it equals the local SHA-256 (or MD5), the size is equal and the replica is
   marked good. A registered checksum is enough to *skip* an upload, never enough
   to *delete* a local file. (Measured on iRODS 4.3.4: a file truncated on the
   server's disk keeps its registered checksum.)
4. **Deleting re-verifies every file at that moment.** Local disks use the Recycle
   Bin; other drives are permanent and require typing DELETE.
5. **Files changed in the last 2 minutes are left alone:** they may still be
   recording.

6. **Nothing is removed from ManGO without a person choosing it.** Upload lists files that
   are on ManGO but not on disk (*extra*), only inside session folders that exist on disk
   with files in them: a session that Clean up removed says nothing about ManGO. Approved
   ones are deleted for good (no trash), and then only their session folders are compared
   and uploaded again. Just before deleting, the file must still be absent on disk, and if
   another copy was shown, ManGO re-reads that copy and it must be identical. A file
   without another copy requires typing DELETE.
7. **`.phy` folders are never transferred** (`jobs.SKIP_DIRS`): phy's cache, rebuilt
   by phy, often thousands of tiny files per session. Upload reports each one as
   *skipped*; Clean up judges a session without it and leaves it on disk.

## Scratch drive and ManGO

Upload (source `scratch`) and Clean up (where `scratch`) share one mapping,
`jobs.cleanup_places`: `<scratch>/raw_data/<x>` <-> `<server root>/raw/<x>` and
`<scratch>/preprocessed_data/<x>` <-> `<server root>/preprocessed/<x>`. Change it in one
place only, or Clean up would look for uploads where Upload did not put them.

## Network drops

`core/transfer.py` writes 4 MB blocks on one stream and records how far the server
has confirmed. On a drop it reconnects (default patience: 30 minutes), reopens the
part, steps back 64 MB and continues. If the server still holds the dead connection
open (`HIERARCHY_ERROR`), it waits up to 2 minutes, then starts a new part.
The multi-stream `put`/`get` of python-irodsclient 3.3.0 is not used: it can hang
when one stream drops and reports drops as `RuntimeError`.

## Processes

The GUI starts `python -m mango_sync.worker` with a job as JSON on stdin and reads
one JSON event per line. Stop = end that process; the journal on disk lets the next
run continue. Only one job runs at a time per Windows user.

## Updating

`core/update.py`: a git clone does `git pull --ff-only`; an unpacked ZIP downloads the ZIP of
the newest commit, checks it completely, then replaces the files, and puts the old ones back
if that fails. `_commit.txt` says which commit a ZIP is: GitHub fills it in (`export-subst`),
later the updater does. Everything pushed to `main` therefore reaches the lab: test first.

## Files

| What | Where |
|---|---|
| Settings | `%APPDATA%\ManGO Sync\settings.json` |
| Journal, history, hash cache | `%LOCALAPPDATA%\ManGO Sync\` |
| ManGO login | `~/.irods/` (shared with the command-line tools) |

## Tests

`pytest` needs no login. With `MANGO_TEST_IRODS=1` it also runs the drop tests
against a throwaway iRODS server (see `tests/README.md`).
