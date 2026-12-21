"""Importing the app's settings on another PC: which servers come along, and where they are here."""
import os

from PyQt5 import QtCore, QtWidgets as W

from . import transfer


class ImportDialog(W.QDialog):
    """When it's accepted, self.entries are the servers to bring in."""

    def __init__(self, parent, data, now):
        """now: how many servers the app has at the moment."""
        super().__init__(parent)
        self.data, self.entries = data, [dict(e) for e in data["settings"].get("servers") or []]
        self.setWindowTitle("Import settings")
        self.resize(820, 460)
        col = W.QVBoxLayout(self)
        col.addWidget(W.QLabel(f"Made on {str(data.get('made') or 'an unknown date')[:40]}. The servers' own files aren't in it, so copy "
                               "those to this PC yourself. If they're in another place here, choose where.", wordWrap=True))
        self.table = W.QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Server", "Folder", ""])
        self.table.setSelectionBehavior(W.QTableWidget.SelectRows)
        self.table.setEditTriggers(W.QTableWidget.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        for c, how in enumerate((W.QHeaderView.ResizeToContents, W.QHeaderView.Stretch, W.QHeaderView.ResizeToContents)):
            head.setSectionResizeMode(c, how)
        self.table.itemSelectionChanged.connect(self.buttons)
        col.addWidget(self.table, 1)
        row = W.QHBoxLayout()
        self.look_b = W.QPushButton("Find the missing ones in…", clicked=self.look)
        self.change_b = W.QPushButton("Change folder…", clicked=self.change)
        self.drop_b = W.QPushButton("Leave out", clicked=self.drop)
        for b in (self.look_b, self.change_b, self.drop_b):
            b.setAutoDefault(False)
            row.addWidget(b)
        row.addStretch(1)
        col.addLayout(row)
        text = "Only import a file you made yourself, because it says which programs to run. The app restarts afterwards."
        if now:
            text = (f"This replaces the app's list of {now} server{'s' if now > 1 else ''} and its settings on this PC. The servers "
                    "themselves aren't touched, and a copy of the settings now is kept. ") + text
        col.addWidget(W.QLabel(text, objectName="warning" if now else "muted", wordWrap=True))
        row = W.QHBoxLayout()
        row.addStretch(1)
        self.go_b = W.QPushButton("Replace and import" if now else "Import", objectName="primary", clicked=self.accept, autoDefault=False)
        row.addWidget(self.go_b)
        row.addWidget(W.QPushButton("Cancel", clicked=self.reject, autoDefault=False))
        col.addLayout(row)
        self.fill()

    @staticmethod
    def there(entry):
        return os.path.isdir(entry["install_dir"])

    def fill(self):
        self.table.setRowCount(len(self.entries))
        for r, e in enumerate(self.entries):
            for c, text in enumerate((e.get("name") or e["id"], e["install_dir"], "" if self.there(e) else "Not on this PC")):
                self.table.setItem(r, c, W.QTableWidgetItem(text))
        self.table.clearSelection()
        self.buttons()

    def chosen(self):
        return sorted({i.row() for i in self.table.selectedIndexes()})

    def buttons(self):
        self.look_b.setEnabled(any(not self.there(e) for e in self.entries))
        self.change_b.setEnabled(len(self.chosen()) == 1)
        self.drop_b.setEnabled(bool(self.chosen()))

    def look(self):
        folder = W.QFileDialog.getExistingDirectory(self, "Choose the folder or drive the servers are in now")
        if folder:
            for i, e in enumerate(self.entries):
                found = None if self.there(e) else transfer.look_under(folder, e)
                if found:
                    self.entries[i] = transfer.moved(e, found)
            self.fill()

    def change(self):
        row = self.chosen()[0]
        folder = W.QFileDialog.getExistingDirectory(self, f"Choose the folder of {self.entries[row].get('name') or 'the server'}")
        if folder:
            self.entries[row] = transfer.moved(self.entries[row], os.path.normpath(folder))
            self.fill()

    def drop(self):
        for row in reversed(self.chosen()):
            del self.entries[row]
        self.fill()
