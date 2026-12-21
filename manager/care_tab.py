"""The Automation tab of a server: when to restart or stop it by itself, and whether friends can start it."""
from PyQt5 import QtWidgets as W

from . import answers, care

NO_WAY = "The app has no way to ask this game whether it still answers."


class CareTab(W.QWidget):
    def __init__(self, win, server):
        super().__init__()
        self.win, self.server, self.snap, self.said = win, server, None, None
        self.counts, self.asks = care.can_count(server), answers.way(server)
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 12, 0, 0)
        area = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)
        area.viewport().setAutoFillBackground(False)
        page = W.QWidget()
        page.setAutoFillBackground(False)
        area.setWidget(page)
        outer.addWidget(area)
        col = W.QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        self.service_note = W.QLabel("This only works while the server runs as a Windows service, because it's done by a "
                                     "background task that can't reach windows on the desktop. Create a service on the "
                                     "Service tab first.", objectName="warning", wordWrap=True)
        col.addWidget(self.service_note)

        box = W.QGroupBox("Restart it")
        inner = W.QVBoxLayout(box)
        row = W.QHBoxLayout()
        self.memory = W.QCheckBox("When it uses more memory than")
        self.gb = W.QDoubleSpinBox(minimum=.5, maximum=1024, decimals=1, singleStep=.5, suffix=" GB", value=8)
        self.now = W.QLabel(objectName="muted")
        for w in (self.memory, self.gb, self.now):
            row.addWidget(w)
        row.addStretch(1)
        inner.addLayout(row)
        note = "It has to stay above that for 3 minutes. Players are warned 5 minutes ahead if the game can show messages."
        if server.d.get("engine") == "minecraft":
            note += (" A Minecraft server grows to the memory limit in its own settings and stays there, which is normal. Set "
                     "this a few GB above that limit.")
        inner.addWidget(W.QLabel(note, objectName="muted", wordWrap=True))
        row = W.QHBoxLayout()
        self.hang = W.QCheckBox("When it runs but stops answering for 5 minutes")
        self.ask_b = W.QPushButton("Does it answer now?", clicked=self.ask)
        row.addWidget(self.hang)
        row.addWidget(self.ask_b)
        self.answer = W.QLabel(objectName="muted")
        row.addWidget(self.answer)
        row.addStretch(1)
        inner.addLayout(row)
        inner.addWidget(W.QLabel(
            "It has to have answered at least once since it started. A server that hangs often can't save any more. If it "
            "doesn't close when asked, it's ended by force and goes back to its last autosave."
            if self.asks else NO_WAY, objectName="muted", wordWrap=True))
        inner.addWidget(W.QLabel("A server is restarted at most once an hour this way. If that isn't enough, it's left alone "
                                 "and you get an alert.", objectName="muted", wordWrap=True))
        col.addWidget(box)

        box = W.QGroupBox("Stop it")
        inner = W.QVBoxLayout(box)
        row = W.QHBoxLayout()
        self.idle = W.QCheckBox("When nobody has played for")
        self.minutes = W.QSpinBox(minimum=5, maximum=1440, singleStep=5, suffix=" minutes", value=30)
        row.addWidget(self.idle)
        row.addWidget(self.minutes)
        row.addStretch(1)
        inner.addLayout(row)
        inner.addWidget(W.QLabel(
            "It saves and closes as when you click Stop. While the app isn't sure who's on, it isn't stopped. Uptime Kuma "
            "shows a stopped server as down." if self.counts else
            "This server doesn't tell the app how many are playing, so it can't be stopped by itself.",
            objectName="muted", wordWrap=True))
        col.addWidget(box)

        box = W.QGroupBox("Friends")
        inner = W.QVBoxLayout(box)
        self.friends = W.QCheckBox("Friends can start it")
        inner.addWidget(self.friends)
        inner.addWidget(W.QLabel("In the web portal with the friends' password, or by asking in Discord. Set those up in "
                                 "Settings, under Web portal and Discord. Friends can't stop or change anything.",
                                 objectName="muted", wordWrap=True))
        col.addWidget(box)
        row = W.QHBoxLayout()
        self.save_b = W.QPushButton("Save", objectName="primary", clicked=self.save)
        row.addWidget(self.save_b)
        row.addStretch(1)
        outer.addLayout(row)
        col.addStretch(1)
        self.fill()
        for signal in (self.memory.toggled, self.gb.valueChanged, self.hang.toggled, self.idle.toggled,
                       self.minutes.valueChanged, self.friends.toggled):
            signal.connect(lambda _: self.buttons())

    def fill(self):
        r = care.rules(self.server.id)
        self.memory.setChecked(bool(r["memory_gb"]))
        if r["memory_gb"]:
            self.gb.setValue(r["memory_gb"])
        self.hang.setChecked(bool(r["hang"] and self.asks))
        self.idle.setChecked(bool(r["idle_minutes"] and self.counts))
        if r["idle_minutes"]:
            self.minutes.setValue(r["idle_minutes"])
        self.friends.setChecked(bool(r["friends"]))
        self.buttons()

    def plan(self):
        return {"memory_gb": self.gb.value() if self.memory.isChecked() else 0, "hang": self.hang.isChecked(),
                "idle_minutes": self.minutes.value() if self.idle.isChecked() else 0, "friends": self.friends.isChecked()}

    def refresh(self, snap):
        self.snap = snap
        self.now.setText(f"It uses {snap['memory'] / 2 ** 30:.1f} GB now." if snap["running"] and snap.get("memory") else "")
        self.buttons()

    def buttons(self):
        free, service = not self.win.job, bool(self.snap and self.snap.get("service"))
        self.service_note.setVisible(bool(self.snap) and not service)
        self.gb.setEnabled(self.memory.isChecked())
        self.minutes.setEnabled(self.idle.isChecked())
        self.hang.setEnabled(bool(self.asks))
        self.idle.setEnabled(self.counts)
        self.ask_b.setVisible(bool(self.asks))
        self.ask_b.setEnabled(free and bool(self.snap and self.snap["running"]))
        now, saved = self.plan(), care.rules(self.server.id)
        turning_off = not care.acts(now) and not now["friends"]
        self.save_b.setEnabled(free and now != saved and (service or turning_off))

    def save(self):
        new = self.plan()
        self.win.run_job("Saving automation", lambda _: care.save_rules(self.server.id, new), done=self.fill)

    def ask(self):
        self.answer.setText("Asking…")

        def work(_):
            self.said = answers.ask(self.server)
        self.win.run_job(f"Asking {self.server.name}", work, done=lambda: self.show_answer(self.said))

    def show_answer(self, found):
        self.answer.setText({True: "Yes, it answers.", False: "No. Unless it's still starting, the app can't tell whether it hangs."}.get(
            found, "It can't be asked. Turn on RCON or its API in its settings, or list it on Steam."))
