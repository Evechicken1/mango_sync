"""First-run setup."""

import os
import shutil

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QFileDialog, QFormLayout, QGroupBox, QLineEdit, QMessageBox,
    QRadioButton, QVBoxLayout, QWizard, QWizardPage,
)

from ..core import config
from .widgets import FolderTable, LoginPanel, PathEdit, button, label, row


class SetupWizard(QWizard):
    def __init__(self, settings=None, parent=None):
        super().__init__(parent)
        self.settings = settings or config.Settings()
        self.setWindowTitle("ManGO Sync setup")
        self.setWizardStyle(QWizard.ModernStyle)
        self.setOption(QWizard.NoBackButtonOnStartPage)
        self.resize(860, 620)
        self.account, self.preset = AccountPage(self), PresetPage(self)
        self.folders, self.places = FoldersPage(self), PlacesPage(self)
        self.check = CheckPage(self)
        for p in (self.account, self.preset, self.folders, self.places, self.check):
            self.addPage(p)

    def collect(self):
        for p in (self.account, self.preset, self.folders, self.places):
            p.store(self.settings)
        return self.settings

    def accept(self):
        config.save(self.collect())
        super().accept()


class Page(QWizardPage):
    def __init__(self, wizard, title, subtitle):
        super().__init__()
        self.w = wizard
        self.setTitle(title)
        self.setSubTitle(subtitle)
        self.v = QVBoxLayout(self)

    def store(self, s):
        pass


class AccountPage(Page):
    def __init__(self, w):
        super().__init__(w, "Your ManGO account",
                         "You log in through the browser, as on the ManGO website. Your "
                         "password is never stored in this app.")
        s = w.settings
        self.user = QLineEdit(s.user_name)
        self.user.setPlaceholderText("u0123456")
        self.user.textChanged.connect(lambda _: self.completeChanged.emit())
        self.zone, self.host = QLineEdit(s.zone), QLineEdit(s.host)
        self.root = QLineEdit(s.server_root)
        form = QFormLayout()
        form.addRow("u-number", self.user)
        self.v.addLayout(form)
        self.advanced = QGroupBox()
        f2 = QFormLayout(self.advanced)
        f2.addRow("Zone", self.zone)
        f2.addRow("Server", self.host)
        f2.addRow("Lab folder on ManGO", self.root)
        self.advanced.hide()
        show = QCheckBox("Show server details (filled in for the lab)")
        show.toggled.connect(self.advanced.setVisible)
        self.v.addWidget(show)
        self.v.addWidget(self.advanced)
        self.login = LoginPanel(self.current)
        self.v.addWidget(self.login)
        self.v.addStretch(1)
        self.v.addWidget(label("You can also log in later. A login lasts about a week.",
                               "small"))
        self.v.addLayout(row(button("Copy the settings of another PC…", self._import, "link"),
                             stretch=True))

    def current(self):
        self.store(self.w.settings)
        return self.w.settings

    def store(self, s):
        s.user_name = self.user.text().strip()
        s.zone, s.host = self.zone.text().strip(), self.host.text().strip()
        s.server_root = self.root.text().strip().rstrip("/")

    def isComplete(self):
        return bool(self.user.text().strip())

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, "Settings of another PC", "", "*.json")
        if not path:
            return
        try:
            s = config.import_from(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Import", f"This file could not be read:\n{exc}")
            return
        s.user_name = self.user.text().strip()
        self.w.settings = s
        self.zone.setText(s.zone)
        self.host.setText(s.host)
        self.root.setText(s.server_root)
        for p in (self.w.preset, self.w.folders, self.w.places):
            p.show_settings(s)


class PresetPage(Page):
    def __init__(self, w):
        super().__init__(w, "What is this PC for?",
                         "This only fills in suggestions; you can change every folder next.")
        self.group, self.chosen = QButtonGroup(self), None
        for name, (text, _) in config.PRESETS.items():
            b = QRadioButton(name)
            b.setProperty("preset", name)
            self.group.addButton(b)
            self.v.addWidget(b)
            hint = label(text, "small")
            hint.setIndent(24)
            self.v.addWidget(hint)
        self.v.addStretch(1)
        self.show_settings(w.settings)

    def show_settings(self, s):
        for b in self.group.buttons():
            b.setChecked(b.property("preset") == s.preset)
        self.chosen = s.preset

    def name(self):
        return self.group.checkedButton().property("preset")

    def validatePage(self):
        # fill in suggestions only when the choice changed, never over existing work
        name = self.name()
        if name != self.chosen:
            current = self.w.folders.table.get()
            if not current or current == config.preset_folders(self.chosen):
                self.w.folders.table.set(config.preset_folders(name))
            self.chosen = name
        return True

    def store(self, s):
        s.preset = self.name()


class FoldersPage(Page):
    def __init__(self, w):
        super().__init__(w, "Which folders should be uploaded?",
                         "Each folder on this PC goes to one folder on ManGO. Leave the list "
                         "empty if this PC only downloads.")
        self.table = FolderTable(lambda: w.settings)
        self.v.addWidget(self.table)
        self.v.addWidget(label("The first level inside each folder should be your sessions, "
                               "named date_animal, for example 261101_XT040.", "small"))
        self.show_settings(w.settings)

    def show_settings(self, s):
        self.table.set(s.folders)

    def store(self, s):
        s.folders = self.table.get()


class PlacesPage(Page):
    def __init__(self, w):
        super().__init__(w, "Scratch drive and downloads",
                         "Both are optional. Clear a field if this PC does not use it.")
        form = QFormLayout()
        self.scratch, self.download = PathEdit(), PathEdit()
        self.types = QLineEdit()
        form.addRow("Scratch drive", self.scratch)
        form.addRow("", label("The folder that holds raw_data and preprocessed_data.", "small"))
        form.addRow("Download to", self.download)
        form.addRow("Data to download", self.types)
        form.addRow("", label("Folder names below raw, separated by commas.", "small"))
        self.v.addLayout(form)
        self.v.addStretch(1)
        self.show_settings(w.settings)

    def show_settings(self, s):
        self.scratch.set(s.scratch_root)
        self.download.set(s.download_target)
        self.types.setText(", ".join(s.download_types))

    def store(self, s):
        s.scratch_root, s.download_target = self.scratch.text(), self.download.text()
        s.download_types = [t.strip() for t in self.types.text().split(",") if t.strip()]


class CheckPage(Page):
    def __init__(self, w):
        super().__init__(w, "Check", "You can change all of this later under Settings.")
        self.box = label("")
        self.box.setTextFormat(Qt.RichText)
        self.v.addWidget(self.box)
        self.v.addStretch(1)
        self.has_errors = False

    def initializePage(self):
        s = self.w.collect()
        found = config.problems(s)
        self.has_errors = any(level == "error" for level, _ in found)
        lines = []
        for f in s.folders:
            if os.path.isdir(f.local):
                free = shutil.disk_usage(f.local).free
                lines.append(f"<span style='color:#2f7d3b'>OK</span> &nbsp; {f.local} → "
                             f"{f.collection} ({free / 1e9:.0f} GB free)")
        if not s.folders:
            lines.append("No folders to upload from this PC.")
        if s.scratch_root and os.path.isdir(s.scratch_root):
            ok = os.access(s.scratch_root, os.W_OK)
            lines.append(f"<span style='color:#2f7d3b'>OK</span> &nbsp; Scratch drive "
                         f"{s.scratch_root}{'' if ok else ' (read only)'}")
        for level, text in found:
            colour = "#b3261e" if level == "error" else "#8a5a00"
            word = "Fix first" if level == "error" else "Note"
            lines.append(f"<span style='color:{colour}'>{word}</span> &nbsp; {text}")
        self.box.setText("<br><br>".join(lines))
        self.completeChanged.emit()

    def isComplete(self):
        return not self.has_errors
