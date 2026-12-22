"""The Mods tab of a server: the tool that loads mods, and the mods themselves."""
import os

from PyQt5 import QtCore, QtGui, QtWidgets as W

from . import mods, modtools, settings, ue4ss
from .server_tabs import ShareDialog

SITES = {"thunderstore": "Thunderstore", "ficsit": "ficsit.app"}


class ModsPage(W.QWidget):
    def __init__(self, win, server, page):
        super().__init__()
        self.win, self.server, self.page, self.spec = win, server, page, server.d["mods"]
        self.tool, self.site = modtools.tool(server), mods.source(server)
        self.release, self.error, self.seen, self.newer, self.failed, self.rows = None, "", False, {}, {}, None
        col = W.QVBoxLayout(self)
        col.setContentsMargins(0, 12, 0, 0)
        for key, style in (("note", "muted"), ("warning", "warning")):
            if self.spec.get(key):
                col.addWidget(W.QLabel(self.spec[key], objectName=style, wordWrap=True))
        self.problem = W.QLabel(objectName="warning", wordWrap=True)
        col.addWidget(self.problem)
        if self.tool:
            self._tool_box(col)
        self._mods_box(col)
        self.auto = W.QCheckBox("Also update these when this server is updated from the Game updates page or on its schedule")
        self.auto.setChecked(mods.automatic(server))
        self.auto.toggled.connect(self.set_auto)
        self.auto.setVisible(bool(self.tool))
        col.addWidget(self.auto)
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono", maximumHeight=110)
        self.out.hide()
        col.addWidget(self.out)
        if not mods.folder(server):
            col.addStretch(1)
        self.refresh()

    def _tool_box(self, col):
        box = W.QGroupBox(self.tool.name)
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(24)
        self.have, self.newest = W.QLabel(), W.QLabel(wordWrap=True)
        form.addRow("Installed", self.have)
        form.addRow("Latest", self.newest)
        row = W.QHBoxLayout()
        row.setSpacing(6)
        self.install_b = W.QPushButton("Install", objectName="primary", clicked=self.install)
        self.turn_b = W.QPushButton("Turn off", clicked=self.turn)
        for b in (self.install_b, self.turn_b, W.QPushButton("Its web page", clicked=lambda: self.open_url(self.tool_url()))):
            row.addWidget(b)
        row.addStretch(1)
        form.addRow(row)
        col.addWidget(box)

    def _mods_box(self, col):
        row = W.QHBoxLayout()
        self.check_b = W.QPushButton("Check for updates", clicked=self.check)
        self.check_b.setVisible(bool(self.tool))
        row.addWidget(self.check_b)
        self.folder_b = W.QPushButton("Open mods folder", clicked=lambda: self.open_folder(mods.folder(self.server)))
        self.folder_b.setVisible(bool(mods.folder(self.server)))
        row.addWidget(self.folder_b)
        for label, path in self.spec.get("folders", []):
            row.addWidget(W.QPushButton(label, clicked=lambda _, p=path: self.open_folder(os.path.join(self.server.dir, p))))
        if self.site:
            row.addWidget(W.QPushButton(f"Browse {SITES[self.site]}", clicked=lambda: self.open_url(self.spec["site"])))
        row.addStretch(1)
        self.share_b = W.QPushButton("Share with players…", clicked=lambda: ShareDialog(self.win, self.server).exec_())
        self.share_b.setVisible(bool(self.site))
        row.addWidget(self.share_b)
        self.table = W.QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Mod", "Version", "Update"])
        self.table.setSelectionBehavior(W.QTableWidget.SelectRows)
        self.table.setSelectionMode(W.QTableWidget.SingleSelection)
        self.table.setEditTriggers(W.QTableWidget.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(110)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        for i, how in enumerate((W.QHeaderView.Stretch, W.QHeaderView.ResizeToContents, W.QHeaderView.Stretch)):
            head.setSectionResizeMode(i, how)
        self.table.itemSelectionChanged.connect(self.buttons)
        self.table.setVisible(bool(mods.folder(self.server)))
        col.addLayout(row)
        col.addWidget(self.table, 1)
        row = W.QHBoxLayout()
        self.link = W.QLineEdit(placeholderText=f"Address of a mod's page on {SITES.get(self.site, '')}")
        self.link.textChanged.connect(self.buttons)
        self.link.returnPressed.connect(self.add)
        self.add_b = W.QPushButton("Add mod", clicked=self.add)
        self.update_b = W.QPushButton("Update mods", clicked=self.update_mods)
        self.remove_b = W.QPushButton("Remove…", clicked=self.remove)
        row.addWidget(self.link, 1)
        for b in (self.add_b, self.update_b, self.remove_b):
            row.addWidget(b)
        for w in (self.link, self.add_b, self.update_b):
            w.setVisible(bool(self.site))
        if not self.site:
            row.addStretch(1)
        self.remove_b.setVisible(bool(mods.folder(self.server)) and self.spec.get("tool") != "ue4ss")
        col.addLayout(row)

    # ---- showing ----
    def showEvent(self, event):
        super().showEvent(event)
        if self.tool and not self.seen and not self.win.job:
            self.check()

    def refresh(self):
        s = self.state = self.tool.state() if self.tool else {"installed": True, "on": True, "problem": ""}
        if self.tool:
            self.have.setText(("Not installed" if not s["installed"] else s["version"] or s["about"] or "Unknown version") +
                              ("" if s["on"] or not s["installed"] else "  ·  turned off"))
            self.newest.setText(self.release.version if self.release else self.error or "Not checked yet")
            current = self.release and self.release.version in (s["version"], s["about"])
            self.install_b.setText("Install again" if current else "Update" if s["installed"] else "Install")
            self.turn_b.setText("Turn off" if s["on"] or not s["installed"] else "Turn on")
        self.problem.setText(f"UE4SS stopped with an error the last time it ran, so its mods weren't loaded: {s['problem']}")
        self.problem.setVisible(bool(s["problem"]))
        self.auto.setEnabled(s["installed"])
        found = mods.installed(self.server)
        rows = [(m.name, m.version, f"{self.newer[m.key].version} is available" if m.key in self.newer else
                 self.failed.get(m.key) or ("Put there by hand. Add its page below to keep it updated" if self.site and not m.key else ""))
                for m in found]
        if rows != self.rows:
            self.rows, self.found = rows, found
            self.table.clearSelection()
            self.table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                for c, text in enumerate(row):
                    item = W.QTableWidgetItem(text)
                    item.setToolTip(text)
                    self.table.setItem(r, c, item)
        self.buttons()

    def running(self):
        return bool(self.page.snap and self.page.snap["running"])

    def buttons(self):
        free, stopped = not self.win.job and not self.win.download, not self.running()
        if self.tool:
            self.install_b.setEnabled(free)
            self.turn_b.setEnabled(free and stopped and self.state["installed"])
            self.turn_b.setToolTip("" if stopped else "Stop the server first.")
        self.check_b.setEnabled(free)
        self.share_b.setEnabled(bool(self.rows) or bool(self.tool and self.state["installed"]))
        self.add_b.setEnabled(free and self.state["installed"] and bool(self.link.text().strip()))
        self.update_b.setEnabled(free and bool(self.newer))
        self.remove_b.setEnabled(free and stopped and bool(self.table.selectedItems()))
        self.remove_b.setToolTip("" if stopped else "Stop the server first.")

    def tool_url(self):
        spec = self.spec
        return {"thunderstore": f"https://thunderstore.io/package/{spec.get('package')}/",
                "ficsit": f"https://ficsit.app/mod/{spec.get('package')}"}.get(
                    spec.get("source"), f"https://github.com/{spec.get('repo')}/releases/latest")

    @staticmethod
    def open_url(url):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))

    def open_folder(self, path):
        if not os.path.isdir(os.path.dirname(path)):
            return W.QMessageBox.information(self, "Not there yet", f"{path} doesn't exist yet. Install the mod tool first.")
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)
        except OSError as e:
            W.QMessageBox.warning(self, "Can't open the folder", str(e))

    # ---- doing ----
    def run(self, title, work):
        self.out.clear()
        self.out.show()

        def whole(report):
            self.server.while_stopped(lambda: work(report), report)
            self.look()
        self.win.run_job(title, whole, self.out.appendPlainText, can_cancel=True)

    def look(self):
        """Asks the sites. Call from a worker thread."""
        try:
            self.release, self.error = self.tool.latest(), ""
        except modtools.Error as e:
            self.error = str(e)
        self.newer, self.failed = mods.newer(self.server)

    def check(self):
        self.seen = True
        self.win.run_job("Checking for mod updates", lambda _: self.look())

    def restarts(self):
        return f"\n\n{self.page.who_is_on()} The server starts again when it's done." if self.running() else ""

    def install(self):
        name, s = self.tool.name, self.tool.state()
        text = f"{name} is downloaded from {self.tool_url().split('/')[2]}. "
        if self.spec.get("source") == "thunderstore":
            text += "Thunderstore doesn't publish checksums, so the app can't check the download any further. "
        if s["installed"]:
            text += "What you have now is backed up first, and your mods and settings are kept. A new version can break mods until " \
                    "their makers update them. "
        programs = ue4ss.program_mods(self.server) if self.spec["tool"] == "ue4ss" else []
        if programs:
            text += (f"\n\n{', '.join(programs)} may crash the server with another version of UE4SS, until its maker "
                     "updates it. Look for a new version of it first.")
        word = "Update" if s["installed"] else "Install"
        if not self.win.ask(f"{word} {name}?", text + self.restarts(), word):
            return

        def work(report):
            self.release = self.tool.latest()
            if s["installed"]:
                self.server.backup_first(report)
            self.tool.install(self.release, report)
        self.run(f"Installing {name}", work)

    def turn(self):
        on = not self.tool.state()["on"]
        self.win.run_job(f"Turning {self.tool.name} {'on' if on else 'off'}", lambda _: self.tool.turn(on))

    def add(self):
        text = self.link.text().strip()
        if not text or not self.add_b.isEnabled():
            return
        if not self.win.ask("Add this mod?", "Mods are programs written by other players, and they run with the same rights as the "
                            "server. Only add ones you trust. Mods it needs are added too, and a loose copy of it in the mods folder "
                            "is moved to the backups." + self.restarts(), "Add"):
            return

        def work(report):
            mods.add(self.server, mods.parse(self.server, text), report)
        self.run("Adding the mod", work)

    def update_mods(self):
        plan = {"tool": None, "mods": dict(self.newer)}
        if self.win.ask("Update the mods?", ", ".join(plan["mods"]) + ". The versions you have now and the worlds are backed up first."
                        + self.restarts(), "Update"):
            self.run("Updating mods", lambda report: mods.update(self.server, plan, report, []))

    def remove(self):
        mod = self.found[self.table.currentRow()]
        if self.win.ask(f"Remove {mod.name}?", "It's moved to this server's backups. Its settings stay. Worlds that use things from "
                        "it can lose them.", "Remove"):
            self.win.run_job(f"Removing {mod.name}", lambda _: mods.remove(self.server, mod))

    def set_auto(self, on):
        try:
            mods.set_automatic(self.server, on)
        except (OSError, settings.SettingsError) as e:
            W.QMessageBox.warning(self, "Not saved", str(e))
