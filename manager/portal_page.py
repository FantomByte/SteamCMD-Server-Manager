"""The Web portal page: turns the portal on, sets its password, and says where to open it."""
import threading

from PyQt5 import QtCore, QtGui, QtWidgets as W

from . import portal
from .status_page import my_address


class PortalPage(W.QWidget):
    answered = QtCore.pyqtSignal(object)

    def __init__(self, win):
        super().__init__(objectName="page")
        self.win, self.busy, self.found = win, False, None
        self.answered.connect(self.show_answer)
        col = W.QVBoxLayout(self)
        col.setContentsMargins(26, 22, 26, 18)
        col.addWidget(W.QLabel("Web portal", objectName="title"))
        col.addWidget(W.QLabel("See and control your servers from a browser on another PC or your phone. It keeps running "
                               "while this app is closed, also when nobody is signed in to Windows.",
                               objectName="muted", wordWrap=True))
        box = W.QGroupBox("Portal")
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(18)
        self.on = W.QCheckBox("Turn on the web portal")
        self.port = W.QSpinBox(minimum=1024, maximum=65535)
        self.port.setMaximumWidth(120)
        self.who = W.QComboBox()
        self.who.addItem("Only this PC", False)
        self.who.addItem("My network", True)
        self.who.setMaximumWidth(220)
        self.source = W.QLineEdit(placeholderText="Optional, such as 192.168.1.0/24, 10.8.0.0/24")
        self.source.setMaximumWidth(360)
        self.password = W.QLineEdit(echoMode=W.QLineEdit.Password)
        self.again = W.QLineEdit(echoMode=W.QLineEdit.Password)
        for w in (self.password, self.again):
            w.setMaximumWidth(260)
        form.addRow("", self.on)
        form.addRow("Password", self.password)
        form.addRow("Password again", self.again)
        self.password_note = W.QLabel(objectName="muted", wordWrap=True)
        form.addRow("", self.password_note)
        self.friends = W.QCheckBox("Friends can sign in with a password of their own, and only start servers")
        self.friends_password = W.QLineEdit(echoMode=W.QLineEdit.Password)
        self.friends_password.setMaximumWidth(260)
        form.addRow("", self.friends)
        form.addRow("Friends' password", self.friends_password)
        self.friends_label = form.labelForField(self.friends_password)
        self.friends_note = W.QLabel("They only see the servers you allow with Friends can start it, on a server's Automation "
                                     "tab. They can't stop them, read logs or see who's on.", objectName="muted", wordWrap=True)
        form.addRow("", self.friends_note)
        form.addRow("Port", self.port)
        form.addRow("Who can open it", self.who)
        form.addRow("Only from", self.source)
        self.source_label = form.labelForField(self.source)
        self.help = W.QLabel("Opens the port in Windows Firewall for your local network, or only for the addresses you enter, "
                             "for example your VPN's.", objectName="muted", wordWrap=True)
        form.addRow("", self.help)
        row = W.QHBoxLayout()
        self.save_b = W.QPushButton("Save", objectName="primary", clicked=self.save)
        row.setSpacing(12)
        row.addWidget(self.save_b)
        self.state = W.QLabel("", objectName="muted", wordWrap=True)
        row.addWidget(self.state, 1)
        form.addRow("", row)
        col.addWidget(box)
        box = W.QGroupBox("Open it at")
        inner = W.QHBoxLayout(box)
        self.address = W.QLabel(textInteractionFlags=QtCore.Qt.TextSelectableByMouse)
        inner.addWidget(self.address, 1)
        inner.addWidget(W.QPushButton("Copy", clicked=self.copy))
        self.open_b = W.QPushButton("Open", clicked=lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(self.url())))
        inner.addWidget(self.open_b)
        col.addWidget(box)
        col.addWidget(W.QLabel(
            "<b>What it can do.</b> Every server shows its state, players, load and log, can be backed up, and can be sent "
            "commands if it takes them through RCON, telnet or its API. Servers that run as a Windows service (see their "
            "Service tab) can also be started, stopped, restarted and updated. The others can't, because the portal runs "
            "in the background and can't reach their windows.<br><br>"
            "<b>Keep it safe.</b> The portal runs with administrator rights so it can control services, and it uses plain "
            "HTTP, so the password crosses the network unencrypted. Use it in your own network or over a VPN, or put a "
            "reverse proxy with HTTPS in front of it. Don't forward its port on your router. After 5 wrong passwords an "
            "address has to wait 10 minutes.", objectName="muted", wordWrap=True, textFormat=QtCore.Qt.RichText))
        col.addStretch(1)
        self.fill()
        for signal in (self.on.toggled, self.port.valueChanged, self.who.currentIndexChanged, self.source.textChanged,
                       self.password.textChanged, self.again.textChanged, self.friends.toggled,
                       self.friends_password.textChanged):
            signal.connect(lambda _: self.buttons())
        self.timer = QtCore.QTimer(self, interval=5000)
        self.timer.timeout.connect(self.check)

    def fill(self):
        plan = portal.plan()
        self.on.setChecked(bool(plan["on"]))
        self.port.setValue(plan["port"])
        self.who.setCurrentIndex(int(bool(plan["network"])))
        self.source.setText(plan["from"])
        self.password.clear()
        self.again.clear()
        self.friends.setChecked(bool(plan["friends"]))
        self.friends_password.clear()
        self.friends_password.setPlaceholderText("Leave empty to keep it" if plan["friends"] else "")
        self.refresh()

    def plan(self):
        return {"on": self.on.isChecked(), "port": self.port.value(), "network": self.who.currentData(),
                "from": self.source.text().strip()}

    def url(self):
        plan = portal.plan()
        return f"http://{my_address() if plan['network'] else '127.0.0.1'}:{plan['port']}/"

    def problem(self):
        typed, again = self.password.text(), self.again.text()
        if typed != again:
            return "The two passwords aren't the same."
        if typed and len(typed) < portal.MIN_PASSWORD:
            return f"Use at least {portal.MIN_PASSWORD} characters."
        if self.on.isChecked() and not typed and not portal.plan()["password"]:
            return "Choose a password."
        return ""

    def friends_problem(self):
        typed = self.friends_password.text()
        if not self.friends.isChecked():
            return ""
        if typed and len(typed) < portal.MIN_PASSWORD:
            return f"Use at least {portal.MIN_PASSWORD} characters for friends too."
        if typed and typed == self.password.text():
            return "Friends need another password than yours."
        return "" if typed or portal.plan()["friends"] else "Choose a password for friends."

    def friends_change(self):
        """None to keep what there is, "" for no friends, or their new password."""
        if not self.friends.isChecked():
            return "" if portal.plan()["friends"] else None
        return self.friends_password.text() or None

    def save(self):
        if self.problem() or self.friends_problem():
            return
        new, password, friends = self.plan(), self.password.text(), self.friends_change()
        self.found = None
        self.win.run_job("Saving the web portal", lambda _: portal.save(new, password, friends), done=self.fill)

    def showEvent(self, event):
        super().showEvent(event)
        self.check()
        self.timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.timer.stop()

    def check(self):
        plan = portal.plan()
        if self.busy or not plan["on"]:
            return self.refresh()
        self.busy = True

        def work():
            found = portal.ask(plan["port"])
            try:
                self.answered.emit(found)
            except RuntimeError:
                pass
        threading.Thread(target=work, daemon=True).start()

    def show_answer(self, found):
        self.busy, self.found = False, found
        self.refresh()

    def refresh(self):
        plan = portal.plan()
        self.address.setText(self.url() if plan["on"] else "Turn the portal on first.")
        self.open_b.setEnabled(bool(plan["on"]))
        self.state.setText("The portal is off." if not plan["on"] else
                           "The portal is running." if self.found and self.found.get("ok") else
                           "Starting. This can take a minute. If it doesn't start, another program may be using the port.")
        self.buttons()

    def copy(self):
        if portal.plan()["on"]:
            W.QApplication.clipboard().setText(self.url())
            self.win.statusBar().showMessage("Address copied", 3000)

    def buttons(self):
        saved, now = portal.plan(), self.plan()
        for w in (self.source, self.source_label, self.help):
            w.setVisible(bool(now["network"]))
        problem = self.problem()
        has = bool(saved["password"])
        self.password_note.setText(problem or ("Leave these empty to keep the current password." if has else
                                               f"At least {portal.MIN_PASSWORD} characters. You need it to sign in."))
        self.password_note.setObjectName("warning" if problem and (self.password.text() or self.again.text()) else "muted")
        self.password_note.setStyle(self.password_note.style())
        for w in (self.friends_password, self.friends_label, self.friends_note):
            w.setVisible(self.friends.isChecked())
        friends_problem = self.friends_problem()
        changed = any(saved[k] != now[k] for k in now) or bool(self.password.text()) or self.friends_change() is not None
        self.save_b.setEnabled(not self.win.job and changed and not problem and not friends_problem)
        self.save_b.setToolTip(problem or friends_problem)
