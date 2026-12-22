"""The Paper tab of a Paper Minecraft server: new builds of its Minecraft version, and moving to a newer version."""
import os

from PyQt5 import QtWidgets as W

from . import paper


class PaperTab(W.QWidget):
    def __init__(self, win, server, page):
        super().__init__()
        self.win, self.server, self.page = win, server, page
        self.newest = self.info = None
        self.newer, self.error, self.seen = [], "", False
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 12, 0, 0)

        box = W.QGroupBox("Paper")
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(24)
        self.have, self.latest, self.support = W.QLabel(), W.QLabel(wordWrap=True), W.QLabel(wordWrap=True)
        form.addRow("Installed", self.have)
        form.addRow("Newest build", self.latest)
        form.addRow("", self.support)
        row = W.QHBoxLayout()
        self.check_b = W.QPushButton("Check for a new build", clicked=self.check)
        self.update_b = W.QPushButton("Update…", objectName="primary", clicked=self.update)
        row.addWidget(self.check_b)
        row.addWidget(self.update_b)
        row.addStretch(1)
        form.addRow(row)
        form.addRow(W.QLabel("Builds come from PaperMC and are checked against its checksums. The server stops, its world "
                             "is backed up, the start script is pointed at the new jar, and it starts again. The old jar "
                             "is kept. Only stable builds are offered.", objectName="muted", wordWrap=True))
        outer.addWidget(box)

        box = W.QGroupBox("A newer Minecraft version")
        col = W.QVBoxLayout(box)
        col.addWidget(W.QLabel("This upgrades the world, which then can't be opened by the version you have now except by "
                               "restoring the backup made first. Plugins may need new versions, and players need the new "
                               "version of Minecraft. Scheduled updates never do this.", objectName="muted", wordWrap=True))
        row = W.QHBoxLayout()
        self.versions = W.QComboBox()
        self.versions.setMinimumWidth(240)
        self.move_b = W.QPushButton("Move to this version…", clicked=self.move)
        row.addWidget(self.versions)
        row.addWidget(self.move_b)
        row.addStretch(1)
        col.addLayout(row)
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

    def installed(self):
        return paper.installed(self.server)

    def label(self, have):
        return f"Minecraft {have['version']}, build {have['build']}" if have["build"] else f"Minecraft {have['version']}"

    def refresh(self):
        have = self.installed()
        if not have:
            self.have.setText("The start script doesn't run a Paper jar the app can find.")
        else:
            self.have.setText(f"{self.label(have)}  ·  {os.path.basename(have['jar'])}")
        n = self.newest
        self.latest.setText(self.error or ("Not checked yet" if not self.seen else
                                           "PaperMC has no stable build of this version" if not n else
                                           f"Build {n.build}" + ("" if have and paper.is_newer(have, n) else "  ·  up to date")))
        i = self.info
        self.support.setText("" if not i or i["supported"] else
                             f"PaperMC stopped supporting this Minecraft version{' on ' + i['end'] if i['end'] else ''}, "
                             "so no more builds are coming. Move to a newer version below to keep getting fixes.")
        self.support.setVisible(bool(self.support.text()))
        current = self.versions.currentData()
        self.versions.clear()
        for b in self.newer:
            self.versions.addItem(f"Minecraft {b.version} (build {b.build})", b)
        if not self.newer:
            self.versions.addItem("Not checked yet" if not self.seen else "None newer with a stable build", None)
        at = next((i for i in range(self.versions.count()) if self.versions.itemData(i) == current), 0)
        self.versions.setCurrentIndex(at)
        back = paper.previous(self.server) if have else None
        self.back_note.setText(f"{back[0]}, which it ran before the last update." if back else
                               "Each update keeps the jar it replaces, so this works after the next one.")
        self.back_b.setEnabled(bool(back) and self.free())
        self.buttons()

    def free(self):
        return not self.win.job and not self.win.download

    def buttons(self):
        free, have = self.free(), self.installed()
        self.check_b.setEnabled(free and bool(have))
        self.update_b.setEnabled(bool(free and have and paper.is_newer(have, self.newest)))
        self.move_b.setEnabled(free and bool(have) and self.versions.currentData() is not None)

    # ---- doing ----
    def check(self):
        self.seen, found = True, {}
        have = self.installed()
        if not have:
            return self.refresh()

        def work(_):
            try:
                found["newest"] = paper.latest(have["version"])
                found["info"] = paper.about(have["version"])
                found["newer"] = paper.newer_versions(have["version"])
            except paper.PaperError as e:
                found["error"] = str(e)

        def done():
            self.newest, self.info = found.get("newest"), found.get("info")
            self.newer, self.error = found.get("newer", []), found.get("error", "")
            self.refresh()
        self.win.run_job("Checking PaperMC", work, done=done)

    def running_note(self):
        if self.page.snap and self.page.snap["running"]:
            return f"\n\n{self.page.who_is_on()} The server starts again when it's done."
        return ""

    def run(self, title, work):
        self.out.clear()
        self.win.run_job(title, work, self.out.appendPlainText, done=self.check, failed=self.refresh, can_cancel=True)

    def update(self):
        b = self.newest
        if self.win.ask(f"Update {self.server.name} to build {b.build}?",
                        f"Paper {b.version} build {b.build} ({b.size / 2 ** 20:.0f} MB) is downloaded from PaperMC. The world "
                        "is backed up first." + self.running_note(), "Update"):
            self.run(f"Updating {self.server.name}", lambda report: paper.update(self.server, b, report))

    def move(self):
        b, have = self.versions.currentData(), self.installed()
        if self.win.ask(f"Move {self.server.name} to Minecraft {b.version}?",
                        f"From Minecraft {have['version']} to {b.version}, Paper build {b.build}. The world is backed up first, "
                        "then upgraded the first time the server starts. Going back afterwards also needs that backup "
                        "restored.\n\nCheck that your plugins work with Minecraft " + b.version + " first. Players need "
                        "Minecraft " + b.version + " to join." + self.running_note(), f"Move to {b.version}"):
            self.run(f"Moving {self.server.name} to Minecraft {b.version}", lambda report: paper.update(self.server, b, report))

    def go_back(self):
        back, have = paper.previous(self.server), self.installed()
        other = back[1] and back[1] != have["version"]
        text = (f"The start script is pointed back at {back[0]}." + (
            f" That's Minecraft {back[1]}, and the world has been opened in {have['version']} since, so also restore the "
            "backup from before the update on the Backups tab, with the server stopped." if other else
            " The world isn't changed.") + self.running_note())
        if self.win.ask("Go back to the previous jar?", text, "Go back"):
            self.run(f"Taking {self.server.name} back", lambda report: paper.go_back(self.server, report))
