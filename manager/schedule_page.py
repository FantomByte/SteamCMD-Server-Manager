"""The Backups and restarts page: how world backups are made and kept, and restarting servers on a schedule."""
import os
import shutil

from PyQt5 import QtCore, QtWidgets as W

from . import auto_update, backups, restarts, settings, status


class SchedulePage(W.QWidget):
    def __init__(self, win):
        super().__init__(objectName="page")
        self.win, self.rows = win, None
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)
        outer.addWidget(scroll)
        inner = W.QWidget()
        scroll.setWidget(inner)
        col = W.QVBoxLayout(inner)
        col.setContentsMargins(26, 22, 26, 18)
        col.addWidget(W.QLabel("Backups and restarts", objectName="title"))
        col.addWidget(W.QLabel("Each server's backups are listed on its Backups tab, where you can also restore one.",
                               objectName="muted", wordWrap=True))
        col.addWidget(self._backups())
        col.addWidget(self._restarts(), 1)
        self.fill()

    # ---- backups ----
    def _backups(self):
        box = W.QGroupBox("World backups")
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(18)
        self.keep = W.QSpinBox(minimum=1, maximum=500, suffix=" backups")
        self.keep.setMaximumWidth(140)
        self.daily = W.QSpinBox(minimum=0, maximum=366, suffix=" days", specialValueText="None")
        self.weekly = W.QSpinBox(minimum=0, maximum=260, suffix=" weeks", specialValueText="None")
        for spin in (self.daily, self.weekly):
            spin.setMaximumWidth(140)
        self.every = W.QSpinBox(minimum=0, maximum=168, suffix=" hours", specialValueText="Never")
        self.every.setMaximumWidth(140)
        place = W.QHBoxLayout()
        self.folder = W.QLineEdit(placeholderText=backups.ROOT)
        self.folder.setToolTip("Each server's backups go in a folder of their own in here.")
        place.addWidget(self.folder, 1)
        place.addWidget(W.QPushButton("Browse…", clicked=self.browse_folder))
        place.addWidget(W.QPushButton("Usual place", clicked=self.folder.clear))
        row = W.QHBoxLayout()
        self.copy_to = W.QLineEdit(placeholderText="Optional: another drive or a network share")
        row.addWidget(self.copy_to, 1)
        row.addWidget(W.QPushButton("Browse…", clicked=self.browse))
        self.backups_b = W.QPushButton("Save", objectName="primary", clicked=self.save_backups)
        form.addRow("", W.QLabel("The worlds are always backed up before an update of a game, its mods or its modpack. If "
                                 "that fails, the server isn't updated.", objectName="muted", wordWrap=True))
        form.addRow("Keep backups in", place)
        form.addRow("Keep the newest", self.keep)
        form.addRow("Also keep one a day for", self.daily)
        form.addRow("Also keep one a week for", self.weekly)
        form.addRow("", W.QLabel("For each server. The last backup of the day or week is kept, and only days and weeks with a "
                                 "backup count. Others are deleted when a new backup is made.",
                                 objectName="muted", wordWrap=True))
        form.addRow("Back up running servers every", self.every)
        form.addRow("Also copy each backup to", row)
        form.addRow("", W.QLabel("Backups every few hours are made by the same background task as the Uptime Kuma page, "
                                 "so they also happen while this app is closed. A running server is asked to save first if "
                                 "it can be, then copied while it runs.", objectName="muted", wordWrap=True))
        save_row = W.QHBoxLayout()
        save_row.addWidget(self.backups_b)
        save_row.addStretch(1)
        form.addRow("", save_row)
        for signal in (self.folder.textChanged, self.keep.valueChanged, self.daily.valueChanged,
                       self.weekly.valueChanged, self.every.valueChanged, self.copy_to.textChanged):
            signal.connect(lambda _: self.buttons())
        return box

    def browse(self):
        folder = W.QFileDialog.getExistingDirectory(self, "Where to copy backups to", self.copy_to.text())
        if folder:
            self.copy_to.setText(os.path.normpath(folder))

    def browse_folder(self):
        folder = W.QFileDialog.getExistingDirectory(self, "Where to keep backups", self.folder.text() or backups.root())
        if folder:
            self.folder.setText(os.path.normpath(folder))

    def backup_plan(self):
        folder = self.folder.text().strip()
        if folder and os.path.normcase(os.path.normpath(folder)) == os.path.normcase(backups.ROOT):
            folder = ""
        return {"keep": self.keep.value(), "daily": self.daily.value(), "weekly": self.weekly.value(), "every_hours": self.every.value(),
                "copy_to": self.copy_to.text().strip(), "folder": folder}

    def ask_to_move(self, old, new):
        """None to cancel, else whether to move the backups from the old backup folder to the new one."""
        count, size = backups.size_of(old)
        if not count or not os.path.isdir(new):
            return False
        text = (f"There are {count} backups ({size / 2 ** 30:.1f} GB) in {old}.\n\nMove them to {new}? Each server's "
                "backups go in a folder of their own there. If you leave them where they are, the app won't list them "
                "any more, but they aren't deleted.")
        try:
            free = shutil.disk_usage(new).free
        except OSError:
            free = None
        other_drive = os.path.splitdrive(os.path.abspath(old))[0].lower() != os.path.splitdrive(os.path.abspath(new))[0].lower()
        if other_drive and free is not None and free < size + 2 ** 30:
            text += f"\n\nThere's only {free / 2 ** 30:.1f} GB free there, which isn't enough to move them."
        box = W.QMessageBox(W.QMessageBox.Question, "Move the existing backups?", text, parent=self)
        move = box.addButton("Move them", W.QMessageBox.AcceptRole)
        leave = box.addButton("Leave them", W.QMessageBox.DestructiveRole)
        box.setDefaultButton(box.addButton("Cancel", W.QMessageBox.RejectRole))
        if other_drive and free is not None and free < size + 2 ** 30:
            move.setEnabled(False)
        box.exec_()
        return True if box.clickedButton() is move else False if box.clickedButton() is leave else None

    def save_backups(self):
        new, old = self.backup_plan(), backups.plan()
        old_root, new_root = backups.root(), new["folder"] or backups.ROOT
        moving = False
        if os.path.normcase(os.path.abspath(old_root)) != os.path.normcase(os.path.abspath(new_root)):
            moving = self.ask_to_move(old_root, new_root)
            if moving is None:
                return

        def work(report):
            status.changing(lambda: backups.save_plan(new), lambda: settings.put("world_backups", old))
            if moving:
                count = backups.move_all(old_root, new_root, report)
                report(f"Moved {count} backups to {new_root}.")
        self.win.run_job("Saving backup settings" if not moving else "Moving the backups", work,
                         lambda m: self.win.statusBar().showMessage(m),
                         done=self.fill, failed=self.fill)

    # ---- restarts ----
    def _restarts(self):
        box = W.QGroupBox("Scheduled restarts")
        col = W.QVBoxLayout(box)
        self.alert = W.QLabel("The app has moved since the schedule was saved, so scheduled restarts won't run. Click Save "
                              "schedule to fix it.", objectName="warning", wordWrap=True)
        col.addWidget(self.alert)
        self.table = W.QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Server (tick to restart on schedule)", "Warning players"])
        self.table.setSelectionMode(W.QTableWidget.NoSelection)
        self.table.setFocusPolicy(QtCore.Qt.NoFocus)
        self.table.setEditTriggers(W.QTableWidget.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(150)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        head.setSectionResizeMode(0, W.QHeaderView.ResizeToContents)
        head.setSectionResizeMode(1, W.QHeaderView.Stretch)
        self.table.itemChanged.connect(lambda _: self.buttons())
        col.addWidget(self.table, 1)
        row = W.QHBoxLayout()
        self.on = W.QCheckBox("Restart the ticked servers")
        self.day = W.QComboBox()
        self.day.addItem("every day", None)
        for i, name in enumerate(auto_update.DAYS):
            self.day.addItem(f"every {name}", i)
        self.times = W.QLineEdit(placeholderText="04:00, 16:00")
        self.times.setMaximumWidth(200)
        for w in (self.on, self.day, W.QLabel("at"), self.times):
            row.addWidget(w)
        row.addStretch(1)
        col.addLayout(row)
        form = W.QFormLayout()
        form.setHorizontalSpacing(18)
        self.warn = W.QLineEdit(placeholderText="15, 5, 1")
        self.warn.setMaximumWidth(200)
        self.message = W.QLineEdit()
        self.with_backup = W.QCheckBox("Back up the worlds while the server is stopped")
        form.addRow("Warn players, minutes before", self.warn)
        form.addRow("Message", self.message)
        form.addRow("", self.with_backup)
        col.addLayout(form)
        col.addWidget(W.QLabel("{minutes} in the message is replaced by the minutes left. Works while this app is closed, "
                               "as long as you're signed in to Windows. Only running servers are restarted. Valheim, Core "
                               "Keeper, Satisfactory, Space Engineers, Windrose and StarRupture can't be sent messages, so "
                               "they're restarted without a warning.", objectName="muted", wordWrap=True))
        row = W.QHBoxLayout()
        row.addStretch(1)
        self.save_b = W.QPushButton("Save schedule", objectName="primary", clicked=self.save_restarts)
        row.addWidget(self.save_b)
        col.addLayout(row)
        for signal in (self.on.toggled, self.day.currentIndexChanged, self.times.textChanged, self.warn.textChanged,
                       self.message.textChanged, self.with_backup.toggled):
            signal.connect(lambda _: self.buttons())
        return box

    def fill(self):
        b = backups.plan()
        self.keep.setValue(int(b["keep"]))
        self.daily.setValue(int(b["daily"]))
        self.weekly.setValue(int(b["weekly"]))
        self.every.setValue(int(b["every_hours"]))
        self.copy_to.setText(b["copy_to"])
        self.folder.setText(b["folder"])
        r = restarts.schedule()
        self.on.setChecked(bool(r["on"]))
        self.day.setCurrentIndex(max(0, self.day.findData(r["day"])))
        self.times.setText(", ".join(r["times"]))
        self.warn.setText(", ".join(str(m) for m in r["warn"]))
        self.message.setText(r["message"])
        self.with_backup.setChecked(bool(r["backup"]))
        self.rows = None
        self.refresh()

    def ticked(self):
        if self.rows is None:
            return restarts.schedule()["servers"]
        cells = [self.table.item(r, 0) for r in range(self.table.rowCount())]
        return [c.data(QtCore.Qt.UserRole) for c in cells if c.checkState() == QtCore.Qt.Checked]

    def restart_plan(self):
        """The schedule as entered. Raises ValueError if something can't be read."""
        warn = sorted({int(x) for x in self.warn.text().replace(",", " ").split()}, reverse=True)
        if any(m < 1 or m > 120 for m in warn):
            raise ValueError("Warnings can be 1 to 120 minutes before the restart.")
        return {"on": self.on.isChecked(), "day": self.day.currentData(), "times": restarts.parse_times(self.times.text()),
                "warn": warn, "message": self.message.text().strip() or restarts.DEFAULT["message"],
                "backup": self.with_backup.isChecked(), "servers": self.ticked()}

    def save_restarts(self):
        try:
            plan = self.restart_plan()
        except ValueError as e:
            return W.QMessageBox.warning(self, "Check the schedule", str(e) or "Enter the warnings as minutes, such as 15, 5, 1.")
        if plan["on"] and not plan["servers"]:
            return W.QMessageBox.information(self, "No servers ticked", "Tick the servers to restart in the list first.")
        self.win.run_job("Saving the restart schedule", lambda _: restarts.save_schedule(plan), done=self.fill)

    # ---- refresh ----
    def refresh(self):
        ticked = self.ticked()
        rows = []
        for s in self.win.servers:
            note = restarts.warning_note(s)
            rows.append((s.id, s.name, note))
        if rows != self.rows:
            self.rows = rows
            self.table.blockSignals(True)
            self.table.setRowCount(len(rows))
            for r, (key, name, note) in enumerate(rows):
                cell = W.QTableWidgetItem(name)
                cell.setData(QtCore.Qt.UserRole, key)
                cell.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsUserCheckable)
                cell.setCheckState(QtCore.Qt.Checked if key in ticked else QtCore.Qt.Unchecked)
                self.table.setItem(r, 0, cell)
                self.table.setItem(r, 1, W.QTableWidgetItem(note))
            self.table.blockSignals(False)
        self.buttons()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def buttons(self):
        free = not self.win.job
        b = backups.plan()
        self.backups_b.setEnabled(free and any(b[k] != v for k, v in self.backup_plan().items()))
        old = restarts.schedule()
        try:
            new = self.restart_plan()
            changed = any(old[k] != new[k] for k in ("on", "day", "times", "warn", "message", "backup")) or (
                set(old["servers"]) & {s.id for s in self.win.servers} != set(new["servers"]))
        except ValueError:
            changed = True
        moved = restarts.moved()
        self.alert.setVisible(moved)
        self.save_b.setEnabled(free and (moved or changed))
