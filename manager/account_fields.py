"""Choosing which Windows account a service runs as."""
from PyQt5 import QtCore, QtWidgets as W

from . import accounts, services


class AccountFields(QtCore.QObject):
    """Rows for a form: Local System or a Windows account, with its name and password."""

    def __init__(self, form, server=None, account=None):
        super().__init__(form.parentWidget())
        self.server = server
        self.kind = W.QComboBox()
        self.kind.addItem("Local System", False)
        self.kind.addItem("A Windows account", True)
        self.name = W.QLineEdit(accounts.me() if accounts.is_system(account) else account)
        self.secret = W.QLineEdit(echoMode=W.QLineEdit.Password)
        self.name.setMaximumWidth(320)
        self.secret.setMaximumWidth(320)
        self.labels = [W.QLabel("Account"), W.QLabel("Password")]
        self.note = W.QLabel(objectName="muted", wordWrap=True, textFormat=QtCore.Qt.PlainText)
        form.addRow("Runs as", self.kind)
        form.addRow(self.labels[0], self.name)
        form.addRow(self.labels[1], self.secret)
        form.addRow("", self.note)
        self.kind.currentIndexChanged.connect(lambda _: self.show_rows())
        self.kind.setCurrentIndex(0 if accounts.is_system(account) else 1)
        self.show_rows()

    def show_rows(self):
        mine = self.kind.currentData()
        for w in (*self.labels, self.name, self.secret):
            w.setVisible(mine)
        text = ("The password you'd sign in to Windows with, not a PIN. With a Microsoft account, it's that account's password. Windows "
                "keeps it, this app doesn't. When it changes, enter it again here." if mine else
                "Windows' own account. It needs no password, and may change anything on this PC.")
        places = accounts.world_places(self.server) if self.server else []
        if places:
            user, system = places[0]
            text += ("\n\nThis game keeps its worlds in the account's own folder. " +
                     (f"For {accounts.me()} that's {user}." if mine else f"For Local System that's {system}."))
        self.note.setText(text)

    def account(self):
        return self.name.text().strip() if self.kind.currentData() else accounts.SYSTEM

    def password(self):
        return self.secret.text() if self.kind.currentData() else ""

    def problem(self):
        if self.kind.currentData():
            if not self.name.text().strip():
                return "Enter the account's name, such as " + accounts.me() + "."
            if not self.secret.text():
                return "Enter the account's password. Windows needs it to run the service, and an account without one can't be used."
        return ""

    def clear(self):
        self.secret.clear()


class AccountDialog(W.QDialog):
    def __init__(self, parent, service, server):
        super().__init__(parent)
        self.setWindowTitle(f"Account of {service['display']}")
        self.setMinimumWidth(560)
        form = W.QFormLayout(self)
        if server and accounts.world_places(server):
            user, system = accounts.world_places(server)[0]
            form.addRow(W.QLabel("With another account, the server won't find the worlds it has now, because this game keeps them in "
                                 f"the account's own folder. They aren't deleted. To keep playing them, copy them over:\n\n{accounts.me()}: "
                                 f"{user}\nLocal System: {system}\n\nAlso check the folder on the server's Backups tab, so the "
                                 "worlds it uses from now on are the ones backed up.", objectName="warning", wordWrap=True, textFormat=QtCore.Qt.PlainText))
        self.fields = AccountFields(form, account=service["account"])
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Ok | W.QDialogButtonBox.Cancel)
        buttons.button(W.QDialogButtonBox.Ok).setText("Change account")
        buttons.accepted.connect(self.check)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def check(self):
        if self.fields.problem():
            return W.QMessageBox.warning(self, "Check the account", self.fields.problem())
        self.accept()


def change_account(win, service, server=None):
    dialog = AccountDialog(win, service, server)
    if dialog.exec_():
        op, password = {"op": "set_account", "name": service["name"], "account": dialog.fields.account()}, dialog.fields.password()
        win.run_job(f"Changing the account of {service['display']}", lambda _: services.change_as(op, password))
    dialog.deleteLater()
