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


def test_download_exact_folders_such_as_ephys_runs(env, tmp_path):
    E = "/gbiomed/home/LAB/Data/raw/ephys"
    env.mango.objects[E + "/261101_X_g0/imec0/a.bin"] = Obj(b"a")
    env.mango.objects[E + "/261101_X_2_g0/b.bin"] = Obj(b"b")
    res = env("download", sessions=["261101_X"], target=str(tmp_path / "dl3"),
              folders=[["ephys", "261101_X_g0"], ["ephys", "261101_X_2_g0"],
                       ["TDMS", "261101_X"]])
    assert (tmp_path / "dl3/ephys/261101_X_g0/imec0/a.bin").read_bytes() == b"a"
    assert (tmp_path / "dl3/ephys/261101_X_2_g0/b.bin").read_bytes() == b"b"
    assert res["261101_X"]["status"] == "missing"        # no TDMS for it


def test_session_names_group_by_day_and_animal():
    assert jobs.session_key("250123_KK152_1_g0") == ("250123", "KK152")
    assert jobs.session_key("261101_XT040") == ("261101", "XT040")
    assert jobs.session_key("test_fin") is None and jobs.session_key("261107") is None
    groups, other = jobs.group_sessions({"261101_XT040": ["TDMS"], "261101_XT040_g0":
                                         ["ephys"], "sweep_XT027": ["ephys"]})
    assert groups == {"261101_XT040": {"TDMS": ["261101_XT040"],
                                       "ephys": ["261101_XT040_g0"]}}
    assert other == ["sweep_XT027"]
