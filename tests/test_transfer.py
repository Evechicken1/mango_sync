import os
import random

import pytest
from fake_mango import FakeMango, Obj
from irods.exception import NetworkException

from mango_sync.core import transfer as T
from mango_sync.core.connection import Connection, OutageTooLong, is_network_error
from mango_sync.core.verify import Verifier

MB = 1 << 20
R = "/z/home/a.bin"


@pytest.fixture
def mango(monkeypatch):
    monkeypatch.setattr(T, "BLOCK", MB)
    monkeypatch.setattr(T, "REWIND", 2 * MB)
    monkeypatch.setattr(T, "LOCK_STEP", 0)
    return FakeMango()


def make(mango, patience=60):
    conn = Connection(patience, 0, 5, mango.opener)
    bar, j = [], T.Journal()
    v = Verifier(conn)
    return T.Uploader(conn, v, j, bar.append), T.Downloader(conn, v, j, bar.append), bar, j


def data(n=10):
    return random.Random(n).randbytes(n * MB + 123)


def parts(m):
    return [p for p in m.objects if T.is_part(p)]


def test_plain_upload(mango, old_file):
    f = old_file("a.bin", data())
    up, _, bar, j = make(mango)
    up.upload(str(f), R)
    assert bytes(mango.objects[R].data) == data() and not parts(mango) and not j.data
    assert sum(bar) == f.stat().st_size


def test_empty_file(mango, old_file):
    make(mango)[0].upload(str(old_file("a.bin", b"")), R)
    assert mango.objects[R].data == b""


def test_drops_resume_without_restarting(mango, old_file):
    f = old_file("a.bin", data())
    mango.drop_at, mango.down_calls = [6 * MB, 9 * MB], 3
    up, _, bar, _ = make(mango)
    up.upload(str(f), R)
    assert bytes(mango.objects[R].data) == data()
    assert mango.total_written < 16 * MB            # 10 + two short steps back
    assert sum(bar) == f.stat().st_size             # the bar ends at exactly 100 %
    assert not any(x[0] == "unlink" for x in mango.log)


def test_resume_in_a_new_process(mango, old_file):
    f = old_file("a.bin", data())
    mango.drop_at, mango.down_calls = [6 * MB], 99999
    with pytest.raises(OutageTooLong):
        make(mango, patience=0)[0].upload(str(f), R)
    assert R not in mango.objects and len(parts(mango)) == 1
    mango.down_calls, before = 0, mango.total_written
    make(mango)[0].upload(str(f), R)                # new journal object, read from disk
    assert bytes(mango.objects[R].data) == data()
    assert mango.total_written - before < 7 * MB and not parts(mango)


def test_local_file_changed_between_runs_starts_over(mango, old_file):
    f = old_file("a.bin", data())
    mango.drop_at, mango.down_calls = [6 * MB], 99999
    with pytest.raises(OutageTooLong):
        make(mango, 0)[0].upload(str(f), R)
    mango.down_calls = 0
    f.write_bytes(data(11))
    before = mango.total_written
    make(mango)[0].upload(str(f), R)
    assert mango.total_written - before < 12 * MB   # one clean upload, no mixture first
    assert bytes(mango.objects[R].data) == data(11) and not parts(mango)


def test_locked_part_then_released(mango, old_file):
    mango.drop_at, mango.locked_opens = [6 * MB], 3
    make(mango)[0].upload(str(old_file("a.bin", data())), R)
    assert bytes(mango.objects[R].data) == data()


def test_part_locked_forever_uses_a_new_part(mango, old_file, monkeypatch):
    monkeypatch.setattr(T, "LOCK_WAIT", 0.05)
    mango.drop_at, mango.locked_opens = [6 * MB], 10 ** 9
    make(mango)[0].upload(str(old_file("a.bin", data())), R)
    assert bytes(mango.objects[R].data) == data()


def test_existing_file_is_never_touched(mango, old_file):
    mango.objects[R] = Obj(b"precious")
    with pytest.raises(T.Conflict):
        make(mango)[0].upload(str(old_file("a.bin", data())), R)
    assert mango.objects[R].data == b"precious" and not mango.total_written


def test_file_appearing_during_upload_is_not_overwritten(mango, old_file):
    up, *_ = make(mango)
    original = up._check_part

    def check(local, part):
        mango.objects[R] = Obj(b"from another PC")
        return original(local, part)
    up._check_part = check
    with pytest.raises(T.Conflict):
        up.upload(str(old_file("a.bin", data())), R)
    assert mango.objects[R].data == b"from another PC" and not parts(mango)


def test_approved_replace_goes_to_trash(mango, old_file):
    mango.objects[R] = Obj(b"old")
    make(mango)[0].upload(str(old_file("a.bin", b"new")), R, replace=True)
    assert mango.objects[R].data == b"new" and mango.trash[R].data == b"old"
    assert ("unlink", R, True) not in mango.log


def test_corruption_on_the_way_is_caught(mango, old_file):
    real, n = mango.open, []

    def corrupting(path, mode, **k):
        h = real(path, mode, **k)
        if mode == "w" and not n:
            n.append(1)
            w = h.raw.write
            h.raw.write = lambda b: w(b"\0" * len(b))
        return h
    mango.open = corrupting
    make(mango)[0].upload(str(old_file("a.bin", data())), R)
    assert bytes(mango.objects[R].data) == data()


def test_corruption_twice_fails_and_leaves_nothing(mango, old_file):
    up, *_ = make(mango)
    up._check_part = lambda local, part: (False, "content differs")
    with pytest.raises(T.VerifyFailed):
        up.upload(str(old_file("a.bin", data())), R)
    assert R not in mango.objects and not parts(mango)


def test_download_resumes(mango, tmp_path):
    mango.objects[R] = Obj(data())
    mango.drop_at, mango.down_calls = [6 * MB], 2
    out = tmp_path / "d" / "a.bin"
    _, down, bar, j = make(mango)
    down.download(R, str(out))
    assert out.read_bytes() == data() and mango.total_read < 11 * MB
    assert sum(bar) == len(data()) and os.listdir(out.parent) == ["a.bin"] and not j.data


def test_download_never_overwrites(mango, tmp_path):
    mango.objects[R] = Obj(data())
    out = tmp_path / "a.bin"
    out.write_bytes(b"mine")
    with pytest.raises(T.Conflict):
        make(mango)[1].download(R, str(out))
    assert out.read_bytes() == b"mine"


def test_download_part_of_an_older_version_is_not_continued(mango, tmp_path):
    mango.objects[R] = Obj(data())
    mango.drop_at, mango.down_calls = [6 * MB], 99999
    out = tmp_path / "a.bin"
    with pytest.raises(OutageTooLong):
        make(mango, 0)[1].download(R, str(out))
    mango.down_calls = 0
    mango.objects[R] = Obj(data(12))
    before = mango.total_read
    make(mango)[1].download(R, str(out))
    assert out.read_bytes() == data(12) and mango.total_read - before < 13 * MB


def test_corrupted_download_is_caught(mango, tmp_path):
    mango.objects[R] = Obj(data())
    mango.chksum(R)
    good, mango.objects[R].data = mango.objects[R].data, bytearray(len(data()))
    out = tmp_path / "a.bin"
    with pytest.raises(T.VerifyFailed):
        make(mango)[1].download(R, str(out))
    assert os.listdir(tmp_path) == ["state"]        # neither a file nor a part is left
    mango.objects[R].data = good
    make(mango)[1].download(R, str(out))
    assert out.read_bytes() == data()


def test_copy_file(tmp_path, old_file):
    src, dst = old_file("s.bin", data(2)), tmp_path / "z" / "s.bin"
    T.copy_file(str(src), str(dst))
    assert dst.read_bytes() == data(2) and dst.stat().st_mtime == src.stat().st_mtime
    src.write_bytes(b"other")
    with pytest.raises(T.Conflict):
        T.copy_file(str(src), str(dst))


def test_wrapped_drop_is_recognised():
    try:
        try:
            raise NetworkException("x")
        except NetworkException as e:
            raise RuntimeError("parallel put failed") from e
    except RuntimeError as e:
        assert is_network_error(e)
    assert not is_network_error(RuntimeError("other"))
