"""The drop scenarios on a real (throwaway) iRODS server; see tests/README.md."""

import json
import os
import random
import subprocess
import sys
import threading
import time
import uuid

import pytest

if not os.environ.get("MANGO_TEST_IRODS"):
    pytest.skip("set MANGO_TEST_IRODS=1 to use the test server", allow_module_level=True)

import irods.client_configuration as cc
import irods.keywords as kw
from dropproxy import DropProxy
from irods.session import iRODSSession

from mango_sync import worker
from mango_sync.core import jobs, transfer as T
from mango_sync.core.config import Folder, Settings

cc.data_objects.allow_redirect = False
HOME = "/tempZone/home/tester"
MB = 1 << 20


def opener(port):
    def open_(timeout):
        s = iRODSSession(host="127.0.0.1", port=port, user="tester", password="testerpw",
                         zone="tempZone")
        s.connection_timeout = min(timeout, 20)
        return s
    return open_


@pytest.fixture
def lab(tmp_path):
    px, root = DropProxy(), f"{HOME}/{uuid.uuid4().hex[:8]}"
    s = Settings(user_name="tester", zone="tempZone", server_root=root,
                 folders=[Folder(str(tmp_path / "TDMS"), root + "/raw/TDMS")],
                 scratch_root="", download_target=str(tmp_path / "dl"),
                 download_types=["TDMS"], outage_minutes=2)
    events = []

    def run(kind, port=None, **params):
        events.clear()
        ctx = jobs.Context(s, lambda t, **f: events.append({"type": t, **f}),
                           opener(port or px.port), retry_wait=1)
        try:
            jobs.JOBS[kind](ctx, **params)
        finally:
            ctx.close()
        return {os.path.basename(e["path"]): e["status"] for e in events
                if e["type"] == "result"}
    run.px, run.settings, run.events, run.root = px, s, events, root
    run.direct = opener(1247)(20)
    run.notes = lambda: " ".join(e["text"] for e in events if e["type"] == "note")
    yield run
    px.heal()


def big(old_file, mb, name="TDMS/261101_X/a.bin"):
    return old_file(name, random.Random(mb).randbytes(mb * MB))


def test_upload_download_round_trip(lab, old_file, tmp_path):
    a, b = big(old_file, 50), big(old_file, 1, "TDMS/261101_X/sub/b.bin")
    big(old_file, 0, "TDMS/261101_X/empty.bin")
    assert set(lab("upload").values()) == {"uploaded"}
    assert set(lab("upload").values()) == {"identical"}
    assert set(lab("download", sessions=["261101_X"]).values()) == {"downloaded"}
    assert (tmp_path / "dl/TDMS/261101_X/a.bin").read_bytes() == a.read_bytes()
    assert (tmp_path / "dl/TDMS/261101_X/sub/b.bin").read_bytes() == b.read_bytes()
    lab("list_sessions")
    assert next(e for e in lab.events if e["type"] == "sessions")["sessions"] == {
        "261101_X": ["TDMS"]}


@pytest.mark.parametrize("mode,outage", [("down", 4), ("freeze", 40)])
def test_upload_survives_a_drop_and_resumes(lab, old_file, mode, outage):
    f = big(old_file, 300)
    lab.px.arm(200 * MB, mode)
    threading.Timer(outage, lab.px.heal).start()
    t = time.monotonic()
    assert lab("upload") == {"a.bin": "uploaded"}
    waits = [e for e in lab.events if e["type"] == "waiting"]
    print(f"\n[{mode}] {time.monotonic() - t:.0f}s, {len(waits)} waits, "
          f"{lab.px.up / MB:.0f} MB sent in total; {lab.notes()}")
    assert waits and lab.px.up < 420 * MB           # 300 + step back, not 200 + 300
    remote = lab.root + "/raw/TDMS/261101_X/a.bin"
    chk = lab.direct.data_objects.chksum(remote, **{kw.FORCE_CHKSUM_KW: ""})
    assert chk == "sha2:" + T.hash_file(str(f))["sha256"]
    coll = lab.direct.collections.get(remote.rsplit("/", 1)[0])
    assert [o.name for o in coll.data_objects] == ["a.bin"]     # no part left behind


def test_upload_resumes_after_the_process_is_killed(lab, old_file):
    big(old_file, 400)
    env = dict(os.environ,
               MANGO_TEST_LOGIN=f"127.0.0.1:{lab.px.port}:tester:testerpw:tempZone",
               PYTHONPATH=os.path.join(os.path.dirname(__file__), "..", "src"))
    code = ("import irods.client_configuration as c; c.data_objects.allow_redirect=False;"
            "from mango_sync.worker import main; main()")
    p = subprocess.Popen([sys.executable, "-B", "-c", code], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True, env=env)
    p.stdin.write(json.dumps({"kind": "upload", "params": {},
                              "settings": lab.settings.to_dict()}) + "\n")
    p.stdin.flush()
    for line in p.stdout:
        e = json.loads(line)
        if e["type"] == "progress" and e["done"] > 150 * MB:
            break
    p.kill()
    p.wait()
    assert worker.read_unfinished()["kind"] == "upload" and T.Journal().data
    assert lab("upload", port=1247) == {"a.bin": "uploaded"}
    print("\n[killed]", lab.notes())
    assert "continuing at" in lab.notes()


def test_download_survives_a_drop(lab, old_file, tmp_path):
    f = big(old_file, 300)
    lab("upload", port=1247)

    def cut():
        lab.px.mode = "down"
        lab.px.kill()
    threading.Timer(0.6, cut).start()
    threading.Timer(5, lab.px.heal).start()
    assert lab("download", sessions=["261101_X"]) == {"a.bin": "downloaded"}
    print("\n[download]", sum(e["type"] == "waiting" for e in lab.events), "waits")
    assert (tmp_path / "dl/TDMS/261101_X/a.bin").read_bytes() == f.read_bytes()


def test_locked_part_starts_a_new_one(lab, old_file, monkeypatch):
    monkeypatch.setattr(T, "LOCK_WAIT", 2)
    monkeypatch.setattr(T, "LOCK_STEP", 1)
    f = big(old_file, 20)
    remote = lab.root + "/raw/TDMS/261101_X/a.bin"
    lab.direct.collections.create(remote.rsplit("/", 1)[0])
    part = remote + ".deadbeef" + T.PART
    other = opener(1247)(20)
    held = other.data_objects.open(part, "w")
    held.raw.write(b"x" * MB)
    st = os.stat(f)
    T.Journal().set(remote, {"part": part, "size": st.st_size, "acked": MB,
                             "mtime_ns": st.st_mtime_ns, "created": True})
    assert lab("upload") == {"a.bin": "uploaded"}
    assert "stays locked" in lab.notes()
    other.cleanup()


def test_conflict_replace_and_trash(lab, old_file):
    f = big(old_file, 1)
    lab("upload")
    f.write_bytes(b"edited")
    os.utime(f, (1_700_000_001, 1_700_000_001))
    assert lab("upload") == {"a.bin": "conflict"}
    c = next(e for e in lab.events if e.get("status") == "conflict")
    assert c["remote_size"] == MB and c["local_size"] == 6 and c["remote_date"]
    assert lab("upload", replace=[[c["path"], c["remote"]]]) == {"a.bin": "replaced"}
    assert lab.direct.data_objects.get(c["remote"]).size == 6
    trash = c["remote"].replace("/tempZone/home/", "/tempZone/trash/home/")
    old = lab.direct.collections.get(trash.rsplit("/", 1)[0]).data_objects
    assert [o.size for o in old] == [MB]


def test_cleanup_end_to_end(lab, old_file):
    f = big(old_file, 5)
    lab("upload")
    lab("cleanup_check", where="local")
    u = next(e for e in lab.events if e["type"] == "units")["units"]
    assert [(x["name"], x["status"]) for x in u] == [("261101_X", "safe")]
    gone = []
    res = lab("cleanup_delete", where="local", paths=[str(f.parent)],
              trash=lambda p: (gone.append(p), os.remove(p)))
    assert res == {"261101_X": "recycled"} and not f.parent.exists() and len(gone) == 1
