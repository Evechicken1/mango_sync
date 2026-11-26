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

6. **`.phy` folders are never transferred** (`jobs.SKIP_DIRS`): phy's cache, rebuilt
   by phy, often thousands of tiny files per session. Upload reports each one as
   *skipped*; Clean up judges a session without it and leaves it on disk.

## Scratch drive and ManGO

Upload (source `scratch`) and Clean up (where `scratch`) share one mapping,
`jobs.cleanup_places`: `<scratch>/raw_data/<x>` <-> `<server root>/raw/<x>` and
`<scratch>/preprocessed_data/<x>` <-> `<server root>/preprocessed/<x>`. Change it in one
place only, or Clean up would look for uploads where Upload did not put them.

## Jobs on hlsort

`remote_client.py` (this PC) and `remote.py` (hlsort) let a job run on the sorting
machine. The window starts `remote_client` like the worker (job JSON on stdin, events on
stdout). It copies the package (without `gui/`) to `~/mango_sync_app/src` when its hash
differs, translates scratch paths (`Y:\...` <-> `/mnt/haesler_scratch/...`) and runs
`remote start` over SSH. That starts a detached runner (new session, survives SSH and
the window) which writes worker events to `~/.local/state/mango-sync/remote/<id>/
events.jsonl`; `remote follow <id> <n>` streams them from line n. On a dropped line the
client reconnects with the count it has; Stop runs `remote stop <id>`. One job at a time
on hlsort (the worker's lock there). Only paths on the scratch drive can go there.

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

## Files

| What | Where |
|---|---|
| Settings | `%APPDATA%\ManGO Sync\settings.json` |
| Journal, history, hash cache | `%LOCALAPPDATA%\ManGO Sync\` |
| ManGO login | `~/.irods/` (shared with the command-line tools) |

## Tests

`pytest` needs no login. With `MANGO_TEST_IRODS=1` it also runs the drop tests
against a throwaway iRODS server (see `tests/README.md`).
