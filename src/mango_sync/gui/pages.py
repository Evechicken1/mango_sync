"""The pages of the main window. Each works on its own."""

import json
import os
import time

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QInputDialog, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QSpinBox, QSplitter,
    QVBoxLayout, QWidget,
)

from .. import __version__, worker
from ..core import config, jobs
from .runner import Job
from .widgets import (
    STATUS, LoginPanel, PathEdit, Progress, Results, TickBar, button, cell, check_cell, human, label,
    plural, row, set_look, table,
)


def job_title(kind, params):
    """What a run does, in words, for above its progress bars."""
    p = params or {}
    n = len(p.get("replace") or [])
    if kind == "upload":
        if p.get("remove"):
            return (f"Removing {plural(len(p['remove']), 'file', 'files')} from ManGO, then "
                    "uploading again")
        if n:
            return f"Replacing {plural(n, 'file', 'files')} on ManGO"
        src = "the scratch drive" if p.get("source") == "scratch" else "this PC"
        if p.get("preview"):
            return f"Preview of the upload from {src} to ManGO · nothing is sent"
        return f"Uploading from {src} to ManGO"
    if kind == "download":
        if n:
            return f"Replacing {plural(n, 'file', 'files')} on this PC"
        if p.get("preview"):
            return "Preview of the download from ManGO · nothing is downloaded"
        return f"Downloading {plural(len(p.get('sessions', [])), 'session', 'sessions')}"
    if kind == "scratch_copy":
        if n:
            return f"Replacing {plural(n, 'file', 'files')} on the scratch drive"
        if p.get("preview"):
            return "Preview of the copy to the scratch drive · nothing is copied"
        return f"Copying {plural(len(p.get('days', [])), 'day', 'days')} to the scratch drive"
    if kind == "cleanup_check":
        where = "the scratch drive" if p.get("where") == "scratch" else "this PC"
        return f"Checking what can safely be deleted from {where} · nothing is deleted"
    if kind == "cleanup_delete":
        return f"Deleting {plural(len(p.get('paths', [])), 'session', 'sessions')}"
    return ""


class Page(QWidget):
    def __init__(self, win, title, hint):
        super().__init__()
        self.setObjectName("page")
        self.win = win
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(28, 22, 28, 22)
        self.v.setSpacing(12)
        self.v.addWidget(label(title, "title"))
        self.v.addWidget(label(hint, "hint"))

    @property
    def s(self):
        return self.win.settings

    def refresh(self):
        """Called when the page is shown or the settings changed."""


class JobPage(Page):
    """A page with Preview / Start / Stop, progress and results."""

    start_text, there = "Start", "ManGO"

    def __init__(self, win, title, hint):
        super().__init__(win, title, hint)
        self.job = None
        self.controls = QVBoxLayout()
        self.v.addLayout(self.controls)
        self.preview_btn = button("Preview", lambda: self.begin(True))
        self.start_btn = button(self.start_text, lambda: self.begin(False), "primary")
        self.stop_btn = button("Stop", self.stop)
        self.v.addLayout(row(self.preview_btn, self.start_btn, self.stop_btn, stretch=True))
        self.progress = Progress()
        self.v.addWidget(self.progress)
        self.results = Results(self.there)
        self.results.replace.connect(self.replace)
        self.results.remove.connect(self.remove)
        self.v.addWidget(self.results, 1)
        self.buttons()

    kind = ""

    def params(self):
        """Parameters for the job, or None when something must be chosen first."""
        return {}

    def begin(self, preview):
        p = self.params()
        if p is not None:
            self.launch(self.kind, dict(p, preview=preview))

    def launch(self, kind, params):
        if self.job is not None:
            return
        self.results.clear()
        self.job = Job(kind, params, self.s, self)
        self.job.event.connect(self.on_event)
        self.job.finished.connect(self.on_finished)
        self.progress.begin("Starting" if self.win.queue.current is None
                            else "Waiting for the other transfer to finish",
                            job_title(kind, params))
        self.win.queue.add(self.job)
        self.buttons()

    def buttons(self):
        busy = self.job is not None
        self.preview_btn.setEnabled(not busy)
        self.start_btn.setEnabled(not busy)
        self.stop_btn.setEnabled(busy)
        self.results.replace_btn.setEnabled(not busy)
        self.results.remove_btn.setEnabled(not busy)

    def stop(self):
        if self.job in self.win.queue.waiting:
            self.win.queue.remove(self.job)
            self.job = None
            self.progress.end("hint", "Cancelled.")
            self.buttons()
        elif self.job is not None:
            self.job.stop()

    def on_event(self, e):
        if e["type"] == "result":
            self.results.add(e)
        elif e["type"] == "done":
            self.progress.complete()
            self.done(e)
        else:
            self.progress.event_(e, time.monotonic())

    def done(self, e):
        t = e["totals"]
        if e.get("preview"):
            n = t.get("new", 0)
            text = (f"{plural(n, 'file', 'files')} to transfer, "
                    f"{human(e.get('bytes', 0))}." if n else "Nothing new to transfer.")
            if t.get("extra"):
                text += (f" {plural(t['extra'], 'file is', 'files are')} only on ManGO; "
                         "see below.")
            self.progress.end("warn" if t.get("extra") else "ok",
                              "Preview: " + text + " Nothing was changed.")
        elif t.get("error"):
            self.progress.end("bad", f"Finished, but {plural(t['error'], 'file', 'files')} "
                              "failed. Start again to retry only those.")
        elif t.get("removed") or t.get("kept"):
            kept, ask = t.get("kept", 0), t.get("conflict", 0) + t.get("extra", 0)
            text = (f"Finished and checked. {plural(t.get('removed', 0), 'file', 'files')} "
                    f"removed from ManGO, {t.get('uploaded', 0)} uploaded.")
            if kept:
                text += f" {plural(kept, 'file was', 'files were')} kept; see why below."
            if ask:
                text += f" {plural(ask, 'file needs', 'files need')} your decision below."
            self.progress.end("warn" if kept or ask else "ok", text)
        elif t.get("conflict") or t.get("extra"):
            n = t.get("conflict", 0) + t.get("extra", 0)
            self.progress.end("warn", "Finished and checked. "
                              f"{plural(n, 'file needs', 'files need')} your decision below.")
        else:
            self.progress.end("ok", "Finished. Every transferred file was checked.")

    def on_finished(self, code):
        job, self.job = self.job, None
        self.buttons()
        if job.stopped:
            self.progress.end("warn", "Stopped. Start again to continue where it stopped.")
        elif code == worker.EXIT_LOGIN:
            self.progress.end("warn", "Paused: log in to ManGO to continue.")
            self.win.ask_login(lambda: self.launch(job.kind, job.params))
        elif job.failure:
            self.progress.end("bad", job.failure["reason"])
        elif code:
            self.progress.end("bad", "Stopped unexpectedly. Start again to continue.")
        self.win.update_unfinished()

    def replace(self, chosen):
        pass

    def remove(self, chosen):
        pass


class UploadPage(JobPage):
    kind, start_text = "upload", "Upload"

    def __init__(self, win):
        super().__init__(win, "Upload", "Sends new files to ManGO and checks each one. Files "
                         "already there are never replaced without asking you.")
        self.source = QComboBox()
        self.source.addItem("This PC", "local")
        self.source.addItem("Scratch drive", "scratch")
        self.source.currentIndexChanged.connect(lambda _: self.refresh(force=True))
        self.controls.addLayout(row(label("From", wrap=False), self.source,
                                    button("Refresh", lambda: self.refresh(force=True),
                                           "link"), stretch=True))
        self.boxes = QVBoxLayout()
        self.controls.addLayout(self.boxes)
        self.empty = label("", "warn")
        self.controls.addWidget(self.empty)

    def refresh(self, force=False):
        source = self.source.currentData()
        try:
            wanted = jobs.upload_places(self.s, source)
            problem = ""
        except OSError as exc:
            wanted, problem = [], str(exc)
        key = (source, wanted)
        if not force and getattr(self, "shown", None) == key:
            return
        ticked = {b.property("local") for b in self._boxes() if b.isChecked()}
        self.shown = key
        while self.boxes.count():
            old = self.boxes.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        for local, coll in wanted:
            b = QCheckBox(f"{local}   →   {coll}")
            b.setProperty("local", local)
            # this PC: everything by default; the shared scratch drive: only what is ticked
            b.setChecked(source == "local" or local in ticked)
            self.boxes.addWidget(b)
        if not wanted:
            problem = problem or (
                "No upload folders are set up on this PC." if source == "local" else
                "No folders in raw_data or preprocessed_data on the scratch drive.")
        self.empty.setText(problem)
        self.empty.setVisible(bool(problem))

    def _boxes(self):
        return [self.boxes.itemAt(i).widget() for i in range(self.boxes.count())]

    def params(self):
        chosen = [b.property("local") for b in self._boxes() if b.isChecked()]
        if not chosen:
            self.progress.end("warn", "Tick at least one folder.")
            return None
        return {"folders": chosen, "source": self.source.currentData()}

    def replace(self, chosen):
        self.launch("upload", {"replace": [[c["path"], c["remote"]] for c in chosen]})

    def remove(self, chosen):
        # the window had DELETE typed if any of these has no other copy
        self.launch("upload", {"remove": [[c["path"], c["also"]] for c in chosen],
                               "source": chosen[0]["source"], "confirm": "DELETE"})


class DownloadPage(JobPage):
    kind, start_text, there = "download", "Download", "this PC"

    def __init__(self, win):
        super().__init__(win, "Download", "Gets sessions from ManGO. Pick them from the list, "
                         "or load an exp_info CSV to tick its sessions.")
        self.target = PathEdit()
        self.controls.addLayout(row(label("Save in", wrap=False), self.target))
        self.types = QVBoxLayout()
        self.find = QLineEdit()
        self.find.setPlaceholderText("Filter, for example 2611 or XT040")
        self.find.textChanged.connect(self._filter)
        self.load_btn = button("Load the list from ManGO", self._load)
        self.controls.addLayout(row(self.load_btn, button("Tick from CSV…", self._csv),
                                    self.find))
        self.list = QListWidget()
        self.list.setMaximumHeight(190)
        self.list.itemChanged.connect(lambda _: self._count())
        self.controls.addWidget(self.list)
        self.count = label("No sessions ticked.", "small")
        self.controls.addLayout(row(
            self.count, button("Tick all shown", lambda: self._tick(True), "link"),
            button("Untick all", lambda: self._tick(False), "link"), stretch=True))
        self.results.conflicts.setHorizontalHeaderLabels(["", "File", "This PC", "ManGO"])
        self.listing = None

    def refresh(self):
        if not self.target.text():
            self.target.set(self.s.download_target)

    def _load(self):
        if self.listing is not None:
            return
        self.load_btn.setEnabled(False)
        self.count.setText("Loading…")
        self.listing = Job("list_sessions", {}, self.s, self)

        def event(e):
            if e["type"] == "sessions":
                for name in sorted(e["sessions"], reverse=True):
                    self._add(name, f"{name}   ({', '.join(e['sessions'][name])})")

        def finished(code):
            job, self.listing = self.listing, None
            self.load_btn.setEnabled(True)
            self._count()
            if code == worker.EXIT_LOGIN:
                self.win.ask_login(self._load)
            elif job.failure:
                set_look(self.count, "bad", job.failure["reason"])
        self.listing.event.connect(event)
        self.listing.finished.connect(finished)
        self.listing.start()

    def _items(self):
        return [self.list.item(i) for i in range(self.list.count())]

    def _add(self, name, text=None, checked=False):
        for i in self._items():
            if i.data(Qt.UserRole) == name:
                if checked:
                    i.setCheckState(Qt.Checked)
                return
        i = QListWidgetItem(text or name)
        i.setData(Qt.UserRole, name)
        i.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
        i.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.list.addItem(i)

    def _csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "exp_info CSV", "", "CSV files (*.csv)")
        if not path:
            return
        try:
            names = jobs.read_sessions(path)
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            QMessageBox.warning(self, "CSV", str(exc))
            return
        for n in names:
            self._add(n, checked=True)
        self._count()

    def _filter(self, text):
        for i in self._items():
            i.setHidden(text.lower() not in i.text().lower())

    def _tick(self, on):
        for i in self._items():
            if not on or not i.isHidden():
                i.setCheckState(Qt.Checked if on else Qt.Unchecked)

    def chosen(self):
        return [i.data(Qt.UserRole) for i in self._items() if i.checkState() == Qt.Checked]

    def _count(self):
        n = len(self.chosen())
        set_look(self.count, "small", f"{plural(n, 'session', 'sessions')} ticked." if n
                 else "No sessions ticked.")

    def params(self):
        if not self.chosen():
            self.progress.end("warn", "Tick at least one session.")
            return None
        if not self.target.text():
            self.progress.end("warn", "Choose where to save the files.")
            return None
        self.last = {"sessions": self.chosen(), "target": self.target.text()}
        return self.last

    def replace(self, chosen):
        self.launch("download", dict(self.last, replace=[c["path"] for c in chosen]))


class ScratchPage(JobPage):
    kind, start_text, there = "scratch_copy", "Copy", "scratch"

    def __init__(self, win):
        super().__init__(win, "Scratch copy", "Copies recording days from this PC to the "
                         "scratch drive. No ManGO login needed.")
        self.days = QListWidget()
        self.days.setMaximumHeight(190)
        self.controls.addWidget(self.days)
        self.note = label("", "small")
        self.controls.addLayout(row(self.note, button("Refresh", self.refresh, "link"),
                                    stretch=True))

    def refresh(self):
        ticked = set(self.chosen())
        self.days.clear()
        try:
            found = jobs.local_days(self.s)
        except OSError as exc:
            set_look(self.note, "bad", str(exc))
            return
        for day in sorted(found, reverse=True):
            names = sorted({n for _, n in found[day]})
            i = QListWidgetItem(f"{day}   ({', '.join(names)})")
            i.setData(Qt.UserRole, day)
            i.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            i.setCheckState(Qt.Checked if day in ticked else Qt.Unchecked)
            self.days.addItem(i)
        target = self.s.scratch_raw
        if not target:
            set_look(self.note, "warn", "No scratch drive is set up on this PC.")
        elif not os.path.isdir(target):
            set_look(self.note, "warn", f"Not connected: {target}")
        else:
            set_look(self.note, "small", f"Copies to {target}")

    def chosen(self):
        return [self.days.item(i).data(Qt.UserRole) for i in range(self.days.count())
                if self.days.item(i).checkState() == Qt.Checked]

    def params(self):
        if not self.chosen():
            self.progress.end("warn", "Tick at least one day.")
            return None
        self.last = {"days": self.chosen()}
        return self.last

    def replace(self, chosen):
        self.launch("scratch_copy", dict(self.last, replace=[c["remote"] for c in chosen]))


class CleanupPage(JobPage):
    kind, start_text = "cleanup_check", "Check what is safe"

    def __init__(self, win):
        super().__init__(win, "Clean up", "Frees space. Only sessions that are completely on "
                         "ManGO can be ticked, and every file is checked again, with ManGO "
                         "re-reading its own copy, before it is deleted.")
        self.where = QComboBox()
        self.where.addItem("This PC", "local")
        self.where.addItem("Scratch drive", "scratch")
        self.where.currentIndexChanged.connect(lambda _: self._clear())
        self.controls.addLayout(row(label("Clean up", wrap=False), self.where, stretch=True))
        self.preview_btn.hide()
        self.units = table(["", "Session", "Status", "Size", "On scratch", "Details"], 5)
        self.delete_btn = button("Delete the ticked sessions…", self._delete, "danger")
        self.total = label("", "small", False)
        self.bar = TickBar(self.units, "2612 or KK191", self._sum)
        self.v.insertWidget(self.v.indexOf(self.results), self.bar)
        self.v.insertWidget(self.v.indexOf(self.results), self.units, 3)
        self.v.insertLayout(self.v.indexOf(self.results),
                            row(self.delete_btn, self.total, stretch=True))
        self.units.itemChanged.connect(lambda _: self._sum())
        self._clear()

    def _clear(self):
        self.units.setRowCount(0)
        self.bar.find.clear()
        self.results.hide()
        self._sum()

    def params(self):
        self._clear()
        return {"where": self.where.currentData()}

    def on_event(self, e):
        if e["type"] == "units":
            self._show(e["units"])
        else:
            super().on_event(e)

    def done(self, e):
        if "freed" in e:
            kept = e["totals"].get("kept", 0)
            extra = (f" {plural(kept, 'session was', 'sessions were')} kept; see why below."
                     if kept else "")
            self.progress.end("warn" if kept else "ok",
                              f"Done, {human(e['freed'])} removed.{extra}")
            self.results.show()
        else:
            self.progress.end("ok", "Check finished. Nothing was deleted.")

    def _show(self, units):
        order = ["safe", "differs", "error", "incomplete", "not uploaded", "busy", "empty"]
        self.units.blockSignals(True)
        for u in sorted(units, key=lambda u: (order.index(u["status"]), u["label"], u["name"])):
            r = self.units.rowCount()
            self.units.insertRow(r)
            text, colour = STATUS[u["status"]]
            scratch = {True: "yes", False: "no", None: ""}[u.get("on_scratch")]
            self.units.setItem(r, 0, check_cell(enabled=u["status"] == "safe"))
            self.units.setItem(r, 1, cell(f"{u['label']}/{u['name']}", data=u, tip=u["path"]))
            self.units.setItem(r, 2, cell(text, colour))
            self.units.setItem(r, 3, cell(
                f"{human(u['bytes'])} in {plural(u['files'], 'file', 'files')}"))
            self.units.setItem(r, 4, cell(scratch, "#8a5a00" if scratch == "no" else None))
            self.units.setItem(r, 5, cell(u["reason"]))
        self.units.blockSignals(False)
        self._sum()

    def ticked(self):
        return [self.units.item(r, 1).data(Qt.UserRole) for r in range(self.units.rowCount())
                if self.units.item(r, 0).checkState() == Qt.Checked
                and self.units.item(r, 0).flags() & Qt.ItemIsEnabled]

    def _sum(self):
        t = self.ticked()
        self.delete_btn.setEnabled(bool(t) and self.job is None)
        self.total.setText(f"{len(t)} ticked, {human(sum(u['bytes'] for u in t))}" if t else "")

    def buttons(self):
        super().buttons()
        if hasattr(self, "units"):
            self._sum()

    def _delete(self):
        chosen = self.ticked()
        size = human(sum(u["bytes"] for u in chosen))
        warn = [u["name"] for u in chosen if u.get("on_scratch") is False]
        names = "\n".join(f"{u['label']}/{u['name']}" for u in chosen[:15])
        more = f"\n… and {len(chosen) - 15} more" if len(chosen) > 15 else ""
        text = (f"Delete {plural(len(chosen), 'session', 'sessions')}, {size}?\n\n"
                f"{names}{more}\n")
        if warn:
            text += ("\nNot on the scratch drive yet: " + ", ".join(warn[:10]) +
                     ("…" if len(warn) > 10 else "") +
                     "\nAfter deleting, they can only come from ManGO.\n")
        params = {"where": self.where.currentData(), "paths": [u["path"] for u in chosen]}
        if all(jobs.is_fixed_drive(u["path"]) for u in chosen):
            text += ("\nFiles go to the Recycle Bin. Windows may remove files that are too "
                     "large for it permanently.")
            if QMessageBox.question(self, "Clean up", text) != QMessageBox.Yes:
                return
        else:
            word, ok = QInputDialog.getText(
                self, "Clean up", text + "\nThis drive has no Recycle Bin: deleting is "
                "PERMANENT.\nType DELETE to continue:")
            if not ok or word.strip() != "DELETE":
                return
            params["confirm"] = "DELETE"
        self._clear()
        self.launch("cleanup_delete", params)


class HistoryPage(Page):
    NAMES = {"upload": "Upload", "download": "Download", "scratch_copy": "Scratch copy",
             "cleanup_check": "Clean-up check", "cleanup_delete": "Clean up"}

    def __init__(self, win):
        super().__init__(win, "History", "What was done on this PC, newest first.")
        self.runs = table(["When", "What", "Result"], 2)
        self.runs.setSelectionMode(QAbstractItemView.SingleSelection)
        self.runs.itemSelectionChanged.connect(self._open)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.runs)
        split.addWidget(self.text)
        self.v.addWidget(split, 1)

    def refresh(self):
        self.runs.setRowCount(0)
        folder = worker.history_dir()
        names = sorted(os.listdir(folder), reverse=True) if os.path.isdir(folder) else []
        for name in names[:300]:
            lines = self._read(os.path.join(folder, name))
            if not lines:
                continue
            first, last = lines[0], lines[-1]
            if last["type"] == "done":
                text = ", ".join(f"{STATUS.get(k, (k,))[0]}: {v}"
                                 for k, v in last["totals"].items()) or "nothing to do"
            else:
                text = last.get("reason") or "stopped before the end"
            r = self.runs.rowCount()
            self.runs.insertRow(r)
            self.runs.setItem(r, 0, cell(first.get("time", "").replace("T", " "),
                                         data=os.path.join(folder, name)))
            self.runs.setItem(r, 1, cell(self.NAMES.get(first.get("kind"), "")))
            self.runs.setItem(r, 2, cell(text))

    @staticmethod
    def _read(path):
        out = []
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    out.append(json.loads(line))
        except (OSError, ValueError):
            pass
        return out

    def _open(self):
        rows = self.runs.selectionModel().selectedRows()
        if not rows:
            return
        out = []
        for e in self._read(self.runs.item(rows[0].row(), 0).data(Qt.UserRole)):
            if e["type"] == "result" and e["status"] not in Results.QUIET:
                out.append(f"{STATUS[e['status']][0]:<15} {e['path']}  {e.get('reason', '')}")
            elif e["type"] in ("note", "log"):
                out.append(e["text"])
            elif e["type"] == "failed":
                out.append(e["reason"])
        self.text.setPlainText("\n".join(out) or "Nothing to show.")


class SettingsPage(Page):
    def __init__(self, win):
        super().__init__(win, "Settings", "")
        self.info = label("")
        self.info.setTextFormat(Qt.RichText)
        self.v.addWidget(self.info)
        self.v.addLayout(row(button("Change the setup…", win.run_wizard, "primary"),
                             button("Save settings for another PC…", self._export),
                             stretch=True))
        self.minutes = QSpinBox()
        self.minutes.setRange(1, 720)
        self.minutes.setSuffix(" minutes")
        self.minutes.editingFinished.connect(self._minutes)
        self.v.addLayout(row(label("After a connection loss, wait at most", wrap=False),
                             self.minutes, label("before pausing.", wrap=False), stretch=True))
        self.v.addSpacing(14)
        self.v.addWidget(label("ManGO login", "hint"))
        self.login = LoginPanel(lambda: self.s)
        self.login.logged_in.connect(lambda: win.set_login(True))
        self.v.addWidget(self.login)
        self.v.addSpacing(14)
        self.v.addWidget(label(f"ManGO Sync {__version__}", "hint"))
        self.update_note = label("", "small")
        self.update_btn = button("Update ManGO Sync", win.update_app)
        self.v.addLayout(row(self.update_btn, button("Open the log folder", self._logs),
                             stretch=True))
        self.v.addWidget(self.update_note)
        self.v.addStretch(1)

    def refresh(self):
        s = self.s
        lines = [f"<b>{f.local}</b> → {f.collection}" for f in s.folders]
        lines.append(f"Scratch drive: {s.scratch_root or 'not used'}")
        lines.append(f"Downloads to: {s.download_target or 'not used'}")
        for level, text in config.problems(s):
            colour = "#b3261e" if level == "error" else "#8a5a00"
            lines.append(f"<span style='color:{colour}'>{text}</span>")
        self.info.setText("<br>".join(lines))
        self.minutes.setValue(s.outage_minutes)

    def _minutes(self):
        self.s.outage_minutes = self.minutes.value()
        config.save(self.s)

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save settings", "mango-sync-settings.json",
                                              "*.json")
        if path:
            config.export_to(self.s, path)

    def _logs(self):
        os.makedirs(config.state_dir(), exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(config.state_dir()))
