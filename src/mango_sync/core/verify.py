"""Content checks: a file is verified only when its bytes are known to be equal."""

import base64
import hashlib
import json
import os
import re
import threading

HASH_CHUNK = 8 * 1024 * 1024


class HashCache:
    """{path: size, mtime_ns, sha256, md5}: an unchanged file is hashed only once."""

    def __init__(self, path):
        self.path, self.lock, self.dirty = path, threading.Lock(), 0
        try:
            with open(path, encoding="utf-8") as fh:
                self.data = json.load(fh)
        except (OSError, ValueError):
            self.data = {}

    @staticmethod
    def _key(path):
        return os.path.normcase(os.path.abspath(path))

    def get(self, path, size, mtime_ns):
        rec = self.data.get(self._key(path))
        if rec and rec["size"] == size and rec["mtime_ns"] == mtime_ns:
            return rec
        return None

    def put(self, path, rec):
        with self.lock:
            self.data[self._key(path)] = rec
            self.dirty += 1
            if self.dirty >= 20:
                self._save()

    def save(self):
        with self.lock:
            self._save()

    def _save(self):
        if not self.dirty:
            return
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(self.data, fh)
        os.replace(self.path + ".tmp", self.path)
        self.dirty = 0


def hash_file(path, cache=None, refresh=False, on_bytes=None):
    """{size, mtime_ns, sha256 (base64), md5 (hex)} of a local file."""
    st = os.stat(path)
    if cache is not None and not refresh:
        rec = cache.get(path, st.st_size, st.st_mtime_ns)
        if rec:
            return rec
    sha, md5 = hashlib.sha256(), hashlib.md5()
    with open(path, "rb") as fh:
        while chunk := fh.read(HASH_CHUNK):
            sha.update(chunk)
            md5.update(chunk)
            if on_bytes:
                on_bytes(len(chunk))
    after = os.stat(path)
    if (after.st_size, after.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
        raise RuntimeError("the file changed while it was being read")
    rec = {"size": st.st_size, "mtime_ns": st.st_mtime_ns,
           "sha256": base64.b64encode(sha.digest()).decode("ascii"),
           "md5": md5.hexdigest()}
    if cache is not None:
        cache.put(path, rec)
    return rec


def checksum_equal(server, rec):
    """True/False, or None if the server's checksum is missing or unreadable."""
    if not server:
        return None
    if server.startswith("sha2:"):
        return server[5:] == rec["sha256"]
    if re.fullmatch(r"[0-9a-fA-F]{32}", server):
        return server.lower() == rec["md5"]
    return None


class Verifier:
    """conn must have a long timeout (connection.CHECKSUM_TIMEOUT)."""

    def __init__(self, conn, cache=None):
        self.conn, self.cache = conn, cache

    def server_checksum(self, path, fresh):
        from irods import keywords as kw
        opts = {kw.FORCE_CHKSUM_KW: ""} if fresh else {}
        return self.conn.run(lambda s: s.data_objects.chksum(path, **opts))

    def check(self, local, remote, fresh, on_bytes=None):
        """(ok, reason). fresh=True makes the server read its stored bytes again;
        required before anything local is deleted."""
        obj = self.conn.stat(remote)
        if obj is None:
            return False, "not on ManGO"
        size = os.path.getsize(local)
        good = [r for r in obj.replicas if str(r.status) == "1"]
        if not good:
            return False, "the copy on ManGO is incomplete"
        if any(r.size != size for r in good):
            return False, f"size differs (here {size}, ManGO {good[0].size})"
        rec = hash_file(local, self.cache, on_bytes=on_bytes)
        registered = [r.checksum for r in good if r.checksum]
        if not fresh and registered and all(checksum_equal(c, rec) for c in registered):
            return True, "identical"
        eq = checksum_equal(self.server_checksum(remote, fresh or bool(registered)), rec)
        if eq is None:
            return False, "ManGO gave no readable checksum"
        if not eq:
            return False, "content differs"
        after = self.conn.stat(remote)
        if after is None:
            return False, "not on ManGO"
        for r in after.replicas:
            if str(r.status) == "1" and r.checksum and not checksum_equal(r.checksum, rec):
                return False, "one of the copies on ManGO differs"
        return True, "identical"


def same_content(a, b, cache=None, refresh=True):
    """(ok, reason) for two local or network-drive files. refresh=True re-reads b
    (always after writing it); False may use a cached hash of an unchanged b."""
    if not os.path.exists(b):
        return False, "not there yet"
    if os.path.getsize(a) != os.path.getsize(b):
        return False, "size differs"
    hb = hash_file(b, refresh=True) if refresh else hash_file(b, cache)
    if hash_file(a, cache)["sha256"] == hb["sha256"]:
        return True, "identical"
    return False, "content differs"
