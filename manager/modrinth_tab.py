"""The Plugins or Mods tab of a Minecraft server: what's installed, and adding more from Modrinth."""
import os
import threading

from PyQt5 import QtCore, QtGui, QtWidgets as W

from . import modrinth, mods, settings
from .modtools import Error


def _table(columns, stretch):
    table = W.QTableWidget(0, len(columns))
    table.setHorizontalHeaderLabels(columns)
    table.setSelectionBehavior(W.QTableWidget.SelectRows)
    table.setSelectionMode(W.QTableWidget.SingleSelection)
    table.setEditTriggers(W.QTableWidget.NoEditTriggers)
    table.verticalHeader().hide()
    table.setShowGrid(False)
    head = table.horizontalHeader()
    head.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
    for i in range(len(columns)):
        head.setSectionResizeMode(i, W.QHeaderView.Stretch if i in stretch else W.QHeaderView.ResizeToContents)
    return table


def _fill(table, rows):
    table.clearSelection()
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            item = W.QTableWidgetItem(text)
            item.setToolTip(text)
            table.setItem(r, c, item)


class SearchDialog(W.QDialog):
    """Finds something on Modrinth. When it's accepted, self.chosen is the project."""
    answered = QtCore.pyqtSignal(int, object)

    def __init__(self, parent, kind, have):
        super().__init__(parent)
        self.kind, self.have, self.chosen, self.hits, self.turn = kind, have, None, [], 0
        self.word = "plugin" if kind.loader == "paper" else "mod"
        self.setWindowTitle(f"Add a {self.word}")
        self.resize(860, 520)
        col = W.QVBoxLayout(self)
        row = W.QHBoxLayout()
        self.text = W.QLineEdit(placeholderText=f"Search Modrinth for {self.word}s", clearButtonEnabled=True)
        self.search_b = W.QPushButton("Search", clicked=self.search, default=True)
        row.addWidget(self.text, 1)
        row.addWidget(self.search_b)
        col.addLayout(row)
        self.note = W.QLabel(objectName="muted", wordWrap=True)
        col.addWidget(self.note)
        self.table = _table(["Name", "What it does", "Downloads", ""], (1,))
        self.table.itemSelectionChanged.connect(self.buttons)
        col.addWidget(self.table, 1)
        col.addWidget(W.QLabel(f"{self.word.capitalize()}s are programs written by other people, and they run with the same rights "
                               "as the server. Only add ones you trust. What they need is added too.", objectName="muted",
                               wordWrap=True))
        row = W.QHBoxLayout()
        self.page_b = W.QPushButton("Its page on Modrinth", clicked=self.open_page)
        self.add_b = W.QPushButton("Add", objectName="primary", clicked=self.add, autoDefault=False)
        row.addWidget(self.page_b)
        row.addStretch(1)
        row.addWidget(self.add_b)
        row.addWidget(W.QPushButton("Cancel", clicked=self.reject, autoDefault=False))
        col.addLayout(row)
        self.answered.connect(self.show_answer)
        self.buttons()
        self.search()

    def search(self):
        self.turn += 1
        turn, text = self.turn, self.text.text().strip()
        self.note.setText("Searching…")

        def work():
            try:
                found = modrinth.search(self.kind, text)
            except Error as e:
                found = str(e)
            try:
                self.answered.emit(turn, found)
            except RuntimeError:
                pass  # it was closed meanwhile
        threading.Thread(target=work, daemon=True).start()

    def show_answer(self, turn, found):
        if turn != self.turn:
            return
        self.hits = [] if isinstance(found, str) else found
        fits = f"{modrinth.NAMES[self.kind.loader]} {self.kind.minecraft}"
        self.note.setText(found if isinstance(found, str) else f"These have a version for {fits}." if found else
                          f"Nothing found for {fits}. Newer Minecraft versions can take a while to be supported.")
        _fill(self.table, [(h["title"], h.get("description") or "", f"{h.get('downloads', 0):,}", self.about(h)) for h in self.hits])
        self.buttons()

    def about(self, hit):
        if hit["project_id"] in self.have:
            return "Installed"
        return "Players need it too" if self.word == "mod" and hit.get("client_side") == "required" else ""

    def current(self):
        return self.hits[self.table.currentRow()] if self.table.selectedItems() else None

    def buttons(self):
        hit = self.current()
        self.page_b.setEnabled(bool(hit))
        self.add_b.setEnabled(bool(hit) and hit["project_id"] not in self.have)

    def open_page(self):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(f"https://modrinth.com/{self.word}/{self.current()['slug']}"))

    def add(self):
        self.chosen = self.current()
        self.accept()


class ModrinthTab(W.QWidget):
    def __init__(self, win, server, page, kind):
        super().__init__()
        self.win, self.server, self.page, self.kind = win, server, page, kind
        self.word = "plugin" if kind.loader == "paper" else "mod"
        self.items, self.newer, self.error, self.seen, self.rows = [], {}, "", False, None
        col = W.QVBoxLayout(self)
        col.setContentsMargins(0, 12, 0, 0)
        text = f"For {modrinth.NAMES[kind.loader]} {kind.minecraft}, from modrinth.com."
        if kind.pack:
            text += (" This server runs a modpack, whose own mods aren't listed: they're updated along with the pack, on the "
                     "Modpack tab. Mods you add here are kept when the pack is updated. Players need the ones that change the "
                     "game too, as the pack doesn't have them.")
        col.addWidget(W.QLabel(text, objectName="muted", wordWrap=True))
        self.problem = W.QLabel(objectName="warning", wordWrap=True)
        col.addWidget(self.problem)
        row = W.QHBoxLayout()
        self.add_b = W.QPushButton(f"Add a {self.word}…", objectName="primary", clicked=self.add)
        self.check_b = W.QPushButton("Check for updates", clicked=self.check)
        self.folder_b = W.QPushButton(f"Open {self.word}s folder", clicked=self.open_folder)
        for b in (self.add_b, self.check_b, self.folder_b):
            row.addWidget(b)
        row.addStretch(1)
        col.addLayout(row)
        self.table = _table([self.word.capitalize(), "Version", "Update"], (0, 2))
        self.table.setMinimumHeight(140)
        self.table.itemSelectionChanged.connect(self.buttons)
        col.addWidget(self.table, 1)
        row = W.QHBoxLayout()
        self.update_b = W.QPushButton("Update all", clicked=lambda: self.update_them(self.newer))
        self.one_b = W.QPushButton("Update this one", clicked=lambda: self.update_them({self.current().path: self.newer[self.current().path]}))
        self.remove_b = W.QPushButton("Remove…", clicked=self.remove)
        for b in (self.update_b, self.one_b, self.remove_b):
            row.addWidget(b)
        row.addStretch(1)
        col.addLayout(row)
        self.auto = W.QCheckBox("Also update these on the schedule on the Game updates page")
        self.auto.setChecked(mods.automatic(server))
        self.auto.toggled.connect(self.set_auto)
        self.auto.setVisible(not kind.pack)
        col.addWidget(self.auto)
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono", maximumHeight=110)
        self.out.hide()
        col.addWidget(self.out)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.seen and not self.win.job:
            self.check()

    def look(self):
        """Asks Modrinth. Call from a worker thread."""
        self.kind = modrinth.kind(self.server) or self.kind  # the server may have been updated
        try:
            self.items = modrinth.installed(self.server, self.kind)
            self.newer, self.error = modrinth.newer(self.server, self.kind, self.items), ""
        except Error as e:
            self.items, self.newer, self.error = modrinth.installed(self.server, self.kind, ask=False), {}, str(e)

    def check(self):
        self.seen = True
        self.win.run_job(f"Checking for {self.word} updates", lambda _: self.look(), done=self.refresh)

    def refresh(self):
        self.problem.setText(self.error)
        self.problem.setVisible(bool(self.error))
        rows = [(i.name, i.version, f"{self.newer[i.path]['version_number']} is available" if i.path in self.newer else
                 "" if i.project or self.error else "Not on Modrinth, so it can't be updated here") for i in self.items]
        if rows != self.rows:
            self.rows = rows
            _fill(self.table, rows)
        self.buttons()

    def running(self):
        return bool(self.page.snap and self.page.snap["running"])

    def current(self):
        return self.items[self.table.currentRow()] if self.table.selectedItems() else None

    def buttons(self):
        free, item = not self.win.job and not self.win.download, self.current()
        self.add_b.setEnabled(free)
        self.check_b.setEnabled(free)
        self.update_b.setEnabled(free and bool(self.newer))
        self.one_b.setEnabled(free and bool(item) and item.path in self.newer)
        self.remove_b.setEnabled(free and bool(item) and not self.running())
        self.remove_b.setToolTip("Stop the server first." if self.running() else "")

    def open_folder(self):
        try:
            os.makedirs(self.kind.folder, exist_ok=True)
            os.startfile(self.kind.folder)
        except OSError as e:
            W.QMessageBox.warning(self, "Can't open the folder", str(e))

    # ---- doing ----
    def run(self, title, work):
        self.out.clear()
        self.out.show()

        def whole(report):
            self.server.while_stopped(lambda: work(report), report)
            self.look()
        self.win.run_job(title, whole, self.out.appendPlainText, done=self.refresh, can_cancel=True)

    def restarts(self):
        return f"\n\n{self.page.who_is_on()} The server starts again when it's done." if self.running() else ""

    def add(self):
        dialog = SearchDialog(self, self.kind, {i.project for i in self.items})
        if not dialog.exec_():
            return
        hit = dialog.chosen
        players = ("\n\nPlayers need this mod too, or they can't join." if self.word == "mod" and hit.get("client_side") == "required"
                   else "")
        if self.running() and not self.win.ask(f"Add {hit['title']}?", "The server has to restart for it." + players + self.restarts(),
                                               "Add and restart"):
            return
        if not self.running() and players and not self.win.ask(f"Add {hit['title']}?", players.strip(), "Add"):
            return
        self.run(f"Adding {hit['title']}", lambda report: modrinth.add(self.server, self.kind, hit["project_id"], report))

    def update_them(self, found):
        found, names = dict(found), {i.path: i.name for i in self.items}
        if self.win.ask(f"Update {len(found)} {self.word}{'s' if len(found) > 1 else ''}?",
                        ", ".join(f"{names[p]} to {v['version_number']}" for p, v in found.items()) + ".\n\nThe worlds and the versions "
                        "you have now are backed up first." + self.restarts(), "Update"):
            self.run(f"Updating {self.word}s", lambda report: modrinth.update(self.server, self.kind, found, report))

    def remove(self):
        item = self.current()
        if self.win.ask(f"Remove {item.name}?", "It's moved to this server's backups. Its settings stay. " +
                        ("Worlds that use blocks or items from it lose them. " if self.word == "mod" else "") +
                        "Others that need it may stop working.", "Remove"):
            def work(_):
                modrinth.remove(self.server, self.kind, item)
                self.look()
            self.win.run_job(f"Removing {item.name}", work, done=self.refresh)

    def set_auto(self, on):
        try:
            mods.set_automatic(self.server, on)
        except (OSError, settings.SettingsError) as e:
            W.QMessageBox.warning(self, "Not saved", str(e))
