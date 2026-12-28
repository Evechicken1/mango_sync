import json
import os
import time

import pytest
from fake_mango import FakeMango, Obj

from mango_sync import worker
from mango_sync.core import config, jobs
from mango_sync.core.config import Folder, Settings
from mango_sync.core.connection import LoginRequired

C = "/gbiomed/home/LAB/Data/raw/TDMS"


@pytest.fixture
def env(tmp_path, monkeypatch):
    mango, events, trashed = FakeMango(), [], []
    (tmp_path / "TDMS").mkdir()
    (tmp_path / "scratch" / "raw_data").mkdir(parents=True)
    s = Settings(user_name="u0", server_root="/gbiomed/home/LAB/Data",
                 folders=[Folder(str(tmp_path / "TDMS"), C)],
                 scratch_root=str(tmp_path / "scratch"),
                 download_target=str(tmp_path / "dl"), download_types=["TDMS"])

    def index(conn, coll):
        return {p[len(coll) + 1:]: [jobs.Replica(len(o.data), o.checksum,
                                                 o.status == "1", None)]
                for p, o in mango.objects.items() if p.startswith(coll + "/")}
    monkeypatch.setattr(jobs, "server_index", index)
    monkeypatch.setattr(jobs, "is_fixed_drive", lambda p: True)

    def run(kind, **params):
        events.clear()
        ctx = jobs.Context(s, lambda t, **f: events.append({"type": t, **f}),
                           mango.opener, retry_wait=0)
        if kind == "cleanup_delete":
            params["trash"] = lambda p: (trashed.append(p), os.remove(p))
        jobs.JOBS[kind](ctx, **params)
        return {os.path.basename(e["path"]): e for e in events if e["type"] == "result"}
    run.mango, run.events, run.trashed, run.settings = mango, events, trashed, s
    return run


def st(res):
    return {k: v["status"] for k, v in res.items()}


def test_upload_new_identical_conflict_busy(env, old_file, tmp_path):
    for n in "abc":
        old_file(f"TDMS/261101_X/{n}.bin", n.encode())
    old_file("TDMS/Thumbs.db")
    (tmp_path / "TDMS" / "live.bin").write_bytes(b"recording")
    env.mango.objects[C + "/261101_X/b.bin"] = Obj(b"b")
    env.mango.objects[C + "/261101_X/c.bin"] = Obj(b"z")
    preview = st(env("upload", preview=True))
    assert preview == {"a.bin": "new", "b.bin": "present", "c.bin": "present",
                       "live.bin": "busy"}
    res = env("upload")
    assert st(res) == {"a.bin": "uploaded", "b.bin": "identical", "c.bin": "conflict",
                       "live.bin": "busy"}
    assert env.mango.objects[C + "/261101_X/c.bin"].data == b"z"
    assert C + "/Thumbs.db" not in env.mango.objects
    c = res["c.bin"]
    env("upload", replace=[[c["path"], c["remote"]]])
    assert env.mango.objects[C + "/261101_X/c.bin"].data == b"c"
    assert env.mango.trash[C + "/261101_X/c.bin"].data == b"z"


def test_upload_from_scratch(env, old_file, tmp_path):
    root = "/gbiomed/home/LAB/Data"
    old_file("scratch/raw_data/FLIR/261101_X/a.bin", b"a")
    old_file("scratch/raw_data/FLIR/261101_X/sub/b.bin", b"b")
    old_file("scratch/preprocessed_data/kilosort/261101_X/c.bin", b"c")
    old_file("scratch/preprocessed_data/other/d.bin", b"d")
    old_file("scratch/loose.bin")                   # not in raw_data / preprocessed_data
    old_file("TDMS/261101_X/e.bin", b"e")            # this PC: not part of a scratch upload
    places = dict(jobs.upload_places(env.settings, "scratch"))
    assert places == {
        str(tmp_path / "scratch/raw_data/FLIR"): root + "/raw/FLIR",
        str(tmp_path / "scratch/preprocessed_data/kilosort"): root + "/preprocessed/kilosort",
        str(tmp_path / "scratch/preprocessed_data/other"): root + "/preprocessed/other"}
    chosen = [str(tmp_path / "scratch/raw_data/FLIR"),
              str(tmp_path / "scratch/preprocessed_data/kilosort")]
    assert st(env("upload", source="scratch", folders=chosen, preview=True)) == {
        "a.bin": "new", "b.bin": "new", "c.bin": "new"}
    assert env.mango.objects == {}
    assert st(env("upload", source="scratch", folders=chosen)) == {
        "a.bin": "uploaded", "b.bin": "uploaded", "c.bin": "uploaded"}
    assert sorted(env.mango.objects) == [
        root + "/preprocessed/kilosort/261101_X/c.bin",
        root + "/raw/FLIR/261101_X/a.bin", root + "/raw/FLIR/261101_X/sub/b.bin"]
    # what was sent is exactly what Clean up then finds safe on the scratch drive
    env("cleanup_check", where="scratch")
    got = {(u["label"], u["name"]): u["status"]
           for e in env.events if e["type"] == "units" for u in e["units"]}
    assert got[("raw_data/FLIR", "261101_X")] == "safe"
    assert got[("preprocessed_data/kilosort", "261101_X")] == "safe"
    assert st(env("upload", source="scratch", folders=chosen)) == {
        "a.bin": "identical", "b.bin": "identical", "c.bin": "identical"}


def test_upload_from_scratch_needs_the_drive(env, tmp_path):
    env.settings.scratch_root = str(tmp_path / "unplugged")
    with pytest.raises(FileNotFoundError):
        env("upload", source="scratch")
    with pytest.raises(ValueError):
        env("upload", source="elsewhere")


def test_one_bad_file_does_not_stop_the_rest(env, old_file):
    old_file("TDMS/a.bin")
    old_file("TDMS/b.bin")
    real = env.mango.open

    def broken(path, mode, **k):
        if "/a.bin" in path:
            raise PermissionError("no")
        return real(path, mode, **k)
    env.mango.open = broken
    assert st(env("upload")) == {"a.bin": "error", "b.bin": "uploaded"}


class Out:
    def __init__(self):
        self.lines = []

    def write(self, x):
        self.lines.append(json.loads(x))

    def flush(self):
        pass


def test_expired_login_stops_and_stays_resumable(env, old_file):
    old_file("TDMS/a.bin")

    def opener(timeout):
        raise LoginRequired("expired")
    # server_index is faked, so the login is first needed for the upload itself
    code = worker.run({"kind": "upload", "params": {}}, Out(), env.settings, opener)
    assert code == worker.EXIT_LOGIN and worker.read_unfinished()["kind"] == "upload"
    code = worker.run({"kind": "upload", "params": {}}, Out(), env.settings,
                      env.mango.opener)
    assert code == worker.EXIT_OK and worker.read_unfinished() is None
    assert len(os.listdir(worker.history_dir())) >= 1


def test_download(env, tmp_path):
    env.mango.objects[C + "/261101_X/a.bin"] = Obj(b"abc")
    env.mango.objects[C + "/261101_X/sub/b.bin"] = Obj(b"b")
    env.mango.objects[C + "/261101_X/..\\evil"] = Obj(b"b")
    res = env("download", sessions=["261101_X", "999999_Y"])
    assert (tmp_path / "dl/TDMS/261101_X/sub/b.bin").read_bytes() == b"b"
    assert res["999999_Y"]["status"] == "missing"
    statuses = [e["status"] for e in env.events if e["type"] == "result"]
    assert statuses.count("error") == 1
    (tmp_path / "dl/TDMS/261101_X/a.bin").write_bytes(b"xyz")
    res = env("download", sessions=["261101_X"])
    assert res["a.bin"]["status"] == "conflict"
    assert (tmp_path / "dl/TDMS/261101_X/a.bin").read_bytes() == b"xyz"
    env("download", sessions=["261101_X"], replace=[res["a.bin"]["path"]])
    assert (tmp_path / "dl/TDMS/261101_X/a.bin").read_bytes() == b"abc"


def test_scratch_copy_needs_no_login(env, old_file):
    def opener(timeout):
        raise AssertionError("connected to ManGO")
    env.mango.opener = opener
    old_file("TDMS/261101_X/a.bin")
    old_file("TDMS/261102_X/b.bin")
    assert st(env("scratch_copy", days=["261101"])) == {"a.bin": "copied"}
    assert st(env("scratch_copy", days=["261101"])) == {"a.bin": "identical"}
    assert sorted(jobs.local_days(env.settings)) == ["261101", "261102"]


def units(env, where="local"):
    env("cleanup_check", where=where)
    return {u["name"]: u for e in env.events if e["type"] == "units" for u in e["units"]}


def test_cleanup_check_and_delete(env, old_file, tmp_path):
    for u in ("ok", "half", "none", "diff"):
        old_file(f"TDMS/{u}/1.bin", b"1")
        old_file(f"TDMS/{u}/2.bin", b"2")
    for p, d in (("ok/1", b"1"), ("ok/2", b"2"), ("half/1", b"1"), ("diff/1", b"1"),
                 ("diff/2", b"X")):
        env.mango.objects[f"{C}/{p}.bin"] = Obj(d)
    got = {k: v["status"] for k, v in units(env).items()}
    assert got == {"ok": "safe", "half": "incomplete", "none": "not uploaded",
                   "diff": "differs"}
    paths = [str(tmp_path / "TDMS" / u) for u in got]
    res = st(env("cleanup_delete", where="local", paths=paths))
    assert res == {"ok": "recycled", "half": "kept", "none": "kept", "diff": "kept"}
    assert sorted(os.listdir(tmp_path / "TDMS")) == ["diff", "half", "none"]
    assert len(env.trashed) == 2


def test_stale_registered_checksum_cannot_cause_a_deletion(env, old_file):
    """Measured on iRODS: damage on the server's disk keeps the old checksum."""
    f = old_file("TDMS/ok/1.bin", b"12345678")
    o = env.mango.objects[f"{C}/ok/1.bin"] = Obj(b"12345678")
    env.mango.chksum(f"{C}/ok/1.bin")
    o.data[:] = b"12340000"
    assert units(env)["ok"]["status"] == "safe"          # the quick check trusts it ...
    res = env("cleanup_delete", where="local", paths=[str(f.parent)])
    assert res["ok"]["status"] == "kept" and f.exists()  # ... deleting does not


def test_stale_replica_is_never_safe(env, old_file):
    f = old_file("TDMS/ok/1.bin", b"1")
    env.mango.objects[f"{C}/ok/1.bin"] = Obj(b"1")
    env.mango.objects[f"{C}/ok/1.bin"].status = "0"
    assert units(env)["ok"]["status"] == "incomplete"
    res = env("cleanup_delete", where="local", paths=[str(f.parent)])
    assert st(res) == {"ok": "kept"}


def test_delete_refuses_paths_outside_the_configured_folders(env, old_file, tmp_path):
    f = old_file("elsewhere/1.bin")
    res = env("cleanup_delete", where="local",
              paths=[str(f.parent), str(tmp_path / "TDMS")])
    assert {r["status"] for r in res.values()} == {"kept"} and f.exists()


def test_permanent_delete_needs_the_word(env, old_file, monkeypatch):
    monkeypatch.setattr(jobs, "is_fixed_drive", lambda p: False)
    f = old_file("TDMS/ok/1.bin", b"1")
    env.mango.objects[f"{C}/ok/1.bin"] = Obj(b"1")
    with pytest.raises(PermissionError):
        env("cleanup_delete", where="local", paths=[str(f.parent)])
    assert f.exists()
    env("cleanup_delete", where="local", paths=[str(f.parent)], confirm="DELETE")
    assert not f.parent.exists()


def test_file_arriving_during_the_check_keeps_the_unit(env, old_file):
    f = old_file("TDMS/ok/1.bin", b"1")
    env.mango.objects[f"{C}/ok/1.bin"] = Obj(b"1")
    real = env.mango.chksum

    def late(path, **o):
        old_file("TDMS/ok/new.bin", b"n")
        return real(path, **o)
    env.mango.chksum = late
    res = env("cleanup_delete", where="local", paths=[str(f.parent)])
    assert st(res) == {"ok": "kept"} and f.exists()


def test_recently_changed_is_not_deleted(env, old_file):
    f = old_file("TDMS/ok/1.bin", b"1")
    env.mango.objects[f"{C}/ok/1.bin"] = Obj(b"1")
    os.utime(f, (time.time(), time.time()))
    assert units(env)["ok"]["status"] == "busy"
    res = env("cleanup_delete", where="local", paths=[str(f.parent)])
    assert st(res) == {"ok": "kept"}


def test_csv(tmp_path):
    p = tmp_path / "e.csv"
    p.write_text("date,animal_name\n261101,X1\n261101,X1\n,X2\n261102,X3\n", "utf-8-sig")
    assert jobs.read_sessions(p) == ["261101_X1", "261102_X3"]
    p.write_text("a,b\n1,2\n")
    with pytest.raises(ValueError):
        jobs.read_sessions(p)


def test_settings_round_trip_and_problems(tmp_path):
    s = Settings(user_name="u1", scratch_root="", folders=[
        Folder(str(tmp_path), "/gbiomed/x"), Folder(str(tmp_path / "in"), "/gbiomed/x"),
        Folder("Q:/nope", "/other/y")])
    config.save(s)
    assert config.load() == s
    text = " ".join(t for _, t in config.problems(s))
    assert "both go to" in text and "uploaded twice" in text and "does not start" in text
    config.export_to(s, str(tmp_path / "x.json"))
    assert "u1" not in (tmp_path / "x.json").read_text()
    with open(config.settings_path(), "w") as fh:
        fh.write("{broken")
    assert config.load() is None


def test_one_job_at_a_time():
    with worker.Lock():
        with pytest.raises(worker.Busy):
            worker.Lock().__enter__()


def test_every_step_is_announced_and_reports_progress(env, old_file):
    """The window draws one bar per announced step; each phase must name one of them."""
    old_file("TDMS/261101_X/a.bin", b"a")
    env("upload")
    steps = next(e["names"] for e in env.events if e["type"] == "steps")
    assert steps == ["Comparing with ManGO", "Uploading",
                     "Checking files that were already on ManGO"]
    phases = [(e["step"], e["text"]) for e in env.events if e["type"] == "phase"]
    assert phases == list(enumerate(steps))
    counted = [e for e in env.events if e["type"] == "progress" and e.get("unit")]
    # one unit for asking ManGO, one for TDMS's loose files, one for the session folder
    done = [e["done"] for e in counted]
    assert done[0] == 0 and done == sorted(done)
    assert (done[-1], counted[-1]["total"], counted[-1]["listed"]) == (3, 3, 1)
    assert any(e["stage"] == jobs.ASKING for e in counted)
    env("upload", preview=True)
    assert [e["names"] for e in env.events if e["type"] == "steps"] == [steps[:1]]
    for kind, params in (("scratch_copy", {"days": ["261101"]}),
                         ("cleanup_check", {"where": "local"}),
                         ("download", {"sessions": ["261101_X"]})):
        env(kind, **params)
        names = next(e["names"] for e in env.events if e["type"] == "steps")
        assert all(names[e["step"]] == e["text"] for e in env.events if e["type"] == "phase")


def _stages(events):
    """[(file name, stage)] in order, without repeats."""
    out = []
    for e in events:
        if e["type"] == "progress" and e.get("stage") and not e.get("unit"):
            key = (os.path.basename(e["name"]), e["stage"])
            if not out or out[-1] != key:
                out.append(key)
    return out


def test_the_window_is_told_which_file_and_what_happens_to_it(env, old_file, tmp_path):
    old_file("TDMS/261101_X/big.bin", b"x" * 300_000)
    env("upload")
    assert _stages(env.events) == [
        ("big.bin", "sending"), ("big.bin", "checking: reading it on this PC"),
        ("big.bin", "checking: ManGO re-reads its copy")]
    reading = [e for e in env.events if e["type"] == "progress"
               and e.get("stage") == "checking: reading it on this PC"]
    assert reading[-1]["file_total"] == 300_000
    sent = [e for e in env.events if e["type"] == "progress" and e.get("stage") == "sending"]
    assert {e["file_total"] for e in sent} == {300_000}
    server = [e for e in env.events if e["type"] == "progress"
              and e.get("stage") == "checking: ManGO re-reads its copy"]
    assert all(e["file_done"] is None for e in server)  # no count ManGO cannot give
    env("download", sessions=["261101_X"], target=str(tmp_path / "dl2"))
    assert _stages(env.events) == [
        ("big.bin", "receiving"), ("big.bin", "checking: reading it on this PC")]


def test_walk_in_pieces_finds_exactly_what_walk_finds(old_file, tmp_path):
    for rel in ("top.bin", "Thumbs.db", "x.mango-part", "a/1.bin", "a/b/2.bin",
                "a/._mac", "c/3.bin", "empty/.keep"):
        old_file(f"root/{rel}")
    (tmp_path / "root" / "nothing").mkdir()
    loose, subs = jobs.walk_top(tmp_path / "root")
    pieces = loose + [lf for s in subs for lf in jobs.walk_sub(s)]
    whole = jobs.walk(tmp_path / "root")
    assert sorted((lf.rel, lf.path) for lf in pieces) ==         sorted((lf.rel, lf.path) for lf in whole)
    assert [s.name for s in subs] == ["a", "c", "empty", "nothing"]


def _old_walk(folder):
    """The os.walk + os.stat listing that walk() replaced, as reference."""
    out = []
    for root, dirs, files in os.walk(folder):
        dirs.sort()
        for name in sorted(files):
            if jobs.is_junk(name) or jobs.is_part(name):
                continue
            path = os.path.join(root, name)
            st = os.stat(path)
            out.append((os.path.relpath(path, folder).replace(os.sep, "/"), path,
                        st.st_size, st.st_mtime_ns))
    return out


def test_walk_matches_os_walk_exactly(old_file, tmp_path):
    for rel, data in (("z.bin", b"1"), ("a/2.bin", b"22"), ("a/b/c/3.bin", b"333"),
                      ("a/B/4.bin", b"4444"), ("Thumbs.db", b""), ("a/x.mango-part", b""),
                      ("m/._x", b""), ("m/5.bin", b"55555")):
        old_file(f"root/{rel}", data)
    os.utime(tmp_path / "root/a/2.bin", ns=(1_700_000_000_123_456_700,) * 2)
    got = [(lf.rel, lf.path, lf.size, lf.mtime_ns) for lf in jobs.walk(tmp_path / "root")]
    assert got == _old_walk(str(tmp_path / "root"))


def test_unreadable_session_folder_stops_the_upload(env, old_file, monkeypatch):
    old_file("TDMS/261101_X/a.bin")
    old_file("TDMS/261102_X/b.bin")

    real = jobs.walk_sub

    def walk_sub(entry, skipped=None):
        if entry.name == "261102_X":
            raise PermissionError("no access")
        return real(entry, skipped)
    monkeypatch.setattr(jobs, "walk_sub", walk_sub)
    with pytest.raises(PermissionError):
        env("upload")
    assert env.mango.objects == {}       # nothing sent from a half-read listing


def test_cleanup_check_lists_sessions_in_parallel_and_reports_unreadable_ones(
        env, old_file, monkeypatch):
    for u in ("s1", "s2", "s3"):
        old_file(f"TDMS/{u}/1.bin", b"1")
        env.mango.objects[f"{C}/{u}/1.bin"] = Obj(b"1")
    real = jobs.unit_files

    def unit_files(path, coll, junk=None):
        if path.endswith("s2"):
            raise PermissionError("no access")
        return real(path, coll, junk)
    monkeypatch.setattr(jobs, "unit_files", unit_files)
    got = {k: v["status"] for k, v in units(env).items()}
    assert got == {"s1": "safe", "s2": "error", "s3": "safe"}


def test_phy_cache_folders_are_skipped_and_reported(env, old_file, tmp_path):
    old_file("TDMS/261101_X/imec0_ks4/spike_times.npy", b"s")
    old_file("TDMS/261101_X/imec0_ks4/.phy/memcache/a/output.pkl", b"c")
    old_file("TDMS/261101_X/imec0_ks4/.phy/spikes_per_cluster.pkl", b"c")
    old_file("TDMS/.phy/top.pkl", b"c")
    res = env("upload")
    assert sorted(env.mango.objects) == [C + "/261101_X/imec0_ks4/spike_times.npy"]
    skipped = sorted(e["path"] for e in env.events
                     if e["type"] == "result" and e["status"] == "skipped")
    assert skipped == sorted([str(tmp_path / "TDMS" / ".phy"),
                              str(tmp_path / "TDMS/261101_X/imec0_ks4/.phy")])
    assert res["spike_times.npy"]["status"] == "uploaded"
    # Clean up judges the session without its cache, and leaves the cache on disk
    assert units(env)["261101_X"]["status"] == "safe"
    env("cleanup_delete", where="local", paths=[str(tmp_path / "TDMS/261101_X")])
    assert not (tmp_path / "TDMS/261101_X/imec0_ks4/spike_times.npy").exists()
    assert (tmp_path / "TDMS/261101_X/imec0_ks4/.phy/spikes_per_cluster.pkl").exists()


def _mixed_up(env, old_file):
    """X2's folder first held X1's files; the PC was corrected, ManGO was not."""
    old_file("TDMS/261101_X1/x1.bin", b"one")
    old_file("TDMS/261101_X2/x2.bin", b"two")
    for rel, d in (("261101_X1/x1.bin", b"one"), ("261101_X2/x1.bin", b"one"),
                   ("261101_X2/x2.bin", b"two"), ("261101_X2/lost.bin", b"only")):
        env.mango.objects[f"{C}/{rel}"] = Obj(d)
        env.mango.chksum(f"{C}/{rel}")


def extras(env):
    return {e["path"][len(C) + 1:]: e["also"][len(C) + 1:] for e in env.events
            if e["type"] == "result" and e["status"] == "extra"}


def test_extra_files_on_mango_are_reported_and_never_removed_unasked(env, old_file):
    _mixed_up(env, old_file)
    before = set(env.mango.objects)
    want = {"261101_X2/x1.bin": "261101_X1/x1.bin", "261101_X2/lost.bin": ""}
    for preview in (True, False):
        env("upload", preview=preview)
        assert extras(env) == want
    assert set(env.mango.objects) == before and env.mango.trash == {}


def test_what_is_not_an_extra(env, old_file, tmp_path):
    old_file("TDMS/261101_X/A.bin", b"a")
    (tmp_path / "TDMS/261102_X").mkdir()                    # emptied by hand
    old_file("TDMS/261103_X/.phy/c.pkl", b"c")              # Clean up left only the cache
    for rel in ("261101_X/a.bin", "261101_X/Thumbs.db", "261101_X/k/.phy/c.pkl",
                "261102_X/1.bin", "261103_X/1.bin", "261104_X/1.bin", "loose.bin"):
        env.mango.objects[f"{C}/{rel}"] = Obj(b"a")
    env("upload", preview=True)
    assert extras(env) == {}


def test_two_extras_are_not_each_others_copy(env, old_file):
    old_file("TDMS/261101_X/a.bin", b"a")
    for n in ("p", "q"):
        env.mango.objects[f"{C}/261101_X/{n}.bin"] = Obj(b"same")
        env.mango.chksum(f"{C}/261101_X/{n}.bin")
    env("upload", preview=True)
    assert extras(env) == {"261101_X/p.bin": "", "261101_X/q.bin": ""}


def test_removing_chosen_extras_then_uploads_that_session_again(env, old_file):
    _mixed_up(env, old_file)
    old_file("TDMS/261101_X2/missing.bin", b"new")
    old_file("TDMS/261105_Y/other.bin", b"not asked for")
    wrong, lost = f"{C}/261101_X2/x1.bin", f"{C}/261101_X2/lost.bin"
    both = [[wrong, f"{C}/261101_X1/x1.bin"], [lost, ""]]
    with pytest.raises(PermissionError):
        env("upload", remove=both)              # lost.bin has no other copy
    assert wrong in env.mango.objects and lost in env.mango.objects
    res = env("upload", remove=both, confirm="DELETE")
    assert st(res) == {"x1.bin": "removed", "lost.bin": "removed", "x2.bin": "identical",
                       "missing.bin": "uploaded"}
    assert env.mango.trash == {}
    assert sorted(env.mango.objects) == [f"{C}/261101_X1/x1.bin", f"{C}/261101_X2/missing.bin",
                                         f"{C}/261101_X2/x2.bin"]
    names = next(e["names"] for e in env.events if e["type"] == "steps")
    assert [(e["step"], e["text"]) for e in env.events if e["type"] == "phase"] == list(
        enumerate(names)) and len(names) == 4
    # continuing an interrupted run: what is gone already is not an error
    res = env("upload", remove=[[wrong, f"{C}/261101_X1/x1.bin"]])
    assert res["x1.bin"]["status"] == "removed"


def test_removal_checks_everything_again(env, old_file, tmp_path):
    _mixed_up(env, old_file)
    wrong, right = f"{C}/261101_X2/x1.bin", f"{C}/261101_X1/x1.bin"
    before = set(env.mango.objects)

    def outcome(remote, also):
        env("upload", remove=[[remote, also]], confirm="DELETE")
        return [e["status"] for e in env.events if e["type"] == "result"
                and e["path"] == remote and e["status"] in ("kept", "removed")]
    env.mango.objects[right].data[:] = b"0ne"        # damaged; registered checksum is stale
    assert outcome(wrong, right) == ["kept"]
    env.mango.objects[right].data[:] = b"one"
    env.mango.objects[right].checksum = env.mango.objects[wrong].checksum
    assert outcome(wrong, f"{C}/gone.bin") == ["kept"]
    assert outcome("/gbiomed/home/OTHER/a.bin", "") == ["kept"]
    assert outcome(f"{C}/261109_X/a.bin", "") == ["kept"]
    f = old_file("TDMS/261101_X2/x1.bin", b"one")    # it is on this PC after all
    assert outcome(wrong, right) == ["kept"]
    f.unlink()
    assert set(env.mango.objects) == before
    assert outcome(wrong, right) == ["removed"]
