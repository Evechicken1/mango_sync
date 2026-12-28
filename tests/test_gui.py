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
    assert job_title("upload", {"remove": [["a", ""]]}) == (
        "Removing 1 file from ManGO, then uploading again")


def test_extra_files_are_asked_about(app, monkeypatch):
    r, sent, asked = widgets.Results(), [], []
    r.remove.connect(sent.append)
    assert r.extras.isHidden() and r.remove_btn.isHidden()
    base = {"type": "result", "status": "extra", "size": 5, "date": "2026-12-27 19:04",
            "source": "local"}
    r.add(dict(base, path="/z/TDMS/X2/a.bin", also="/z/TDMS/X1/a.bin"))
    r.add(dict(base, path="/z/TDMS/X2/b.bin", also=""))
    assert not r.extras.isHidden() and "2 files are" in r.extra_text.text()
    answer, typed = [widgets.QMessageBox.No], ["no"]
    monkeypatch.setattr(widgets.QInputDialog, "getText",
                        lambda *a: asked.append(a[2]) or (typed[0], True))
    monkeypatch.setattr(widgets.QMessageBox, "question",
                        lambda *a: asked.append(a[2]) or answer[0])
    r._remove()
    assert asked == [] and sent == []            # nothing is ticked beforehand
    r._tick_copies()
    r._remove()
    assert len(asked) == 1 and "WARNING" not in asked[0] and sent == []
    assert "X2/a.bin" in asked[0] and "for good" in asked[0]
    answer[0] = widgets.QMessageBox.Yes
    r._remove()
    assert len(sent.pop()) == 1
    r.extras.item(1, 0).setCheckState(widgets.Qt.Checked)
    r._remove()
    assert "WARNING" in asked[-1] and sent == []     # the only copy: DELETE must be typed
    typed[0] = "DELETE"
    r._remove()
    assert [[e["path"], e["also"]] for e in sent[0]] == [
        ["/z/TDMS/X2/a.bin", "/z/TDMS/X1/a.bin"], ["/z/TDMS/X2/b.bin", ""]]
    r.clear()
    assert r.extras.isHidden()


def _cleanup_page(app, units):
    from types import SimpleNamespace as NS

    from mango_sync.gui.pages import CleanupPage
    page = CleanupPage(NS(settings=None, queue=NS(current=None, waiting=[])))
    page._show([dict({"label": "TDMS", "path": "p/" + n, "files": 2, "bytes": 10, "reason": "",
                      "status": s}, name=n) for n, s in units])
    return page


def test_tick_many_sessions_at_once(app):
    page = _cleanup_page(app, [("261222_KK191", "safe"), ("261227_KK191", "safe"),
                               ("261227_KK193", "safe"), ("261228_KK191", "incomplete")])

    def ticked():
        return sorted(u["name"] for u in page.ticked())
    page.bar.tick(True)
    assert ticked() == ["261222_KK191", "261227_KK191", "261227_KK193"]     # only safe ones
    assert "3 ticked" in page.total.text() and page.delete_btn.isEnabled()
    page.bar.find.setText("kk193")
    page.bar.tick(False)                     # also what the filter hides
    assert ticked() == [] and not page.delete_btn.isEnabled()
    page.bar.tick(True)
    assert ticked() == ["261227_KK193"]      # only what is shown
    page.bar.find.setText("")
    page.bar.tick(False)
    page.units.selectAll()
    space = widgets.QEvent.KeyPress
    from PySide6.QtGui import QKeyEvent
    for want in (3, 0):                      # Space ticks the selected rows, then unticks
        app.sendEvent(page.units, QKeyEvent(space, widgets.Qt.Key_Space,
                                            widgets.Qt.NoModifier, " "))
        assert len(ticked()) == want


def test_deleting_names_the_sessions(app, monkeypatch):
    from mango_sync.gui import pages
    page, asked = _cleanup_page(app, [("261222_KK191", "safe"), ("261227_KK193", "safe")]), []
    monkeypatch.setattr(pages.jobs, "is_fixed_drive", lambda p: True)
    monkeypatch.setattr(pages.QMessageBox, "question",
                        lambda *a: asked.append(a[2]) or pages.QMessageBox.No)
    page.bar.find.setText("KK193")
    page.bar.tick(True)
    page._delete()
    assert "TDMS/261227_KK193" in asked[0] and "KK191" not in asked[0]


def test_update_button_follows_the_update(app, monkeypatch):
    from mango_sync.core.config import Settings
    from mango_sync.gui import app as A
    started, asked = [], []

    class FakeJob(widgets.Job):
        def start(self):
            started.append(self)
    monkeypatch.setattr(A, "Job", FakeJob)
    monkeypatch.setattr(A.QMessageBox, "question", lambda *a: asked.append(a[2]))
    w = A.MainWindow(Settings())
    w.check_update()
    started[0].event.emit({"type": "update", "available": True})
    started[0].finished.emit(0)
    assert w.update_btn.text() == "Update available" and w.update_btn.objectName() == "primary"
    w.queue.current = object()
    w.update_app()
    assert len(started) == 1 and "transfer" in w.update_text.text()
    w.queue.current = None
    w.update_app()
    assert started[1].kind == "update_install" and not w.update_btn.isEnabled()
    started[1].failure = {"reason": "GitHub cannot be reached"}
    started[1].finished.emit(1)
    assert "cannot be reached" in w.update_text.text() and w.update_btn.isEnabled()
    w.update_app()
    started[2].event.emit({"type": "update", "installed": True})
    started[2].finished.emit(0)
    app.processEvents()
    assert asked and w.update_btn.text() == "Restart ManGO Sync"
    ran = []
    monkeypatch.setattr(A.QProcess, "startDetached", lambda *a: ran.append(a) or True)
    w.update_app()
    assert ran[0][1] == ["-m", "mango_sync"] and len(started) == 3
