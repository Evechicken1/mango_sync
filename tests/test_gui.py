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
    assert d.params()["sessions"] == sorted(d.chosen())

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


def test_overview_grid_ticks_and_folders_for_download(app, tmp_path):
    from mango_sync.core.config import Settings
    from mango_sync.gui.app import MainWindow
    from mango_sync.gui.pages import DownloadPage
    s = Settings(user_name="u0", scratch_root=str(tmp_path), download_target=str(tmp_path),
                 download_types=["TDMS", "FLIR"])
    w = MainWindow(s)
    d = next(p for p in w.pages if isinstance(p, DownloadPage))
    d._set_found({"261101_XT040": ["TDMS", "FLIR"], "261101_XT041": ["TDMS"],
                  "261102_XT040": ["FLIR"], "261101_XT040_g0": ["ephys"],
                  "261101_XT040_2_g0": ["ephys"], "test_fin": ["TDMS"]})
    g = d.grid
    assert g.days == ["261102", "261101"] and g.animals == ["XT040", "XT041"]
    assert g.types == ["ephys", "FLIR", "TDMS"]
    cell = g.item(1, 0)                                  # 261101, XT040
    assert cell.data(g.KEY) == "261101_XT040"
    assert cell.data(g.TYPES) == ["FLIR", "TDMS", "ephys"]
    assert g.item(0, 1).data(g.KEY) is None              # XT041 not on 261102
    d._view(1)
    assert "test_fin" in d.legend.text() and "<b>EP</b> ephys" in d.legend.text()
    # types to download: as in the settings at first
    assert {t: b.isChecked() for t, b in d.type_boxes.items()} ==         {"ephys": False, "FLIR": True, "TDMS": True}
    g._cell(1, 0)                                        # click: ticks it
    assert d.chosen() == ["261101_XT040"] and g.ticked == {"261101_XT040"}
    g._line(col=0)                                       # the XT040 column: both days
    assert sorted(d.chosen()) == ["261101_XT040", "261102_XT040"]
    g._line(col=0)                                       # again: all ticked -> untick
    assert d.chosen() == []
    g._line(row=1)                                       # the day 261101
    assert sorted(d.chosen()) == ["261101_XT040", "261101_XT041"]
    d.type_boxes["ephys"].setChecked(True)
    d.type_boxes["FLIR"].setChecked(False)
    p = d.params()
    assert s.download_types == ["ephys", "TDMS"]          # remembered for next time
    assert sorted(map(tuple, p["folders"])) == [
        ("TDMS", "261101_XT040"), ("TDMS", "261101_XT041"),
        ("ephys", "261101_XT040_2_g0"), ("ephys", "261101_XT040_g0")]
    d.find.setText("XT041")
    assert [g.isColumnHidden(c) for c in range(2)] == [True, False]
    assert [g.isRowHidden(r) for r in range(2)] == [True, False]


def test_without_types_in_the_settings_all_but_ephys_are_ticked(app, tmp_path):
    from mango_sync.core.config import Settings
    from mango_sync.gui.app import MainWindow
    from mango_sync.gui.pages import DownloadPage
    w = MainWindow(Settings(user_name="u0", scratch_root=str(tmp_path), download_types=[]))
    d = next(p for p in w.pages if isinstance(p, DownloadPage))
    d._set_found({"261101_XT040": ["TDMS", "FLIR"], "261101_XT040_g0": ["ephys"]})
    assert {t: b.isChecked() for t, b in d.type_boxes.items()} ==         {"ephys": False, "FLIR": True, "TDMS": True}


def test_closing_the_window_leaves_a_job_on_hlsort_running(app, tmp_path, monkeypatch):
    from mango_sync.core.config import Settings
    from mango_sync.gui import app as appmod
    from mango_sync.gui.app import MainWindow

    class FakeJob:
        remote, remote_id = True, "20261126_150000_abcdef"

        def __init__(self):
            self.calls = []
            self.process = type("P", (), {"waitForFinished": lambda self, ms: True})()

        def detach(self):
            self.calls.append("detach")

        def stop(self):
            self.calls.append("stop")

    w = MainWindow(Settings(user_name="u0", scratch_root=str(tmp_path)))
    job = FakeJob()
    w.queue.current = job
    w.close()
    assert job.calls == ["detach"]                   # followed no more, never stopped

    asked = []
    monkeypatch.setattr(appmod.QMessageBox, "question",
                        lambda *a: (asked.append(a[2]), appmod.QMessageBox.Yes)[1])
    w2 = MainWindow(Settings(user_name="u0", scratch_root=str(tmp_path)))
    job2 = FakeJob()
    w2.queue.current, w2.queue.waiting = job2, [object()]
    w2.close()
    assert job2.calls == ["detach"] and "keeps running" in asked[0]
    assert w2.queue.waiting == []
