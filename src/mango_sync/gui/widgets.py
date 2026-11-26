"""Shared pieces: style, folder table, server browser, login button, result lists."""

import html
import os
import re
import time

from PySide6.QtCore import QRect, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QStyle,
    QStyledItemDelegate, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from ..core.config import Folder
from .runner import Job, PortCheck

ACCESS_URL = "https://access.kuleuven.be/"

STYLE = """
* { font-family: "Segoe UI"; font-size: 10pt; color: #23262b; }
QMainWindow, QWizard, QDialog, QWidget#page { background: #f7f7f5; }
QWidget#sidebar { background: #ffffff; border-right: 1px solid #e3e3df; }
QLabel#brand { font-size: 15pt; font-weight: 600; padding: 18px 16px 10px 16px; }
QListWidget#nav { border: none; background: transparent; outline: none; }
QListWidget#nav::item { padding: 10px 16px; border-radius: 6px; margin: 1px 8px; }
QListWidget#nav::item:hover { background: #f2f0ec; }
QListWidget#nav::item:selected { background: #fdeedd; color: #9a4b00; }
QLabel#title { font-size: 17pt; font-weight: 600; }
QLabel#runtitle { font-size: 11pt; font-weight: 600; padding-top: 4px; }
QLabel#hint, QLabel#small { color: #666a71; }
QLabel#small { font-size: 9pt; }
QLabel#ok { color: #2f7d3b; } QLabel#bad { color: #b3261e; } QLabel#warn { color: #8a5a00; }
QFrame#card { background: #ffffff; border: 1px solid #e3e3df; border-radius: 8px; }
QPushButton { background: #ffffff; border: 1px solid #cfcfca; border-radius: 6px;
              padding: 7px 14px; }
QPushButton:hover { background: #f2f0ec; }
QPushButton:disabled { color: #a5a7ab; background: #f3f3f1; border-color: #e3e3df; }
QPushButton#primary { background: #b85c00; border-color: #b85c00; color: white;
                      font-weight: 600; }
QPushButton#primary:hover { background: #9a4b00; }
QPushButton#primary:disabled { background: #dcc3a8; border-color: #dcc3a8; color: white; }
QPushButton#danger { background: #b3261e; border-color: #b3261e; color: white; }
QPushButton#danger:disabled { background: #e0b9b6; border-color: #e0b9b6; }
QPushButton#link { border: none; background: transparent; color: #9a4b00; padding: 2px 4px;
                   text-decoration: underline; }
QLineEdit { background: white; border: 1px solid #cfcfca; border-radius: 6px; padding: 6px; }
QLineEdit:focus { border-color: #b85c00; }
QTableWidget, QTreeWidget, QListWidget, QPlainTextEdit { background: white;
    border: 1px solid #e3e3df; border-radius: 6px; gridline-color: #efefec; }
QTableWidget::item { padding: 2px 8px; }
QTableWidget::item:selected, QTreeWidget::item:selected { background: #fdeedd;
                                                          color: #23262b; }
QHeaderView::section { background: #f7f7f5; border: none; padding: 6px 8px;
                       border-bottom: 1px solid #e3e3df; color: #666a71; }
QProgressBar { border: none; border-radius: 5px; background: #e9e8e4; height: 10px; }
QProgressBar::chunk { background: #d97706; border-radius: 5px; }
"""

def light_look(app):
    """The same light look on every PC, also when Windows uses dark mode."""
    app.setStyle("Fusion")
    if hasattr(app.styleHints(), "setColorScheme"):     # Qt 6.8+
        app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    pal = QPalette()
    for role, colour in ((QPalette.Window, "#f7f7f5"), (QPalette.Base, "#ffffff"),
                         (QPalette.AlternateBase, "#f7f7f5"), (QPalette.Button, "#ffffff"),
                         (QPalette.Text, "#23262b"), (QPalette.WindowText, "#23262b"),
                         (QPalette.ButtonText, "#23262b"), (QPalette.ToolTipBase, "#ffffff"),
                         (QPalette.ToolTipText, "#23262b"), (QPalette.Mid, "#cfcfca"),
                         (QPalette.Dark, "#a5a7ab"), (QPalette.Shadow, "#a5a7ab"),
                         (QPalette.Highlight, "#b85c00"),
                         (QPalette.HighlightedText, "#ffffff"),
                         (QPalette.PlaceholderText, "#8d9097")):
        pal.setColor(role, QColor(colour))
    app.setPalette(pal)
    app.setStyleSheet(STYLE)


# status -> (shown as, colour)
STATUS = {
    "new": ("To transfer", "#23262b"), "present": ("Already there", "#666a71"),
    "identical": ("Identical", "#666a71"), "uploaded": ("Uploaded", "#2f7d3b"),
    "downloaded": ("Downloaded", "#2f7d3b"), "copied": ("Copied", "#2f7d3b"),
    "replaced": ("Replaced", "#2f7d3b"), "conflict": ("Differs", "#8a5a00"),
    "busy": ("In use, later", "#8a5a00"), "missing": ("Not on ManGO", "#8a5a00"),
    "error": ("Error", "#b3261e"), "kept": ("Kept", "#8a5a00"),
    "recycled": ("In Recycle Bin", "#2f7d3b"), "deleted": ("Deleted", "#2f7d3b"),
    "safe": ("Safe on ManGO", "#2f7d3b"), "incomplete": ("Incomplete on ManGO", "#8a5a00"),
    "not uploaded": ("Not uploaded", "#b3261e"), "differs": ("Differs", "#b3261e"),
    "empty": ("Empty", "#666a71"), "skipped": ("Skipped", "#666a71"),
}


def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def plural(n, one, many):
    return f"{n} {one if n == 1 else many}"


def duration(seconds):
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    return f"{s // 60} min" if s < 3600 else f"{s // 3600} h {s % 3600 // 60} min"


def elapsed(seconds):
    """A clock that visibly moves: 45 s, 3 min 07 s, 1 h 02 min."""
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60:02d} s"
    return f"{s // 3600} h {s % 3600 // 60:02d} min"


def label(text="", name="", wrap=True):
    w = QLabel(text)
    w.setObjectName(name)
    w.setWordWrap(wrap)
    return w


def set_look(w, name, text=None):
    """Change a label's style name (and text) and repaint it."""
    w.setObjectName(name)
    if text is not None:
        w.setText(text)
    w.style().unpolish(w)
    w.style().polish(w)


def button(text, slot=None, name=""):
    b = QPushButton(text)
    b.setObjectName(name)
    b.setCursor(Qt.PointingHandCursor)
    b.setAutoDefault(False)
    if slot:
        b.clicked.connect(lambda: slot())
    return b


def row(*items, stretch=False):
    h = QHBoxLayout()
    h.setContentsMargins(0, 0, 0, 0)
    for i in items:
        h.addLayout(i) if isinstance(i, QHBoxLayout) else h.addWidget(i)
    if stretch:
        h.addStretch(1)
    return h


def table(headers, stretch_col, editable=False):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().hide()
    t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    t.setShowGrid(False)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    if not editable:
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    for c in range(len(headers)):
        t.horizontalHeader().setSectionResizeMode(
            c, QHeaderView.Stretch if c == stretch_col else QHeaderView.ResizeToContents)
    return t


def cell(text, colour=None, data=None, tip=None):
    i = QTableWidgetItem(str(text))
    if colour:
        i.setForeground(QColor(colour))
    if data is not None:
        i.setData(Qt.UserRole, data)
    i.setToolTip(tip or str(text))
    return i


def check_cell(checked=False, enabled=True):
    i = QTableWidgetItem()
    i.setFlags((Qt.ItemIsUserCheckable | Qt.ItemIsEnabled) if enabled else Qt.NoItemFlags)
    if enabled:
        i.setCheckState(Qt.Checked if checked else Qt.Unchecked)
    return i


class PathEdit(QWidget):
    """Line edit with a Browse button for a folder."""

    changed = Signal()

    def __init__(self, text=""):
        super().__init__()
        self.edit = QLineEdit(text)
        self.edit.textChanged.connect(lambda _: self.changed.emit())
        self.setLayout(row(self.edit, button("Browse…", self._browse)))

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Choose a folder", self.edit.text())
        if d:
            self.edit.setText(os.path.normpath(d))

    def text(self):
        return self.edit.text().strip().strip('"')

    def set(self, text):
        self.edit.setText(text)


class ServerBrowser(QDialog):
    """Pick a collection by clicking through the ManGO tree."""

    def __init__(self, settings, start, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Choose a folder on ManGO")
        self.resize(560, 480)
        self.settings, self.jobs = settings, []
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.itemExpanded.connect(self._load)
        self.tree.currentItemChanged.connect(self._picked)
        self.path = QLineEdit(start or settings.server_root)
        self.note = label("You can also type a path. A folder that does not exist yet is "
                          "made at the first upload.", "small")
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        v = QVBoxLayout(self)
        for w in (self.tree, self.path, self.note, box):
            v.addWidget(w)
        self._item(self.tree.invisibleRootItem(), settings.server_root).setExpanded(True)

    def _item(self, parent, path):
        i = QTreeWidgetItem(parent, [path if parent is self.tree.invisibleRootItem()
                                     else path.rsplit("/", 1)[-1]])
        i.setData(0, Qt.UserRole, path)
        QTreeWidgetItem(i, ["Loading…"])
        return i

    def _picked(self, item, _old=None):
        if item is not None and item.data(0, Qt.UserRole):
            self.path.setText(item.data(0, Qt.UserRole))

    def _load(self, item):
        if item.data(0, Qt.UserRole + 1):
            return
        item.setData(0, Qt.UserRole + 1, True)
        job = Job("ls", {"path": item.data(0, Qt.UserRole)}, self.settings, self)

        def event(e):
            if e["type"] == "listing":
                item.takeChildren()
                for name in e["names"]:
                    self._item(item, f"{e['path'].rstrip('/')}/{name}")
            elif e["type"] == "failed":
                item.takeChildren()
                set_look(self.note, "bad", f"Could not read ManGO: {e['reason']}")
        job.event.connect(event)
        self.jobs.append(job)
        job.start()

    def done(self, result):
        for j in self.jobs:
            if j.running:
                j.stop()
        super().done(result)


class FolderTable(QWidget):
    """Which folders on this PC go to which collections on ManGO."""

    changed = Signal()

    def __init__(self, get_settings):
        super().__init__()
        self.get_settings = get_settings
        self.table = table(["Folder on this PC", "", "Folder on ManGO", "", ""], 2, True)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setWordWrap(False)
        self.table.setStyleSheet("QTableWidget::item { padding: 0; }")
        for c in (1, 3, 4):
            self.table.horizontalHeader().setSectionResizeMode(c, QHeaderView.Fixed)
            self.table.setColumnWidth(c, 92)
        self.table.itemChanged.connect(lambda _: self.changed.emit())
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(self.table)
        v.addLayout(row(button("Add a folder", self._add), stretch=True))

    def set(self, folders):
        self.table.setRowCount(0)
        for f in folders:
            self._row(f.local, f.collection)

    def get(self):
        out = []
        for r in range(self.table.rowCount()):
            local = self.table.item(r, 0).text().strip().strip('"')
            coll = self.table.item(r, 2).text().strip().rstrip("/")
            if local and coll:
                out.append(Folder(os.path.normpath(local), coll))
        return out

    def _row(self, local, coll):
        r = self.table.rowCount()
        self.table.insertRow(r)
        a, b = cell(local), cell(coll)
        self.table.setItem(r, 0, a)
        self.table.setItem(r, 2, b)
        self.table.setCellWidget(r, 1, button("Browse…", lambda: self._local(a)))
        self.table.setCellWidget(r, 3, button("Browse…", lambda: self._server(b)))
        self.table.setCellWidget(r, 4, button("Remove", lambda: self._remove(a)))

    def _add(self):
        d = QFileDialog.getExistingDirectory(self, "Choose the folder to upload")
        if d:
            name = os.path.basename(os.path.normpath(d))
            self._row(os.path.normpath(d), f"{self.get_settings().raw_root}/{name}")
            self.changed.emit()

    def _local(self, item):
        d = QFileDialog.getExistingDirectory(self, "Choose a folder", item.text())
        if d:
            item.setText(os.path.normpath(d))

    def _server(self, item):
        dlg = ServerBrowser(self.get_settings(), item.text(), self)
        if dlg.exec():
            item.setText(dlg.path.text().strip().rstrip("/"))

    def _remove(self, item):
        self.table.removeRow(item.row())
        self.changed.emit()


class LoginPanel(QWidget):
    """Log in / test buttons with a status line."""

    logged_in = Signal()

    def __init__(self, get_settings):
        super().__init__()
        self.get_settings, self.job = get_settings, None
        self.login_btn = button("Log in with the browser", self.login, "primary")
        self.test_btn = button("Test connection", self.test)
        self.cancel_btn = button("Cancel", self.cancel)
        self.cancel_btn.hide()
        self.status = label("", "hint")
        self.access = button("Open access.kuleuven.be",
                             lambda: QDesktopServices.openUrl(QUrl(ACCESS_URL)), "link")
        self.access.hide()
        self.port = PortCheck(self)
        self.port.result.connect(self._port)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.addLayout(row(self.login_btn, self.test_btn, self.cancel_btn, stretch=True))
        v.addWidget(self.status)
        v.addLayout(row(self.access, stretch=True))
        self.pending = None

    def login(self):
        if not self.get_settings().user_name:
            set_look(self.status, "bad", "Fill in your u-number first.")
            return
        self._begin("login")

    def test(self):
        self._begin("check_login")

    def _begin(self, kind):
        if self.job is not None:
            return
        self.pending = kind
        self._busy(True)
        set_look(self.status, "hint", "Contacting ManGO…")
        s = self.get_settings()
        self.port.start(s.host, s.port)

    def _busy(self, on):
        self.login_btn.setEnabled(not on)
        self.test_btn.setEnabled(not on)
        self.cancel_btn.setVisible(on)

    def _port(self, ok):
        kind, self.pending = self.pending, None
        if kind is None:
            return
        self.access.setVisible(not ok)
        if not ok:
            self._busy(False)
            set_look(self.status, "bad", "ManGO cannot be reached from this PC. Log in to "
                     "the KU Leuven network first, then try again.")
            return
        if kind == "login":
            set_look(self.status, "hint", "Your browser opens. Finish the login there; "
                     "this window continues by itself.")
        self.job = Job(kind, {}, self.get_settings(), self)
        self.job.event.connect(self._event)
        self.job.finished.connect(self._finished)
        self.job.start()

    def _event(self, e):
        if e["type"] == "login" and e.get("root_exists") is False:
            self.job.failure = {"reason": "Logged in, but your account cannot see "
                                f"{self.get_settings().server_root}."}

    def _finished(self, code):
        job, self.job = self.job, None
        self._busy(False)
        if job.failure:
            set_look(self.status, "bad", job.failure["reason"])
        elif code == 0:
            set_look(self.status, "ok", "Connected to ManGO.")
            self.logged_in.emit()
        elif code == -1:
            set_look(self.status, "hint", "Cancelled.")
        else:
            set_look(self.status, "bad", "The login did not finish.")

    def cancel(self):
        self.pending = None
        if self.job is not None:
            self.job.stop()
        else:
            self._busy(False)


class Results(QWidget):
    """The outcome per file, problems first; identical files are only counted."""

    replace = Signal(list)
    MAX_ROWS = 3000
    QUIET = {"identical", "present"}

    def __init__(self, there="ManGO"):
        super().__init__()
        self.there = there
        self.summary = label("", "hint")
        self.list = table(["Result", "File", "Details"], 1)
        self.conflict_text = label("", "warn")
        self.conflicts = table(["", "File", "This PC", there], 1)
        self.replace_btn = button("Replace the ticked files…", self._replace)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        for w in (self.summary, self.list, self.conflict_text, self.conflicts):
            v.addWidget(w)
        v.addLayout(row(self.replace_btn, stretch=True))
        self.clear()

    def clear(self):
        self.counts, self.rows = {}, []
        self.list.setRowCount(0)
        self.conflicts.setRowCount(0)
        self.summary.setText("")
        self._show_conflicts()

    def _show_conflicts(self):
        n = self.conflicts.rowCount()
        for w in (self.conflict_text, self.conflicts, self.replace_btn):
            w.setVisible(bool(n))
        self.conflict_text.setText(
            f"{plural(n, 'file differs', 'files differ')} from the copy already on "
            f"{self.there}. Nothing was replaced. Tick a file only if you are sure it "
            "should be replaced.")

    def add(self, e):
        status = e["status"]
        self.counts[status] = self.counts.get(status, 0) + 1
        self.summary.setText("   ".join(f"{STATUS[k][0]}: {v}" for k, v in self.counts.items()))
        if status == "conflict":
            r = self.conflicts.rowCount()
            self.conflicts.insertRow(r)
            self.conflicts.setItem(r, 0, check_cell())
            self.conflicts.setItem(r, 1, cell(e["path"], data=e, tip=e.get("reason")))
            for c, side in ((2, "local"), (3, "remote")):
                self.conflicts.setItem(
                    r, c, cell(f"{human(e[side + '_size'])}, {e[side + '_date']}"))
            self._show_conflicts()
        elif status not in self.QUIET and self.list.rowCount() < self.MAX_ROWS:
            text, colour = STATUS[status]
            r = self.list.rowCount()
            self.list.insertRow(r)
            self.list.setItem(r, 0, cell(text, colour))
            self.list.setItem(r, 1, cell(e["path"]))
            self.list.setItem(r, 2, cell(e.get("reason") or
                                         (human(e["size"]) if "size" in e else "")))

    def _replace(self):
        chosen = [self.conflicts.item(r, 1).data(Qt.UserRole)
                  for r in range(self.conflicts.rowCount())
                  if self.conflicts.item(r, 0).checkState() == Qt.Checked]
        if not chosen:
            return
        names = "\n".join(os.path.basename(c["path"]) for c in chosen[:8])
        more = f"\n… and {len(chosen) - 8} more" if len(chosen) > 8 else ""
        after = ("The old copies go to the ManGO trash." if self.there == "ManGO"
                 else "The old copies cannot be recovered.")
        if QMessageBox.question(
                self, "Replace files", f"Replace {plural(len(chosen), 'file', 'files')}?"
                f"\n\n{names}{more}\n\n{after}") == QMessageBox.Yes:
            self.replace.emit(chosen)


class _Step:
    """One step of a run: a line of text and its own bar."""

    MARK = {"pending": ("○", "#a5a7ab"), "active": ("●", "#b85c00"),
            "done": ("✓", "#2f7d3b"), "stopped": ("■", "#8a5a00")}

    def __init__(self, name, layout):
        self.name, self.state, self.info, self.final, self.moved = name, "pending", "", "", False
        self.label = label("", "", False)
        self.label.setTextFormat(Qt.RichText)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        layout.addWidget(self.label)
        layout.addWidget(self.bar)
        self.paint()

    def set(self, state, info=None):
        self.state = state
        if info is not None:
            self.info = info
        if state == "done":
            self.bar.setRange(0, 1000)
            self.bar.setValue(1000)
            self.info = self.final if self.moved else "nothing to do"
        self.paint()

    def paint(self):
        mark, colour = self.MARK[self.state]
        name_colour = "#a5a7ab" if self.state == "pending" else "#23262b"
        text = (f"<span style='color:{colour}'>{mark}</span>&nbsp; "
                f"<span style='color:{name_colour}'>{html.escape(self.name)}</span>")
        if self.info:
            text += f"<span style='color:#666a71'>&nbsp; · &nbsp;{html.escape(self.info)}</span>"
        self.label.setText(text)

    def remove(self):
        for w in (self.label, self.bar):
            w.hide()
            w.deleteLater()


class Progress(QWidget):
    """A bar for each step of a run, with speed, time left and outage countdown."""

    def __init__(self):
        super().__init__()
        # what is running (e.g. "Preview of the upload ... · nothing is sent") and for how long
        self.title = label("", "runtitle", True)
        self.title.setTextFormat(Qt.RichText)
        self.title.hide()
        self.what, self.started = "", None
        self.clock = QTimer(self)
        self.clock.timeout.connect(self._show_title)
        self.text, self.file = label("", "", False), label("", "small", False)
        self.file.setTextFormat(Qt.RichText)
        self.note = label("", "warn", False)
        self.note.hide()
        self._shown_name, self._fkey, self._fsamples = "", None, []
        self.busy = QProgressBar()          # moves until the first step starts
        self.busy.setTextVisible(False)
        self.busy.setFixedHeight(8)
        self.busy.setRange(0, 0)
        self.box = QVBoxLayout()
        self.box.setSpacing(3)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(self.title)
        v.addWidget(self.text)
        v.addWidget(self.busy)
        v.addLayout(self.box)
        v.addSpacing(4)
        v.addWidget(self.file)
        v.addWidget(self.note)
        self.steps, self.current, self.samples, self.running = [], None, [], False
        self.hide()

    def _clear(self):
        for s in self.steps:
            s.remove()
        self.steps, self.current = [], None

    def begin(self, text, what=""):
        """A new run starts (or waits for another one). what: a title saying what
        runs; it stays above the steps, with the time it has been running."""
        self._clear()
        self.show()
        self.what, self.started = what, time.monotonic()
        self._show_title()
        if what:
            self.clock.start(1000)
        self.running, self.samples = True, []
        set_look(self.text, "", text)
        self.text.show()
        self.busy.show()
        self.file.setText("")
        self.file.show()
        self.note.hide()
        self._shown_name, self._fkey, self._fsamples = "", None, []

    def end(self, look, text):
        """Show the outcome. The steps of the run that just ended stay visible."""
        self.show()
        self.busy.hide()
        self.file.hide()
        self.note.hide()
        set_look(self.text, look, text)
        self.text.show()
        self.clock.stop()
        if not self.running:
            self._clear()           # a message before any run: no old steps under it
            self.title.hide()
        else:
            self._show_title(done=True)
            if self.current is not None and self.current.state == "active":
                self.current.set("stopped")
        self.running = False

    def _show_title(self, done=False):
        if not self.what:
            self.title.hide()
            return
        took = elapsed(time.monotonic() - self.started)
        self.title.setText(f"{html.escape(self.what)}<span style='color:#666a71; "
                           f"font-weight:400'>&nbsp; · &nbsp;"
                           f"{'took' if done else 'running for'} {took}</span>")
        self.title.show()

    def complete(self):
        """The run reached its end: every step is done."""
        for s in self.steps:
            s.set("done")
        self.current = None
        self.busy.hide()
        self.file.setText("")
        self.note.hide()

    def _start(self, text, i):
        self.busy.hide()
        self.text.hide()
        if i is None or i >= len(self.steps):
            self.steps.append(_Step(text, self.box))
            i = len(self.steps) - 1
        for s in self.steps[:i]:
            if s.state != "done":
                s.set("done")
        self.current = self.steps[i]
        self.current.name = text
        self.current.set("active")
        self.samples = []

    def event_(self, e, now):
        kind = e["type"]
        if kind == "steps":
            self._clear()
            for name in e["names"]:
                self.steps.append(_Step(name, self.box))
        elif kind == "phase":
            self._start(e["text"], e.get("step"))
        elif kind == "plan":
            self.samples = []
        elif kind == "note":
            self.note.setText(e["text"])
            self.note.show()
        elif kind == "waiting":
            set_look(self.text, "warn", "Connection lost. Waiting for it to return "
                     f"(pausing after {duration(e['seconds_left'])})…")
            self.text.show()
            self.samples, self._fsamples = [], []
        elif kind == "progress" and self.current is not None:
            if e["total"]:
                self._progress(self.current, e, now)
            self._file_line(e, now)

    # files at least this large get their own numbers on the file line
    BIG = 50 * 1024 * 1024

    @staticmethod
    def _speed(samples, now, value, window, after):
        """Add (now, value) to samples; bytes per second over the last `window`
        seconds once `after` seconds are covered, else None."""
        samples[:] = [s for s in samples if now - s[0] < window] + [(now, value)]
        (t0, d0), (t1, d1) = samples[0], samples[-1]
        return (d1 - d0) / (t1 - t0) if t1 - t0 >= after and d1 > d0 else None

    def _file_line(self, e, now):
        """The exact file being worked on, what happens to it, how far it is and how fast."""
        name = e.get("name") or ""
        if name != self._shown_name:
            self._shown_name = name
            self.note.hide()                # notes are about the previous file
        if (name, e.get("stage")) != self._fkey:
            self._fkey, self._fsamples = (name, e.get("stage")), []
        if not name:
            self.file.setText("")
            return
        base = re.split(r"[\\/]", name.rstrip("\\/"))[-1]
        folder = name[:len(name.rstrip("\\/")) - len(base)].rstrip("\\/")
        if len(folder) > 110:
            folder = "…" + folder[-108:]
        line = f"<b>{html.escape(base)}</b>"
        if e.get("stage"):
            line += f" &nbsp;·&nbsp; {html.escape(e['stage'])}"
        done, total = e.get("file_done"), e.get("file_total")
        if total and total >= self.BIG and done is not None:
            done = max(0, min(done, total))
            line += (f" &nbsp;·&nbsp; {human(done)} of {human(total)}"
                     f" ({100 * done / total:.0f}%)")
            speed = self._speed(self._fsamples, now, done, 10, 1)
            if speed:
                line += (f" &nbsp;·&nbsp; <b>{human(speed)}/s</b>, about "
                         f"{duration((total - done) / speed)} left")
        elif total:
            line += f" &nbsp;·&nbsp; {human(total)}"
        if folder:
            line += f"<br><span style='color:#8d9097'>{html.escape(folder)}</span>"
        self.file.setText(line)

    def _progress(self, step, e, now):
        self.text.hide()                # a connection warning is over once data moves
        done, total, unit = e["done"], e["total"], e.get("unit")
        step.moved = True
        step.bar.setRange(0, 1000)
        step.bar.setValue(int(1000 * min(done, total) / total))
        if unit:
            info = f"{done:,} of {total:,} {unit}"
            step.final = f"{total:,} {unit}"
            n = e.get("listed")
            if n is not None:
                files = f"{n:,} {'file' if n == 1 else 'files'}"
                info += f", {files} found"
                step.final += f", {files}"
            rate = self._speed(self.samples, now, done, 30, 3)
            if rate and done < total:
                info += f", about {duration((total - done) / rate)} left"
        else:
            info = f"{human(done)} of {human(total)}"
            step.final = human(total)
            speed = self._speed(self.samples, now, done, 20, 2)
            if speed:
                info += f", {human(speed)}/s, about {duration((total - done) / speed)} left"
        step.set(step.state, info)


# --------------------------------------------------------------------------
# Overview of sessions: rows = days, columns = animals, a mark per file type
# --------------------------------------------------------------------------
def type_marks(types):
    """{type: short mark} that differ from each other: TDMS -> TD, FLIR -> FL, ..."""
    marks = {}
    for t in types:
        letters = re.sub(r"[^A-Za-z0-9]", "", t) or t
        n = 2
        while letters[:n].upper() in marks.values() and n < len(letters):
            n += 1
        mark = letters[:n].upper()
        while mark in marks.values():
            mark += "'"
        marks[t] = mark
    return marks


def _animal_order(name):
    m = re.match(r"^([A-Za-z]*)(\d*)(.*)$", name)
    return (m[1].upper(), int(m[2]) if m[2] else -1, m[3])


class _MarksDelegate(QStyledItemDelegate):
    BOX_W, BOX_H, GAP = 22, 16, 3

    def __init__(self, grid):
        super().__init__(grid)
        self.grid = grid

    def paint(self, p, option, index):
        key = index.data(SessionGrid.KEY)
        if not key:
            return
        present = index.data(SessionGrid.TYPES) or ()
        p.save()
        if key in self.grid.ticked:
            p.fillRect(option.rect, QColor("#fbd9b0"))
        elif option.state & QStyle.State_MouseOver:
            p.fillRect(option.rect, QColor("#f2f0ec"))
        font = p.font()
        font.setPointSizeF(7.5)
        font.setBold(True)
        p.setFont(font)
        x = option.rect.left() + 4
        y = option.rect.center().y() - self.BOX_H // 2
        for t in self.grid.types:
            box = QRect(x, y, self.BOX_W, self.BOX_H)
            if t in present:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#2f7d3b"))
                p.drawRoundedRect(box, 3, 3)
                p.setPen(QColor("white"))
            else:
                p.setPen(QColor("#d6d6d1"))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(box.adjusted(0, 0, -1, -1), 3, 3)
                p.setPen(QColor("#c2c2bc"))
            p.drawText(box, Qt.AlignCenter, self.grid.marks[t])
            x += self.BOX_W + self.GAP
        p.restore()

    def sizeHint(self, option, index):
        n = max(1, len(self.grid.types))
        return QSize(8 + n * (self.BOX_W + self.GAP), self.BOX_H + 10)


class SessionGrid(QTableWidget):
    """Which file types are there for each animal on each day. Clicking a cell ticks
    that session; clicking a day or an animal ticks the whole row or column."""

    KEY, TYPES = Qt.UserRole, Qt.UserRole + 1
    toggled = Signal(list, bool)        # keys, ticked or not

    def __init__(self):
        super().__init__(0, 0)
        self.types, self.marks, self.ticked = [], {}, set()
        self.days, self.animals = [], []
        self.setItemDelegate(_MarksDelegate(self))
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setMouseTracking(True)
        self.setStyleSheet("QTableWidget { gridline-color: #ecece8; }")
        self.cellClicked.connect(self._cell)
        self.horizontalHeader().sectionClicked.connect(lambda c: self._line(col=c))
        self.verticalHeader().sectionClicked.connect(lambda r: self._line(row=r))
        self.horizontalHeader().setToolTip("Click an animal to tick all its sessions")
        self.verticalHeader().setToolTip("Click a day to tick all its sessions")

    def set_sessions(self, groups, types):
        """groups: {"day_animal": {type: [folders]}}; types: the file types to show."""
        self.types, self.marks = list(types), type_marks(types)
        cells = {}
        for key, per_type in groups.items():
            day, _, animal = key.partition("_")
            cells[(day, animal)] = (key, set(per_type))
        self.days = sorted({d for d, _ in cells}, reverse=True)
        self.animals = sorted({a for _, a in cells}, key=_animal_order)
        self.clear()
        self.setRowCount(len(self.days))
        self.setColumnCount(len(self.animals))
        self.setVerticalHeaderLabels(self.days)
        self.setHorizontalHeaderLabels(self.animals)
        for r, day in enumerate(self.days):
            for c, animal in enumerate(self.animals):
                key, present = cells.get((day, animal), (None, set()))
                item = QTableWidgetItem()
                item.setFlags(Qt.ItemIsEnabled)
                if key:
                    item.setData(self.KEY, key)
                    item.setData(self.TYPES, sorted(present))
                    lines = [f"{chr(0x2713) if t in present else chr(0x2717)}  {t}"
                             for t in self.types]
                    item.setToolTip(key + "\n" + "\n".join(lines) + "\n\nClick to tick it")
                self.setItem(r, c, item)
        width = _MarksDelegate.BOX_W + _MarksDelegate.GAP
        self.horizontalHeader().setMinimumSectionSize(40)
        self.horizontalHeader().setDefaultSectionSize(8 + max(1, len(self.types)) * width)
        self.verticalHeader().setDefaultSectionSize(_MarksDelegate.BOX_H + 10)

    def set_ticked(self, keys):
        self.ticked = set(keys)
        self.viewport().update()

    def filter(self, text):
        """Show only the rows and columns with a session whose name contains text."""
        text = text.lower()
        rows, cols = set(), set()
        for r in range(self.rowCount()):
            for c in range(self.columnCount()):
                key = self.item(r, c).data(self.KEY)
                if key and text in key.lower():
                    rows.add(r)
                    cols.add(c)
        for r in range(self.rowCount()):
            self.setRowHidden(r, r not in rows)
        for c in range(self.columnCount()):
            self.setColumnHidden(c, c not in cols)

    def keys_in(self, row=None, col=None):
        """Session keys of the shown cells (of one row or column)."""
        out = []
        for r in range(self.rowCount()):
            if self.isRowHidden(r) or (row is not None and r != row):
                continue
            for c in range(self.columnCount()):
                if self.isColumnHidden(c) or (col is not None and c != col):
                    continue
                key = self.item(r, c).data(self.KEY)
                if key:
                    out.append(key)
        return out

    def _cell(self, r, c):
        key = self.item(r, c).data(self.KEY)
        if key:
            self.toggled.emit([key], key not in self.ticked)

    def _line(self, row=None, col=None):
        keys = self.keys_in(row, col)
        if keys:
            self.toggled.emit(keys, not all(k in self.ticked for k in keys))
