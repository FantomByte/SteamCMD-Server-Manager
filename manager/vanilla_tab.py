"""The Minecraft tab of a vanilla Minecraft server: moving it to a newer release from Mojang, and back."""
import os

from PyQt5 import QtWidgets as W

from . import vanilla
from .servers import ServerError


class VanillaTab(W.QWidget):
    def __init__(self, win, server, page):
        super().__init__()
        self.win, self.server, self.page = win, server, page
        self.found, self.error, self.seen = [], "", False
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 12, 0, 0)

        box = W.QGroupBox("Minecraft")
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(24)
        self.have, self.latest = W.QLabel(), W.QLabel(wordWrap=True)
        form.addRow("Installed", self.have)
        form.addRow("Newest release", self.latest)
        row = W.QHBoxLayout()
        self.versions = W.QComboBox()
        self.versions.setMinimumWidth(200)
        self.versions.currentIndexChanged.connect(lambda _: self.buttons())
        self.check_b = W.QPushButton("Check for a new release", clicked=self.check)
        self.update_b = W.QPushButton("Update…", objectName="primary", clicked=self.update)
        row.addWidget(self.versions)
        row.addWidget(self.update_b)
        row.addWidget(self.check_b)
        row.addStretch(1)
        form.addRow("Update to", row)
        form.addRow(W.QLabel("Releases come from Mojang and are checked against its checksums. The server stops, its world "
                             "is backed up, the start script is pointed at the new jar, and it starts again. The old jar "
                             "is kept. A world opened in a newer version can't go back without its backup, and players "
                             "need the same version to join: the Minecraft launcher moves them to the newest release by "
                             "itself. Tick the server on Game updates to update it to each new release on schedule.",
                             objectName="muted", wordWrap=True))
        outer.addWidget(box)

        row = W.QHBoxLayout()
        self.back_b = W.QPushButton("Go back to the previous jar…", clicked=self.go_back)
        self.back_note = W.QLabel(objectName="muted", wordWrap=True)
        row.addWidget(self.back_b)
        row.addWidget(self.back_note, 1)
        outer.addLayout(row)
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono", placeholderText="Progress appears here.")
        self.out.setMinimumHeight(90)
        outer.addWidget(self.out, 1)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.seen and not self.win.job:
            self.check()

    def refresh(self):
        have = vanilla.installed(self.server)
        self.have.setText(f"Minecraft {have['version']}  ·  {os.path.basename(have['jar'])}" if have else
                          "The start script doesn't run Mojang's server jar in a way the app can find.")
        newer = vanilla.newer(have, self.found) if have and self.found else []
        self.latest.setText(self.error or ("Not checked yet" if not self.seen or not self.found else
                                           self.found[0][0] + ("" if newer else "  ·  up to date")))
        current = self.versions.currentData()
        self.versions.clear()
        for version, url in newer:
            self.versions.addItem(f"Minecraft {version}", (version, url))
        if not newer:
            self.versions.addItem("Nothing newer" if self.found else "Not checked yet", None)
        at = next((i for i in range(self.versions.count()) if self.versions.itemData(i) == current), 0)
        self.versions.setCurrentIndex(at)
        back = vanilla.previous(self.server) if have else None
        self.back_note.setText(f"{back[0]}, which it ran before the last update." if back else
                               "Each update keeps the jar it replaces, so this works after the next one.")
        self.back_b.setEnabled(bool(back) and self.free())
        self.buttons()

    def free(self):
        return not self.win.job and not self.win.download

    def buttons(self):
        self.check_b.setEnabled(self.free() and is_there(self.server))
        self.update_b.setEnabled(self.free() and self.versions.currentData() is not None)

    def check(self):
        self.seen, found = True, {}

        def work(_):
            try:
                found["releases"] = vanilla.releases()
            except ServerError as e:
                found["error"] = str(e)

        def done():
            self.found, self.error = found.get("releases", self.found), found.get("error", "")
            self.refresh()
        self.win.run_job("Checking Mojang", work, done=done)

    def running_note(self):
        if self.page.snap and self.page.snap["running"]:
            return f"\n\n{self.page.who_is_on()} The server starts again when it's done."
        return ""

    def run(self, title, work):
        self.out.clear()
        self.win.run_job(title, work, self.show_line, done=self.check, failed=self.refresh, can_cancel=True)

    def show_line(self, line):
        if not line.startswith("\r"):
            self.out.appendPlainText(line)

    def update(self):
        version, url = self.versions.currentData()
        have = vanilla.installed(self.server)
        if self.win.ask(f"Update {self.server.name} to Minecraft {version}?",
                        f"From {have['version']} to {version}. The world is backed up first, then upgraded the first time "
                        f"the server starts. Going back afterwards also needs that backup restored.\n\nPlayers need "
                        f"Minecraft {version} to join." + self.running_note(), "Update"):
            self.run(f"Updating {self.server.name}", lambda report: vanilla.update(self.server, version, url, report))

    def go_back(self):
        back, have = vanilla.previous(self.server), vanilla.installed(self.server)
        text = (f"The start script is pointed back at {back[0]}, Minecraft {back[1]}. The world has been opened in "
                f"{have['version']} since, so also restore the backup from before the update on the Backups tab, with the "
                "server stopped." + self.running_note())
        if self.win.ask("Go back to the previous jar?", text, "Go back"):
            self.run(f"Taking {self.server.name} back", lambda report: vanilla.go_back(self.server, report))


def is_there(server):
    return vanilla.is_vanilla(server)
