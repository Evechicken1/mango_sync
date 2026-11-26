"""The pages of the main window. Each works on its own."""

import html
import json
import os
import time

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QInputDialog,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QSpinBox,
    QSplitter, QStackedWidget, QVBoxLayout, QWidget,
)

from .. import __version__, remote_client, worker
from ..core import config, jobs
from .runner import Job
from .widgets import (
    STATUS, LoginPanel, PathEdit, Progress, Results, SessionGrid, button, cell, check_cell,
    human, label, plural, row, set_look, table, type_marks,
)


def job_title(kind, params, remote=False):
    """What a run does, in words, for above its progress bars."""
    title = _title(kind, params or {})
    return f"{title} · on hlsort" if remote and title else title


def _title(kind, p):
    n = len(p.get("replace") or [])
    if kind == "upload":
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
            return "Preview of the copy from this PC · nothing is copied"
        if p.get("sessions"):
            return f"Copying {plural(len(p['sessions']), 'session', 'sessions')} from this PC"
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
    hlsort = False          # this page can run its job on hlsort

    def __init__(self, win, title, hint):
        super().__init__(win, title, hint)
        self.job, self.last_remote = None, False
        self.controls = QVBoxLayout()
        self.v.addLayout(self.controls)
        self.preview_btn = button("Preview", lambda: self.begin(True))
        self.start_btn = button(self.start_text, lambda: self.begin(False), "primary")
        self.stop_btn = button("Stop", self.stop)
        self.on_hlsort = QCheckBox("Run on hlsort")
        self.on_hlsort.setToolTip("The job runs on the lab's sorting machine: the data does not "
                                  "pass through this PC, and it keeps running when this PC is "
                                  "off. Reopen ManGO Sync to see it again.")
        self.on_hlsort.setVisible(False)
        self.v.addLayout(row(self.preview_btn, self.start_btn, self.stop_btn, self.on_hlsort,
                             stretch=True))
        self.progress = Progress()
        self.v.addWidget(self.progress)
        self.results = Results(self.there)
        self.results.replace.connect(self.replace)
        self.v.addWidget(self.results, 1)
        self.buttons()

    kind = ""

    def params(self):
        """Parameters for the job, or None when something must be chosen first."""
        return {}

    def remote_ok(self):
        """'' if this job can run on hlsort now, else why not."""
        return "This job cannot run on hlsort."

    def update_hlsort(self):
        """Show the option where it applies; enable it where the job can run there."""
        if not (self.hlsort and self.s.remote_host):
            self.on_hlsort.setVisible(False)
            return
        why = self.remote_ok()
        self.on_hlsort.setVisible(True)
        self.on_hlsort.setEnabled(not why)
        if why:
            self.on_hlsort.setChecked(False)
        self.on_hlsort.setToolTip(why or "The job runs on the lab's sorting machine: the data "
                                  "does not pass through this PC, and it keeps running when "
                                  "this PC is off. Reopen ManGO Sync to see it again.")

    def begin(self, preview):
        p = self.params()
        if p is not None:
            remote = not self.on_hlsort.isHidden() and self.on_hlsort.isChecked()
            self.launch(self.kind, dict(p, preview=preview), remote)

    def launch(self, kind, params, remote=False, attach=None):
        if self.job is not None:
            return
        self.results.clear()
        self.last_remote = remote or attach is not None
        if self.last_remote and not self.s.remote_used:
            self.s.remote_used = True       # from now on, look for runs there at start
            config.save(self.s)
        self.job = Job(kind, params, self.s, self, remote=remote, attach=attach)
        self.job.event.connect(self.on_event)
        self.job.finished.connect(self.on_finished)
        self.progress.begin("Connecting to hlsort" if self.last_remote and
                            self.win.queue.current is None else
                            "Starting" if self.win.queue.current is None
                            else "Waiting for the other transfer to finish",
                            job_title(kind, params, self.last_remote))
        self.win.queue.add(self.job)
        self.buttons()

    def attach(self, run):
        """Show a run that is going on hlsort (started from here or elsewhere)."""
        self.launch(run["kind"], run.get("params") or {}, attach=run["id"])

    def buttons(self):
        busy = self.job is not None
        self.preview_btn.setEnabled(not busy)
        self.start_btn.setEnabled(not busy)
        self.stop_btn.setEnabled(busy)
        self.results.replace_btn.setEnabled(not busy)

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
            self.progress.end("ok", "Preview: " + text + " Nothing was changed.")
        elif t.get("error"):
            self.progress.end("bad", f"Finished, but {plural(t['error'], 'file', 'files')} "
                              "failed. Start again to retry only those.")
        elif t.get("conflict"):
            self.progress.end("warn", "Finished and checked. "
                              f"{plural(t['conflict'], 'file needs', 'files need')} your "
                              "decision below.")
        else:
            self.progress.end("ok", "Finished. Every transferred file was checked.")

    def on_finished(self, code):
        job, self.job = self.job, None
        self.buttons()
        if job.stopped:
            self.progress.end("warn", "Stopped. Start again to continue where it stopped.")
        elif job.remote and code == worker.EXIT_LOGIN:
            self.progress.end("warn", "hlsort is not logged in to ManGO (a login lasts about "
                              "a week). Log in there once: ssh hlsort, then "
                              "~/micromamba/envs/mango-sync/bin/mango_auth <u-number> gbiomed. "
                              "Then start again.")
        elif job.detached:
            self.progress.end("warn", "No longer shown here, but the job keeps running on "
                              "hlsort. Reopen ManGO Sync to see it again.")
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


class UploadPage(JobPage):
    kind, start_text = "upload", "Upload"
    hlsort = True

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
        self.update_hlsort()

    def remote_ok(self):
        return "" if self.source.currentData() == "scratch" else             "Only uploads from the scratch drive can run on hlsort."

    def _boxes(self):
        return [self.boxes.itemAt(i).widget() for i in range(self.boxes.count())]

    def params(self):
        chosen = [b.property("local") for b in self._boxes() if b.isChecked()]
        if not chosen:
            self.progress.end("warn", "Tick at least one folder.")
            return None
        return {"folders": chosen, "source": self.source.currentData()}

    def attach(self, run):
        if (run.get("params") or {}).get("source") == "scratch":
            self.source.setCurrentIndex(self.source.findData("scratch"))
        super().attach(run)

    def replace(self, chosen):
        self.launch("upload", {"replace": [[c["path"], c["remote"]] for c in chosen]},
                    self.last_remote)


class DownloadPage(JobPage):
    """Gets sessions from ManGO, or copies them from this PC (to the scratch drive).
    The sessions show as a list or as an overview: days x animals, a mark per file type."""

    kind, start_text, there = "download", "Download", "this PC"
    hlsort = True

    def __init__(self, win):
        super().__init__(win, "Download", "Gets sessions from ManGO, or copies them from this "
                         "PC to the scratch drive. Tick them in the list or the overview, by "
                         "animal or day, or from an exp_info CSV.")
        self.source = QComboBox()
        self.source.addItem("ManGO", "mango")
        self.source.addItem("This PC (copy to the scratch drive)", "local")
        self.source.currentIndexChanged.connect(lambda _: self._mode())
        self.target = PathEdit()
        self.target.edit.textChanged.connect(lambda _: self.update_hlsort())
        self.controls.addLayout(row(label("From", wrap=False), self.source,
                                    label("Save in", wrap=False), self.target))
        self.find = QLineEdit()
        self.find.setPlaceholderText("Filter, for example 2611 or XT040")
        self.find.textChanged.connect(self._filter)
        self.load_btn = button("Load the list from ManGO", self._load)
        self.list_btn = button("List", lambda: self._view(0))
        self.grid_btn = button("Overview", lambda: self._view(1))
        for b in (self.list_btn, self.grid_btn):
            b.setCheckable(True)
        self.controls.addLayout(row(self.load_btn, button("Tick from CSV…", self._csv),
                                    self.find, self.list_btn, self.grid_btn))
        self.list = QListWidget()
        self.list.itemChanged.connect(lambda _: self._ticks_changed())
        self.grid = SessionGrid()
        self.grid.toggled.connect(self._grid_toggled)
        self.views = QStackedWidget()
        self.views.addWidget(self.list)
        self.views.addWidget(self.grid)
        self.views.setMinimumHeight(340)
        self.controls.addWidget(self.views)
        self.legend = label("", "small")
        self.legend.setTextFormat(Qt.RichText)
        self.controls.addWidget(self.legend)
        self.types_row = QHBoxLayout()
        self.types_label = label("File types to download", "small", False)
        self.types_row.addWidget(self.types_label)
        self.types_row.addStretch(1)
        self.controls.addLayout(self.types_row)
        self.type_boxes = {}
        self.animal = QComboBox()
        self.day = QComboBox()
        for box, what in ((self.animal, "animal"), (self.day, "day")):
            box.activated.connect(lambda i, box=box, what=what: self._tick_group(box, what, i))
        self.count = label("No sessions ticked.", "small")
        self.controls.addLayout(row(
            self.count, label("Tick all of", "small", False), self.animal, self.day,
            button("Tick all shown", lambda: self._tick(True), "link"),
            button("Untick all", lambda: self._tick(False), "link"), stretch=True))
        self.listing, self.last = None, None
        self.groups, self.other, self.all_types = {}, [], []
        self._set_found({})
        self._view(0)
        self._mode(first=True)

    # --- mode -------------------------------------------------------------
    def mode(self):
        return self.source.currentData()

    def set_mode(self, mode):
        self.source.setCurrentIndex(self.source.findData(mode))

    def _default_target(self, mode):
        # downloads without a folder of their own go to the scratch drive, like copies
        if mode == "mango":
            return self.s.download_target or self.s.scratch_raw
        return self.s.scratch_raw

    def _mode(self, first=False):
        mode = self.mode()
        other = "local" if mode == "mango" else "mango"
        if first or not self.target.text() or os.path.normcase(self.target.text()) == \
                os.path.normcase(self._default_target(other) or ""):
            self.target.set(self._default_target(mode) or "")
        self.kind = "download" if mode == "mango" else "scratch_copy"
        self.start_btn.setText("Download" if mode == "mango" else "Copy")
        self.load_btn.setText("Load the list from ManGO" if mode == "mango"
                              else "Load the list from this PC")
        self.results.there = "this PC" if mode == "mango" else "the copy"
        self.results.conflicts.setHorizontalHeaderLabels(
            ["", "File", "This PC", "ManGO"] if mode == "mango" else
            ["", "File", "This PC", "Copy"])
        if not first:
            self._set_found({})
            if mode == "local":
                self._load()
        self.update_hlsort()

    def refresh(self):
        if not self.target.text():
            self.target.set(self._default_target(self.mode()) or "")
        if self.mode() == "local" and self.listing is None:
            self._load()
        self.update_hlsort()

    def remote_ok(self):
        if self.mode() != "mango":
            return "Copying from this PC runs on this PC."
        paths = remote_client.Paths(self.s.scratch_root, self.s.remote_scratch)
        if not self.target.text() or paths._local_rest(self.target.text()) is None:
            return "Only downloads to the scratch drive can run on hlsort."
        return ""

    # --- loading ------------------------------------------------------------
    def _load(self):
        if self.mode() == "local":
            try:
                found = jobs.local_sessions(self.s)
            except OSError as exc:
                set_look(self.count, "bad", str(exc))
                return
            self._set_found(found)
            if not found:
                set_look(self.count, "warn", "No session folders found in this PC's "
                                             "upload folders.")
            return
        if self.listing is not None:
            return
        self.load_btn.setEnabled(False)
        self.count.setText("Loading…")
        self.listing = Job("list_sessions", {"types": "all"}, self.s, self)

        def event(e):
            if e["type"] == "sessions":
                self._set_found(e["sessions"])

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

    def _set_found(self, found):
        """found: {folder: [types]} from ManGO or this PC. Keeps what was ticked."""
        ticked = set(self.chosen())
        self.groups, self.other = jobs.group_sessions(found)
        self.all_types = sorted({t for ts in found.values() for t in ts}, key=str.lower)
        self.list.blockSignals(True)
        self.list.clear()
        for key in sorted(self.groups, reverse=True):
            per = self.groups[key]
            self._add(key, f"{key}   ({', '.join(t for t in self.all_types if t in per)})",
                      key in ticked)
        for key in sorted(ticked - set(self.groups), reverse=True):
            self._add(key, f"{key}   (not found)", True)     # ticked from a CSV
        self.list.blockSignals(False)
        self.grid.set_sessions(self.groups, self.all_types)
        self._type_boxes()
        self._tick_menus()
        self._legend()
        self._filter(self.find.text())
        self._ticks_changed()

    def _type_boxes(self):
        """A checkbox per file type found on ManGO; ticked as in the settings at first."""
        before = {t: b.isChecked() for t, b in self.type_boxes.items()}
        for b in self.type_boxes.values():
            self.types_row.removeWidget(b)
            b.deleteLater()
        self.type_boxes = {}
        # as in the settings; with none there: everything but raw ephys (very large)
        wanted = set(self.s.download_types) or {t for t in self.all_types if t != "ephys"}
        for t in self.all_types:
            b = QCheckBox(t)
            b.setChecked(before.get(t, t in wanted))
            self.type_boxes[t] = b
            self.types_row.insertWidget(self.types_row.count() - 1, b)
        shown = self.mode() == "mango" and bool(self.type_boxes)
        self.types_label.setVisible(shown)
        for b in self.type_boxes.values():
            b.setVisible(shown)

    def _legend(self):
        if self.views.currentIndex() != 1 or not self.all_types:
            self.legend.hide()
            return
        where = "on ManGO" if self.mode() == "mango" else "on this PC"
        marks = type_marks(self.all_types)
        parts = [f"<b>{marks[t]}</b> {html.escape(t)}" for t in self.all_types]
        text = (" &nbsp;·&nbsp; ".join(parts) + f" &nbsp;&nbsp; <span style='color:#2f7d3b'>"
                f"■</span> {where} &nbsp; <span style='color:#c2c2bc'>□</span> missing. "
                "Click a cell, a day or an animal to tick it.")
        if self.other:
            names = ", ".join(self.other[:6]) + (" …" if len(self.other) > 6 else "")
            text += (f"<br>{plural(len(self.other), 'folder is', 'folders are')} not named "
                     f"day_animal and not shown here: {html.escape(names)}")
        self.legend.setText(text)
        self.legend.show()

    # --- list and overview ----------------------------------------------------
    def _view(self, i):
        self.views.setCurrentIndex(i)
        self.list_btn.setChecked(i == 0)
        self.grid_btn.setChecked(i == 1)
        self._legend()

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

    def _set_ticks(self, keys, on):
        keys = set(keys)
        self.list.blockSignals(True)
        for i in self._items():
            if i.data(Qt.UserRole) in keys:
                i.setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.list.blockSignals(False)
        self._ticks_changed()

    def _grid_toggled(self, keys, on):
        self._set_ticks(keys, on)

    def _ticks_changed(self):
        self._count()
        self.grid.set_ticked(self.chosen())

    @staticmethod
    def _parts(name):
        """(day, animal) of a session name such as 261101_XT040."""
        day, _, animal = name.partition("_")
        return day, animal

    def _tick_menus(self):
        """Fill the 'tick all of an animal / a day' choices from the list."""
        names = list(self.groups)
        for box, what, values in (
                (self.animal, "animal", sorted({self._parts(n)[1] for n in names} - {""})),
                (self.day, "day", sorted({self._parts(n)[0] for n in names} - {""},
                                         reverse=True))):
            box.blockSignals(True)
            box.clear()
            box.addItem("an animal…" if what == "animal" else "a day…")
            for v in values:
                n = sum(1 for x in names if self._parts(x)[1 if what == "animal" else 0] == v)
                box.addItem(f"{v}  ({n})", v)
            box.setEnabled(bool(values))
            box.blockSignals(False)

    def _tick_group(self, box, what, index):
        value = box.itemData(index)
        box.setCurrentIndex(0)
        if value is None:
            return
        part = 1 if what == "animal" else 0
        self._set_ticks([i.data(Qt.UserRole) for i in self._items()
                         if self._parts(i.data(Qt.UserRole))[part] == value], True)

    def _csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "exp_info CSV", "", "CSV files (*.csv)")
        if not path:
            return
        try:
            names = jobs.read_sessions(path)
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            QMessageBox.warning(self, "CSV", str(exc))
            return
        self.list.blockSignals(True)
        for n in names:
            self._add(n, None if n in self.groups else f"{n}   (not found)", True)
        self.list.blockSignals(False)
        self._ticks_changed()

    def _filter(self, text):
        for i in self._items():
            i.setHidden(text.lower() not in i.text().lower())
        self.grid.filter(text)

    def _tick(self, on):
        if not on:
            self._set_ticks([i.data(Qt.UserRole) for i in self._items()], False)
        elif self.views.currentIndex() == 1:
            self._set_ticks(self.grid.keys_in(), True)
        else:
            self._set_ticks([i.data(Qt.UserRole) for i in self._items() if not i.isHidden()],
                            True)

    def chosen(self):
        return [i.data(Qt.UserRole) for i in self._items() if i.checkState() == Qt.Checked]

    def _count(self):
        n = len(self.chosen())
        set_look(self.count, "small", f"{plural(n, 'session', 'sessions')} ticked." if n
                 else "No sessions ticked.")

    # --- running ------------------------------------------------------------
    def chosen_types(self):
        if not self.type_boxes:
            return list(self.s.download_types)
        return [t for t, b in self.type_boxes.items() if b.isChecked()]

    def params(self):
        keys = self.chosen()
        if not keys:
            self.progress.end("warn", "Tick at least one session.")
            return None
        if not self.target.text():
            self.progress.end("warn", "Choose where to save the files.")
            return None
        if self.mode() == "local":
            names = []
            for key in keys:
                per = self.groups.get(key, {key: [key]})
                names += [f for folders in per.values() for f in folders]
            self.last = {"sessions": sorted(set(names)), "target": self.target.text()}
            return self.last
        types = self.chosen_types()
        if not types:
            self.progress.end("warn", "Tick at least one file type.")
            return None
        folders = []
        for key in keys:
            per = self.groups.get(key)
            for t in types:
                # a session from a CSV that ManGO did not list: asked for, reported missing
                folders += [[t, f] for f in (per.get(t, []) if per else [key])]
        if set(types) != set(self.s.download_types):
            self.s.download_types = types           # next time, the same types
            config.save(self.s)
        self.last = {"sessions": keys, "folders": folders, "target": self.target.text()}
        return self.last

    def attach(self, run):
        self.set_mode("mango" if run["kind"] == "download" else "local")
        super().attach(run)

    def replace(self, chosen):
        if self.kind == "download":
            self.launch("download", dict(self.last, replace=[c["path"] for c in chosen]),
                        self.last_remote)
        else:
            self.launch("scratch_copy", dict(self.last, replace=[c["remote"] for c in chosen]))


class CleanupPage(JobPage):
    kind, start_text = "cleanup_check", "Check what is safe"
    hlsort = True

    def __init__(self, win):
        super().__init__(win, "Clean up", "Frees space. Only sessions that are completely on "
                         "ManGO can be ticked, and every file is checked again, with ManGO "
                         "re-reading its own copy, before it is deleted.")
        self.where = QComboBox()
        self.where.addItem("This PC", "local")
        self.where.addItem("Scratch drive", "scratch")
        self.where.currentIndexChanged.connect(lambda _: (self._clear(), self.update_hlsort()))
        self.controls.addLayout(row(label("Clean up", wrap=False), self.where, stretch=True))
        self.preview_btn.hide()
        self.units = table(["", "Session", "Status", "Size", "On scratch", "Details"], 5)
        self.delete_btn = button("Delete the ticked sessions…", self._delete, "danger")
        self.total = label("", "small", False)
        self.v.insertWidget(self.v.indexOf(self.results), self.units, 3)
        self.v.insertLayout(self.v.indexOf(self.results),
                            row(self.delete_btn, self.total, stretch=True))
        self.units.itemChanged.connect(lambda _: self._sum())
        self._clear()

    def refresh(self):
        self.update_hlsort()

    def remote_ok(self):
        return "" if self.where.currentData() == "scratch" else             "Only the scratch drive can be cleaned up from hlsort."

    def attach(self, run):
        self.where.setCurrentIndex(self.where.findData((run.get("params") or {}).get(
            "where", "local")))
        super().attach(run)

    def _clear(self):
        self.units.setRowCount(0)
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
        text = f"Delete {plural(len(chosen), 'session', 'sessions')}, {size}?\n"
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
        self.launch("cleanup_delete", params,
                    not self.on_hlsort.isHidden() and self.on_hlsort.isChecked())


class HistoryPage(Page):
    NAMES = {"upload": "Upload", "download": "Download", "scratch_copy": "Copy from this PC",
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
        self.update_btn = button("Update", win.update_app)
        self.v.addLayout(row(self.update_btn, button("Open the log folder", self._logs),
                             stretch=True))
        self.v.addWidget(self.update_note)
        self.v.addStretch(1)

    def refresh(self):
        s = self.s
        lines = [f"<b>{f.local}</b> → {f.collection}" for f in s.folders]
        lines.append(f"Scratch drive: {s.scratch_root or 'not used'}")
        lines.append(f"Downloads to: {s.download_target or 'not used'}")
        if s.remote_host:
            lines.append(f"Jobs on the scratch drive can run on hlsort ({s.remote_host}), "
                         f"which sees it as {s.remote_scratch}")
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
