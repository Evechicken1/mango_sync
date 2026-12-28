"""Main window."""

import sys

from PySide6.QtCore import QProcess, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QListWidget, QMainWindow, QMessageBox,
    QStackedWidget, QVBoxLayout, QWidget,
)

from .. import worker
from ..core import config
from .pages import (
    CleanupPage, DownloadPage, HistoryPage, ScratchPage, SettingsPage, UploadPage,
)
from .runner import Job, PortCheck, Queue
from .widgets import ACCESS_URL, LoginPanel, button, label, light_look, set_look
from .wizard import SetupWizard

PAGE_OF = {"upload": 0, "download": 1, "scratch_copy": 2}


class MainWindow(QMainWindow):
    def __init__(self, settings):
        super().__init__()
        self.settings, self.queue = settings, Queue(self)
        self.setWindowTitle("ManGO Sync")
        self.resize(1120, 760)
        self.pages = [UploadPage(self), DownloadPage(self), ScratchPage(self),
                      CleanupPage(self), HistoryPage(self), SettingsPage(self)]
        self.stack = QStackedWidget()
        for p in self.pages:
            self.stack.addWidget(p)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.addItems(["Upload", "Download", "Scratch copy", "Clean up", "History",
                           "Settings"])
        self.nav.currentRowChanged.connect(self._go)

        self.net, self.login = label("", "small"), label("", "small")
        self.access_btn = button("Log in to the network", lambda: QDesktopServices.openUrl(
            QUrl(ACCESS_URL)), "link")
        self.login_btn = button("Log in to ManGO", lambda: self.ask_login(None), "link")
        self.running = label("", "small")
        side = QWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(210)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 14)
        sv.addWidget(label("ManGO Sync", "brand"))
        sv.addWidget(self.nav, 1)
        for w in (self.running, self.net, self.access_btn, self.login, self.login_btn):
            w.setContentsMargins(16, 0, 8, 0)
            sv.addWidget(w)
        self.update_job, self.update_ready, self.updated = None, False, False
        self.update_btn = button("Update ManGO Sync", self.update_app)
        self.update_text = label("", "small")
        self.update_text.hide()
        uv = QVBoxLayout()
        uv.setContentsMargins(16, 10, 16, 0)
        uv.addWidget(self.update_btn)
        uv.addWidget(self.update_text)
        sv.addLayout(uv)

        self.resume_bar = QFrame()
        self.resume_bar.setObjectName("card")
        self.resume_text = label("", "warn", False)
        rb = QHBoxLayout(self.resume_bar)
        rb.addWidget(self.resume_text, 1)
        rb.addWidget(button("Dismiss", self._dismiss))
        rb.addWidget(button("Continue", self._resume, "primary"))
        right = QWidget()
        right.setObjectName("page")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(self.resume_bar)
        rv.addWidget(self.stack, 1)

        body = QWidget()
        h = QHBoxLayout(body)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        h.addWidget(side)
        h.addWidget(right, 1)
        self.setCentralWidget(body)

        self.queue.changed.connect(self._queue_changed)
        self.port = PortCheck(self)
        self.port.result.connect(self._net)
        self.net_ok, self.login_job = None, None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check_network)
        self.set_login(None)
        self._queue_changed()
        self.update_unfinished()
        self.nav.setCurrentRow(0)

    def begin_checks(self):
        self.timer.start(60_000)
        self.check_network()
        self.update_timer = QTimer(self)
        self.update_timer.timeout.connect(self.check_update)
        self.update_timer.start(6 * 3600 * 1000)
        self.check_update()

    # --- navigation -------------------------------------------------------
    def _go(self, i):
        self.stack.setCurrentIndex(i)
        self.pages[i].refresh()

    def run_wizard(self):
        if self.queue.current:
            QMessageBox.information(self, "Setup", "Wait until the transfer is finished.")
            return
        w = SetupWizard(config.Settings.from_dict(self.settings.to_dict()), self)
        if w.exec():
            self.settings = w.settings
            self.pages[self.stack.currentIndex()].refresh()
            self.check_network()

    # --- status -----------------------------------------------------------
    def check_network(self):
        self.port.start(self.settings.host, self.settings.port)

    def _net(self, ok):
        set_look(self.net, "ok" if ok else "bad",
                 "● Network connected" if ok else "● ManGO cannot be reached")
        self.access_btn.setVisible(not ok)
        came_back, self.net_ok = ok and not self.net_ok, ok
        if came_back and self.login_job is None:
            self._check_login()

    def _check_login(self):
        self.login_job = Job("check_login", {}, self.settings, self)

        def finished(code):
            job, self.login_job = self.login_job, None
            if code == 0:
                self.set_login(True)
            elif code == worker.EXIT_LOGIN:
                self.set_login(False)
            elif job.failure:
                self.login.setToolTip(job.failure["reason"])
        self.login_job.finished.connect(finished)
        self.login_job.start()

    def set_login(self, ok):
        look, text = {True: ("ok", f"● Logged in as {self.settings.user_name}"),
                      False: ("bad", "● Not logged in to ManGO"),
                      None: ("small", "○ Login not checked yet")}[ok]
        set_look(self.login, look, text)
        self.login_btn.setVisible(ok is False)

    def ask_login(self, then):
        self.set_login(False)
        dlg = QDialog(self)
        dlg.setWindowTitle("Log in to ManGO")
        dlg.resize(440, 160)
        v = QVBoxLayout(dlg)
        v.addWidget(label("Log in to continue. A login lasts about a week."))
        panel = LoginPanel(lambda: self.settings)
        panel.logged_in.connect(dlg.accept)
        v.addWidget(panel)
        if dlg.exec():
            self.set_login(True)
            if then:
                then()
        else:
            panel.cancel()

    # --- running and unfinished jobs ---------------------------------------
    def _queue_changed(self):
        names = {"upload": "Uploading", "download": "Downloading",
                 "scratch_copy": "Copying to scratch", "cleanup_check": "Checking",
                 "cleanup_delete": "Cleaning up"}
        previews = {"upload": "Previewing an upload", "download": "Previewing a download",
                    "scratch_copy": "Previewing a copy"}
        c = self.queue.current
        if c and c.params.get("preview"):
            text = f"▶ {previews.get(c.kind, 'Previewing')}"
        else:
            text = f"▶ {names.get(c.kind, '')}" if c else ""
        if self.queue.waiting:
            text += f" ({len(self.queue.waiting)} waiting)"
        set_look(self.running, "warn", text)
        self.update_unfinished()

    def update_unfinished(self):
        job = None if self.queue.current or self.queue.waiting else worker.read_unfinished()
        self.resume_bar.setVisible(job is not None)
        if job:
            name = {"upload": "upload", "download": "download",
                    "scratch_copy": "scratch copy"}.get(job["kind"], "transfer")
            self.resume_text.setText(f"The last {name} was not finished.")

    def _resume(self):
        job = worker.read_unfinished()
        if job:
            i = PAGE_OF[job["kind"]]
            self.nav.setCurrentRow(i)
            self.pages[i].last = job["params"]
            self.pages[i].launch(job["kind"], job["params"])

    def _dismiss(self):
        worker.clear_unfinished()
        self.update_unfinished()

    def closeEvent(self, e):
        if self.queue.current:
            box = QMessageBox(QMessageBox.Question, "ManGO Sync", "A transfer is running. "
                              "Stop it now? You can continue it later.", parent=self)
            stop = box.addButton("Stop and close", QMessageBox.AcceptRole)
            box.addButton("Keep running", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is not stop:
                e.ignore()
                return
            self.queue.waiting.clear()
            self.queue.current.stop()
            self.queue.current.process.waitForFinished(3000)
        if self.update_job is not None:
            if self.update_job.kind == "update_install":
                self._update_note("warn", "Wait until the update is finished.")
                e.ignore()
                return
            self.update_job.stop()
            self.update_job.process.waitForFinished(3000)
        if self.login_job is not None:
            self.login_job.stop()
            self.login_job.process.waitForFinished(3000)
        e.accept()

    # --- update -------------------------------------------------------------
    def check_update(self):
        """In the background: is there a newer version? A failure is not worth a message."""
        if self.update_job is None and not self.updated:
            self._update_job("update_check", lambda job: None)

    def update_app(self):
        if self.updated:
            self._restart()
        elif self.queue.current:
            self._update_note("warn", "Wait until the transfer is finished.")
        elif self.update_job is None or self.update_job.kind == "update_check":
            if self.update_job is not None:
                self.update_job.stop()
                self.update_job = None
            self._update_note("hint", "Updating…")
            self._update_job("update_install",
                             lambda job: self._update_note("bad", job.failure["reason"]
                                                           if job.failure else
                                                           "The update stopped. Try again."))

    def _update_job(self, kind, failed):
        job = self.update_job = Job(kind, {}, self.settings, self)
        self._update_buttons()

        def finished(code):
            if self.update_job is not job:
                return              # replaced by a newer one
            self.update_job = None
            if code:
                failed(job)
            self._update_buttons()
        job.event.connect(lambda e: self._update_event(e) if e["type"] == "update" else None)
        job.finished.connect(finished)
        job.start()

    def _update_event(self, e):
        if "available" in e:
            self.update_ready = e["available"]
        elif e["installed"]:
            self.updated, self.update_ready = True, False
            self._update_note("ok", "Updated. Restart to use the new version.")
            # after this event is handled, so the question does not hold it up
            QTimer.singleShot(0, self._offer_restart)
        else:
            self.update_ready = False
            self._update_note("ok", "Already the newest version.")

    def _update_note(self, look, text):
        for w in (self.update_text, self.pages[5].update_note):
            set_look(w, look, text)
        self.update_text.setVisible(bool(text))

    def _update_buttons(self):
        busy = self.update_job is not None and self.update_job.kind == "update_install"
        text = ("Restart ManGO Sync" if self.updated else
                "Update available" if self.update_ready else "Update ManGO Sync")
        for b in (self.update_btn, self.pages[5].update_btn):
            b.setEnabled(not busy)
            b.setText(text)
        set_look(self.update_btn, "primary" if self.updated or self.update_ready else "")

    def _offer_restart(self):
        if QMessageBox.question(self, "ManGO Sync", "ManGO Sync was updated. Restart it now?"
                                ) == QMessageBox.Yes:
            self._restart()

    def _restart(self):
        if self.queue.current:
            self._update_note("warn", "Wait until the transfer is finished.")
        elif QProcess.startDetached(sys.executable, ["-m", "mango_sync"]):
            self.close()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("ManGO Sync")
    light_look(app)
    settings = config.load()
    if settings is None:
        w = SetupWizard()
        if not w.exec():
            return 0
        settings = w.settings
    win = MainWindow(settings)
    win.show()
    win.begin_checks()
    return app.exec()
