"""The "In-game settings" tab: settings changed through a running server's API."""
import datetime
import re

from PyQt5 import QtCore, QtWidgets as W

from .config_form import NoScroll, SecretEdit
from .configs import get_path
from .satisfactory_api import OPTIONS, is_true, like


class ApiPage(W.QWidget):
    def __init__(self, window, server):
        super().__init__()
        self.win, self.server, self.api = window, server, server.api
        self.no_scroll = NoScroll(self)
        self.widgets, self.initial, self.shown = {}, {}, None
        self.status, self.busy = None, False
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 12, 0, 0)
        self.message = W.QLabel(objectName="warning", wordWrap=True)
        outer.addWidget(self.message)

        self.connect_box = W.QGroupBox("Connect to the server")
        col = W.QVBoxLayout(self.connect_box)
        col.addWidget(W.QLabel(
            "These settings need an API token from your server. You only do this once.\n\n"
            "1.  In Satisfactory, open Server Manager and choose your server.\n"
            "2.  Open its Console tab and run:  server.GenerateAPIToken\n"
            "3.  Copy what it prints and paste it below.", wordWrap=True))
        row = W.QHBoxLayout()
        self.token = SecretEdit()
        self.connect_b = W.QPushButton("Connect", objectName="primary", clicked=self.connect_token)
        row.addWidget(self.token, 1)
        row.addWidget(self.connect_b)
        col.addLayout(row)
        col.addWidget(W.QLabel("The token gives full control of the server. It's stored encrypted for your Windows "
                               "account and only ever sent to this PC.", objectName="muted", wordWrap=True))
        outer.addWidget(self.connect_box)

        self.scroll = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)
        body = W.QWidget()
        col = W.QVBoxLayout(body)
        col.setContentsMargins(0, 0, 12, 0)
        col.setSpacing(14)
        live = W.QGroupBox("Right now")
        self.live = W.QLabel("", textFormat=QtCore.Qt.PlainText, wordWrap=True)
        W.QVBoxLayout(live).addWidget(self.live)
        col.addWidget(live)
        self.options_box = W.QGroupBox("Server options")
        self.options_form = self._form(self.options_box)
        col.addWidget(self.options_box)
        identity = W.QGroupBox("Name and password")
        form = self._form(identity)
        self.name = W.QLineEdit(placeholderText="Leave empty to keep the current name")
        self.password = SecretEdit()
        self.password.edit.setPlaceholderText("Leave empty to keep the current password")
        self.no_password = W.QCheckBox("Let people join without a password")
        self.no_password.toggled.connect(lambda on: self.password.setEnabled(not on))
        for w in (self.name, self.password):
            w.textChanged.connect(self.changed)
        self.no_password.toggled.connect(self.changed)
        form.addRow(self._label("New server name"), self.name)
        form.addRow(self._label("New player password"), self.password)
        form.addRow("", self.no_password)
        form.addRow("", W.QLabel("The server doesn't reveal the current name or password. Change the admin password in "
                                 "the game.", objectName="muted", wordWrap=True))
        col.addWidget(identity)
        col.addStretch(1)
        self.scroll.setWidget(body)
        outer.addWidget(self.scroll, 1)

        self.foot = W.QWidget()
        row = W.QHBoxLayout(self.foot)
        row.setContentsMargins(0, 0, 0, 0)
        self.forget_b = W.QPushButton("Disconnect", clicked=self.forget)
        self.save_game_b = W.QPushButton("Save game now", clicked=self.save_game)
        self.note = W.QLabel(objectName="muted")
        self.discard_b = W.QPushButton("Discard changes", clicked=self.reset)
        self.save_b = W.QPushButton("Apply", objectName="primary", clicked=self.save)
        row.addWidget(self.forget_b)
        row.addWidget(self.save_game_b)
        row.addWidget(self.note, 1)
        row.addWidget(self.discard_b)
        row.addWidget(self.save_b)
        outer.addWidget(self.foot)
        self.spacer = W.QWidget()
        outer.addWidget(self.spacer, 1)
        self.set_state({"status": "offline"}, False)

    @staticmethod
    def _form(box):
        form = W.QFormLayout(box)
        form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(24)
        form.setVerticalSpacing(10)
        return form

    @staticmethod
    def _label(text):
        label = W.QLabel(text)
        label.setMinimumWidth(210)
        return label

    # ---- showing ----
    def set_state(self, state, busy):
        self.status, self.busy = state["status"], busy
        ok = self.status == "ok"
        text = {"offline": f"Start {self.server.name} to see and change these settings. They can only be changed while "
                           "it's running.",
                "bad_token": "The server no longer accepts the saved API token. Create a new one to reconnect.",
                "error": state.get("error", "")}.get(self.status, "")
        self.message.setText(text)
        self.message.setVisible(bool(text))
        self.connect_box.setVisible(self.status in ("no_token", "bad_token"))
        self.connect_b.setEnabled(not busy)
        self.scroll.setVisible(ok)
        self.foot.setVisible(ok)
        self.spacer.setVisible(not ok)
        if ok:
            self._show_live(state["game"])
            latest = (state["options"], state["pending"])
            if latest != self.shown and not self.option_changes():
                self._build(*latest)
        self.changed()

    def _show_live(self, game):
        def g(key, default="unknown"):
            value = get_path(game, [key])
            return default if value is None else value
        lines = [f"Players: {g('NumConnectedPlayers')} of {g('PlayerLimit')}"]
        if g("IsGameRunning", True):
            hours = g("TotalGameDuration", 0) / 3600
            lines += [f"Session: {g('ActiveSessionName')}, {hours:.0f} hours played, tier {g('TechTier')}",
                      f"Speed: {g('AverageTickRate', 0):.0f} updates per second" +
                      (", paused" if g("IsGamePaused", False) else "")]
        else:
            lines.append("No game is loaded.")
        self.live.setText("\n".join(lines))

    def _build(self, options, pending):
        self.shown = (options, pending)
        while self.options_form.rowCount():
            self.options_form.removeRow(0)
        self.widgets, self.initial = {}, {}
        order = list(OPTIONS)
        for key in sorted(options, key=lambda k: (order.index(k) if k in order else 99, k)):
            waiting = get_path(pending, [key])
            value = options[key] if waiting is None else waiting
            # Options this app doesn't know, e.g. from a game update, are still shown.
            guess = "bool" if str(value).lower() in ("true", "false") else "text"
            label, kind, help_text = OPTIONS.get(key, (key, guess, ""))
            if kind == "number" and not re.fullmatch(r"-?\d+(\.\d+)?", str(value)):
                kind = "text"
            if kind == "bool":
                w = W.QCheckBox()
                w.setChecked(is_true(value))
                w.toggled.connect(self.changed)
            elif kind == "number":
                w = W.QDoubleSpinBox()
                w.setDecimals(0 if float(value) == int(float(value)) else 2)
                w.setRange(min(0, float(value)), max(1e6, float(value)))
                w.setValue(float(value))
                w.setMaximumWidth(140)
                w.setFocusPolicy(QtCore.Qt.StrongFocus)
                w.installEventFilter(self.no_scroll)
                w.valueChanged.connect(self.changed)
            else:
                w = W.QLineEdit(str(value))
                w.textChanged.connect(self.changed)
            if waiting is not None:
                help_text = (help_text + " Takes effect after the server restarts.").strip()
            if help_text:
                col = W.QVBoxLayout()
                col.setSpacing(3)
                col.addWidget(w)
                col.addWidget(W.QLabel(help_text, objectName="muted", wordWrap=True))
                self.options_form.addRow(self._label(label), col)
            else:
                self.options_form.addRow(self._label(label), w)
            self.widgets[key] = (w, value)
        self.initial = {k: self._value(k) for k in self.widgets}

    def _value(self, key):
        w = self.widgets[key][0]
        return w.isChecked() if isinstance(w, W.QCheckBox) else w.text() if isinstance(w, W.QLineEdit) else w.value()

    # ---- editing ----
    def option_changes(self):
        out = {}
        for key, before in self.initial.items():
            now = self._value(key)
            if now != before:
                out[key] = now if isinstance(now, str) else like(self.widgets[key][1], now)
        return out

    def new_password(self):
        return "" if self.no_password.isChecked() else self.password.edit.text() or None

    def changes(self):
        return len(self.option_changes()) + bool(self.name.text().strip()) + (self.new_password() is not None)

    def changed(self, *_):
        count = self.changes()
        self.note.setText(f"{count} unsaved change{'s' if count > 1 else ''}." if count else "")
        self.save_b.setEnabled(bool(count) and not self.busy)
        self.discard_b.setEnabled(bool(count) and not self.busy)
        self.save_game_b.setEnabled(not self.busy)
        self.forget_b.setEnabled(not self.busy)

    def reset(self):
        self.name.clear()
        self.password.edit.clear()
        self.no_password.setChecked(False)
        if self.shown:
            self._build(*self.shown)
        self.changed()

    # ---- actions ----
    def connect_token(self):
        text = self.token.edit.text()
        self.win.run_job("Connecting to the server", lambda _: self.api.connect(text), done=self.token.edit.clear)

    def forget(self):
        if self.win.ask("Disconnect from the server's API?", "The saved token is deleted from this PC. It stays valid "
                        "until you run server.InvalidateAPITokens in the server's console.", "Disconnect"):
            self.win.run_job("Disconnecting", lambda _: self.api.forget())

    def save(self):
        options, name, password = self.option_changes(), self.name.text().strip(), self.new_password()
        if password == "" and not self.win.ask("Remove the password?", "Anyone who can reach the server will be able "
                                               "to join it.", "Remove password"):
            return
        self.win.run_job("Applying settings", lambda _: self.api.apply(options, name, password), done=self.reset)

    def save_game(self):
        name = "ServerManager_" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.win.run_job("Saving the game", lambda _: self.api.save_game(name))
