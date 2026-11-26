"""Jobs on another machine (hlsort), with that machine played by this PC: the
'SSH' command is a local Python. Checks the detached run, its event file,
following, re-attaching, and the path translation in both directions."""

import json
import os
import subprocess
import sys

import pytest

from mango_sync import remote, remote_client, worker
from mango_sync.core.config import Folder, Settings
from mango_sync.remote_client import Paths

C = "/gbiomed/home/LAB/Data/raw/TDMS"


def test_paths_both_ways():
    p = Paths("Y:\\", "/mnt/haesler_scratch")
    assert p.to_remote("Y:\\preprocessed_data\\ephys_sorted") == \
        "/mnt/haesler_scratch/preprocessed_data/ephys_sorted"
    assert p.to_remote("y:/raw_data") == "/mnt/haesler_scratch/raw_data"
    assert p.to_remote("/gbiomed/home/x") == "/gbiomed/home/x"        # ManGO: untouched
    assert p.to_remote({"folders": ["C:\\elsewhere"]}) == {"folders": ["C:\\elsewhere"]}
    assert p.to_local({"path": "/mnt/haesler_scratch/raw_data/TDMS/a.bin", "n": 3}) == \
        {"path": "Y:\\raw_data\\TDMS\\a.bin", "n": 3}
    assert p.to_local("/mnt/haesler_scratchy/x") == "/mnt/haesler_scratchy/x"
    assert p.unreachable({"folders": ["Y:\\raw_data", "C:\\Users\\me\\TDMS"],
                          "collection": "/gbiomed/x"}) == ["C:\\Users\\me\\TDMS"]
    q = Paths(r"Z:\haesler_scratch", "/mnt/haesler_scratch")
    assert q.to_remote(r"Z:\haesler_scratch\raw_data") == "/mnt/haesler_scratch/raw_data"
    assert q.unreachable(r"Z:\other\x") == [r"Z:\other\x"]


class Out:
    def __init__(self):
        self.events = []

    def write(self, line):
        self.events.append(json.loads(line))

    def flush(self):
        pass

    def results(self):
        return {os.path.basename(e["path"]): e for e in self.events if e["type"] == "result"}


@pytest.fixture
def machine(tmp_path, monkeypatch, old_file):
    """A 'remote' scratch drive at tmp/real, seen by 'this PC' as Q:\\scratch."""
    real = tmp_path / "real"
    (real / "raw_data").mkdir(parents=True)
    old_file("real/pc/TDMS/261101_X/a.bin", b"aaa")
    old_file("real/pc/TDMS/261101_X/sub/b.bin", b"bb")
    old_file("real/pc/TDMS/261102_Y/c.bin", b"c")
    s = Settings(user_name="u0", server_root="/gbiomed/home/LAB/Data",
                 scratch_root="Q:\\scratch", remote_scratch=real.as_posix(),
                 folders=[Folder("Q:\\scratch\\pc\\TDMS", C)])
    monkeypatch.setattr(remote_client, "remote_argv",
                        lambda settings, args: [sys.executable, "-m", "mango_sync.remote",
                                                *args])
    monkeypatch.setattr(remote_client, "ensure_code", lambda settings, emit: None)
    monkeypatch.setattr(remote_client, "RETRY_SECONDS", 0)
    return s, real


def test_job_runs_there_with_translated_paths_and_can_be_followed_again(machine):
    s, real = machine
    out = Out()
    job = {"kind": "scratch_copy", "params": {"sessions": ["261101_X"]}}
    code = remote_client.start(job, out, s)
    assert code == worker.EXIT_OK
    assert (real / "raw_data/TDMS/261101_X/sub/b.bin").read_bytes() == b"bb"
    assert not (real / "raw_data/TDMS/261102_Y").exists()
    res = out.results()
    assert {k: v["status"] for k, v in res.items()} == {"a.bin": "copied", "b.bin": "copied"}
    assert res["a.bin"]["path"] == "Q:\\scratch\\pc\\TDMS\\261101_X\\a.bin"   # local view
    assert res["a.bin"]["remote"] == "Q:\\scratch\\raw_data\\TDMS\\261101_X\\a.bin"
    run_id = next(e["id"] for e in out.events if e["type"] == "remote")
    # the window's history on this PC has it too
    hist = os.listdir(worker.history_dir())
    assert f"{run_id}_scratch_copy.jsonl" in hist

    again = Out()
    assert remote_client.attach(run_id, again, s, "scratch_copy", job["params"]) == 0
    assert [e for e in again.events if e["type"] != "remote"] == \
        [e for e in out.events if e["type"] != "remote"]

    runs = remote_client.list_runs(s)
    assert runs[0]["id"] == run_id and runs[0]["state"] == "ended" and runs[0]["code"] == 0
    assert runs[0]["params"] == {"sessions": ["261101_X"]}


def test_paths_this_pc_cannot_reach_are_refused(machine):
    s, _ = machine
    out = Out()
    job = {"kind": "upload", "params": {"source": "scratch", "folders": ["C:\\Users\\x\\TDMS"]}}
    assert remote_client.start(job, out, s) == worker.EXIT_FAILED
    assert "not on the scratch drive" in out.events[-1]["reason"]


def test_a_run_whose_process_vanished_is_reported(tmp_path):
    d = remote.run_dir("20260101_000000_dead00")
    os.makedirs(d)
    with open(os.path.join(d, "job.json"), "w") as fh:
        json.dump({"kind": "upload", "params": {}}, fh)
    with open(os.path.join(d, "events.jsonl"), "w") as fh:
        fh.write(json.dumps({"type": "phase", "text": "Uploading", "step": 1}) + "\n")
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    with open(os.path.join(d, "pid"), "w") as fh:
        fh.write(str(p.pid))
    assert remote.state("20260101_000000_dead00") == "lost"
    r = subprocess.run([sys.executable, "-m", "mango_sync.remote", "follow",
                        "20260101_000000_dead00", "0"], capture_output=True, text=True)
    events = [json.loads(x) for x in r.stdout.splitlines()]
    assert [e["type"] for e in events] == ["phase", "failed", "remote_end"]
    assert "stopped unexpectedly" in events[1]["reason"]


def test_run_ids_cannot_leave_the_runs_folder():
    for bad in ("../x", "a/b", "", "..", "x" * 80):
        with pytest.raises(ValueError):
            remote.run_dir(bad)
