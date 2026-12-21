"""The Alerts page: where alerts go, and which ones to send."""
from PyQt5 import QtWidgets as W

from . import alerts, disks, settings, status

HELP = {
    "discord": "In Discord, open the channel's settings, then Integrations, Webhooks, New Webhook, and Copy Webhook URL.",
    "gotify": "Your Gotify address with an application's token, such as https://gotify.example.com/message?token=… "
              "Create the application in Gotify under Apps.",
    "ntfy": "The topic's address, such as https://ntfy.sh/my-servers-7f3k. Anyone who knows a topic on ntfy.sh can read "
            "it, so choose a name that's hard to guess, or use your own ntfy server.",
    "json": "Each alert is sent as a POST with JSON: title, message, urgent (true for crashes and failures) and time.",
}


class AlertsPage(W.QWidget):
    def __init__(self, win):
        super().__init__(objectName="page")
        self.win = win
        col = W.QVBoxLayout(self)
        col.setContentsMargins(26, 22, 26, 18)
        col.addWidget(W.QLabel("Alerts", objectName="title"))
        col.addWidget(W.QLabel("Get a message when a server crashes, keeps crashing or comes back, and when a scheduled "
                               "update, restart or backup does something, Java or a mod loader has an update, or a drive is getting full. Crashes are noticed by the background task that "
                               "also runs the Uptime Kuma page, so they're seen while this app is closed and when nobody "
                               "is signed in to Windows.", objectName="muted", wordWrap=True))
        box = W.QGroupBox("Where to")
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(18)
        self.on = W.QCheckBox("Send alerts")
        self.kind = W.QComboBox()
        for key, label in alerts.KINDS:
            self.kind.addItem(label, key)
        self.kind.setMaximumWidth(220)
        self.url = W.QLineEdit(placeholderText="https://…")
        self.help = W.QLabel(objectName="muted", wordWrap=True)
        form.addRow("", self.on)
        form.addRow("Send to", self.kind)
        form.addRow("Address", self.url)
        form.addRow("", self.help)
        col.addWidget(box)
        box = W.QGroupBox("What to send")
        events = W.QVBoxLayout(box)
        self.events = {}
        for key, label in alerts.EVENTS:
            self.events[key] = b = W.QCheckBox(label)
            if key != "disk":
                events.addWidget(b)
            b.toggled.connect(lambda _: self.buttons())
        row = W.QHBoxLayout()
        self.disk_gb = W.QSpinBox(minimum=1, maximum=5000, suffix=" GB free")
        self.disk_gb.valueChanged.connect(lambda _: self.buttons())
        row.addWidget(self.events["disk"])
        row.addWidget(W.QLabel("Below"))
        row.addWidget(self.disk_gb)
        row.addStretch(1)
        events.addLayout(row)
        self.space = W.QLabel(objectName="muted", wordWrap=True)
        events.addWidget(self.space)
        events.addWidget(W.QLabel("A server you stop from this app, from its scheduled update or restart, or by stopping "
                                  "its service isn't counted as a crash. Closing its window yourself is.",
                                  objectName="muted", wordWrap=True))
        col.addWidget(box)
        row = W.QHBoxLayout()
        self.save_b = W.QPushButton("Save", objectName="primary", clicked=self.save)
        self.test_b = W.QPushButton("Send a test", clicked=self.test)
        row.addWidget(self.save_b)
        row.addWidget(self.test_b)
        row.addStretch(1)
        col.addLayout(row)
        col.addWidget(W.QLabel("The address is kept in settings.json, next to your server list. Treat it like a password: "
                               "anyone who has it can post messages there.", objectName="muted", wordWrap=True))
        col.addStretch(1)
        self.fill()
        self.on.toggled.connect(lambda _: self.buttons())
        self.kind.currentIndexChanged.connect(lambda _: self.buttons())
        self.url.textChanged.connect(lambda _: self.buttons())

    def fill(self):
        p = alerts.plan()
        self.on.setChecked(bool(p["on"]))
        self.kind.setCurrentIndex(max(0, self.kind.findData(p["kind"])))
        self.url.setText(p["url"])
        for key, b in self.events.items():
            b.setChecked(key in p["events"])
        self.disk_gb.setValue(int(p["disk_gb"]))
        self.buttons()

    def showEvent(self, event):
        super().showEvent(event)
        # Only this PC's drives: asking for a network share that's off would hold up the window.
        found = [(d, disks.free(d)) for d in sorted(disks.drives(self.win.servers, network=False))]
        self.space.setText("Free now: " + ", ".join(f"{d} {disks.gb(left)}" for d, left in found if left is not None) + ".")

    def plan(self):
        return {"on": self.on.isChecked(), "kind": self.kind.currentData(), "url": self.url.text().strip(),
                "events": [k for k, b in self.events.items() if b.isChecked()],
                "disk_gb": self.disk_gb.value(), "known": alerts.DEFAULT["known"]}

    def save(self):
        new, old = self.plan(), alerts.plan()
        try:
            alerts.check(new)
        except alerts.AlertError as e:
            return W.QMessageBox.warning(self, "Check the address", str(e))
        self.win.run_job("Saving alerts", lambda _: status.changing(lambda: alerts.save(new),
                                                                     lambda: settings.put("alerts", old)), done=self.fill)

    def test(self):
        new = self.plan()
        self.win.run_job("Sending a test alert", lambda _: alerts.test(new),
                         done=lambda: W.QMessageBox.information(self, "Sent", "The test alert was sent. Check that it "
                                                                "arrived."))

    def buttons(self):
        self.help.setText(HELP.get(self.kind.currentData(), ""))
        free = not self.win.job
        self.save_b.setEnabled(free and self.plan() != {k: alerts.plan()[k] for k in self.plan()})
        self.test_b.setEnabled(free and bool(self.url.text().strip()))
