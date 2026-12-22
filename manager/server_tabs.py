"""Parts of a server's page: the command box, the Players tab, the "Can players reach it?" check, holding and going back
to an earlier build, and sharing the mod list with players."""
import os

from PyQt5 import QtCore, QtWidgets as W

from . import builds, modshare, mods, modtools, playerlists, reach, remote, services


class Task(QtCore.QThread):
    """Something quick that shouldn't wait for, or block, the window's one job at a time."""
    done = QtCore.pyqtSignal(object, str)

    def __init__(self, work, parent):
        super().__init__(parent)
        self.work = work

    def run(self):
        try:
            self.done.emit(self.work(), "")
        except Exception as e:
            self.done.emit(None, str(e) or type(e).__name__)


def start_task(owner, work, then):
    task = Task(work, owner)
    task.done.connect(then)
    task.finished.connect(task.deleteLater)
    task.start()
    return task


# ---- commands ----
class CommandBox(W.QWidget):
    """A line to type console commands into, and what the server answered."""

    def __init__(self, server, page, tall=False):
        super().__init__()
        self.server, self.page, self.busy = server, page, False
        col = W.QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono", maximumBlockCount=2000,
                                    placeholderText="What the server answers appears here.")
        if not tall:
            self.out.setMaximumHeight(130)
        col.addWidget(self.out, 1)
        row = W.QHBoxLayout()
        self.line = W.QLineEdit(placeholderText="Type a command for the server, then press Enter")
        examples = (server.d.get("commands") or {}).get("examples", [])
        if examples:
            self.line.setCompleter(W.QCompleter(examples, self))
            self.line.setToolTip("For example: " + ", ".join(examples))
        self.line.returnPressed.connect(self.send)
        self.send_b = W.QPushButton("Send", clicked=self.send)
        row.addWidget(W.QLabel("Command"))
        row.addWidget(self.line, 1)
        row.addWidget(self.send_b)
        col.addLayout(row)
        col.addWidget(W.QLabel(remote.HELP.get(remote.how(server), ""), objectName="muted", wordWrap=True))

    def send(self):
        text = self.line.text().strip()
        if not text or self.busy:
            return
        self.busy = True
        self.buttons()
        self.out.appendPlainText(f"> {text}")
        start_task(self, lambda: remote.run(self.server, text), self.answered)

    def answered(self, answer, error):
        self.busy = False
        if error:
            self.out.appendPlainText(error)
        else:
            self.line.clear()
            self.out.appendPlainText(answer.strip() if answer and answer.strip() else "(no answer)")
        self.buttons()

    def buttons(self):
        running = bool(self.page.snap and self.page.snap["running"])
        self.send_b.setEnabled(running and not self.busy)
        self.line.setEnabled(running)
        self.line.setPlaceholderText("Type a command for the server, then press Enter" if running else
                                     "Start the server to send it commands")


# ---- players ----
class PlayersTab(W.QWidget):
    def __init__(self, win, server, page):
        super().__init__()
        self.win, self.server, self.page, self.busy, self.names = win, server, page, False, None
        self.actions = remote.player_actions(server)
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)
        outer.addWidget(scroll)
        inside = W.QWidget()
        scroll.setWidget(inside)
        col = W.QVBoxLayout(inside)
        col.setContentsMargins(0, 12, 0, 0)
        if self.actions:
            box = W.QGroupBox("Online now")
            inner = W.QVBoxLayout(box)
            self.online = W.QListWidget()
            self.online.setMaximumHeight(140)
            self.online.itemSelectionChanged.connect(self.buttons)
            inner.addWidget(self.online)
            row = W.QHBoxLayout()
            self.kick_b = W.QPushButton("Kick", clicked=lambda: self.act("kick"))
            self.ban_b = W.QPushButton("Ban…", clicked=lambda: self.act("ban"))
            row.addWidget(self.kick_b)
            row.addWidget(self.ban_b if "ban" in self.actions else W.QWidget())
            row.addStretch(1)
            inner.addLayout(row)
            col.addWidget(box)
        self.lists, self.switches, self.saving = [], {}, False
        for spec, path in playerlists.lists(server):
            box = W.QGroupBox(spec["label"])
            inner = W.QVBoxLayout(box)
            inner.addWidget(W.QLabel(spec.get("help", ""), objectName="muted", wordWrap=True))
            if spec.get("switch"):
                switch = self.switches[spec["id"]] = W.QCheckBox(spec["switch"]["label"])
                switch.clicked.connect(lambda on, s=spec: self.turn(s, on))
                inner.addWidget(switch)
            edit = W.QPlainTextEdit(objectName="mono")
            edit.setPlaceholderText("Nobody yet. One per line.")
            edit.setMinimumHeight(70)
            inner.addWidget(edit, 1)
            row = W.QHBoxLayout()
            save = W.QPushButton("Save", clicked=lambda _, s=spec, p=path: self.save_list(s, p))
            where = W.QLabel(path, objectName="muted")
            where.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            row.addWidget(save)
            row.addWidget(where, 1)
            inner.addLayout(row)
            col.addWidget(box, 1)
            self.lists.append((spec, path, edit, save))
            edit.textChanged.connect(self.buttons)
        if self.lists:
            col.addWidget(W.QLabel("Some games only read these lists when they start. If a change doesn't take effect, "
                                   "restart the server.", objectName="muted", wordWrap=True))
        else:
            col.addStretch(1)
        self.saved = {}
        self.load_lists()

    def load_lists(self):
        for spec, path, edit, _ in self.lists:
            try:
                entries = playerlists.read(path, spec)
                edit.setReadOnly(False)
            except (playerlists.ListError, OSError) as e:
                entries = []
                edit.setReadOnly(True)
                edit.setPlaceholderText(str(e))
            self.saved[spec["id"]] = entries
            edit.setPlainText("\n".join(entries))
        self.show_switches()
        self.buttons()

    def show_switches(self):
        for spec, *_ in self.lists:
            if spec["id"] in self.switches:
                try:
                    self.switches[spec["id"]].setChecked(playerlists.is_on(self.server, spec))
                except Exception:
                    pass  # the settings can't be read, which their own tab says

    def showEvent(self, event):
        super().showEvent(event)
        if not self.unsaved() and not self.saving:
            self.load_lists()  # the game may have changed them

    def changed(self, spec, edit):
        return [line.strip() for line in edit.toPlainText().splitlines() if line.strip()] != self.saved.get(spec["id"])

    def unsaved(self):
        return any(self.changed(spec, edit) for spec, _, edit, _ in self.lists)

    def save_list(self, spec, path):
        edit = next(e for s, _, e, _ in self.lists if s is spec)
        wanted, self.saving = edit.toPlainText().splitlines(), True
        self.buttons()

        def then(entries, error):
            self.saving = False
            if error:
                W.QMessageBox.warning(self, f"{spec['label']} wasn't saved", error)
                try:
                    self.saved[spec["id"]] = playerlists.read(path, spec)  # part of it may have worked
                except (playerlists.ListError, OSError):
                    pass
            else:
                self.saved[spec["id"]] = entries
                edit.setPlainText("\n".join(entries))
                self.win.statusBar().showMessage(f"{spec['label']} saved", 4000)
            self.buttons()
        start_task(self, lambda: playerlists.save(self.server, spec, path, wanted), then)

    def turn(self, spec, on):
        if on and not self.saved.get(spec["id"]) and not self.win.ask("Turn it on with an empty list?", "Nobody is on the list yet, so only "
                                                                      "admins can join until you add someone.", "Turn on"):
            return self.show_switches()
        self.saving = True
        self.buttons()

        def then(_, error):
            self.saving = False
            if error:
                W.QMessageBox.warning(self, "That wasn't changed", error)
            self.show_switches()
            self.buttons()
        start_task(self, lambda: playerlists.turn(self.server, spec, on), then)

    def refresh(self, snap):
        if not self.actions:
            return
        names = list(snap["players"]) if snap["running"] else []
        if names != self.names:
            chosen = [i.text() for i in self.online.selectedItems()]
            self.names = names
            self.online.clear()
            self.online.addItems(names)
            for i in range(self.online.count()):
                self.online.item(i).setSelected(self.online.item(i).text() in chosen)
            if not names:
                note = snap.get("players_unknown") if snap["running"] else "The server is stopped."
                item = W.QListWidgetItem(note or "Nobody is connected.")
                item.setFlags(QtCore.Qt.NoItemFlags)
                self.online.addItem(item)
        self.buttons()

    def buttons(self):
        for spec, _, edit, save in self.lists:
            save.setEnabled(not self.saving and self.changed(spec, edit))
            edit.setEnabled(not self.saving)
        for switch in self.switches.values():
            switch.setEnabled(not self.saving)
        if self.actions:
            chosen = bool(self.online.selectedItems()) and not self.busy
            self.kick_b.setEnabled(chosen)
            self.ban_b.setEnabled(chosen)

    def act(self, action):
        name = self.online.selectedItems()[0].text()
        if action == "ban" and not self.win.ask(f"Ban {name}?", f"{name} is disconnected and can't join again until "
                                                "you take them off the ban list.", "Ban"):
            return
        self.busy = True
        self.buttons()

        def then(_, error):
            self.busy = False
            if error:
                W.QMessageBox.warning(self, f"Couldn't {action} {name}", error)
            else:
                self.win.statusBar().showMessage(f"{name}: {'kicked' if action == 'kick' else 'banned'}", 5000)
                self.load_lists()
            self.buttons()
        start_task(self, lambda: remote.act(self.server, action, name), then)


def wants_players_tab(server):
    return bool(remote.player_actions(server) or playerlists.lists(server))


# ---- can players reach it? ----
MARKS = {True: "✔", False: "✖", None: "•"}


class ReachDialog(W.QDialog):
    def __init__(self, win, server):
        super().__init__(win)
        self.win, self.server, self.task = win, server, None
        self.setWindowTitle(f"Can players reach {server.name}?")
        self.resize(640, 380)
        col = W.QVBoxLayout(self)
        self.text = W.QLabel(wordWrap=True, textFormat=QtCore.Qt.PlainText)
        self.text.setAlignment(QtCore.Qt.AlignTop)
        self.text.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        col.addWidget(self.text, 1)
        col.addWidget(W.QLabel("To find your public address the app asks api.ipify.org, and to see whether Steam lists the "
                               "server it asks Steam. Neither learns anything else.", objectName="muted", wordWrap=True))
        row = W.QHBoxLayout()
        self.allow_b = W.QPushButton("Allow in Windows Firewall", clicked=self.allow)
        self.again_b = W.QPushButton("Check again", clicked=self.check)
        row.addWidget(self.allow_b)
        row.addWidget(self.again_b)
        row.addStretch(1)
        row.addWidget(W.QPushButton("Close", clicked=self.accept))
        col.addLayout(row)
        self.check()

    def check(self):
        self.text.setText("Checking…")
        self.again_b.setEnabled(False)
        self.allow_b.setEnabled(False)
        self.task = start_task(self, lambda: reach.check(self.server), self.show_result)

    def show_result(self, lines, error):
        self.task = None
        self.again_b.setEnabled(True)
        self.allow_b.setEnabled(True)
        if error:
            return self.text.setText(f"The check didn't finish: {error}")
        self.text.setText("\n\n".join(f"{MARKS[ok]}  {text}" for ok, text in lines))

    def allow(self):
        op = {"op": "allow_program", "name": f"{self.server.name} (Server Manager)", "program": self.server.exe}
        self.allow_b.setEnabled(False)

        def then(_, error):
            if error:
                W.QMessageBox.warning(self, "Windows Firewall wasn't changed", error)
            self.check()
        start_task(self, lambda: services.change([op]), then)

    def done(self, result):
        if self.task:
            self.task.wait(15000)
        super().done(result)


# ---- builds ----
class BuildBox(W.QGroupBox):
    """Holding the server at its build, and going back to the one before the last update. Part of the Update tab."""

    def __init__(self, win, server, page):
        super().__init__("Stay on this build")
        self.win, self.server, self.page = win, server, page
        col = W.QVBoxLayout(self)
        self.hold = W.QCheckBox("Hold it at the installed build: skip it on the Game updates page and on the schedule")
        self.hold.setChecked(bool(builds.held(server)))
        self.hold.toggled.connect(self.set_hold)
        col.addWidget(self.hold)
        row = W.QHBoxLayout()
        self.back_b = W.QPushButton("Go back to the previous build…", clicked=self.go_back)
        row.addWidget(self.back_b)
        self.back_note = W.QLabel(objectName="muted", wordWrap=True)
        row.addWidget(self.back_note, 1)
        col.addLayout(row)

    def set_hold(self, on):
        try:
            builds.hold(self.server, on)
        except (builds.BuildError, OSError) as e:
            W.QMessageBox.warning(self, "Couldn't change it", str(e))
        self.win.redraw()

    def refresh(self):
        held, old = builds.held(self.server), builds.previous(self.server)
        if self.hold.isChecked() != bool(held):
            self.hold.blockSignals(True)
            self.hold.setChecked(bool(held))
            self.hold.blockSignals(False)
        self.back_note.setText(f"Build {old['build']}, which it had until {old['replaced'].replace('T', ' ')}." if old else
                               "The app notes the build before each update, so this works after the next one.")
        self.back_b.setEnabled(bool(old) and not self.win.job and not self.win.download)
        self.hold.setEnabled(not self.win.job)

    def go_back(self):
        old = builds.previous(self.server)
        if not old:
            return
        text = (f"SteamCMD downloads build {old['build']} and puts its files over the server's. Worlds are backed up first. "
                "Worlds saved by the newer build may not open in the older one, and players have to be on the same build. "
                "Afterwards the server is held at that build until you untick the box.")
        if self.page.snap and self.page.snap["running"]:
            text += f"\n\n{self.page.who_is_on()} It starts again when it's done."
        if not self.win.ask(f"Go back to build {old['build']}?", text, "Go back"):
            return
        page, s = self.page, self.server
        page.update_out.clear()

        def work(report):
            def inside():
                s.backup_first(report, reason="before going back")
                builds.roll_back(s, old, report)
            s.while_stopped(inside, report)
        self.win.run_job(f"Taking {s.name} back to build {old['build']}", work, page.update_out.appendPlainText, can_cancel=True)


# ---- sharing mods ----
class ShareDialog(W.QDialog):
    def __init__(self, win, server):
        super().__init__(win)
        self.win, self.server = win, server
        self.found = mods.installed(server)
        self.setWindowTitle(f"Share {server.name}'s mods with players")
        self.resize(640, 460)
        col = W.QVBoxLayout(self)
        thunderstore = mods.source(server) == "thunderstore"
        known, unknown = modshare.split(self.found)
        if thunderstore:
            col.addWidget(W.QLabel(
                "Players with r2modman or Thunderstore Mod Manager can get the same mods in one step: give them a profile "
                "code, which they enter under Import profile, From code, or the profile file, under Import profile, From "
                "file. Mods' settings aren't included, because on a server they can hold passwords.", wordWrap=True))
            row = W.QHBoxLayout()
            self.code = W.QLineEdit(readOnly=True, placeholderText="No code yet")
            self.code_b = W.QPushButton("Get a profile code", objectName="primary", clicked=self.get_code)
            copy = W.QPushButton("Copy", clicked=lambda: self.copy(self.code.text(), "Profile code"))
            row.addWidget(self.code_b)
            row.addWidget(self.code, 1)
            row.addWidget(copy)
            col.addLayout(row)
            col.addWidget(W.QLabel("Getting a code uploads the list of mods to Thunderstore, where anyone with the code can "
                                   "read it.", objectName="muted", wordWrap=True))
            row = W.QHBoxLayout()
            row.addWidget(W.QPushButton("Save profile file…", clicked=self.save_file))
            row.addStretch(1)
            col.addLayout(row)
        if unknown:
            col.addWidget(W.QLabel("Put there by hand, so they can't be included: " + ", ".join(unknown) +
                                   ". Players have to get these themselves.", objectName="warning", wordWrap=True))
        col.addWidget(W.QLabel("Or send them this list:"))
        self.list = W.QPlainTextEdit(modshare.text_list(server, self.found), readOnly=True, objectName="mono")
        col.addWidget(self.list, 1)
        row = W.QHBoxLayout()
        row.addWidget(W.QPushButton("Copy the list", clicked=lambda: self.copy(self.list.toPlainText(), "Mod list")))
        row.addStretch(1)
        row.addWidget(W.QPushButton("Close", clicked=self.accept))
        col.addLayout(row)
        if thunderstore and not known and not modtools_installed(server):
            self.code_b.setEnabled(False)

    def copy(self, text, name):
        if text:
            W.QApplication.clipboard().setText(text)
            self.win.statusBar().showMessage(f"{name} copied", 3000)

    def get_code(self):
        self.code_b.setEnabled(False)
        self.code.setText("Uploading…")

        def then(key, error):
            self.code_b.setEnabled(True)
            self.code.setText(key or "")
            if error:
                W.QMessageBox.warning(self, "No code", error)
        start_task(self, lambda: modshare.profile_code(self.server, self.found), then)

    def save_file(self):
        name = "".join(c for c in self.server.name if c not in '\\/:*?"<>|') or "server"
        path, _ = W.QFileDialog.getSaveFileName(self, "Save the profile", os.path.join(os.path.expanduser("~"), "Desktop",
                                                f"{name}.r2z"), "r2modman profile (*.r2z)")
        if not path:
            return
        try:
            with open(path, "wb") as f:
                f.write(modshare.profile_file(self.server, self.found))
        except OSError as e:
            return W.QMessageBox.warning(self, "The file wasn't saved", str(e))
        self.win.statusBar().showMessage(f"Saved {path}", 5000)


def modtools_installed(server):
    tool = modtools.tool(server)
    return bool(tool and tool.state()["installed"])
