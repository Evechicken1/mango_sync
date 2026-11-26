"""Main window."""

import json
import os
import sys

from PySide6.QtCore import QProcess, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QListWidget, QMainWindow, QMessageBox,
    QStackedWidget, QVBoxLayout, QWidget,
)

from .. import worker
from ..core import config
from .pages import job_title
from .pages import (
    CleanupPage, DownloadPage, HistoryPage, SettingsPage, UploadPage,
)
from .runner import Job, PortCheck, Queue, python_exe
from .widgets import ACCESS_URL, LoginPanel, button, label, light_look, plural, set_look
from .wizard import SetupWizard

PAGE_OF = {"upload": 0, "download": 1, "scratch_copy": 1, "cleanup_check": 2,
           "cleanup_delete": 2}
SETTINGS_PAGE = 4


def repo_dir():
    """The folder Install.bat was run in, when the app runs from a git clone."""
    d = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    return d if os.path.isdir(os.path.join(d, ".git")) else None


class MainWindow(QMainWindow):
    def __init__(self, settings):
        super().__init__()
        self.settings, self.queue = settings, Queue(self)
        self.setWindowTitle("ManGO Sync")
        self.resize(1120, 760)
        self.pages = [UploadPage(self), DownloadPage(self), CleanupPage(self),
                      HistoryPage(self), SettingsPage(self)]
        self.stack = QStackedWidget()
        for p in self.pages:
            self.stack.addWidget(p)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.addItems(["Upload", "Download", "Clean up", "History", "Settings"])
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
        # jobs that run on hlsort, also when this window was closed in between
        self.remote_bar = QFrame()
        self.remote_bar.setObjectName("card")
        self.remote_text = label("", "warn", False)
        self.remote_btn = button("Show", self._show_remote, "primary")
        qb = QHBoxLayout(self.remote_bar)
        qb.addWidget(self.remote_text, 1)
        qb.addWidget(self.remote_btn)
        self.remote_bar.hide()
        self.remote_runs, self.remote_lister = [], None
        rv.addWidget(self.remote_bar)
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
        self.look_for_remote_runs()

    # --- jobs on hlsort -------------------------------------------------------
    def look_for_remote_runs(self):
        """Ask hlsort (in the background) for jobs that are going there."""
        s = self.settings
        if not (s.remote_host and s.remote_used) or self.remote_lister is not None:
            return
        self.remote_lister = QProcess(self)
        self.remote_lister.finished.connect(self._remote_listed)
        self.remote_lister.start(python_exe(), ["-m", "mango_sync.remote_client", "list"])

    def _remote_listed(self, *_):
        out = bytes(self.remote_lister.readAllStandardOutput()).decode("utf-8", "replace")
        self.remote_lister.deleteLater()
        self.remote_lister = None
        runs = []
        for line in out.splitlines():
            try:
                runs = json.loads(line).get("runs", runs)
            except (ValueError, AttributeError):
                pass
        shown = {j.remote_id for j in [self.queue.current, *self.queue.waiting]
                 if j is not None and j.remote}
        self.remote_runs = [r for r in runs if r["state"] == "running"
                            and r["id"] not in shown and r.get("kind") in PAGE_OF]
        self._remote_bar()

    def _remote_bar(self):
        if not self.remote_runs:
            self.remote_bar.hide()
            return
        r = self.remote_runs[0]
        when = f"{r['id'][9:11]}:{r['id'][11:13]}"
        what = job_title(r["kind"], r.get("params") or {}).split(" · ")[0]
        origin = r.get("origin", "").split("@")[-1]
        more = f" (and {len(self.remote_runs) - 1} more)" if len(self.remote_runs) > 1 else ""
        self.remote_text.setText(f"Running on hlsort since {when}: {what}"
                                 + (f", started from {origin}" if origin else "") + more + ".")
        self.remote_bar.show()

    def _show_remote(self):
        if not self.remote_runs:
            return
        run = self.remote_runs.pop(0)
        i = PAGE_OF[run["kind"]]
        self.nav.setCurrentRow(i)
        self.pages[i].attach(run)
        self._remote_bar()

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
            if job["kind"] in ("download", "scratch_copy"):
                self.pages[i].set_mode("mango" if job["kind"] == "download" else "local")
            self.pages[i].last = job["params"]
            self.pages[i].launch(job["kind"], job["params"])

    def _dismiss(self):
        worker.clear_unfinished()
        self.update_unfinished()

    def closeEvent(self, e):
        cur = self.queue.current
        if cur and cur.remote and (cur.remote_id is None or self.queue.waiting):
            # not started on hlsort yet, or more waiting here: say what closing does
            text = ("The job is still being started on hlsort; if you close now it may not "
                    "start." if cur.remote_id is None else
                    "The job on hlsort keeps running, but "
                    f"{plural(len(self.queue.waiting), 'transfer', 'transfers')} waiting here "
                    "will not start.")
            if QMessageBox.question(self, "ManGO Sync", text + "\n\nClose anyway?") \
                    != QMessageBox.Yes:
                e.ignore()
                return
            self.queue.waiting.clear()
        if cur and cur.remote:
            # runs on hlsort: it carries on there; only stop showing it
            cur.detach()
            cur.process.waitForFinished(3000)
        elif cur:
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
        if self.login_job is not None:
            self.login_job.stop()
            self.login_job.process.waitForFinished(3000)
        e.accept()

    # --- update -------------------------------------------------------------
    def update_app(self):
        page = self.pages[SETTINGS_PAGE]
        root = repo_dir()
        if self.queue.current:
            set_look(page.update_note, "warn", "Wait until the transfer is finished.")
            return
        if root is None:
            set_look(page.update_note, "warn", "This copy was not installed with git. "
                     "Download the new version from GitHub and run Install.bat again.")
            return
        page.update_btn.setEnabled(False)
        steps = [("git", ["pull", "--ff-only"]),
                 (python_exe(), ["-m", "pip", "install", "-q", "-e", "."])]
        output = []

        def run_next():
            if not steps:
                page.update_btn.setEnabled(True)
                fresh = any("Already up to date" in o for o in output)
                set_look(page.update_note, "ok", "Already the newest version." if fresh else
                         "Updated. Close and start ManGO Sync again.")
                return
            program, args = steps.pop(0)
            set_look(page.update_note, "hint", "Updating…")
            p = QProcess(self)
            p.setWorkingDirectory(root)
            p.setProcessChannelMode(QProcess.MergedChannels)

            def fail(text):
                page.update_btn.setEnabled(True)
                set_look(page.update_note, "bad", f"The update failed: {text[-400:]}")

            def finished(code, _status):
                output.append(bytes(p.readAll()).decode("utf-8", "replace").strip())
                run_next() if code == 0 else fail(output[-1])
            p.finished.connect(finished)
            p.errorOccurred.connect(lambda err: fail("git is not installed on this PC.")
                                    if err == QProcess.FailedToStart else None)
            p.start(program, args)
        run_next()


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
