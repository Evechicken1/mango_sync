"""An in-memory ManGO that can drop the line. Behaves like iRODS 4.3.4 did in the
measurements: a dropped write leaves a stale replica without checksum, an object
held open elsewhere refuses a second writer, rename never overwrites."""

import base64
import datetime as dt
import hashlib
from types import SimpleNamespace as NS

from irods.exception import (
    CAT_NAME_EXISTS_AS_DATAOBJ, HIERARCHY_ERROR, DataObjectDoesNotExist, NetworkException,
)


class Obj:
    def __init__(self, data=b""):
        self.data, self.status, self.checksum = bytearray(data), "1", None


class FakeMango:
    def __init__(self):
        self.objects, self.trash, self.log = {}, {}, []
        self.drop_at = []           # total byte counts at which the line drops
        self.down_calls = 0         # this many connects fail after that
        self.locked_opens = 0       # this many reopens find the part still locked
        self.total_written = self.total_read = 0
        self.collections = NS(exists=lambda p: True, get=lambda p: NS(subcollections=[]),
                              create=lambda p: self.log.append(("mkdir", p)))
        self.data_objects = self

    # session
    def cleanup(self):
        pass

    def opener(self, timeout):
        if self.down_calls and self.total_written + self.total_read:
            self.down_calls -= 1
            raise NetworkException("down")
        return self

    # data_objects
    def get(self, path):
        o = self.objects.get(path)
        if o is None:
            raise DataObjectDoesNotExist(path)
        return NS(replicas=[NS(size=len(o.data), status=o.status, checksum=o.checksum,
                               modify_time=dt.datetime(2026, 1, 1))])

    def exists(self, path):
        return path in self.objects

    def chksum(self, path, **opts):
        o = self.objects[path]
        if o.checksum is None or opts:
            digest = hashlib.sha256(bytes(o.data)).digest()
            o.checksum = "sha2:" + base64.b64encode(digest).decode()
        return o.checksum

    def unlink(self, path, force=False):
        self.log.append(("unlink", path, force))
        o = self.objects.pop(path)
        if not force:
            self.trash[path] = o

    def move(self, src, dst):
        if dst in self.objects:
            raise CAT_NAME_EXISTS_AS_DATAOBJ("exists")
        self.objects[dst] = self.objects.pop(src)
        self.log.append(("move", src, dst))

    def open(self, path, mode, create=True):
        if mode == "r":
            return NS(raw=Raw(self, path), close=lambda: None)
        if mode == "a":
            if path not in self.objects:
                raise DataObjectDoesNotExist(path)
            if self.locked_opens:
                self.locked_opens -= 1
                raise HIERARCHY_ERROR("locked")
        if mode == "w":
            self.objects[path] = Obj()
        o = self.objects[path]
        o.status, o.checksum = "2", None
        raw = Raw(self, path)

        def close():
            if not raw.broken:
                o.status = "1"
        return NS(raw=raw, close=close)


class Raw:
    def __init__(self, server, path):
        self.s, self.path, self.pos, self.broken = server, path, 0, False
        self.conn, self.desc = self, 0

    def seek(self, pos):
        self.pos = pos

    def _maybe_drop(self, total):
        if self.s.drop_at and total >= self.s.drop_at[0]:
            self.s.drop_at.pop(0)
            self.broken = True
            raise NetworkException("Could not receive server response")

    def write(self, block):
        try:
            self._maybe_drop(self.s.total_written)
        except NetworkException:
            self.s.objects[self.path].status = "0"
            raise
        data = self.s.objects[self.path].data
        if len(data) < self.pos:
            data.extend(b"\0" * (self.pos - len(data)))
        data[self.pos:self.pos + len(block)] = block
        self.pos += len(block)
        self.s.total_written += len(block)
        return len(block)

    def read_file(self, desc, n):
        self._maybe_drop(self.s.total_read)
        block = bytes(self.s.objects[self.path].data[self.pos:self.pos + n])
        self.pos += len(block)
        self.s.total_read += len(block)
        return block
