"""The window's progress display, driven by job events (no screen needed)."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from mango_sync.gui import widgets  # noqa: E402
from mango_sync.gui.pages import job_title  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def feed(p, events):
    for t, e in events:
        p.event_(e, t)


def test_steps_title_file_line_and_outcome(app, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(widgets.time, "monotonic", lambda: clock[0])
    p = widgets.Progress()
    p.begin("Starting", job_title("upload", {"preview": True, "source": "scratch"}))
    assert "Preview of the upload from the scratch drive" in p.title.text()
    assert "nothing is sent" in p.title.text()
    feed(p, [(0, {"type": "steps", "names": ["Comparing with ManGO"]}),
             (0, {"type": "phase", "text": "Comparing with ManGO", "step": 0})]
         + [(k, {"type": "progress", "done": k, "total": 20, "unit": "folders",
                 "listed": 10 * k, "stage": "listing", "name": rf"Y:\pre\eph\s{k}"})
            for k in range(11)])
    step = p.steps[0]
    assert step.state == "active" and step.bar.value() == 500
    assert "10 of 20 folders, 100 files found, about 10 s left" in step.label.text()
    assert "<b>s10</b>" in p.file.text() and "listing" in p.file.text()
    clock[0] = 185
    p._show_title()
    assert "running for 3 min 05 s" in p.title.text()
    p.end("warn", "Stopped.")
    assert step.state == "stopped" and "took 3 min 05 s" in p.title.text()
    p.end("warn", "Tick at least one folder.")       # a message outside a run
    assert p.steps == [] and p.title.isHidden()


def test_big_file_line_shows_speed_and_no_fake_count(app):
    p = widgets.Progress()
    p.begin("Starting", "Uploading from this PC to ManGO")
    feed(p, [(0, {"type": "steps", "names": ["Uploading"]}),
             (0, {"type": "phase", "text": "Uploading", "step": 0})])
    big = 1000 * 2 ** 20
    for k in range(5):
        p.event_({"type": "progress", "done": k * 10 * 2 ** 20, "total": big, "name": "C:/d/f.bin",
                  "stage": "sending", "file_done": k * 10 * 2 ** 20, "file_total": big}, k)
    assert "10.0 MB/s" in p.file.text() and "(4%)" in p.file.text()
    p.event_({"type": "progress", "done": big, "total": big, "name": "C:/d/f.bin",
              "stage": "checking: ManGO re-reads its copy", "file_done": None,
              "file_total": big}, 9)
    assert "%" not in p.file.text() and "1000.0 MB" in p.file.text()
    p.event_({"type": "done", "totals": {}}, 10)
    p.complete()
    assert p.steps[0].state == "done"


def test_titles():
    assert job_title("upload", {}) == "Uploading from this PC to ManGO"
    assert job_title("upload", {"replace": [[1, 2]]}) == "Replacing 1 file on ManGO"
    assert "nothing is deleted" in job_title("cleanup_check", {"where": "scratch"})
    assert job_title("cleanup_delete", {"paths": ["a", "b"]}) == "Deleting 2 sessions"


def test_window_download_page_modes_ticking_and_hlsort_option(app, tmp_path, old_file):
    from mango_sync.core.config import Folder, Settings
    from mango_sync.gui.app import MainWindow
    from mango_sync.gui.pages import CleanupPage, DownloadPage, UploadPage
    for name in ("261101_XT040", "261101_XT041", "261102_XT040"):
        old_file(f"pc/TDMS/{name}/a.bin")
    (tmp_path / "scr" / "raw_data").mkdir(parents=True)
    s = Settings(user_name="u0", folders=[Folder(str(tmp_path / "pc/TDMS"),
                                                 "/gbiomed/home/HAESLER/Data/raw/TDMS")],
                 scratch_root=str(tmp_path / "scr"),
                 download_target=str(tmp_path / "scr" / "raw_data"))
    w = MainWindow(s)
    assert [w.nav.item(i).text() for i in range(w.nav.count())] == \
        ["Upload", "Download", "Clean up", "History", "Settings"]
    d = next(p for p in w.pages if isinstance(p, DownloadPage))
    d.refresh()
    assert d.kind == "download" and d.start_btn.text() == "Download"
    assert d.on_hlsort.isEnabled()                  # target is on the scratch drive
    d.target.set(str(tmp_path / "elsewhere"))
    assert not d.on_hlsort.isEnabled()
    d.target.set("")
    assert not d.on_hlsort.isEnabled()
    d.target.set(str(tmp_path / "elsewhere"))
    d.set_mode("local")
    assert d.kind == "scratch_copy" and d.start_btn.text() == "Copy"
    assert d.target.text() == s.scratch_raw or d.target.text() == str(tmp_path / "elsewhere")
    assert not d.on_hlsort.isEnabled()              # copying from this PC runs here
    names = sorted(i.data(0x0100) for i in d._items())
    assert names == ["261101_XT040", "261101_XT041", "261102_XT040"]
    d._tick_group(d.animal, "animal", d.animal.findData("XT040"))
    assert sorted(d.chosen()) == ["261101_XT040", "261102_XT040"]
    d._tick(False)
    d._tick_group(d.day, "day", d.day.findData("261101"))
    assert sorted(d.chosen()) == ["261101_XT040", "261101_XT041"]
    assert d.params()["sessions"] == d.chosen()

    u = next(p for p in w.pages if isinstance(p, UploadPage))
    u.refresh()
    assert not u.on_hlsort.isEnabled()
    u.source.setCurrentIndex(u.source.findData("scratch"))
    assert u.on_hlsort.isEnabled()
    c = next(p for p in w.pages if isinstance(p, CleanupPage))
    c.where.setCurrentIndex(c.where.findData("scratch"))
    assert c.on_hlsort.isEnabled()
    s.remote_host = ""
    c.update_hlsort()
    assert c.on_hlsort.isHidden()
