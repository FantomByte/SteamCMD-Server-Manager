"""The Cloud backups page in Settings: where encrypted copies of the backups go, the recovery key, and what's been sent."""
import datetime

from PyQt5 import QtCore, QtWidgets as W

from . import backups, cloud

HOURS = [("Every backup", 0), ("At most once a day", 24), ("At most once a week", 168)]
HELP = {
    "b2": "Make a private bucket at Backblaze, then an application key that can read and write only that bucket. The app deletes old "
          "backups there for good, so leave the bucket's file lock off.",
    "s3": "For storage that works like Amazon S3, such as Cloudflare R2, Wasabi or your own MinIO. Make a private bucket and a key for "
          "only that bucket. The endpoint is the address your provider gives. Leave the region empty if you don't have one.",
    "onedrive": "Connect opens Microsoft's sign-in page in your browser. The permission it asks for covers all your OneDrive files, but "
                "only the folder below is used.",
    "dropbox": "Connect opens Dropbox's sign-in page in your browser. The permission it asks for covers all your Dropbox files, but only "
               "the folder below is used."}


class CloudPage(W.QWidget):
    def __init__(self, win):
        super().__init__(objectName="page")
        self.win = win
        col = W.QVBoxLayout(self)
        col.setContentsMargins(26, 22, 26, 18)
        col.addWidget(W.QLabel("Cloud backups", objectName="title"))
        col.addWidget(W.QLabel("Sends each server's newest world backup to storage outside your home, so a fire, a theft or ransomware can't "
                               "take every copy. The backups are encrypted on this PC first. It works while this app is closed.",
                               objectName="muted", wordWrap=True))
        self.state = W.QLabel(wordWrap=True, textFormat=QtCore.Qt.PlainText)
        col.addWidget(self.state)

        box = W.QGroupBox("Storage")
        form = self.form = W.QFormLayout(box)
        form.setHorizontalSpacing(18)
        self.kind = W.QComboBox()
        for key, name in cloud.KINDS:
            self.kind.addItem(name, key)
        form.addRow("Where", self.kind)
        self.help = W.QLabel(objectName="muted", wordWrap=True)
        form.addRow("", self.help)
        self.fields = {}
        for kind, fields in cloud.FIELDS.items():
            for key, name in fields:
                edit = W.QLineEdit()
                if key in ("key", "secret_access_key"):
                    edit.setEchoMode(W.QLineEdit.Password)
                self.fields[kind, key] = edit
                form.addRow(name, edit)
                edit.textChanged.connect(lambda _: self.buttons())
        self.place = W.QLineEdit(placeholderText="Game server backups")
        form.addRow("Folder", self.place)
        self.recovery = W.QLineEdit()
        copy = W.QPushButton("Copy", clicked=lambda: W.QApplication.clipboard().setText(self.recovery.text()))
        save = W.QPushButton("Save to a file…", clicked=self.save_key)
        row = W.QHBoxLayout()
        for w in (self.recovery, copy, save):
            row.addWidget(w)
        form.addRow("Recovery key", row)
        form.addRow("", W.QLabel("Without this key nobody can open the backups, not even you. If this PC breaks, the copy you kept is the "
                                 "only one. Keep it on paper, in a password manager or on another device. To get at backups you made with "
                                 "an earlier key, enter that key here.", objectName="warning", wordWrap=True))
        self.kept = W.QCheckBox("I've kept this key somewhere other than this PC")
        form.addRow("", self.kept)
        self.connect_b = W.QPushButton("Connect", objectName="primary", clicked=self.connect_storage)
        self.off_b = W.QPushButton("Turn off…", clicked=self.turn_off)
        row = W.QHBoxLayout()
        row.addWidget(self.connect_b)
        row.addWidget(self.off_b)
        row.addStretch(1)
        form.addRow("", row)
        form.addRow("", W.QLabel("The first time, this downloads rclone, a free open source program that does the encrypting and sending. "
                                 "The storage's keys are kept in a file with the app's data on this PC.", objectName="muted", wordWrap=True))
        col.addWidget(box)

        box = W.QGroupBox("What to send and keep")
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(18)
        self.hours = W.QComboBox()
        for name, hours in HOURS:
            self.hours.addItem(name, hours)
        form.addRow("Send each server's newest", self.hours)
        self.keep, self.daily, self.weekly = (W.QSpinBox(minimum=low, maximum=99) for low in (1, 0, 0))
        for name, parts in (("Keep there, per server", ("the newest", self.keep)),
                            ("", ("the last one of", self.daily, "days, and of", self.weekly, "weeks"))):
            row = W.QHBoxLayout()
            for part in parts:
                row.addWidget(W.QLabel(part) if isinstance(part, str) else part)
            row.addStretch(1)
            form.addRow(name, row)
        self.limit = W.QDoubleSpinBox(minimum=0, maximum=1000, decimals=1, singleStep=.5, suffix=" MB/s", specialValueText="As fast as it goes")
        form.addRow("Upload speed", self.limit)
        form.addRow("", W.QLabel("A limit leaves room for the players on your internet connection.", objectName="muted", wordWrap=True))
        self.save_b = W.QPushButton("Save", clicked=self.save)
        row = W.QHBoxLayout()
        row.addWidget(self.save_b)
        row.addStretch(1)
        form.addRow("", row)
        col.addWidget(box)

        box = W.QGroupBox("Sent")
        inner = W.QVBoxLayout(box)
        self.table = W.QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Server", "Newest backup there", "Status"])
        self.table.setEditTriggers(W.QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(W.QTableWidget.NoSelection)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(150)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        for i, how in enumerate((W.QHeaderView.ResizeToContents, W.QHeaderView.ResizeToContents, W.QHeaderView.Stretch)):
            head.setSectionResizeMode(i, how)
        inner.addWidget(self.table)
        row = W.QHBoxLayout()
        self.now_b = W.QPushButton("Send now", clicked=self.send_now)
        self.settings_b = W.QPushButton("Get the app's settings back…", clicked=self.get_settings)
        for b in (self.now_b, self.settings_b):
            row.addWidget(b)
        row.addStretch(1)
        inner.addLayout(row)
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono", maximumHeight=110)
        self.out.hide()
        inner.addWidget(self.out)
        inner.addWidget(W.QLabel("To get a world back, open the server's Backups tab and click From the cloud. On a new PC, connect the same "
                                 "storage here with the same key first. The app's settings are sent once a day too, without passwords.",
                                 objectName="muted", wordWrap=True))
        col.addWidget(box)
        col.addStretch(1)
        self.fill()
        self.kind.currentIndexChanged.connect(lambda _: self.show_fields())
        for w in (self.recovery, self.place):
            w.textChanged.connect(lambda _: self.buttons())
        self.recovery.textChanged.connect(lambda _: self.kept.setChecked(False))
        self.kept.toggled.connect(lambda _: self.buttons())
        self.hours.currentIndexChanged.connect(lambda _: self.buttons())
        for w in (self.keep, self.daily, self.weekly, self.limit):
            w.valueChanged.connect(lambda _: self.buttons())

    # ---- showing ----
    def fill(self):
        mine = cloud.plan()
        self.kind.setCurrentIndex(max(0, self.kind.findData(mine["kind"])))
        self.place.setText(mine["place"])
        if (mine["kind"], "bucket") in self.fields:
            self.fields[mine["kind"], "bucket"].setText(mine.get("bucket", ""))
        for (_, key), edit in self.fields.items():
            if edit.echoMode() == W.QLineEdit.Password:
                edit.clear()
        have = cloud.key()
        self.recovery.setText(have or self.recovery.text() or cloud.new_key())
        self.recovery.setCursorPosition(0)
        self.kept.setChecked(bool(have and mine["on"]))
        self.hours.setCurrentIndex(max(0, self.hours.findData(mine["hours"])))
        for w, key in ((self.keep, "keep"), (self.daily, "daily"), (self.weekly, "weekly"), (self.limit, "limit")):
            w.setValue(mine[key])
        self.show_fields()
        self.show_sent()

    def show_fields(self):
        now = self.kind.currentData()
        self.help.setText(HELP[now])
        for (kind, _), edit in self.fields.items():
            edit.setVisible(kind == now)
            self.form.labelForField(edit).setVisible(kind == now)
        self.buttons()

    def showEvent(self, event):
        super().showEvent(event)
        self.show_sent()

    def show_sent(self):
        mine, sent = cloud.plan(), cloud.state()
        name = dict(cloud.KINDS)[mine["kind"]]
        self.state.setText(f"On. Backups go to {name}, in the folder {mine['place']}." if mine["on"] else "Off. Backups stay on this PC.")
        servers = [s for s in self.win.servers if backups.backups(s) or s.id in sent]
        self.table.setRowCount(len(servers))
        for r, s in enumerate(servers):
            m = sent.get(s.id) or {}
            made = datetime.datetime.fromisoformat(m["made"]).strftime("%Y-%m-%d %H:%M") if m.get("made") else "None yet"
            status = m.get("error") or ("Sent" if m.get("made") else "Waiting" if mine["on"] else "")
            for c, text in enumerate((s.name, made, status)):
                item = W.QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(r, c, item)
        self.buttons()

    def rules(self):
        return {"hours": self.hours.currentData(), "keep": self.keep.value(), "daily": self.daily.value(), "weekly": self.weekly.value(),
                "limit": round(self.limit.value(), 1)}

    def values(self):
        now = self.kind.currentData()
        return {key: edit.text() for (kind, key), edit in self.fields.items() if kind == now}

    def buttons(self):
        mine, free = cloud.plan(), not self.win.job and not self.win.download
        filled = all(v.strip() or k in cloud.OPTIONAL for k, v in self.values().items())
        self.connect_b.setEnabled(free and filled and self.kept.isChecked())
        self.connect_b.setText("Connect again" if mine["on"] else "Connect")
        self.off_b.setVisible(bool(mine["on"]))
        self.off_b.setEnabled(free)
        self.save_b.setEnabled(free and any(mine[k] != v for k, v in self.rules().items()))
        self.now_b.setEnabled(free and bool(mine["on"]))
        self.settings_b.setEnabled(free and bool(mine["on"]))

    # ---- actions ----
    def run(self, title, work, done=None, background=False):
        self.out.clear()
        self.out.show()
        self.win.run_job(title, work, self.out.appendPlainText, done=done or self.show_sent, failed=self.show_sent, background=background, can_cancel=background)

    def save_key(self):
        path, _ = W.QFileDialog.getSaveFileName(self, "Save the recovery key", "Server backups recovery key.txt", "Text (*.txt)")
        if path:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write("Recovery key for the game server backups in the cloud (SteamCMD Server Manager):\n\n" + self.recovery.text() +
                            "\n\nEnter it under Settings, Cloud backups. rclone can open the backups too, as a crypt remote with this "
                            "key as its password.\n")
            except OSError as e:
                W.QMessageBox.warning(self, "Not saved", str(e))

    def connect_storage(self):
        new, values, key = {**self.rules(), "kind": self.kind.currentData(), "place": self.place.text()}, self.values(), self.recovery.text()
        self.run("Connecting the storage", lambda report: cloud.connect(new, values, key, report), done=self.fill)

    def turn_off(self):
        if self.win.ask("Turn off cloud backups?", "Nothing more is sent, and the app forgets the storage's keys. The backups that are there "
                        "stay there. Delete them at your storage provider if you don't want them. Keep the recovery key as long as you "
                        "want to open them.", "Turn off"):
            self.run("Turning cloud backups off", lambda _: cloud.turn_off(), done=self.fill)

    def save(self):
        new = self.rules()
        self.win.run_job("Saving", lambda _: cloud.save_rules(new), done=self.buttons)

    def send_now(self):
        servers = list(self.win.servers)

        def work(report):
            problems = cloud.look(servers, report, all_=True)
            report("Some couldn't be sent. They're tried again later." if problems else "Everything there is to send has been sent.")
        self.run("Sending backups to the cloud", work, background=True)

    def get_settings(self):
        path, _ = W.QFileDialog.getSaveFileName(self, "Save the app's settings", "Server Manager settings.json", "Settings (*.json)")
        if path:
            self.run("Getting the settings", lambda report: (cloud.download_settings(path, report),
                                                             report("Import them on the General page, under Another PC.")))


class CloudDialog(W.QDialog):
    """A server's backups in the cloud, to choose one to get back."""

    def __init__(self, parent, server, found):
        super().__init__(parent)
        from .backups_tab import size_text
        self.setWindowTitle(f"{server.name}'s backups in the cloud")
        self.resize(520, 380)
        col = W.QVBoxLayout(self)
        col.addWidget(W.QLabel("Choose the backup to download. It's then in the list on the Backups tab, where you can restore it.", wordWrap=True))
        self.list = W.QListWidget()
        for b in found:
            item = W.QListWidgetItem(f"{b['made']:%Y-%m-%d %H:%M}   {b['reason'].capitalize()}   {size_text(b['size'])}")
            item.setData(QtCore.Qt.UserRole, b["path"])
            self.list.addItem(item)
        self.list.itemDoubleClicked.connect(lambda _: self.accept())
        col.addWidget(self.list, 1)
        row = W.QDialogButtonBox(W.QDialogButtonBox.Cancel)
        self.get_b = row.addButton("Download", W.QDialogButtonBox.AcceptRole)
        self.get_b.setEnabled(False)
        self.list.currentRowChanged.connect(lambda r: self.get_b.setEnabled(r >= 0))
        row.accepted.connect(self.accept)
        row.rejected.connect(self.reject)
        col.addWidget(row)

    def chosen(self):
        item = self.list.currentItem()
        return item.data(QtCore.Qt.UserRole) if item else None
