"""The NeoForge, Forge or Fabric tab of a Minecraft server: updating its mod loader, and going back."""
from PyQt5 import QtWidgets as W

from . import loaders
from .servers import ServerError


class LoaderTab(W.QWidget):
    def __init__(self, win, server, page, have):
        super().__init__()
        self.win, self.server, self.page, self.have = win, server, page, have
        self.name = loaders.NAMES[have["loader"]]
        self.found, self.error, self.seen, self.back = None, "", False, None
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 12, 0, 0)
        box = W.QGroupBox(self.name)
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(24)
        self.now, self.state = W.QLabel(), W.QLabel(wordWrap=True)
        form.addRow("Installed", self.now)
        form.addRow("Newest", self.state)
        row = W.QHBoxLayout()
        row.setSpacing(8)
        self.versions = W.QComboBox()
        self.versions.setMinimumWidth(200)
        self.update_b = W.QPushButton("Update…", objectName="primary", clicked=self.update)
        self.check_b = W.QPushButton("Check for a new version", clicked=self.check)
        for w in (self.versions, self.update_b, self.check_b):
            row.addWidget(w)
        row.addStretch(1)
        form.addRow("Update to", row)
        form.addRow(W.QLabel(
            f"Only versions for Minecraft {have['minecraft']} are offered, because the mods are made for it. The new version is made ready "
            "while the server runs. Then the server stops, its world is backed up, the start script is pointed at the new version, and it "
            "starts again. If this server runs a modpack, update the pack instead, as it needs its own version of the loader.",
            objectName="muted", wordWrap=True))
        outer.addWidget(box)
        row = W.QHBoxLayout()
        self.back_b = W.QPushButton("Go back to the previous version…", clicked=self.go_back)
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
        """Reads what's installed again and shows it."""
        self.have = loaders.installed(self.server) or self.have
        newer = [v for v in self.found or [] if loaders.numbers(v) > loaders.numbers(self.have["version"])]
        self.now.setText(f"{self.name} {self.have['version']}  ·  Minecraft {self.have['minecraft']}")
        self.state.setText(self.error or ("Not checked yet" if self.found is None else
                                          "Up to date" if not newer else newer[0]))
        self.versions.clear()
        for v in newer:
            self.versions.addItem(v, v)
        if not newer:
            self.versions.addItem("Not checked yet" if self.found is None else "Nothing newer", None)
        self.back = loaders.previous(self.server, self.have)
        self.back_note.setText(f"{self.back}, which it ran before the last update." if self.back else
                               "Each update keeps the version it replaces, so this works after the next one.")
        self.buttons()

    def buttons(self):
        free = not self.win.job and not self.win.download
        self.check_b.setEnabled(free)
        self.update_b.setEnabled(free and self.versions.currentData() is not None)
        self.back_b.setEnabled(free and bool(self.back))

    def check(self):
        self.seen, found = True, {}

        def work(_):
            try:
                found["new"] = loaders.newer(self.have)
            except ServerError as e:
                found["error"] = str(e)

        def done():
            self.found, self.error = found.get("new", self.found), found.get("error", "")
            self.refresh()
        self.win.run_job(f"Checking for a new {self.name}", work, done=done)

    def restarts(self):
        return f"\n\n{self.page.who_is_on()} The server starts again when it's done." if self.page.snap and self.page.snap["running"] else ""

    def run(self, title, work):
        self.out.clear()
        self.win.run_job(title, work, self.out.appendPlainText, done=self.refresh, failed=self.refresh, can_cancel=True)

    def update(self):
        version = self.versions.currentData()
        if self.win.ask(f"Update {self.server.name} to {self.name} {version}?", f"From {self.have['version']}. The world is backed up first. "
                        "Players may need the same version if their mods ask for it." + self.restarts(), "Update"):
            self.run(f"Updating {self.server.name}", lambda report: loaders.update(self.server, version, report))

    def go_back(self):
        if self.win.ask(f"Go back to {self.name} {self.back}?", "The world and the mods stay as they are. A mod that needs the newer version "
                        "won't load." + self.restarts(), "Go back"):
            self.run(f"Taking {self.server.name} back", lambda report: loaders.go_back(self.server, report))
