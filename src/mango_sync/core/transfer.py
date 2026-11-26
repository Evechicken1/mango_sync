"""Transfers of single files that continue after a network drop.

Uploads go to <name>.<id>.mango-part and are renamed once the server has
recomputed the checksum and it matches. Nothing at the real name is touched.
"""

import json
import os
import shutil
import time
import uuid

from .config import state_dir, write_json
from .connection import is_network_error
from .verify import checksum_equal, hash_file, no_stage, same_content

BLOCK = 4 * 1024 * 1024
REWIND = 64 * 1024 * 1024        # re-sent after a drop
SAVE_EVERY = 64 * 1024 * 1024    # how often progress is written to the journal
LOCK_WAIT = 120                  # seconds to wait for a part the server still holds
LOCK_STEP = 10
PART = ".mango-part"


class Conflict(Exception):
    """The destination already has a different file; a person has to choose."""


class VerifyFailed(Exception):
    pass


class FileChanged(Exception):
    """The local file changed during the transfer (still recording?)."""


class Journal:
    """Which transfers are unfinished, and how far each one got."""

    def __init__(self, path=None):
        self.path = path or os.path.join(state_dir(), "journal.json")
        try:
            with open(self.path, encoding="utf-8") as fh:
                self.data = json.load(fh)
        except (OSError, ValueError):
            self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, rec):
        self.data[key] = rec
        write_json(self.path, self.data)

    def done(self, key):
        if self.data.pop(key, None) is not None:
            write_json(self.path, self.data)


def is_part(name):
    return name.endswith(PART)


def _locked(exc):
    return type(exc).__name__ in ("HIERARCHY_ERROR", "LOCKED_DATA_OBJECT_ACCESS",
                                  "INTERMEDIATE_REPLICA_ACCESS")


def _stamp(path):
    st = os.stat(path)
    return st.st_size, st.st_mtime_ns


def _read(raw, n):
    """Read up to n bytes. Not raw.read(): that path (readinto) of irodsclient 3.3.0
    loops forever when the line is closed in the middle of a block."""
    return raw.conn.read_file(raw.desc, n)


def _close_quietly(handle):
    """Give up a handle on a broken connection."""
    if handle is not None:
        try:
            handle.close()
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------
# Upload
# --------------------------------------------------------------------------
class Uploader:
    def __init__(self, conn, verifier, journal, on_bytes=None, on_note=None, on_stage=None):
        self.conn, self.verifier, self.journal = conn, verifier, journal
        self.on_bytes = on_bytes or (lambda n: None)    # may be negative (re-sending)
        self.on_note = on_note or (lambda text: None)
        self.on_stage = on_stage or no_stage            # what happens to the file now

    def upload(self, local, remote, replace=False):
        """Upload one file. Raises Conflict if `remote` already exists (unless
        replace=True, which moves the old copy to the iRODS trash)."""
        if not replace and self.conn.stat(remote) is not None:
            raise Conflict("ManGO already has a file with this name")
        size, mtime = _stamp(local)
        for attempt in (1, 2):
            self.on_stage("sending")
            part = self._send(local, remote, size, mtime)
            if _stamp(local) != (size, mtime):
                self._remove_part(part)
                self.journal.done(remote)
                raise FileChanged("the file changed during the upload")
            ok, why = self._check_part(local, part)
            if ok:
                break
            self._remove_part(part)
            self.journal.done(remote)
            self.on_bytes(-size)
            if attempt == 2:
                raise VerifyFailed(f"after two uploads: {why}")
            self.on_note(f"{os.path.basename(local)}: {why}; uploading it again")
        self._publish(part, remote, replace)
        self.journal.done(remote)

    def _check_part(self, local, part):
        return self.verifier.check(local, part, fresh=True)

    def _new_part(self, remote, size, mtime):
        rec = {"part": f"{remote}.{uuid.uuid4().hex[:8]}{PART}", "size": size,
               "mtime_ns": mtime, "acked": 0, "created": False}
        self.journal.set(remote, rec)
        return rec

    def _resume_point(self, remote, size, mtime):
        """(journal record, offset) to continue from; a new part if there is none."""
        rec = self.journal.get(remote)
        if rec and rec.get("size") == size and rec.get("mtime_ns") == mtime:
            obj = self.conn.stat(rec["part"])
            if obj is not None:
                # never trust more than what the catalogue has (0 while in use)
                on_server = max((r.size for r in obj.replicas), default=0)
                offset = min(rec["acked"], on_server) - REWIND
                return rec, max(0, offset)
        elif rec:
            self._remove_part(rec["part"])      # the local file is a different one now
        return self._new_part(remote, size, mtime), 0

    def _send(self, local, remote, size, mtime):
        """Get all bytes of `local` into a part on the server; returns its path."""
        rec, offset = self._resume_point(remote, size, mtime)
        if offset:
            self.on_note(f"{os.path.basename(local)}: continuing at "
                         f"{100 * offset / size:.0f}%")
        self._counted = offset      # bytes reported to the progress bar so far
        self.on_bytes(offset)
        locked_since = None
        while True:
            handle = None
            try:
                handle = self._open_part(rec)
                locked_since = None
                self._pump(local, handle.raw, rec, remote, offset, size)
                handle.close()
                self.conn.ok()
                return rec["part"]
            except Exception as exc:
                _close_quietly(handle)
                self.journal.set(remote, rec)
                if _locked(exc):
                    # the server has not noticed yet that our old line is dead
                    locked_since = locked_since or time.monotonic()
                    if time.monotonic() - locked_since > LOCK_WAIT:
                        self.on_note("the interrupted copy stays locked on ManGO; "
                                     "starting this file again")
                        rec, offset, locked_since = (
                            self._new_part(remote, size, mtime), 0, None)
                    else:
                        time.sleep(LOCK_STEP)
                        rec, offset = self._resume_point(remote, size, mtime)
                elif is_network_error(exc):
                    self.conn.wait_out(exc)
                    rec, offset = self._resume_point(remote, size, mtime)
                else:
                    raise
            self.on_bytes(offset - self._counted)   # step the bar back to what is there
            self._counted = offset

    def _open_part(self, rec):
        session = self.conn.session
        if rec["created"]:
            return session.data_objects.open(rec["part"], "a", create=False)
        rec["created"] = True
        return session.data_objects.open(rec["part"], "w")

    def _pump(self, local, raw, rec, remote, offset, size):
        saved = offset
        raw.seek(offset)
        with open(local, "rb") as fh:
            fh.seek(offset)
            while offset < size:
                block = fh.read(min(BLOCK, size - offset))
                if not block:
                    raise FileChanged("the file became shorter during the upload")
                raw.write(block)
                offset += len(block)
                self._counted += len(block)
                self.on_bytes(len(block))
                self.conn.ok()
                rec["acked"] = offset
                if offset - saved >= SAVE_EVERY:
                    self.journal.set(remote, rec)
                    saved = offset
        self.journal.set(remote, rec)

    def _publish(self, part, remote, replace):
        """Rename the verified part to its real name."""
        def op(s):
            from irods.exception import DataObjectDoesNotExist
            try:
                s.data_objects.get(part)
            except DataObjectDoesNotExist:
                return          # an earlier try got through before the line dropped
            if replace and s.data_objects.exists(remote):
                s.data_objects.unlink(remote, force=False)      # to the iRODS trash
            s.data_objects.move(part, remote)
        try:
            self.conn.run(op)
        except Exception as exc:
            if type(exc).__name__ == "CAT_NAME_EXISTS_AS_DATAOBJ":
                self._remove_part(part)
                self.journal.done(remote)
                raise Conflict("someone else uploaded a file with this name") from exc
            raise

    def _remove_part(self, part):
        """Only ever removes parts this app made."""
        if not is_part(part):
            return
        try:
            if self.conn.stat(part) is not None:
                self.conn.run(lambda s: s.data_objects.unlink(part, force=True))
        except Exception as exc:  # noqa: BLE001 -- leftovers are harmless
            self.on_note(f"could not remove {part}: {type(exc).__name__}")


# --------------------------------------------------------------------------
# Download
# --------------------------------------------------------------------------
class Downloader:
    def __init__(self, conn, verifier, journal, on_bytes=None, on_note=None, on_stage=None):
        self.conn, self.verifier, self.journal = conn, verifier, journal
        self.on_bytes = on_bytes or (lambda n: None)
        self.on_note = on_note or (lambda text: None)
        self.on_stage = on_stage or no_stage

    def download(self, remote, local, replace=False):
        if os.path.exists(local) and not replace:
            raise Conflict("a different file with this name is already here")
        os.makedirs(os.path.dirname(local), exist_ok=True)
        part, key = local + PART, "down:" + os.path.normcase(os.path.abspath(local))
        for attempt in (1, 2):
            size, want = self._source(remote)
            mark = {"remote": remote, "size": size, "checksum": want}
            if not (os.path.exists(part) and self.journal.get(key) == mark
                    and os.path.getsize(part) <= size):
                if os.path.exists(part):
                    os.remove(part)
                self.journal.set(key, mark)
            self.on_stage("receiving")
            self._fetch(remote, part, size)
            got = hash_file(part, on_bytes=self.on_stage("checking: reading it on this PC", size))
            if checksum_equal(want, got):
                os.replace(part, local)
                self.journal.done(key)
                return
            os.remove(part)
            self.journal.done(key)
            self.on_bytes(-size)
            if attempt == 2:
                raise VerifyFailed("after two downloads the content still differs")
            self.on_note(f"{os.path.basename(local)}: content differs; downloading again")

    def _source(self, remote):
        obj = self.conn.stat(remote)
        good = [r for r in obj.replicas if str(r.status) == "1"] if obj else []
        if not good:
            raise VerifyFailed("there is no complete copy on ManGO")
        want = next((r.checksum for r in good if r.checksum), None)
        want = want or self.verifier.server_checksum(remote, fresh=False)
        return good[0].size, want

    def _fetch(self, remote, part, size):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have:
            self.on_note(f"{os.path.basename(remote)}: continuing at "
                         f"{100 * have / max(size, 1):.0f}%")
        self.on_bytes(have)
        with open(part, "ab") as out:
            while have < size:
                handle = None
                try:
                    handle = self.conn.session.data_objects.open(remote, "r")
                    handle.raw.seek(have)
                    while have < size:
                        block = _read(handle.raw, min(BLOCK, size - have))
                        if not block:
                            raise VerifyFailed("ManGO sent fewer bytes than expected")
                        out.write(block)
                        have += len(block)
                        self.on_bytes(len(block))
                        self.conn.ok()
                    _close_quietly(handle)
                except Exception as exc:
                    _close_quietly(handle)
                    out.flush()
                    if not is_network_error(exc):
                        raise
                    self.conn.wait_out(exc)


# --------------------------------------------------------------------------
# Copy to the scratch drive
# --------------------------------------------------------------------------
def copy_file(src, dst, cache=None, on_bytes=None, replace=False, on_stage=None):
    """Copy via a part file, read the copy back and compare; one retry."""
    on_bytes = on_bytes or (lambda n: None)
    on_stage = on_stage or no_stage
    if os.path.exists(dst) and not replace:
        raise Conflict("a different file with this name is already there")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    part, before = dst + PART, _stamp(src)
    for attempt in (1, 2):
        sent = 0
        on_stage("copying")
        with open(src, "rb") as fin, open(part, "wb") as fout:
            while block := fin.read(BLOCK):
                fout.write(block)
                sent += len(block)
                on_bytes(len(block))
            fout.flush()
            os.fsync(fout.fileno())
        if _stamp(src) != before:
            os.remove(part)
            raise FileChanged("the file changed during the copy")
        ok, why = same_content(src, part, cache, on_stage=on_stage)
        if ok:
            shutil.copystat(src, part)
            os.replace(part, dst)
            return
        os.remove(part)
        on_bytes(-sent)
        if attempt == 2:
            raise VerifyFailed(f"after two copies: {why}")
