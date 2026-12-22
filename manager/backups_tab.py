"""The Backups tab of a server: its world backups, making one now, restoring one, and which folders are backed up."""
import os

from PyQt5 import QtCore, QtWidgets as W

from . import backups, cloud, room, settings


def size_text(size):
    return f"{size / 2**30:.1f} GB" if size >= 2**30 else f"{size / 2**20:.1f} MB" if size >= 2**20 else f"{size // 1024} KB"


class BackupsTab(W.QWidget):
    def __init__(self, win, server, page):
        super().__init__()
        self.win, self.server, self.page, self.rows = win, server, page, None
        col = W.QVBoxLayout(self)
        col.setContentsMargins(0, 12, 0, 0)
        box = W.QGroupBox("What's backed up")
        form = W.QVBoxLayout(box)
        self.where = W.QLabel(wordWrap=True, textFormat=QtCore.Qt.PlainText)
        self.where.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        form.addWidget(self.where)
        self.problem = W.QLabel(objectName="warning", wordWrap=True)
        form.addWidget(self.problem)
        row = W.QHBoxLayout()
        self.choose_b = W.QPushButton("Choose folder…", clicked=self.choose)
        self.add_b = W.QPushButton("Add another folder…", clicked=lambda: self.choose(add=True))
        self.usual_b = W.QPushButton("Use the usual folder", clicked=self.use_usual)
        for b in (self.choose_b, self.add_b, self.usual_b):
            row.addWidget(b)
        row.addStretch(1)
        form.addLayout(row)
        form.addWidget(W.QLabel("Choose the folder yourself if the server keeps its worlds somewhere else, for example "
                                "because it runs as a service under another account.", objectName="muted", wordWrap=True))
        col.addWidget(box)
        row = W.QHBoxLayout()
        self.now_b = W.QPushButton("Back up now", objectName="primary", clicked=self.back_up)
        self.restore_b = W.QPushButton("Restore…", clicked=self.restore)
        self.check_b = W.QPushButton("Check all", clicked=self.check)
        self.check_b.setToolTip("Reads every backup of this server back, and the copies, to see that none is damaged.")
        self.delete_b = W.QPushButton("Delete…", clicked=self.delete)
        self.open_b = W.QPushButton("Open backups folder", clicked=self.open_folder)
        self.cloud_b = W.QPushButton("From the cloud…", clicked=self.from_cloud)
        self.cloud_b.setToolTip("Shows this server's backups in the cloud, and downloads the one you choose.")
        for b in (self.now_b, self.restore_b, self.check_b, self.delete_b, self.open_b, self.cloud_b):
            row.addWidget(b)
        row.addStretch(1)
        col.addLayout(row)
        self.table = W.QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Made", "Why", "Size"])
        self.table.setSelectionBehavior(W.QTableWidget.SelectRows)
        self.table.setSelectionMode(W.QTableWidget.SingleSelection)
        self.table.setEditTriggers(W.QTableWidget.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        for i, how in enumerate((W.QHeaderView.ResizeToContents, W.QHeaderView.Stretch, W.QHeaderView.ResizeToContents)):
            head.setSectionResizeMode(i, how)
        self.table.itemSelectionChanged.connect(self.buttons)
        col.addWidget(self.table, 1)
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono", maximumHeight=90)
        self.out.hide()
        col.addWidget(self.out)
        col.addWidget(W.QLabel("They're also made before every update, and each new one is read back to check it. Where they're kept, how many are kept, backups every "
                               "few hours, and a second copy elsewhere are set on the Backups and restarts page.",
                               objectName="muted", wordWrap=True))
        self.refresh()

    # ---- showing ----
    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def refresh(self):
        where = backups.folders(self.server)
        chosen = bool(self.server.d.get("backup_folders"))
        self.where.setText("\n".join(where) if where else "No folder yet.")
        problem = backups.missing(self.server)
        self.problem.setText(problem)
        self.problem.setVisible(bool(problem))
        self.usual_b.setVisible(chosen and bool(backups.usual_folders(self.server)))
        self.add_b.setVisible(bool(where))
        rows = [(b["path"], b["made"].strftime("%Y-%m-%d %H:%M"), b["reason"].capitalize(), size_text(b["size"]))
                for b in backups.backups(self.server)]
        if rows != self.rows:
            keep = self.selected()
            self.rows = rows
            self.table.setRowCount(len(rows))
            for r, (path, *texts) in enumerate(rows):
                for c, text in enumerate(texts):
                    item = W.QTableWidgetItem(text)
                    item.setData(QtCore.Qt.UserRole, path)
                    self.table.setItem(r, c, item)
                if path == keep:
                    self.table.selectRow(r)
        self.buttons()

    def selected(self):
        items = self.table.selectedItems()
        return items[0].data(QtCore.Qt.UserRole) if items else None

    def buttons(self):
        free = not self.win.job
        self.now_b.setEnabled(free and not backups.missing(self.server))
        self.check_b.setEnabled(free and bool(self.rows))
        self.cloud_b.setVisible(bool(cloud.plan()["on"]))
        self.cloud_b.setEnabled(free)
        for b in (self.restore_b, self.delete_b):
            b.setEnabled(free and bool(self.selected()))
        for b in (self.choose_b, self.add_b, self.usual_b):
            b.setEnabled(free)

    # ---- actions ----
    def run(self, title, work):
        self.out.clear()
        self.out.show()
        self.win.run_job(title, work, self.out.appendPlainText, done=self.refresh, failed=self.refresh, can_cancel=True)

    def back_up(self):
        """Looks whether it fits first, and asks if it leaves little room."""
        found = []

        def start():
            tight = [r for r in found if r.low and not r.full]
            if tight and not self.win.ask("Back up with little room left?", "\n\n".join(room.low_text(r) for r in tight) +
                                          "\n\nWorlds can't be saved on a full drive. Older backups that aren't worth keeping are counted as "
                                          "deleted already.", "Back up anyway"):
                return
            self.run(f"Backing up {self.server.name}", lambda report: backups.make(self.server, "by hand", report))
        # Once the first job is over, because only one runs at a time.
        self.win.run_job("Looking whether the backup fits", lambda _: found.extend(room.look(self.server)),
                         done=lambda: QtCore.QTimer.singleShot(0, start))

    def check(self):
        def work(report):
            count = backups.check_all(self.server, report)
            report(f"All {count} backups are fine." if count > 1 else "The backup is fine.")
        self.run(f"Checking {self.server.name}'s backups", work)

    def restore(self):
        path = self.selected()
        if not path:
            return
        made = next(r[1] for r in self.rows if r[0] == path)
        try:
            gone = backups.left_out(path)
        except backups.BackupError as e:
            return W.QMessageBox.warning(self, "This backup can't be restored", str(e))
        running = self.page.snap and self.page.snap["running"]
        text = (f"The worlds are put back as they were at {made}. What's there now is backed up first, so you can go "
                "back to it.")
        if gone:
            names = ", ".join(os.path.basename(p) for p in gone[:5]) + ("…" if len(gone) > 5 else "")
            text += (f"\n\nThis backup isn't complete: {len(gone)} file(s) couldn't be read when it was made, because the game "
                     f"had them open: {names}. They stay as they are now, so the world may not fit together. Choose another "
                     "backup if you have one.")
        now = [os.path.normcase(f) for f in backups.folders(self.server)]
        other = [f for f in backups.contents(path).get("folders", []) if os.path.normcase(os.path.normpath(f)) not in now]
        if other:
            text += (f"\n\nThis backup is of a folder that the server isn't using now: {other[0]}. It's put back there. If it's another "
                     "world, switch to it on the Worlds tab afterwards.")
        if running:
            text += f"\n\nThe server is stopped for this and started again afterwards. {self.page.who_is_on()}"
        if not self.win.ask("Restore this backup?", text, "Restore"):
            return
        s = self.server
        self.run(f"Restoring {s.name}", lambda report: s.while_stopped(lambda: backups.restore(s, path, report), report))

    def from_cloud(self):
        found = []

        def done():
            from .cloud_page import CloudDialog
            if not found:
                return W.QMessageBox.information(self, "Nothing there", f"There are no backups of {self.server.name} in the cloud yet.")
            dialog = CloudDialog(self, self.server, found)
            if dialog.exec_() and dialog.chosen():
                name = dialog.chosen()
                self.run(f"Getting {self.server.name}'s backup", lambda report: cloud.download(self.server, name, report))
        # Once the first job is over, because only one runs at a time.
        self.win.run_job("Looking in the cloud", lambda _: found.extend(cloud.listing(self.server)),
                         done=lambda: QtCore.QTimer.singleShot(0, done))

    def delete(self):
        path = self.selected()
        if path and self.win.ask("Delete this backup?", f"{os.path.basename(path)} is deleted for good. Copies in the "
                                 "second backup folder, if you set one, are kept.", "Delete"):
            try:
                os.remove(path)
            except OSError as e:
                W.QMessageBox.warning(self, "Not deleted", str(e))
            self.refresh()

    def open_folder(self):
        folder = backups.folder_of(self.server)
        os.makedirs(folder, exist_ok=True)
        os.startfile(folder)

    def choose(self, add=False):
        start = (backups.folders(self.server) or [self.server.dir])[0]
        folder = W.QFileDialog.getExistingDirectory(self, "Folder with the server's worlds", start)
        if not folder:
            return
        folder = os.path.normpath(folder)
        if os.path.normcase(folder) in (os.path.normcase(self.server.dir), os.path.normcase(os.path.dirname(self.server.dir))):
            if not self.win.ask("Back up the whole server?", "That folder holds the whole server program, which can be "
                                "many gigabytes for each backup. Usually only its save folder is needed.", "Use it anyway"):
                return
        chosen = (backups.folders(self.server) if add else []) + [folder]
        self.set_folders(list(dict.fromkeys(chosen)))

    def use_usual(self):
        self.set_folders(None)

    def set_folders(self, chosen):
        try:
            entry = next(e for e in settings.servers() if e.get("id") == self.server.id)
            if chosen:
                entry["backup_folders"] = chosen
            else:
                entry.pop("backup_folders", None)
            settings.put_server(entry)
        except (StopIteration, OSError, settings.SettingsError) as e:
            return W.QMessageBox.warning(self, "Not saved", str(e) or "The server isn't in settings.json any more.")
        if chosen:
            self.server.d["backup_folders"] = chosen
        else:
            self.server.d.pop("backup_folders", None)
        self.refresh()
