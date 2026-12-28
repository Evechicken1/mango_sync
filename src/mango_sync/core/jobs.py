"""The jobs behind the buttons: upload, download, scratch copy, clean up.

Each job is independent. A job reports through ctx.emit(type, **fields):
  steps(names)  phase(text, step)  plan(files, bytes)  note(text)
  progress(done, total, name[, unit])  waiting(seconds_left)
  result(status, path, ...)  units(units)  done(...)
`steps` lists the steps of the run up front (the window shows a bar for each);
`phase` starts step number `step`. progress without `unit` counts bytes.
"""

import csv
import datetime as dt
import os
import stat
import time
from concurrent.futures import ThreadPoolExecutor

from . import config, update
from .connection import (
    CHECKSUM_TIMEOUT, Connection, LoginRequired, OutageTooLong, is_auth_error,
)
from .transfer import (
    Conflict, Downloader, FileChanged, Journal, Uploader, copy_file, is_part,
)
from .verify import HashCache, Verifier, checksum_equal, hash_file, same_content

JUNK = {".ds_store", "thumbs.db", "desktop.ini"}
# folders that are never transferred: phy's cache (rebuilt by phy; thousands of tiny files)
SKIP_DIRS = {".phy"}
BUSY_SECONDS = 120       # changed more recently than this: may still be recording
# stages in which the step's byte count is this file's progress ("" = not said yet)
TRANSFER_STAGES = {"", "sending", "receiving", "copying"}
# session folders listed at once: a network drive answers slowly, but in parallel
# (measured on the lab's scratch drive: 1.6 ms per file with 8, 2.9 ms with 1)
LIST_THREADS = 8


def is_skipped_dir(name):
    return name.lower() in SKIP_DIRS


def is_junk(name):
    return name.lower() in JUNK or name.startswith("._")


class Context:
    def __init__(self, settings, emit, opener=None, retry_wait=10):
        self.settings, self.emit = settings, emit
        patience = settings.outage_minutes * 60

        def waiting(left):
            emit("waiting", seconds_left=int(left))
        self.conn = Connection(patience, retry_wait, 30, opener, waiting)
        self.check_conn = Connection(patience, retry_wait, CHECKSUM_TIMEOUT, opener, waiting)
        self.cache = HashCache(os.path.join(config.state_dir(), "hash_cache.json"))
        self.verifier = Verifier(self.check_conn, self.cache, self.stage)
        self.journal = Journal()
        self.totals = {}
        self._done = self._total = 0
        self._name, self._last = "", 0.0
        self._fsize = self._fstart = None
        self._stage, self._sdone, self._stotal = "", None, None

    def steps(self, *names):
        """Announce the steps of this run; then start each with step(i)."""
        self._steps = names
        self.emit("steps", names=list(names))

    def step(self, i):
        self.emit("phase", text=self._steps[i], step=i)

    def count(self, done, total, name="", unit="folders", stage="", listed=None, force=True):
        """Progress of a step that is counted in items rather than bytes.
        listed: files found so far. force=False skips it if one went out < 0.2 s ago."""
        now = time.monotonic()
        if force or now - self._last > 0.2:
            self._last = now
            self.emit("progress", done=done, total=total, name=name, unit=unit,
                      stage=stage, listed=listed)

    def close(self):
        self.cache.save()
        self.conn.close()
        self.check_conn.close()

    def result(self, status, path, **extra):
        self.totals[status] = self.totals.get(status, 0) + 1
        self.emit("result", status=status, path=path, **extra)

    def start(self, items, total):
        self._done, self._total = 0, total
        self.emit("plan", files=items, bytes=total)

    def file(self, name, size=None):
        """The file this step is busy with now (size in bytes, if known)."""
        self._name, self._fsize, self._fstart = name, size, self._done
        self._stage, self._sdone, self._stotal = "", None, None
        self._tick(True)

    def stage(self, text, total=None):
        """What is happening to the current file now, e.g. "sending". With a
        total (bytes), returns a counter for this stage's own progress."""
        self._stage, self._sdone, self._stotal = text, 0, total
        self._tick(True)

        def tick(n):
            self._sdone += n
            self._tick(False)
        return tick

    def add(self, n):
        self._done += n
        self._tick(False)

    def _tick(self, force):
        now = time.monotonic()
        if force or now - self._last > 0.2:
            self._last = now
            if self._stotal:            # a stage with its own count, e.g. reading it back
                fdone, ftotal = self._sdone, self._stotal
            elif self._fsize is not None and self._stage in TRANSFER_STAGES:
                fdone, ftotal = self._done - self._fstart, self._fsize
            else:                       # e.g. ManGO re-reading: no count, only the size
                fdone, ftotal = None, self._fsize
            self.emit("progress", done=max(0, self._done), total=self._total, name=self._name,
                      stage=self._stage, file_done=fdone, file_total=ftotal)

    def finish(self, **extra):
        self._tick(True)
        self.emit("done", totals=self.totals, **extra)


# --------------------------------------------------------------------------
# Listing
# --------------------------------------------------------------------------
class LocalFile:
    __slots__ = ("rel", "path", "size", "mtime", "mtime_ns")

    def __init__(self, rel, path, st=None):
        st = st or os.stat(path)
        self.rel, self.path, self.size = rel, path, st.st_size
        self.mtime, self.mtime_ns = st.st_mtime, st.st_mtime_ns

    @property
    def busy(self):
        return time.time() - self.mtime < BUSY_SECONDS


def walk(folder, junk=None, skipped=None):
    """Every file below folder as LocalFile, sorted; junk paths go into `junk`.
    Folders in SKIP_DIRS are not entered; their paths go into `skipped`.

    Like os.walk (files of a folder first, then its subfolders by name; links to
    folders are not followed), but size and date come with the folder listing:
    on Windows that saves one question to a network drive per file."""
    out = []

    def visit(path, prefix):
        files, dirs = [], []
        # an unreadable folder raises: it must not look like an empty one
        for e in sorted(os.scandir(path), key=lambda e: e.name):
            if e.is_dir():
                if is_skipped_dir(e.name):
                    if skipped is not None:
                        skipped.append(e.path)
                elif not e.is_symlink():
                    dirs.append(e)
            else:
                files.append(e)
        for e in files:
            if is_junk(e.name):
                if junk is not None:
                    junk.append(e.path)
            elif not is_part(e.name):
                out.append(LocalFile(prefix + e.name, e.path, e.stat()))
        for e in dirs:
            visit(e.path, f"{prefix}{e.name}/")
    visit(os.fspath(folder), "")
    return out


def list_parallel(fn, items):
    """(item, fn(item), error) for each item, in order, while up to LIST_THREADS
    items are being listed at once. error is the OSError fn raised, else None."""
    pool = ThreadPoolExecutor(LIST_THREADS)
    try:
        futures = [pool.submit(fn, x) for x in items]
        for x, f in zip(items, futures):
            try:
                yield x, f.result(), None
            except OSError as exc:
                yield x, None, exc
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def walk_top(folder, skipped=None):
    """walk(folder) in pieces: (loose files, subfolder entries). The loose files are
    listed; each subfolder is listed later with walk_sub, so a long listing can
    show progress per session folder. Together they give exactly walk(folder)."""
    loose, subs = [], []
    for e in sorted(os.scandir(folder), key=lambda e: e.name):
        if e.is_dir():
            if is_skipped_dir(e.name):
                if skipped is not None:
                    skipped.append(e.path)
            elif not e.is_symlink():    # os.walk does not descend into links either
                subs.append(e)
        elif not is_junk(e.name) and not is_part(e.name):
            loose.append(LocalFile(e.name, e.path, e.stat()))
    return loose, subs


def walk_sub(entry, skipped=None):
    files = walk(entry.path, skipped=skipped)
    for lf in files:
        lf.rel = f"{entry.name}/{lf.rel}"
    return files


class Listing:
    """Steady progress for a step that lists folders: one unit per session folder,
    and one per question to ManGO, with a running count of files found."""

    def __init__(self, ctx, total):
        self.ctx, self.total, self.done, self.files = ctx, total, 0, 0

    def busy(self, name, stage, force=False):
        """Now working on `name` (shown on the file line)."""
        self.ctx.count(self.done, self.total, name, stage=stage, listed=self.files,
                       force=force)

    def tick(self, name="", files=0):
        self.done += 1
        self.files += files
        self.ctx.count(self.done, self.total, name, listed=self.files,
                       force=self.done >= self.total)


ASKING = "asking ManGO which files it has"


class Replica:
    __slots__ = ("size", "checksum", "good", "modified")

    def __init__(self, size, checksum, good, modified):
        self.size, self.checksum, self.good, self.modified = size, checksum, good, modified


def server_index(conn, coll):
    """{relative path: [Replica]} of everything below coll, in one query."""
    if not conn.collection_exists(coll):
        return {}

    def op(s):
        from irods.column import Like
        from irods.models import Collection, DataObject as D
        prefix, index = coll.rstrip("/") + "/", {}
        for filt in (Collection.name == coll, Like(Collection.name, prefix + "%")):
            rows = s.query(Collection.name, D.name, D.size, D.checksum, D.replica_status,
                           D.modify_time, D.replica_number).filter(filt)
            for row in rows:
                cname = row[Collection.name]
                if cname != coll and not cname.startswith(prefix):
                    continue        # LIKE's "_" also matches other characters
                name = row[D.name]
                if is_part(name):
                    continue
                index.setdefault(f"{cname}/{name}"[len(prefix):], []).append(Replica(
                    int(row[D.size]), row[D.checksum] or None,
                    str(row[D.replica_status]) == "1", row[D.modify_time]))
        return index
    return conn.run(op)


def compare(lf, reps, size_only, ctx):
    """('new'|'same'|'differs', reason) for a local file and its server replicas."""
    if not reps:
        return "new", ""
    good = [r for r in reps if r.good]
    if not good:
        return "differs", "the copy on ManGO is incomplete"
    if any(r.size != lf.size for r in good):
        return "differs", "size differs"
    if size_only:
        return "same", "same size"
    rec = hash_file(lf.path, ctx.cache)
    if all(checksum_equal(r.checksum, rec) for r in good):
        return "same", "identical"
    return "check", ""


def _when(ts):
    return dt.datetime.fromtimestamp(ts).isoformat(" ", "minutes")


def _server_when(reps):
    m = reps[0].modified if reps else None
    if m is None:
        return ""
    if m.tzinfo is None:
        m = m.replace(tzinfo=dt.timezone.utc)
    return m.astimezone().strftime("%Y-%m-%d %H:%M")


def _conflict(ctx, lf, remote, reps, why):
    ctx.result("conflict", lf.path, remote=remote, reason=why,
               local_size=lf.size, local_date=_when(lf.mtime),
               remote_size=reps[0].size if reps else 0, remote_date=_server_when(reps))


def _stops_job(exc):
    return isinstance(exc, (LoginRequired, OutageTooLong)) or is_auth_error(exc)


def _error(ctx, path, exc):
    """Report one failed file, or stop the job if nothing else can work either."""
    if _stops_job(exc):
        raise exc
    ctx.result("error", path, reason=f"{exc}" or type(exc).__name__)


# --------------------------------------------------------------------------
# Upload
# --------------------------------------------------------------------------
def upload_places(settings, source="local"):
    """[(folder on disk, collection)] that Upload can send.

    "local": the folders set up for this PC. "scratch": every folder in the
    scratch drive's raw_data and preprocessed_data, mapped as Clean up checks them
    (raw_data/<x> -> <server root>/raw/<x>, preprocessed_data/<x> -> .../preprocessed/<x>).
    """
    if source == "scratch":
        if not settings.scratch_root or not os.path.isdir(settings.scratch_root):
            raise FileNotFoundError(f"Scratch drive not connected: {settings.scratch_root}")
        return [(folder, coll) for _, folder, coll in cleanup_places(settings, "scratch")]
    if source != "local":
        raise ValueError(f"unknown upload source: {source}")
    return [(f.local, f.collection) for f in settings.folders]


def upload(ctx, folders=None, preview=False, replace=None, source="local", remove=None,
           confirm="", **_):
    """folders: paths on disk to include (None = all of `source`). source: "local"
    or "scratch" (see upload_places). replace: [[local, remote]] that a person
    approved; then only those are uploaded. remove: [[remote, other copy or ""]] that
    a person approved: those are deleted from ManGO, and then only their session folders
    are compared and uploaded again. confirm: "DELETE" if any of them has no other copy."""
    if replace:
        return _replace(ctx, replace)
    every = places = upload_places(ctx.settings, source)
    sessions = None         # {folder on disk: {session folders}}; None = all
    if remove:
        if any(not also for _, also in remove) and confirm != "DELETE":
            raise PermissionError("permanent deletion was not confirmed")
        preview, sessions = False, _sessions_of(places, [remote for remote, _ in remove])
        folders = list(sessions)
    if folders is not None:
        wanted = {os.path.normcase(os.path.abspath(p)) for p in folders}
        places = [(l, c) for l, c in places if os.path.normcase(os.path.abspath(l)) in wanted]
    steps = ["Comparing with ManGO"]
    if not preview:
        steps += ["Uploading", "Checking files that were already on ManGO"]
    if remove:
        steps.insert(0, "Removing the files you chose from ManGO")
    ctx.steps(*steps)
    first = len(steps) - (1 if preview else 3)      # the step that compares
    if remove:
        ctx.step(0)
        _remove_extras(ctx, every, remove)
    ctx.step(first)
    skipped = []            # .phy folders (list.append is safe from the listing threads)
    tops = {local: walk_top(local, skipped) for local, _ in places if os.path.isdir(local)}
    if sessions is not None:
        tops = {local: ([], [e for e in subs if e.name.casefold() in sessions[local]])
                for local, (_, subs) in tops.items()}
    # units: per folder one question to ManGO, its loose files, and each subfolder
    listing = Listing(ctx, sum(2 + len(subs) for _, subs in tops.values())
                      + len(places) - len(tops))
    new, check, extras = [], [], []
    for local, collection in places:
        if local not in tops:
            ctx.result("error", local, reason="folder not found")
            listing.tick(local)
            continue
        listing.busy(collection, ASKING, force=True)
        index = server_index(ctx.conn, collection)
        listing.tick(collection)
        loose, subs = tops[local]

        def pieces():
            yield local, loose
            for sub, files, error in list_parallel(lambda e: walk_sub(e, skipped), subs):
                if error:
                    raise error     # an unreadable folder must not look like an empty one
                yield sub.path, files
        here = {}           # session folder -> its files, as names on ManGO
        for path, files in pieces():
            if path != local and files:
                here[os.path.basename(path).casefold()] = {lf.rel.casefold() for lf in files}
            for lf in files:
                remote, reps = f"{collection}/{lf.rel}", index.get(lf.rel, [])
                if lf.busy:
                    ctx.result("busy", lf.path)
                elif not reps:
                    new.append((lf, remote))
                else:
                    check.append((lf, remote, reps))
            listing.tick(path, len(files))
        extras += find_extras(every, collection, index, here)
    for path in sorted(skipped):
        ctx.result("skipped", path, reason="phy cache, not uploaded")
    for remote, reps, also in extras:
        ctx.result("extra", remote, also=also, source=source, size=reps[0].size,
                   date=_server_when(reps), reason=f"only on ManGO; same content as {also}"
                   if also else "only on ManGO; no other copy found there")

    if preview:
        for lf, remote in new:
            ctx.result("new", lf.path, remote=remote, size=lf.size)
        for lf, remote, reps in check:
            state, why = compare(lf, reps, True, ctx)
            if state == "differs":
                _conflict(ctx, lf, remote, reps, why)
            else:
                ctx.result("present", lf.path)
        return ctx.finish(bytes=sum(lf.size for lf, _ in new), preview=True)

    ctx.step(first + 1)
    ctx.start(len(new), sum(lf.size for lf, _ in new))
    up, made = _uploader(ctx), set()
    for lf, remote in new:
        ctx.file(lf.path, lf.size)
        before = ctx._done
        try:
            parent = remote.rsplit("/", 1)[0]
            if parent not in made:
                ctx.conn.make_collection(parent)
                made.add(parent)
            up.upload(lf.path, remote)
            ctx.result("uploaded", lf.path, remote=remote, size=lf.size)
        except FileChanged:
            ctx.result("busy", lf.path)
        except Conflict as exc:
            obj = ctx.conn.stat(remote)
            _conflict(ctx, lf, remote,
                      [Replica(r.size, r.checksum, True, r.modify_time)
                       for r in (obj.replicas if obj else [])], str(exc))
        except Exception as exc:  # noqa: BLE001 -- one bad file never stops the rest
            _error(ctx, lf.path, exc)
        ctx.add(before + lf.size - ctx._done)

    ctx.step(first + 2)
    ctx.start(len(check), sum(lf.size for lf, *_ in check))
    for lf, remote, reps in check:
        ctx.file(lf.path, lf.size)
        try:
            state, why = compare(lf, reps, False, ctx)
            if state == "check":
                ok, why = ctx.verifier.check(lf.path, remote, fresh=False)
                state = "same" if ok else "differs"
            if state == "same":
                ctx.journal.done(remote)
                ctx.result("identical", lf.path)
            else:
                _conflict(ctx, lf, remote, reps, why)
        except Exception as exc:  # noqa: BLE001
            _error(ctx, lf.path, exc)
        ctx.add(lf.size)
    ctx.finish()


def _on_disk(places, remote):
    """Where `remote` would be on disk, for each upload folder that covers it."""
    out = []
    for local, coll in places:
        prefix = coll.rstrip("/") + "/"
        if remote.startswith(prefix) and _safe(remote[len(prefix):]):
            out.append((local, os.path.join(local, *remote[len(prefix):].split("/"))))
    return out


def find_extras(places, collection, index, here):
    """[(server path, replicas, other copy)] of files on ManGO that are not on disk,
    inside session folders that are. here: {session folder: {its files}}, casefolded.

    A session folder that is not on disk, or is empty there, says nothing (Clean up
    empties them), so its files are never listed. other copy: a file elsewhere in the
    collection with the same registered checksum that is not itself an extra, or ""."""
    found = []
    for rel, reps in sorted(index.items()):
        parts = rel.split("/")
        files = here.get(parts[0].casefold()) if len(parts) > 1 else None
        if files is None or rel.casefold() in files:
            continue
        if is_junk(parts[-1]) or any(is_skipped_dir(p) for p in parts[:-1]):
            continue            # never uploaded, so never missing here either
        remote = f"{collection}/{rel}"
        disk = _on_disk(places, remote)
        if disk and not any(os.path.exists(p) for _, p in disk):
            found.append((rel, remote, reps))
    if not found:
        return []
    extra, copies = {rel for rel, *_ in found}, {}
    for rel, reps in sorted(index.items()):
        if rel not in extra:
            for r in reps:
                if r.good and r.checksum and r.size:
                    copies.setdefault((r.size, r.checksum), f"{collection}/{rel}")
    return [(remote, reps, next((copies[r.size, r.checksum] for r in reps
                                 if (r.size, r.checksum) in copies), ""))
            for _, remote, reps in found]


def _sessions_of(places, remotes):
    """{folder on disk: {session folder, casefolded}} that the server paths belong to."""
    out = {}
    for remote in remotes:
        for local, path in _on_disk(places, remote):
            name = os.path.relpath(path, local).split(os.sep)[0]
            out.setdefault(local, set()).add(name.casefold())
    return out


def _remove_extras(ctx, places, items):
    """Delete files that a person chose from the "extra" results from ManGO, for good.
    Everything the person was told is checked again first."""
    chosen = {remote for remote, _ in items}
    for i, (remote, also) in enumerate(items):
        ctx.count(i, len(items), remote, unit="files", stage="checking once more")
        try:
            why = _keep_extra(ctx, places, remote, also, chosen)
            if why:
                ctx.result("kept", remote, reason=why)
                continue
            if ctx.conn.stat(remote) is not None:       # None: an earlier try got through
                ctx.conn.run(lambda s: _unlink(s, remote))
            ctx.result("removed", remote)
        except Exception as exc:  # noqa: BLE001
            _error(ctx, remote, exc)
    ctx.count(len(items), len(items), unit="files")


def _keep_extra(ctx, places, remote, also, chosen):
    """Why `remote` must stay on ManGO after all, or ""."""
    disk = _on_disk(places, remote)
    if not disk:
        return "not inside an upload folder"
    if any(os.path.exists(p) for _, p in disk):
        return "this file is on disk here now"
    if not any(os.path.isdir(os.path.join(local, os.path.relpath(p, local).split(os.sep)[0]))
               for local, p in disk):
        return "its session folder is not on disk here any more"
    if also and ctx.conn.stat(remote) is not None:
        if also in chosen or ctx.conn.stat(also) is None:
            return "the other copy on ManGO is gone"
        if (ctx.verifier.server_checksum(also, fresh=True)
                != ctx.verifier.server_checksum(remote, fresh=False)):
            return "the other copy on ManGO is not identical"
    return ""


def _unlink(session, remote):
    from irods.exception import DataObjectDoesNotExist
    try:
        session.data_objects.unlink(remote, force=True)         # not to the trash
    except DataObjectDoesNotExist:
        pass            # an earlier try got through before the line dropped


def _uploader(ctx):
    return Uploader(ctx.conn, ctx.verifier, ctx.journal, ctx.add,
                    lambda text: ctx.emit("note", text=text), ctx.stage)


def _replace(ctx, pairs):
    ctx.steps("Replacing the files you chose")
    ctx.step(0)
    ctx.start(len(pairs), sum(os.path.getsize(p) for p, _ in pairs))
    up = _uploader(ctx)
    for local, remote in pairs:
        ctx.file(local, os.path.getsize(local))
        try:
            up.upload(local, remote, replace=True)
            ctx.result("replaced", local, remote=remote)
        except Exception as exc:  # noqa: BLE001
            _error(ctx, local, exc)
    ctx.finish()


# --------------------------------------------------------------------------
# Download
# --------------------------------------------------------------------------
def read_sessions(csv_path):
    """Ordered unique '<date>_<animal_name>' keys of an exp_info CSV."""
    with open(csv_path, newline="", encoding="utf-8-sig") as fh:
        rows = csv.DictReader(fh)
        missing = {"date", "animal_name"} - set(rows.fieldnames or [])
        if missing:
            raise ValueError("The CSV has no column " + " / ".join(sorted(missing)))
        keys = (f"{(r['date'] or '').strip()}_{(r['animal_name'] or '').strip()}"
                for r in rows)
        return list(dict.fromkeys(k for k in keys
                                  if not k.startswith("_") and not k.endswith("_")))


def list_sessions(ctx, types=None, **_):
    """Session folders on ManGO: {session: [types]}."""
    found = {}
    for t in types or ctx.settings.download_types:
        coll = f"{ctx.settings.raw_root}/{t}"
        if ctx.conn.collection_exists(coll):
            for name in ctx.conn.list_collections(coll):
                found.setdefault(name, []).append(t)
    ctx.emit("sessions", sessions=found)
    ctx.finish()


def _safe(rel):
    return not any(p in ("", ".", "..") or set(p) & set('\\:*?"<>|') for p in rel.split("/"))


def download(ctx, sessions, types=None, target=None, preview=False, replace=None, **_):
    """replace: local paths a person approved to overwrite."""
    s = ctx.settings
    target, replace = target or s.download_target, set(replace or [])
    if preview:
        ctx.steps("Listing on ManGO")
    else:
        ctx.steps("Listing on ManGO", "Downloading", "Checking files that were already here")
    ctx.step(0)
    pairs = [(sess, t) for sess in sessions for t in types or s.download_types]
    new, check = [], []
    for i, (sess, t) in enumerate(pairs):
        coll = f"{s.raw_root}/{t}/{sess}"
        ctx.count(i, len(pairs), f"{t}/{sess}")
        index = server_index(ctx.conn, coll)
        if not index:
            ctx.result("missing", f"{t}/{sess}")
        for rel, reps in sorted(index.items()):
            if not _safe(rel):
                ctx.result("error", f"{coll}/{rel}", reason="name not allowed on Windows")
                continue
            item = (os.path.join(target, t, sess, *rel.split("/")), f"{coll}/{rel}", reps)
            fresh = not os.path.exists(item[0]) or item[0] in replace
            (new if fresh else check).append(item)
    ctx.count(len(pairs), len(pairs))
    if replace:
        new, check = [i for i in new if i[0] in replace], []

    if preview:
        for local, remote, reps in new:
            ctx.result("new", local, remote=remote, size=reps[0].size)
        for local, remote, reps in check:
            same = os.path.getsize(local) == reps[0].size
            if same:
                ctx.result("present", local)
            else:
                _conflict(ctx, LocalFile("", local), remote, reps, "size differs")
        return ctx.finish(bytes=sum(i[2][0].size for i in new), preview=True)

    ctx.step(1)
    ctx.start(len(new), sum(i[2][0].size for i in new))
    down = Downloader(ctx.conn, ctx.verifier, ctx.journal, ctx.add,
                      lambda text: ctx.emit("note", text=text), ctx.stage)
    for local, remote, reps in new:
        ctx.file(remote, reps[0].size)
        before = ctx._done
        try:
            down.download(remote, local, replace=local in replace)
            ctx.result("downloaded", local, size=reps[0].size)
        except Exception as exc:  # noqa: BLE001
            _error(ctx, local, exc)
        ctx.add(before + reps[0].size - ctx._done)

    ctx.step(2)
    ctx.start(len(check), sum(i[2][0].size for i in check))
    for local, remote, reps in check:
        ctx.file(local, reps[0].size)
        try:
            ok, why = ctx.verifier.check(local, remote, fresh=False)
            if ok:
                ctx.result("identical", local)
            else:
                _conflict(ctx, LocalFile("", local), remote, reps, why)
        except Exception as exc:  # noqa: BLE001
            _error(ctx, local, exc)
        ctx.add(reps[0].size)
    ctx.finish()


# --------------------------------------------------------------------------
# Scratch copy (needs no ManGO login)
# --------------------------------------------------------------------------
def local_days(settings):
    """{day: [(type, session folder name)]} of session folders on this PC."""
    days = {}
    for f in settings.folders:
        if os.path.isdir(f.local):
            for e in os.scandir(f.local):
                day = e.name.split("_", 1)[0]
                if e.is_dir() and "_" in e.name and day.isdigit():
                    days.setdefault(day, []).append((f.type_name, e.name))
    return days


def scratch_copy(ctx, days, preview=False, replace=None, **_):
    s, replace = ctx.settings, set(replace or [])
    if not os.path.isdir(s.scratch_raw):
        raise FileNotFoundError(f"Scratch drive not connected: {s.scratch_raw}")
    if preview:
        ctx.steps("Comparing with the scratch drive")
    else:
        ctx.steps("Comparing with the scratch drive", "Copying to the scratch drive",
                  "Checking files that were already on scratch")
    ctx.step(0)
    sessions = {}           # the session folders of the chosen days, per folder
    for f in s.folders:
        if os.path.isdir(f.local):
            sessions[f.local] = [
                e for e in sorted(os.scandir(f.local), key=lambda e: e.name)
                if e.is_dir() and "_" in e.name and e.name.split("_", 1)[0] in days]
    listing = Listing(ctx, sum(len(v) for v in sessions.values())
                      + len(s.folders) - len(sessions))
    new, check = [], []
    for f in s.folders:
        if f.local not in sessions:
            ctx.result("error", f.local, reason="folder not found on this PC")
            listing.tick(f.local)
            continue
        for e in sessions[f.local]:
            listing.busy(e.path, "comparing")
            files = walk(e.path)
            for lf in files:
                dst = os.path.join(s.scratch_raw, f.type_name, e.name, *lf.rel.split("/"))
                if lf.busy:
                    ctx.result("busy", lf.path)
                elif not os.path.exists(dst) or dst in replace:
                    new.append((lf, dst))
                else:
                    check.append((lf, dst))
            listing.tick(e.path, len(files))
    if replace:
        new, check = [i for i in new if i[1] in replace], []

    def differs(lf, dst, why):
        st = os.stat(dst)
        ctx.result("conflict", lf.path, remote=dst, reason=why, local_size=lf.size,
                   local_date=_when(lf.mtime), remote_size=st.st_size,
                   remote_date=_when(st.st_mtime))

    if preview:
        for lf, dst in new:
            ctx.result("new", lf.path, remote=dst, size=lf.size)
        for lf, dst in check:
            if os.path.getsize(dst) == lf.size:
                ctx.result("present", lf.path)
            else:
                differs(lf, dst, "size differs")
        return ctx.finish(bytes=sum(lf.size for lf, _ in new), preview=True)

    ctx.step(1)
    ctx.start(len(new), sum(lf.size for lf, _ in new))
    for lf, dst in new:
        ctx.file(lf.path, lf.size)
        before = ctx._done
        try:
            copy_file(lf.path, dst, ctx.cache, ctx.add, replace=dst in replace,
                      on_stage=ctx.stage)
            ctx.result("copied", lf.path, remote=dst, size=lf.size)
        except FileChanged:
            ctx.result("busy", lf.path)
        except Exception as exc:  # noqa: BLE001
            _error(ctx, lf.path, exc)
        ctx.add(before + lf.size - ctx._done)

    ctx.step(2)
    ctx.start(len(check), sum(lf.size for lf, _ in check))
    for lf, dst in check:
        ctx.file(lf.path, lf.size)
        try:
            ok, why = same_content(lf.path, dst, ctx.cache, refresh=False,
                                    on_stage=ctx.stage)
            if ok:
                ctx.result("identical", lf.path)
            else:
                differs(lf, dst, why)
        except Exception as exc:  # noqa: BLE001
            _error(ctx, lf.path, exc)
        ctx.add(lf.size)
    ctx.finish()


# --------------------------------------------------------------------------
# Clean up
# --------------------------------------------------------------------------
SCRATCH_TOPS = {"raw_data": "raw", "preprocessed_data": "preprocessed"}


def cleanup_places(settings, where):
    """[(label, folder on disk, collection)]: each subfolder is one unit."""
    if where == "local":
        return [(f.type_name, f.local, f.collection) for f in settings.folders
                if os.path.isdir(f.local)]
    out = []
    for top, sub in SCRATCH_TOPS.items():
        top_dir = os.path.join(settings.scratch_root, top)
        if os.path.isdir(top_dir):
            for e in sorted(os.scandir(top_dir), key=lambda e: e.name.lower()):
                if e.is_dir():
                    out.append((f"{top}/{e.name}", e.path,
                                f"{settings.server_root.rstrip('/')}/{sub}/{e.name}"))
    return out


def unit_files(path, collection, junk=None):
    """[(LocalFile, server path)] of one unit (a folder or a loose file)."""
    name = os.path.basename(path)
    if os.path.isdir(path):
        return [(lf, f"{collection}/{name}/{lf.rel}") for lf in walk(path, junk)]
    return [(LocalFile(name, path), f"{collection}/{name}")]


def has_parts(path):
    return os.path.isdir(path) and any(
        is_part(n) for _, _, files in os.walk(path) for n in files)


def cleanup_check(ctx, where, **_):
    """Which units are completely on ManGO? Deletes nothing."""
    units, hashing = [], []
    ctx.steps("Comparing with ManGO", "Comparing contents")
    ctx.step(0)
    places = cleanup_places(ctx.settings, where)
    entries = {folder: [e for e in sorted(os.scandir(folder), key=lambda e: e.name.lower())
                        if not is_junk(e.name) and not is_part(e.name)]
               for _, folder, _ in places}
    # units: per place one question to ManGO, then each session in it
    listing = Listing(ctx, sum(1 + len(v) for v in entries.values()))
    for label, folder, coll in places:
        listing.busy(coll, ASKING, force=True)
        index = server_index(ctx.conn, coll)
        listing.tick(coll)
        listed = list_parallel(lambda e, coll=coll: unit_files(e.path, coll), entries[folder])
        for e, files, error in listed:
            unit = {"label": label, "name": e.name, "path": e.path, "collection": coll,
                    "files": 0, "bytes": 0, "status": "", "reason": ""}
            units.append(unit)
            if error:
                unit.update(status="error", reason=str(error))
                listing.tick(e.path)
                continue
            listing.tick(e.path, len(files))
            unit.update(files=len(files), bytes=sum(lf.size for lf, _ in files))
            if where == "local":
                unit["on_scratch"] = _on_scratch(ctx.settings, label, e.name, files)
            states = [compare(lf, index.get(r[len(coll) + 1:], []), True, ctx)
                      for lf, r in files]
            kinds = {k for k, _ in states}
            if not files:
                unit.update(status="empty")
            elif any(lf.busy for lf, _ in files) or has_parts(e.path):
                unit.update(status="busy", reason="changed in the last minutes, or unfinished")
            elif kinds == {"new"}:
                unit.update(status="not uploaded")
            elif kinds != {"same"}:
                bad = [f"{lf.rel}: {w or 'not on ManGO'}"
                       for (lf, _), (k, w) in zip(files, states) if k != "same"]
                unit.update(status="incomplete", reason="; ".join(bad[:3]) +
                            (f" and {len(bad) - 3} more" if len(bad) > 3 else ""))
            else:
                hashing.append((unit, files))
    ctx.step(1)
    ctx.start(len(hashing), sum(u["bytes"] for u, _ in hashing))
    for unit, files in hashing:
        unit["status"] = "safe"
        for lf, remote in files:
            ctx.file(lf.path, lf.size)
            try:
                ok, why = ctx.verifier.check(lf.path, remote, fresh=False)
            except Exception as exc:  # noqa: BLE001
                if _stops_job(exc):
                    raise
                ok, why = False, str(exc)
            if not ok:
                unit.update(status="differs", reason=f"{lf.rel}: {why}")
            ctx.add(lf.size)
    ctx.emit("units", units=units)
    ctx.finish()


def _on_scratch(settings, type_name, name, files):
    if not os.path.isdir(settings.scratch_raw):
        return None         # unknown
    base = os.path.join(settings.scratch_raw, type_name)
    for lf, _ in files:
        rel = lf.rel.split("/") if lf.rel == name else [name, *lf.rel.split("/")]
        p = os.path.join(base, *rel)
        if not os.path.exists(p) or os.path.getsize(p) != lf.size:
            return False
    return True


def is_fixed_drive(path):
    """True for a disk inside this PC (its Recycle Bin works)."""
    try:
        import ctypes
        root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
        return ctypes.windll.kernel32.GetDriveTypeW(root) == 3
    except (AttributeError, OSError):
        return False


def cleanup_delete(ctx, where, paths, confirm="", trash=None, **_):
    """Delete units after checking every file once more, with ManGO re-reading
    its stored bytes. All files of a unit must pass before any is deleted."""
    if trash is None:
        from send2trash import send2trash as trash
    # only folders/files that are direct children of a configured place
    allowed = {}
    for label, folder, coll in cleanup_places(ctx.settings, where):
        for e in os.scandir(folder):
            allowed[os.path.normcase(e.path)] = (label, coll)
    chosen = []
    for p in paths:
        hit = allowed.get(os.path.normcase(p))
        if hit is None:
            ctx.result("kept", p, reason="not inside a configured folder")
        else:
            chosen.append((p, hit[1]))
    permanent = [p for p, _ in chosen if not is_fixed_drive(p)]
    if permanent and confirm != "DELETE":
        raise PermissionError("permanent deletion was not confirmed")

    total = 0
    for p, coll in chosen:
        try:
            total += sum(lf.size for lf, _ in unit_files(p, coll))
        except OSError:
            pass
    ctx.steps("Checking once more, then deleting")
    ctx.step(0)
    ctx.start(len(chosen), total)
    freed = 0
    for path, coll in chosen:
        ctx.file(path)
        try:
            freed += _delete_unit(ctx, path, coll, trash)
        except Exception as exc:  # noqa: BLE001
            if _stops_job(exc):
                raise
            ctx.result("kept", path, reason=str(exc) or type(exc).__name__)
    ctx.finish(freed=freed)


def _delete_unit(ctx, path, coll, trash):
    junk = []
    files = unit_files(path, coll, junk)
    if not files:
        raise RuntimeError("no files")
    if has_parts(path):
        raise RuntimeError("contains an unfinished transfer")
    for lf, remote in files:
        if lf.busy:
            raise RuntimeError(f"{lf.rel} changed in the last minutes")
        ctx.file(lf.path, lf.size)
        ok, why = ctx.verifier.check(lf.path, remote, fresh=True)
        if not ok:
            raise RuntimeError(f"{lf.rel}: {why}")
        ctx.add(lf.size)
    again = {lf.path: (lf.size, lf.mtime_ns) for lf, _ in unit_files(path, coll)}
    if again != {lf.path: (lf.size, lf.mtime_ns) for lf, _ in files}:
        raise RuntimeError("the folder changed while it was being checked")
    recycle, size = is_fixed_drive(path), 0
    for lf, _ in files:
        _remove(lf.path, recycle, trash)
        size += lf.size
        ctx.emit("log", text=f"deleted {lf.path} ({lf.size} bytes)")
    for p in junk:
        _remove(p, False, trash)
    if os.path.isdir(path):
        for root, _dirs, _files in os.walk(path, topdown=False):
            try:
                os.rmdir(root)
            except OSError:
                pass        # something new appeared: leave it
    ctx.result("recycled" if recycle else "deleted", path, size=size)
    return size


def _remove(path, recycle, trash):
    if recycle:
        trash(path)         # no fallback: if the Recycle Bin fails, the file stays
        return
    try:
        os.remove(path)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        os.remove(path)


# --------------------------------------------------------------------------
# Small questions from the GUI
# --------------------------------------------------------------------------
def check_login(ctx, **_):
    ok = ctx.conn.collection_exists(ctx.settings.server_root)
    ctx.emit("login", ok=True, root_exists=ok)
    ctx.finish()


def ls(ctx, path, **_):
    ctx.emit("listing", path=path, names=ctx.conn.list_collections(path))
    ctx.finish()


def login(ctx, **_):
    """Browser login; writes ~/.irods like the mango_auth command does."""
    from mango_auth import iinit
    s = ctx.settings
    iinit(s.user_name, s.zone, s.host)
    ctx.emit("login", ok=True, root_exists=None)
    ctx.finish()


def update_check(ctx, **_):
    ctx.emit("update", available=update.available())
    ctx.finish()


def update_install(ctx, **_):
    ctx.emit("update", installed=update.install())
    ctx.finish()


JOBS = {"upload": upload, "download": download, "scratch_copy": scratch_copy,
        "cleanup_check": cleanup_check, "cleanup_delete": cleanup_delete,
        "list_sessions": list_sessions, "check_login": check_login, "ls": ls,
        "login": login, "update_check": update_check, "update_install": update_install}
# these transfer or delete: one at a time, kept in the history
BIG_JOBS = {"upload", "download", "scratch_copy", "cleanup_check", "cleanup_delete"}
# never two of these at once, also not from another window or a scheduled task
EXCLUSIVE = BIG_JOBS | {"update_install"}
RESUMABLE = {"upload", "download", "scratch_copy"}
