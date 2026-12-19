"""The UE4SS tab of a server that can use it."""
import os

from PyQt5 import QtCore, QtGui, QtWidgets as W

from . import settings, ue4ss


class Ue4ssPage(W.QWidget):
    def __init__(self, win, server, page):
        super().__init__()
        self.win, self.server, self.page, self.release, self.error, self.seen = win, server, page, None, "", False
        col = W.QVBoxLayout(self)
        col.setContentsMargins(0, 12, 0, 0)
        col.addWidget(W.QLabel("UE4SS loads script mods (Lua and Blueprint). Mods that are only .pak files usually don't need "
                               "it.", objectName="muted", wordWrap=True))
        self.problem = W.QLabel(objectName="warning", wordWrap=True)
        col.addWidget(self.problem)
        box = W.QGroupBox("Version")
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(24)
        self.have, self.newest = W.QLabel(), W.QLabel()
        form.addRow("Installed", self.have)
        form.addRow("Latest", self.newest)
        col.addWidget(box)
        row = W.QHBoxLayout()
        self.install_b = W.QPushButton("Install", objectName="primary", clicked=self.install)
        self.check_b = W.QPushButton("Check for updates", clicked=self.check)
        self.turn_b = W.QPushButton("Turn off", clicked=self.turn)
        self.mods_b = W.QPushButton("Open mods folder", clicked=self.open_mods)
        notes = W.QPushButton("Release page", clicked=lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(
            f"https://github.com/{server.d['ue4ss']['repo']}/releases/latest")))
        for b in (self.install_b, self.check_b, self.turn_b, self.mods_b, notes):
            row.addWidget(b)
        row.addStretch(1)
        col.addLayout(row)
        self.auto = W.QCheckBox("Also update UE4SS when this server is updated from the Game updates page or on its schedule")
        self.auto.setChecked(ue4ss.automatic(server))
        self.auto.toggled.connect(self.set_auto)
        col.addWidget(self.auto)
        col.addWidget(W.QLabel("Your mods, which ones are on, and your settings are kept, and everything is backed up first. "
                               "A new version of UE4SS or the game can break mods until their makers update them. If the "
                               "server won't start, turn UE4SS off here.", objectName="muted", wordWrap=True))
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono")
        col.addWidget(self.out, 1)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.seen and not self.win.job:
            self.check()

    def refresh(self):
        s, running = ue4ss.state(self.server), bool(self.page.snap and self.page.snap["running"])
        self.have.setText(("Not installed" if not s["installed"] else s["version"] or s["about"] or "Unknown version") +
                          ("" if s["on"] or not s["installed"] else "  ·  turned off"))
        self.newest.setText(self.release.version if self.release else self.error or "Not checked yet")
        self.problem.setText(f"UE4SS stopped with an error the last time it ran, so its mods weren't loaded: {s['problem']}")
        self.problem.setVisible(bool(s["problem"]))
        free = not self.win.job and not self.win.download
        current = bool(self.release) and s["version"] == self.release.version
        self.install_b.setText("Install again" if current else "Update" if s["installed"] else "Install")
        self.install_b.setEnabled(free)
        self.check_b.setEnabled(free)
        self.turn_b.setText("Turn off" if s["on"] else "Turn on")
        self.turn_b.setEnabled(free and s["installed"] and not running)
        self.turn_b.setToolTip("Stop the server first." if running else "")
        self.mods_b.setEnabled(s["installed"])
        self.auto.setEnabled(s["installed"])

    def check(self):
        self.seen = True

        def work(_):
            try:
                self.release, self.error = ue4ss.latest(self.server), ""
            except ue4ss.Ue4ssError as e:
                self.error = str(e)
        self.win.run_job("Checking for UE4SS updates", work)

    def install(self):
        s = ue4ss.state(self.server)
        text = (f"The {self.server.name} edition of UE4SS is downloaded from github.com/{self.server.d['ue4ss']['repo']}. ")
        if s["installed"]:
            text += "Your current UE4SS and mods are backed up first, and your mods are carried over. "
        programs = ue4ss.program_mods(self.server)
        if programs:
            text += (f"\n\n{', '.join(programs)} may crash the server with another version of UE4SS, until its maker "
                     "updates it. Look for a new version of it first.")
        if self.page.snap["running"]:
            text += "\n\n" + self.page.who_is_on() + " The server starts again when it's done."
        if not self.win.ask("Update UE4SS?" if s["installed"] else "Install UE4SS?", text, "Update" if s["installed"] else "Install"):
            return
        self.out.clear()

        def work(report):
            self.release = ue4ss.latest(self.server)
            self.server.while_stopped(lambda: ue4ss.install(self.server, self.release, report), report)
        self.win.run_job("Installing UE4SS", work, self.out.appendPlainText)

    def turn(self):
        on = not ue4ss.state(self.server)["on"]
        self.win.run_job(f"Turning UE4SS {'on' if on else 'off'}", lambda _: ue4ss.turn(self.server, on))

    def open_mods(self):
        path = os.path.join(ue4ss.home(self.server) or "", "Mods")
        if os.path.isdir(path):
            os.startfile(path)

    def set_auto(self, on):
        try:
            ue4ss.set_automatic(self.server, on)
        except (OSError, settings.SettingsError) as e:
            W.QMessageBox.warning(self, "Not saved", str(e))
