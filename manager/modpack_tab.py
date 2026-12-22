"""The Modpack tab of a modded Minecraft server: new versions of its pack, and extra mods that stay through updates."""
import os

from PyQt5 import QtCore, QtGui, QtWidgets as W

from . import curseforge, modpack, settings
from .servers import ServerError

KEY_PAGE = "https://console.curseforge.com/"


class ModpackTab(W.QWidget):
    def __init__(self, win, server, page):
        super().__init__()
        self.win, self.server, self.page, self.newest, self.error, self.seen = win, server, page, None, "", False
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)
        outer.addWidget(scroll)
        inside = W.QWidget(objectName="page")
        scroll.setWidget(inside)
        col = W.QVBoxLayout(inside)
        col.setContentsMargins(0, 12, 6, 0)

        box = W.QGroupBox("Version")
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(24)
        self.have, self.latest = W.QLabel(), W.QLabel(wordWrap=True)
        self.address = W.QLineEdit(placeholderText="https://www.curseforge.com/minecraft/modpacks/…")
        self.address.setText(self.page_of(modpack.options(server)["slug"]))
        self.address.editingFinished.connect(self.save_address)
        form.addRow("Installed", self.have)
        form.addRow("Latest", self.latest)
        form.addRow("CurseForge page", self.address)
        row = W.QHBoxLayout()
        row.setSpacing(6)
        self.check_b = W.QPushButton("Check for a new version", clicked=self.check)
        self.update_b = W.QPushButton("Download and update…", objectName="primary", clicked=self.download)
        self.zip_b = W.QPushButton("Update from a zip…", clicked=self.choose_zip)
        for b in (self.check_b, self.update_b, self.zip_b):
            row.addWidget(b)
        row.addStretch(1)
        form.addRow(row)
        row = W.QHBoxLayout()
        row.setSpacing(6)
        self.open_b = W.QPushButton("Open its page", clicked=self.open_page)
        self.key_b = W.QPushButton("CurseForge API key…", clicked=self.enter_key)
        row.addWidget(self.open_b)
        row.addWidget(self.key_b)
        row.addStretch(1)
        form.addRow(row)
        self.how = W.QLabel(objectName="muted", wordWrap=True)
        form.addRow(self.how)
        col.addWidget(box)

        box = W.QGroupBox("Extra mods")
        inner = W.QVBoxLayout(box)
        inner.addWidget(W.QLabel("Mods of your own that aren't part of the pack. Each update puts them back before the server "
                                 "starts, after checking that they can load with the new version.", objectName="muted", wordWrap=True))
        self.extra = W.QListWidget()
        self.extra.setMaximumHeight(96)
        self.extra.itemSelectionChanged.connect(self.buttons)
        inner.addWidget(self.extra)
        row = W.QHBoxLayout()
        row.setSpacing(6)
        self.add_b = W.QPushButton("Add a mod…", clicked=self.add_mod)
        self.remove_b = W.QPushButton("Take off the list", clicked=self.remove_mod)
        row.addWidget(self.add_b)
        row.addWidget(self.remove_b)
        row.addStretch(1)
        inner.addLayout(row)
        col.addWidget(box)

        row = W.QHBoxLayout()
        self.back_b = W.QPushButton("Go back to the previous version…", clicked=self.go_back)
        self.back_note = W.QLabel(objectName="muted", wordWrap=True)
        row.addWidget(self.back_b)
        row.addWidget(self.back_note, 1)
        col.addLayout(row)
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono", placeholderText="Progress appears here.")
        self.out.setMinimumHeight(110)
        col.addWidget(self.out, 1)
        self.refresh()

    @staticmethod
    def page_of(slug):
        return f"https://www.curseforge.com/minecraft/modpacks/{slug}" if slug else ""

    # ---- showing ----
    def showEvent(self, event):
        super().showEvent(event)
        if not self.seen and curseforge.key() and curseforge.slug(self.address.text()) and not self.win.job:
            self.check()

    def is_new(self):
        return bool(self.newest and self.newest.version != modpack.installed(self.server.dir)[1])

    def refresh(self):
        name, version = modpack.installed(self.server.dir)
        self.have.setText(" ".join(x for x in (name, version) if x) or "The pack doesn't say")
        keyed = bool(curseforge.key())
        self.latest.setText(self.error or (f"{self.newest.version}" + ("" if self.is_new() else "  ·  up to date") if self.newest
                                           else "Not checked yet" if keyed else "Needs a CurseForge API key"))
        self.how.setText("The new version is made ready while the server runs. Then the server stops, its world is backed up, the "
                         "pack's folders are replaced and it starts again." + ("" if keyed else
                         " To check and download from here, get a free API key from CurseForge and enter it. Without one, "
                         "download the pack's server files from its page and choose Update from a zip."))
        extra = modpack.options(self.server)["extra"]
        if [self.extra.item(i).data(QtCore.Qt.UserRole) for i in range(self.extra.count())] != extra:
            self.extra.clear()
            for path in extra:
                item = W.QListWidgetItem(os.path.basename(path))
                item.setToolTip(path)
                item.setData(QtCore.Qt.UserRole, path)
                self.extra.addItem(item)
        old = modpack.previous(self.server)
        self.back_note.setText(f"{old[0][1] or 'The one before'}, which it had before the last update." if old else
                               "Each update keeps the version it replaces, so this works after the next one.")
        self.back_b.setEnabled(bool(old) and self.free())
        self.buttons()

    def free(self):
        return not self.win.job and not self.win.download

    def buttons(self):
        free, keyed, known = self.free(), bool(curseforge.key()), bool(curseforge.slug(self.address.text()))
        self.check_b.setEnabled(free and keyed and known)
        self.update_b.setEnabled(free and keyed and known and self.is_new())
        self.zip_b.setEnabled(free)
        self.open_b.setEnabled(known)
        self.add_b.setEnabled(free)
        self.remove_b.setEnabled(free and bool(self.extra.selectedItems()))

    # ---- settings ----
    def keep(self, **changes):
        try:
            modpack.save_options(self.server, **changes)
        except (OSError, settings.SettingsError, ServerError) as e:
            W.QMessageBox.warning(self, "Not saved", str(e))
        self.refresh()

    def save_address(self):
        slug = curseforge.slug(self.address.text())
        if slug and slug != modpack.options(self.server)["slug"]:
            self.newest, self.error = None, ""
            self.keep(slug=slug)
            self.win.load_art()
        self.buttons()

    def enter_key(self):
        text, ok = W.QInputDialog.getText(
            self, "CurseForge API key", f"Sign in at {KEY_PAGE} and copy your API key from there. It's kept on this PC and only "
            "sent to CurseForge.\n\nKey (leave it empty to remove the one you have):", W.QLineEdit.Password)
        if not ok:
            return
        try:
            curseforge.save_key(text)
        except OSError as e:
            return W.QMessageBox.warning(self, "Not saved", str(e))
        self.newest, self.error = None, ""
        self.refresh()
        self.win.load_art()
        if text.strip() and self.check_b.isEnabled():
            self.check()

    def open_page(self):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(curseforge.page(curseforge.slug(self.address.text()))))

    def add_mod(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "Choose a mod", os.path.dirname(self.server.dir), "Mods (*.jar)")
        extra = modpack.options(self.server)["extra"]
        if not path or os.path.normpath(path) in extra:
            return
        try:
            modpack.mod_info(path)
        except ServerError as e:
            return W.QMessageBox.warning(self, "Not a mod", str(e))
        self.keep(extra=extra + [os.path.normpath(path)])

    def remove_mod(self):
        path = self.extra.currentItem().data(QtCore.Qt.UserRole)
        self.keep(extra=[p for p in modpack.options(self.server)["extra"] if p != path])

    # ---- doing ----
    def check(self):
        self.seen, slug, found = True, curseforge.slug(self.address.text()), {}

        def work(_):
            try:
                found["pack"] = curseforge.latest(slug)
            except curseforge.Error as e:
                found["error"] = str(e)

        def done():
            self.newest, self.error = found.get("pack"), found.get("error", "")
            self.refresh()
        self.win.run_job("Checking CurseForge", work, done=done)

    def confirm(self, version):
        extra = [os.path.basename(p) for p in modpack.options(self.server)["extra"]]
        text = ("The pack's folders (config, mods and so on) are replaced. The old ones are kept in Previous versions in the "
                "server's folder, with any changes you made to the pack's settings. Your world, server settings, player lists and "
                "memory settings stay.\n\n" + (f"Your extra mods are put back: {', '.join(extra)}." if extra else
                                               "You have no extra mods on the list, so any you added to the mods folder by hand "
                                               "won't be in the new version.") +
                "\n\nPlayers need the same version of the pack. A world can't always go back to an older one.")
        if self.page.snap and self.page.snap["running"]:
            text += f"\n\n{self.page.who_is_on()} The server starts again when it's done."
        return self.win.ask(f"Update {self.server.name} to {version or 'this version'}?", text, "Update")

    def run(self, title, work):
        self.out.clear()
        self.win.run_job(title, work, self.show_line, done=self.refresh, can_cancel=True)

    def show_line(self, line):
        """A line that starts with \\r replaces the one before."""
        if line.startswith("\r") and getattr(self, "moving", False):
            cursor = self.out.textCursor()
            cursor.movePosition(QtGui.QTextCursor.End)
            cursor.select(QtGui.QTextCursor.BlockUnderCursor)
            cursor.insertText(("\n" if self.out.blockCount() > 1 else "") + line.strip())
        else:
            self.out.appendPlainText(line.strip())
        self.moving = line.startswith("\r")

    def download(self):
        pack, s = self.newest, self.server
        if not pack.url:
            return W.QMessageBox.information(self, "Download it in your browser", "This pack's makers only allow downloads in a "
                                             "browser. Download the server files from its page, then choose Update from a zip.")
        if not self.confirm(f"{pack.version} ({pack.size / 2 ** 20:.0f} MB)"):
            return

        def work(report):
            folder = os.path.join(s.dir, ".download")
            path = curseforge.download(pack, folder, report)
            try:
                modpack.update(s, path, report)
            finally:
                os.remove(path)
                os.rmdir(folder)
        self.run(f"Updating {s.name}", work)

    def choose_zip(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "Choose the pack's server files",
                                                os.path.join(os.path.expanduser("~"), "Downloads"), "Server files (*.zip)")
        if not path:
            return
        try:
            version = modpack.look_in(path)["version"]
        except ServerError as e:
            return W.QMessageBox.warning(self, "Can't use this file", str(e))
        if self.confirm(version or os.path.basename(path)):
            self.run(f"Updating {self.server.name}", lambda report: modpack.update(self.server, path, report))

    def go_back(self):
        folder, version, _ = modpack.previous(self.server)[0]
        if self.win.ask(f"Go back to {version or 'the previous version'}?", "The pack's folders from before the last update are put "
                        "back. The world isn't changed: one that has been used with the newer version may lose things or not "
                        "open, so then also restore the backup from before the update on the Backups tab, with the server stopped."
                        + (f"\n\n{self.page.who_is_on()} The server starts again when it's done, so stop it first if you want to "
                           "restore the world too." if self.page.snap and self.page.snap["running"] else ""), "Go back"):
            self.run(f"Taking {self.server.name} back", lambda report: modpack.undo(self.server, folder, report))
