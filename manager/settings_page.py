"""The Settings page: the app's own settings, and the pages for things that are set up once (SteamCMD, alerts, Uptime Kuma
and the web portal), each in a list on its left."""
from PyQt5 import QtCore, QtWidgets as W

from . import curseforge, memory, services, settings, startup, transfer, updates
from .modpack_tab import KEY_PAGE
from .transfer_dialog import ImportDialog


class SettingsPage(W.QWidget):
    def __init__(self, win, sections):
        """sections: [(name, page)] shown after General."""
        super().__init__(objectName="page")
        self.win = win
        row = W.QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        left = W.QWidget()
        col = W.QVBoxLayout(left)
        col.setContentsMargins(26, 22, 6, 18)
        col.addWidget(W.QLabel("Settings", objectName="title"))
        self.list = W.QListWidget(objectName="nav")
        self.list.setFixedWidth(170)
        col.addWidget(self.list, 1)
        row.addWidget(left)
        self.stack = W.QStackedWidget()
        row.addWidget(self.stack, 1)
        self.general = GeneralPage(win)
        self.sections = [self.general] + [page for _, page in sections]
        for name, page in [("General", self.general)] + list(sections):
            self.list.addItem(name)
            scroll = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)
            scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
            scroll.setWidget(page)
            self.stack.addWidget(scroll)
        self.list.currentRowChanged.connect(lambda r: r >= 0 and self.stack.setCurrentIndex(r))
        self.list.setCurrentRow(0)

    def holds(self, page):
        return page in self.sections

    def open(self, page):
        self.list.setCurrentRow(self.sections.index(page))


class GeneralPage(W.QWidget):
    def __init__(self, win):
        super().__init__(objectName="page")
        self.win = win
        col = W.QVBoxLayout(self)
        col.setContentsMargins(20, 22, 26, 18)
        col.addWidget(W.QLabel("General", objectName="title"))

        box = W.QGroupBox("When Windows starts")
        inner = W.QVBoxLayout(box)
        self.modes = W.QButtonGroup(self)
        for i, (key, label) in enumerate(startup.MODES):
            b = W.QRadioButton(label)
            b.setProperty("mode", key)
            self.modes.addButton(b, i)
            inner.addWidget(b)
        self.modes.buttonClicked.connect(self.choose_mode)
        self.mode_note = W.QLabel("", objectName="muted", wordWrap=True)
        inner.addWidget(self.mode_note)
        col.addWidget(box)

        box = W.QGroupBox("Notification area")
        inner = W.QVBoxLayout(box)
        self.tray = W.QCheckBox("Show an icon in the notification area")
        self.close_to = W.QCheckBox("Closing the window keeps the app running there")
        self.tray.toggled.connect(lambda on: self.keep("tray", on))
        self.close_to.toggled.connect(lambda on: self.keep("close_to_tray", on))
        inner.addWidget(self.tray)
        inner.addWidget(self.close_to)
        inner.addWidget(W.QLabel("While it runs there, crashed servers are still restarted and players still shown. Quit it "
                                 "from the icon's menu. Backups every few hours, alerts and Uptime Kuma don't need the app "
                                 "running at all.", objectName="muted", wordWrap=True))
        col.addWidget(box)

        box = W.QGroupBox("Memory")
        inner = W.QVBoxLayout(box)
        row = W.QHBoxLayout()
        self.check_memory = W.QCheckBox("Check for enough free memory before starting a server, and keep")
        self.spare = W.QDoubleSpinBox(minimum=0, maximum=64, decimals=1, singleStep=.5, suffix=" GB")
        row.addWidget(self.check_memory)
        row.addWidget(self.spare)
        row.addWidget(W.QLabel("for Windows"))
        row.addStretch(1)
        inner.addLayout(row)
        inner.addWidget(W.QLabel("If there isn't, you're asked first, and friends can't start it. It goes by the most a server used in "
                                 "the last 8 days, if its History is recorded. Restarts and updates aren't held up.",
                                 objectName="muted", wordWrap=True))
        self.check_memory.toggled.connect(lambda _: self.keep_memory())
        self.spare.editingFinished.connect(self.keep_memory)
        col.addWidget(box)

        box = W.QGroupBox("CurseForge")
        inner = W.QHBoxLayout(box)
        self.key_state = W.QLabel("", wordWrap=True)
        self.key_b = W.QPushButton("Enter a key…", clicked=self.enter_key)
        self.remove_b = W.QPushButton("Remove it", clicked=self.remove_key)
        inner.addWidget(self.key_state, 1)
        inner.addWidget(self.key_b)
        inner.addWidget(self.remove_b)
        col.addWidget(box)

        box = W.QGroupBox("Another PC, or a new Windows")
        inner = W.QVBoxLayout(box)
        inner.addWidget(W.QLabel("Keeps the server list, schedules, automation and other settings of this app in one file. Passwords, "
                                 "tokens and keys aren't in it, and neither are the servers' files, worlds and backups.",
                                 objectName="muted", wordWrap=True))
        row = W.QHBoxLayout()
        row.addWidget(W.QPushButton("Export settings…", clicked=self.export))
        row.addWidget(W.QPushButton("Import settings…", clicked=self.bring_in))
        row.addStretch(1)
        inner.addLayout(row)
        col.addWidget(box)
        col.addStretch(1)
        self.fill()

    def fill(self):
        current = startup.mode()
        for b in self.modes.buttons():
            b.setChecked(b.property("mode") == current)
        self.mode_note.setText(
            "It starts in the notification area, without its window. As administrator, Windows doesn't ask for "
            "permission each time you change a service, and asks once now to set it up." +
            ("" if startup.is_current() else "\n\nIt's set to start a copy of the app in another place. Choose again to "
                                              "start this one."))
        for w, on in ((self.tray, startup.tray_on()), (self.close_to, startup.close_to_tray())):
            w.blockSignals(True)
            w.setChecked(on)
            w.blockSignals(False)
        self.close_to.setEnabled(self.tray.isChecked())
        m = memory.plan()
        for w, put, value in ((self.check_memory, self.check_memory.setChecked, m["on"]),
                              (self.spare, self.spare.setValue, m["spare_gb"])):
            w.blockSignals(True)
            put(value)
            w.blockSignals(False)
        self.spare.setEnabled(m["on"])
        has = bool(curseforge.key())
        self.key_state.setText("A key is saved. Modpacks are found and updated with it." if has else
                               f"No key. It's needed to find and update modpacks on CurseForge. Get one at {KEY_PAGE}.")
        self.key_b.setText("Change the key…" if has else "Enter a key…")
        self.remove_b.setVisible(has)

    def showEvent(self, event):
        super().showEvent(event)
        self.fill()

    def choose_mode(self, button):
        new = button.property("mode")
        if new == startup.mode() and startup.is_current():
            return
        failed = []

        def work(_):
            try:
                startup.set_mode(new)
            except services.Cancelled:
                failed.append("")
            except (OSError, services.ServiceError, settings.SettingsError) as e:
                failed.append(str(e))

        def done():
            if failed and failed[0]:
                W.QMessageBox.warning(self, "Not changed", failed[0])
            self.fill()
            self.win.apply_tray()
        self.win.run_job("Changing how the app starts", work, done=done)

    def keep(self, key, on):
        try:
            settings.put(key, on)
        except (OSError, settings.SettingsError) as e:
            W.QMessageBox.warning(self, "Not saved", str(e))
        if key == "tray" and not on and startup.mode() != "off":
            W.QMessageBox.information(self, "Still starts with Windows", "The app starts without its window when you sign "
                                      "in, so the icon stays while it does. Choose Don't start it by itself first.")
            settings.put("tray", True)
        self.fill()
        self.win.apply_tray()

    def keep_memory(self):
        new = {"on": self.check_memory.isChecked(), "spare_gb": self.spare.value()}
        self.spare.setEnabled(new["on"])
        if new != memory.plan():
            try:
                settings.put("memory_check", new)
            except (OSError, settings.SettingsError) as e:
                W.QMessageBox.warning(self, "Not saved", str(e))

    def export(self):
        path, _ = W.QFileDialog.getSaveFileName(self, "Export settings", "Server Manager settings.json", "Settings (*.json)")
        if path:
            self.win.run_job("Exporting settings", lambda _: transfer.export(path))

    def bring_in(self):
        if self.win.job or self.win.download:
            return W.QMessageBox.information(self, "Not now", "Wait for the current step to finish first.")
        path, _ = W.QFileDialog.getOpenFileName(self, "Import settings", "", "Settings (*.json)")
        if not path:
            return
        try:
            data = transfer.read(path)
        except transfer.TransferError as e:
            return W.QMessageBox.warning(self, "Can't import this", str(e))
        dialog, todo = ImportDialog(self, data, len(self.win.servers)), []
        if not dialog.exec_():
            return

        def done():
            text = "The app restarts now to use the settings."
            if todo:
                text = "Still to do on this PC:\n\n" + "\n".join("• " + t for t in todo) + "\n\n" + text
            W.QMessageBox.information(self, "Imported", text)
            updates.restart()
            self.win.quit_app()
        self.win.run_job("Importing settings", lambda report: todo.extend(transfer.bring_in(data, dialog.entries, report)), done=done)

    def enter_key(self):
        text, ok = W.QInputDialog.getText(
            self, "CurseForge API key", f"Sign in at {KEY_PAGE} and copy your API key from there. It's kept on this PC and "
            "only sent to CurseForge.\n\nKey:", W.QLineEdit.Password)
        if ok and text.strip():
            self.save_key(text)

    def remove_key(self):
        if self.win.ask("Remove the CurseForge key?", "Modpacks can't be found or updated on CurseForge without it.",
                        "Remove it"):
            self.save_key("")

    def save_key(self, text):
        try:
            curseforge.save_key(text)
        except OSError as e:
            return W.QMessageBox.warning(self, "Not saved", str(e))
        self.fill()
        QtCore.QTimer.singleShot(0, self.win.load_art)
