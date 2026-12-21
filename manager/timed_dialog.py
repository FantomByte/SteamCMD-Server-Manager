"""Adding or changing a message or command that's sent to a server at set times."""
from PyQt5 import QtWidgets as W

from . import restarts, timed

EVERY = (15, 30, 60, 120, 180, 240, 360, 480, 720)


class TimedDialog(W.QDialog):
    """When it's accepted, self.entry is what to keep."""

    def __init__(self, parent, win, server, entry=None):
        super().__init__(parent)
        self.win, self.server, self.entry = win, server, {**timed.NEW, **(entry or {})}
        self.setWindowTitle("Change it" if entry else "Add a message or command")
        self.setMinimumWidth(560)
        form = W.QFormLayout(self)
        form.setHorizontalSpacing(20)
        form.setVerticalSpacing(10)
        self.kind = W.QComboBox()
        labels = {"message": "Message to the players", "command": "Command"}
        for k in timed.kinds(server):
            self.kind.addItem(labels[k], k)
        self.kind.setCurrentIndex(max(0, self.kind.findData(self.entry["kind"])))
        self.kind.currentIndexChanged.connect(lambda _: self.explain())
        form.addRow("Send a", self.kind)
        self.text = W.QLineEdit(self.entry["text"], maxLength=400)
        form.addRow("Text", self.text)
        self.note = W.QLabel(objectName="muted", wordWrap=True)
        form.addRow("", self.note)

        row = W.QHBoxLayout()
        row.setSpacing(8)
        self.at = W.QRadioButton("At")
        self.times = W.QLineEdit(", ".join(self.entry["times"]), placeholderText="18:00, 21:30")
        self.repeat = W.QRadioButton("Every")
        self.every = W.QComboBox()
        for m in EVERY:
            self.every.addItem(f"{m} minutes" if m < 60 else "hour" if m == 60 else f"{m // 60} hours", m)
        self.every.setCurrentIndex(max(0, self.every.findData(self.entry["every"] or 60)))
        (self.repeat if self.entry["every"] else self.at).setChecked(True)
        for w in (self.at, self.times, self.repeat, self.every):
            row.addWidget(w)
        row.setStretch(1, 1)
        form.addRow("When", row)
        row = W.QHBoxLayout()
        self.days = []
        for i, name in enumerate(timed.DAYS):
            box = W.QCheckBox(name)
            box.setChecked(self.entry["days"] is None or i in self.entry["days"])
            self.days.append(box)
            row.addWidget(box)
        row.addStretch(1)
        form.addRow("Days", row)
        self.on = W.QCheckBox("On")
        self.on.setChecked(bool(self.entry["on"]))
        form.addRow("", self.on)
        self.problem = W.QLabel(objectName="warning", wordWrap=True)
        form.addRow("", self.problem)
        row = W.QHBoxLayout()
        row.setSpacing(8)
        self.try_b = W.QPushButton("Send it now", clicked=self.try_it, autoDefault=False)
        row.addWidget(self.try_b)
        row.addStretch(1)
        row.addWidget(W.QPushButton("OK", objectName="primary", clicked=self.keep, default=True))
        row.addWidget(W.QPushButton("Cancel", clicked=self.reject, autoDefault=False))
        form.addRow(row)
        self.repeat.toggled.connect(lambda _: self.explain())
        self.explain()

    def explain(self):
        examples = (self.server.d.get("commands") or {}).get("examples") or []
        self.note.setText("Everyone who's playing sees it." if self.kind.currentData() == "message" else
                          "It's sent as it is, so check it with Send it now." +
                          (f" For example: {', '.join(examples)}." if examples else ""))
        self.times.setEnabled(self.at.isChecked())
        self.every.setEnabled(self.repeat.isChecked())
        self.problem.hide()

    def read(self):
        """What's filled in, or None after saying what's wrong with it."""
        days = [i for i, box in enumerate(self.days) if box.isChecked()]
        try:
            entry = {"on": self.on.isChecked(), "kind": self.kind.currentData(), "text": self.text.text().strip(),
                     "days": None if len(days) == 7 else days,
                     "times": restarts.parse_times(self.times.text()) if self.at.isChecked() else self.entry["times"],
                     "every": self.every.currentData() if self.repeat.isChecked() else 0}
            timed.check(entry)
        except ValueError as e:
            self.say(str(e))
            return None
        return entry

    def say(self, text):
        self.problem.setText(text)
        self.problem.show()

    def keep(self):
        entry = self.read()
        if entry:
            self.entry = entry
            self.accept()

    def try_it(self):
        entry, result = self.read(), []
        if not entry:
            return

        def work(_):
            try:
                result.append(timed.send(self.server, entry) or "It was sent.")
            except Exception as e:
                result.append(str(e))
        self.win.run_job("Sending it", work, done=lambda: self.isVisible() and self.say(result[0][:600]))
