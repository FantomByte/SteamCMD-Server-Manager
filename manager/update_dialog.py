"""The update button in the sidebar, and its window."""
import threading

from PyQt5 import QtCore, QtGui, QtWidgets as W

from . import __version__, settings, updates

EVERY = 6 * 60 * 60 * 1000  # milliseconds between automatic checks


class UpdateButton(W.QPushButton):
    checked_for_updates = QtCore.pyqtSignal(object, str)  # release or None, error

    def __init__(self, win):
        super().__init__(f"Version {__version__}")
        self.win, self.release, self.dialog, self.checking = win, None, None, False
        self.setToolTip("Check for a new version of this app")
        self.clicked.connect(self.open)
        self.checked_for_updates.connect(self.show_result)

    def begin(self):
        """Automatic checks, unless they're turned off."""
        if updates.can_update():
            threading.Thread(target=updates.clean_up, daemon=True).start()
        timer = QtCore.QTimer(self, interval=EVERY)
        timer.timeout.connect(self.check_quietly)
        timer.start()
        self.check_quietly()

    def check_quietly(self):
        if settings.get("check_updates") is not False:
            self.check()

    def check(self):
        if self.checking:
            return
        self.checking = True

        def work():
            try:
                result = updates.check(), ""
            except Exception as e:
                result = None, str(e) or type(e).__name__
            try:
                self.checked_for_updates.emit(*result)
            except RuntimeError:
                pass  # the app was closed meanwhile
        threading.Thread(target=work, daemon=True).start()

    def show_result(self, release, error):
        self.checking = False
        if not error:
            self.release = release
        self.setText(f"Update to {self.release.version}" if self.release else f"Version {__version__}")
        self.setObjectName("primary" if self.release else "")
        self.style().unpolish(self)
        self.style().polish(self)
        if self.dialog:
            self.dialog.fill(error)

    def open(self):
        self.dialog = UpdateDialog(self)
        if not self.release:
            self.check()
        self.dialog.fill("")
        self.dialog.exec_()
        self.dialog = None


class UpdateDialog(W.QDialog):
    def __init__(self, button):
        super().__init__(button.win)
        self.button, self.win, self.busy = button, button.win, False
        self.setWindowTitle("App updates")
        self.setMinimumWidth(560)
        col = W.QVBoxLayout(self)
        self.text = W.QLabel(wordWrap=True)
        col.addWidget(self.text)
        self.notes = W.QTextBrowser(openExternalLinks=True)
        self.notes.setMinimumHeight(260)
        col.addWidget(self.notes)
        self.auto = W.QCheckBox("Check for updates automatically")
        self.auto.setChecked(settings.get("check_updates") is not False)
        self.auto.toggled.connect(self.set_auto)
        col.addWidget(self.auto)
        row = W.QHBoxLayout()
        row.addWidget(W.QPushButton("Open release page", autoDefault=False,
                                    clicked=lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(updates.PAGE))))
        row.addStretch(1)
        self.close_b = W.QPushButton("Close", clicked=self.reject, autoDefault=False)
        self.go = W.QPushButton("Update and restart", objectName="primary", clicked=self.install)
        row.addWidget(self.close_b)
        row.addWidget(self.go)
        col.addLayout(row)

    def fill(self, error):
        if self.busy:
            return
        r = self.button.release
        if r:
            self.text.setText(f"<b>Version {r.version} is available.</b> You have {__version__}. " + (
                "The app restarts when it's done. Your servers keep running." if updates.can_update() else
                "You're running from source, so get the new code with Git, or download the .exe."))
            self.notes.setMarkdown(r.notes)
        else:
            self.text.setText("Checking for updates…" if self.button.checking else error or
                              f"You have the latest version, {__version__}.")
        self.notes.setVisible(bool(r))
        self.go.setVisible(bool(r) and updates.can_update())
        self.adjustSize()

    def set_auto(self, on):
        try:
            settings.put("check_updates", on)
        except (OSError, settings.SettingsError) as e:
            W.QMessageBox.warning(self, "Not saved", str(e))

    def install(self):
        if self.win.job or self.win.download:
            return W.QMessageBox.information(self, "Still working", "Wait for the current step to finish, then update.")
        if self.win.unsaved():
            return W.QMessageBox.information(self, "Unsaved settings", "Save or discard your changes to the servers' "
                                             "settings first, because the app restarts.")
        new = []
        self.lock(True)
        self.win.run_job("Updating the app", lambda report: new.append(updates.download(self.button.release, report)),
                         self.text.setText, done=lambda: self.finish(new[0]), failed=lambda: self.lock(False))

    def lock(self, busy):
        self.busy = busy
        self.go.setEnabled(not busy)
        self.close_b.setEnabled(not busy)
        if not busy:
            self.fill("")

    def finish(self, new):
        try:
            updates.swap(new)
        except updates.UpdateError as e:
            self.lock(False)
            return W.QMessageBox.warning(self, "Not updated", str(e))
        try:
            updates.restart()
        except OSError:
            W.QMessageBox.information(self, "Updated", "The new version is in place. Open the app again to use it.")
        self.busy = False
        self.accept()
        self.win.quit_app()

    def reject(self):
        if not self.busy:
            super().reject()
