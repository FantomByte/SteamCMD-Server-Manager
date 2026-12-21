"""The Worlds tab of a server: the worlds it has, switching, starting a new one, and bringing one in."""
import datetime
import os

from PyQt5 import QtCore, QtWidgets as W

from . import worlds
from .backups_tab import size_text


class WorldsTab(W.QWidget):
    def __init__(self, win, server, page):
        super().__init__()
        self.win, self.server, self.page, self.rows, self.looking = win, server, page, [], False
        w = server.d["worlds"]
        col = W.QVBoxLayout(self)
        col.setContentsMargins(0, 12, 0, 0)
        row = W.QHBoxLayout()
        self.switch_b = W.QPushButton("Switch to it…", objectName="primary", clicked=self.switch)
        self.new_b = W.QPushButton("Start a new one…", clicked=self.fresh)
        self.folder_b = W.QPushButton("Bring in a folder…", clicked=lambda: self.bring_in(True))
        self.file_b = W.QPushButton("Bring in a zip or file…" if w.get("files") else "Bring in a zip…", clicked=lambda: self.bring_in(False))
        self.open_b = W.QPushButton("Open folder", clicked=self.open_folder)
        for b in (self.switch_b, self.new_b, self.folder_b, self.file_b, self.open_b):
            row.addWidget(b)
        row.addStretch(1)
        col.addLayout(row)
        self.table = W.QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["World", "", "Last changed", "Size", "Minecraft"])
        self.table.setColumnHidden(4, w["has"] != "level.dat")
        self.table.setSelectionBehavior(W.QTableWidget.SelectRows)
        self.table.setSelectionMode(W.QTableWidget.SingleSelection)
        self.table.setEditTriggers(W.QTableWidget.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        for i in range(5):
            head.setSectionResizeMode(i, W.QHeaderView.ResizeToContents if i else W.QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self.buttons)
        col.addWidget(self.table, 1)
        self.state = W.QLabel(objectName="warning", wordWrap=True)
        self.state.hide()
        col.addWidget(self.state)
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono", maximumHeight=90)
        self.out.hide()
        col.addWidget(self.out)
        col.addWidget(W.QLabel(("The server plays one of these at a time. Before each change the world it plays is backed up, and it stays here "
                                "for later. " + w.get("help", "")).strip(), objectName="muted", wordWrap=True))
        self.buttons()

    def showEvent(self, event):
        super().showEvent(event)
        self.look()

    def look(self):
        """Reads the worlds on a thread: big ones have thousands of files to add up."""
        from .server_tabs import start_task
        if self.looking:
            return
        self.looking = True
        start_task(self, lambda: worlds.found(self.server), self.show_found)

    def show_found(self, found, error):
        self.looking = False
        self.state.setText(error)
        self.state.setVisible(bool(error))
        keep, self.rows = self.selected(), found or []
        self.table.setRowCount(len(self.rows))
        for r, f in enumerate(self.rows):
            when = datetime.datetime.fromtimestamp(f["changed"]).strftime("%Y-%m-%d %H:%M") if f["changed"] else "Made at the next start"
            for c, text in enumerate((f["label"], "Played now" if f["played"] else "", when, size_text(f["size"]) if f["size"] else "",
                                      f["version"])):
                item = W.QTableWidgetItem(text)
                item.setToolTip(f["name"])
                self.table.setItem(r, c, item)
            if f["name"] == keep:
                self.table.selectRow(r)
        self.buttons()

    def selected(self):
        rows = self.table.selectionModel().selectedRows()
        return self.rows[rows[0].row()]["name"] if rows and rows[0].row() < len(self.rows) else None

    def buttons(self):
        free, name = not self.win.job and not self.win.download, self.selected()
        row = next((f for f in self.rows if f["name"] == name), None)
        self.switch_b.setEnabled(free and bool(row) and not row["played"])
        for b in (self.new_b, self.folder_b, self.file_b):
            b.setEnabled(free and bool(self.rows or self.state.isHidden()))

    # ---- actions ----
    def run(self, title, work, background=False):
        self.out.clear()
        self.out.show()
        self.win.run_job(title, work, self.out.appendPlainText, done=self.look, failed=self.look, background=background)

    def restarts(self):
        return (f"\n\nThe server is stopped for this and started again afterwards. {self.page.who_is_on()}"
                if self.page.snap and self.page.snap["running"] else "")

    def switch(self):
        name, label = self.selected(), next((f["label"] for f in self.rows if f["name"] == self.selected()), "")
        if name and self.win.ask(f"Play {label}?", "The world that's played now is backed up first, and stays on this list." + self.restarts(),
                                 "Switch"):
            self.run(f"Changing {self.server.name}'s world", lambda report: worlds.switch(self.server, name, report))

    def fresh(self):
        dialog = NameDialog(self, "Start a new world", "Name", "The server makes the new world when it starts. The one that's played now is "
                            "backed up first, and stays on the list." + self.restarts(), "Start it", seed=bool(self.server.d["worlds"].get("seed")))
        if dialog.exec_():
            name, seed = dialog.name.text(), dialog.seed.text()
            self.run(f"Starting a new world on {self.server.name}", lambda report: worlds.fresh(self.server, name, report, seed))

    def bring_in(self, folder):
        w = self.server.d["worlds"]
        if folder:
            source = W.QFileDialog.getExistingDirectory(self, "Folder of the world to bring in", os.path.expandvars(w.get("from", "")))
        else:
            ends = " ".join("*" + e for e in [".zip", *w.get("files", [])])
            source, _ = W.QFileDialog.getOpenFileName(self, "World to bring in", "", f"Worlds ({ends})")
        if not source:
            return
        name = os.path.splitext(os.path.basename(source))[0]
        if w.get("name") != "keep":
            dialog = NameDialog(self, "Bring in a world", "Call it", "It's copied, so the original stays as it is. The server can go on "
                                "running. " + w.get("note", ""), "Bring it in", text=name)
            if not dialog.exec_():
                return
            name = dialog.name.text()
        elif w.get("note") and not self.win.ask("Bring in this world?", "It's copied, so the original stays as it is. " + w["note"], "Bring it in"):
            return
        self.run(f"Bringing a world to {self.server.name}", lambda report: worlds.bring_in(self.server, os.path.normpath(source), name, report),
                 background=True)

    def open_folder(self):
        try:
            folder = worlds.place(self.server)
            if self.server.d["worlds"].get("swap"):
                folder = os.path.dirname(folder)
        except worlds.WorldError as e:
            return W.QMessageBox.information(self, "No folder yet", str(e))
        if os.path.isdir(folder):
            os.startfile(folder)


class NameDialog(W.QDialog):
    def __init__(self, parent, title, label, text_above, button, text="", seed=False):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(460)
        col = W.QVBoxLayout(self)
        col.addWidget(W.QLabel(text_above, wordWrap=True))
        form = W.QFormLayout()
        self.name, self.seed = W.QLineEdit(text), W.QLineEdit(placeholderText="Empty for a random one")
        form.addRow(label, self.name)
        if seed:
            form.addRow("Seed", self.seed)
        col.addLayout(form)
        row = W.QDialogButtonBox(W.QDialogButtonBox.Cancel)
        self.go_b = row.addButton(button, W.QDialogButtonBox.AcceptRole)
        self.go_b.setEnabled(bool(text))
        self.name.textChanged.connect(lambda t: self.go_b.setEnabled(bool(t.strip())))
        row.accepted.connect(self.accept)
        row.rejected.connect(self.reject)
        col.addWidget(row)
