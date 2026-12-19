"""The page that installs and updates SteamCMD."""
import datetime
import os

from PyQt5 import QtCore, QtWidgets as W

from . import settings, steamcmd


def built(version):
    return f"{datetime.datetime.fromtimestamp(version):%d %B %Y} (build {version})".lstrip("0")


class SteamCmdPage(W.QWidget):
    def __init__(self, window):
        super().__init__(objectName="page")
        self.win, self.latest, self.checked = window, None, False
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 18)
        layout.addWidget(W.QLabel("SteamCMD", objectName="title"))
        layout.addWidget(W.QLabel("Valve's tool for downloading game servers. The Update tabs use it.",
                                  objectName="muted"))
        box = W.QGroupBox("Details")
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(24)
        self.place, self.version, self.newest = W.QLabel(), W.QLabel(), W.QLabel()
        for label, w in (("Location", self.place), ("Installed version", self.version),
                         ("Latest version", self.newest)):
            w.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            name = W.QLabel(label)
            name.setMinimumWidth(130)
            form.addRow(name, w)
        layout.addWidget(box)
        bar = W.QHBoxLayout()
        self.update_b = W.QPushButton("Update", clicked=self.update_it)
        self.check_b = W.QPushButton("Check for updates", clicked=self.check)
        self.open_b = W.QPushButton("Open folder", clicked=lambda: os.startfile(os.path.dirname(steamcmd.find())))
        self.use_b = W.QPushButton("Use another copy…", clicked=self.choose)
        self.install_b = W.QPushButton("Install…", clicked=self.install)
        for b in (self.update_b, self.check_b, self.open_b):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(self.use_b)
        bar.addWidget(self.install_b)
        layout.addLayout(bar)
        layout.addWidget(W.QLabel("SteamCMD also updates itself each time it runs, so a server update brings it up to "
                                  "date too.", objectName="muted", wordWrap=True))
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono",
                                    placeholderText="SteamCMD's output appears here, mostly once it finishes.")
        layout.addWidget(self.out, 1)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.checked and not self.win.job:
            self.check()

    def refresh(self):
        exe = steamcmd.find()
        there, have, free = os.path.isfile(exe), steamcmd.installed_version(exe), not (self.win.job or self.win.download)
        self.place.setText(exe if there else f"Not found at {exe}")
        self.version.setText(built(have[0]) if have else "Not set up yet. Choose Update to finish it." if there
                             else "Not installed")
        newest = self.latest or "Not checked yet"
        if isinstance(self.latest, int):
            newest = built(self.latest) + (", update available" if have and have[0] < self.latest else "")
        self.newest.setText(newest)
        for b, on in ((self.update_b, there), (self.check_b, True), (self.use_b, True), (self.install_b, True)):
            b.setEnabled(on and free)
        self.open_b.setEnabled(there)
        self.install_b.setText("Install another copy…" if there else "Install…")
        primary = self.update_b if there else self.install_b
        for b in (self.update_b, self.install_b):
            name = "primary" if b is primary else ""
            if b.objectName() != name:
                b.setObjectName(name)
                b.style().unpolish(b)
                b.style().polish(b)

    def check(self):
        self.checked = True

        def work(_):
            have = steamcmd.installed_version(steamcmd.find())
            try:
                self.latest = steamcmd.latest_version(have[1] if have else "win64")
            except steamcmd.SteamCmdError as e:
                self.latest = str(e)
        self.win.run_job("Checking for SteamCMD updates", work)

    def update_it(self):
        self.out.clear()
        exe = steamcmd.find()
        self.win.run_job("Updating SteamCMD", lambda report: steamcmd.update(exe, report), self.out.appendPlainText,
                         done=self.check)

    def choose(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "Choose steamcmd.exe", os.path.dirname(steamcmd.find()),
                                                "SteamCMD (steamcmd.exe)")
        if path:
            self.use(path)

    def use(self, path):
        try:
            steamcmd.use(path)
        except (OSError, settings.SettingsError) as e:
            return W.QMessageBox.warning(self, "Location not changed", str(e))
        self.check()

    def install(self):
        current = os.path.dirname(steamcmd.find())
        start = current if os.path.isdir(current) else os.path.splitdrive(current)[0] + "\\"
        chosen = W.QFileDialog.getExistingDirectory(self, "Choose where to install SteamCMD", start)
        if not chosen:
            return
        existing = os.path.join(os.path.normpath(chosen), "steamcmd.exe")
        if os.path.isfile(existing):
            if self.win.ask("Use the copy that's already there?", f"{existing} exists. The app can use it as it is.",
                            "Use this copy"):
                self.use(existing)
            return
        try:
            folder = steamcmd.target_folder(chosen)
        except (OSError, steamcmd.SteamCmdError) as e:
            return W.QMessageBox.warning(self, "Choose another folder", str(e))
        text = f"It goes in {folder} and is downloaded from Valve."
        if os.path.isfile(steamcmd.find()):
            text += ("\n\nThe app uses the new copy from then on. The current one isn't removed, and any scripts of "
                     "your own keep using it.")
        if self.win.ask("Install SteamCMD?", text, "Install"):
            self.out.clear()
            self.win.run_job("Installing SteamCMD", lambda report: steamcmd.install(folder, report),
                             self.out.appendPlainText, done=self.check)
