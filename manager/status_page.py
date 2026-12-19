"""The Uptime Kuma page: turns the status page on, and lists the address to monitor for each server."""
import socket
import threading

from PyQt5 import QtCore, QtWidgets as W

from . import status


def my_address():
    """This PC's address in the local network. Nothing is sent to find out."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return socket.gethostname()


class StatusPage(W.QWidget):
    answered = QtCore.pyqtSignal(object)

    def __init__(self, win):
        super().__init__(objectName="page")
        self.win, self.rows, self.busy, self.found = win, None, False, None
        self.answered.connect(self.show_answer)
        col = W.QVBoxLayout(self)
        col.setContentsMargins(26, 22, 26, 18)
        col.addWidget(W.QLabel("Uptime Kuma", objectName="title"))
        col.addWidget(W.QLabel("A small status page that Uptime Kuma can watch. It has an address for each server and keeps "
                               "running while this app is closed, also when nobody is signed in to Windows.",
                               objectName="muted", wordWrap=True))
        box = W.QGroupBox("Status page")
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(18)
        self.on = W.QCheckBox("Turn on the status page")
        self.port = W.QSpinBox(minimum=1024, maximum=65535)
        self.port.setMaximumWidth(120)
        self.who = W.QComboBox()
        self.who.addItem("Only this PC", False)
        self.who.addItem("My network", True)
        self.who.setMaximumWidth(220)
        self.source = W.QLineEdit(placeholderText="Optional, such as 192.168.1.20")
        self.source.setMaximumWidth(260)
        self.save_b = W.QPushButton("Save", objectName="primary", clicked=self.save)
        form.addRow("", self.on)
        form.addRow("Port", self.port)
        form.addRow("Who can open it", self.who)
        form.addRow("Uptime Kuma's address", self.source)
        self.source_label = form.labelForField(self.source)
        self.help = W.QLabel("Opens the port in Windows Firewall, for Uptime Kuma's address only, or for your local network if "
                             "you leave it empty. Enter the address if Uptime Kuma is in another subnet or VLAN. Anyone "
                             "allowed sees server names, whether they're up and how many are playing. Don't forward this "
                             "port on your router.", objectName="muted", wordWrap=True)
        form.addRow("", self.help)
        row = W.QHBoxLayout()
        row.addWidget(self.save_b)
        self.state = W.QLabel("", objectName="muted")
        row.addWidget(self.state, 1)
        form.addRow("", row)
        col.addWidget(box)
        self.table = W.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Server", "Says", "Address to monitor", ""])
        self.table.setSelectionMode(W.QTableWidget.NoSelection)
        self.table.setFocusPolicy(QtCore.Qt.NoFocus)
        self.table.setEditTriggers(W.QTableWidget.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setShowGrid(False)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        for i, how in enumerate((W.QHeaderView.ResizeToContents, W.QHeaderView.ResizeToContents, W.QHeaderView.Stretch,
                                 W.QHeaderView.Fixed)):
            head.setSectionResizeMode(i, how)
        self.table.setColumnWidth(3, 96)
        col.addWidget(self.table, 1)
        col.addWidget(W.QLabel("In Uptime Kuma, add a monitor of type HTTP(s) with one of these addresses. It answers 200 while "
                               "the server is running or starting, and 503 when it isn't, also if you stopped it yourself. Allow "
                               "a few retries, so updates and restarts don't set off an alert.",
                               objectName="muted", wordWrap=True))
        self.fill()
        for signal in (self.on.toggled, self.port.valueChanged, self.who.currentIndexChanged, self.source.textChanged):
            signal.connect(lambda _: self.buttons())
        self.timer = QtCore.QTimer(self, interval=5000)
        self.timer.timeout.connect(self.check)

    def fill(self):
        plan = status.plan()
        self.on.setChecked(bool(plan["on"]))
        self.port.setValue(plan["port"])
        self.who.setCurrentIndex(int(bool(plan["network"])))
        self.source.setText(plan["from"])

    def plan(self):
        return {"on": self.on.isChecked(), "port": self.port.value(), "network": self.who.currentData(),
                "from": self.source.text().strip()}

    def save(self):
        self.found = None
        self.win.run_job("Saving the status page", lambda _: status.save(self.plan()), done=self.fill)

    def showEvent(self, event):
        super().showEvent(event)
        self.check()
        self.timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.timer.stop()

    def check(self):
        plan = status.plan()
        if self.busy or not plan["on"]:
            return self.refresh()
        self.busy = True

        def work():
            found = status.ask(plan["port"])
            try:
                self.answered.emit(found)
            except RuntimeError:
                pass  # the app was closed meanwhile
        threading.Thread(target=work, daemon=True).start()

    def show_answer(self, found):
        self.busy, self.found = False, found
        self.refresh()

    def refresh(self):
        plan = status.plan()
        says = {s["id"]: s["state"] for s in (self.found or {}).get("servers", [])} if plan["on"] else {}
        host = my_address() if plan["network"] else "127.0.0.1"
        rows = [(s.name, says.get(s.id, ""), f"http://{host}:{plan['port']}/status/{s.id}") for s in self.win.servers]
        if rows != self.rows:
            self.rows = rows
            self.table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                for c, text in enumerate(row):
                    self.table.setItem(r, c, W.QTableWidgetItem(text.capitalize() if c == 1 else text))
                self.table.setCellWidget(r, 3, W.QPushButton("Copy", clicked=lambda _, t=row[2]: self.copy(t)))
        self.state.setText("The status page is off." if not plan["on"] else
                           "The status page is running." if self.found and "servers" in self.found else
                           "Starting. This can take a minute. If it doesn't start, another program may be using the port.")
        self.buttons()

    def copy(self, text):
        W.QApplication.clipboard().setText(text)
        self.win.statusBar().showMessage("Address copied", 3000)

    def buttons(self):
        saved, now = status.plan(), self.plan()
        for w in (self.source, self.source_label, self.help):
            w.setVisible(bool(now["network"]))
        self.save_b.setEnabled(not self.win.job and any(saved[k] != now[k] for k in now))
