"""The page that adds servers: ones already on this PC, or new ones it installs. And the settings of one server."""
import glob
import os

from PyQt5 import QtCore, QtGui, QtWidgets as W

from . import configs, curseforge, deploy, loaders, minecraft_new, other, services, settings, steamcmd
from .servers import ServerError

OTHER, MINECRAFT = "other", "minecraft"
NEW, NONE = object(), ""  # choices for the start script besides a file name
UNCHANGED = "Adding a server doesn't change its files, unless you have the app create a start script for it."


class ServerDialog(W.QDialog):
    """Name, folder and start script of one server. self.entry is the result."""

    def __init__(self, win, game, entry, adding):
        super().__init__(win)
        self.win, self.game, self.old, self.entry = win, game, entry, None
        self.setWindowTitle("Add server" if adding else "App settings")
        self.setMinimumWidth(620)
        form = W.QFormLayout(self)
        form.setHorizontalSpacing(18)
        self.name = W.QLineEdit(entry["name"])
        form.addRow("Game", W.QLabel(game["name"]))
        form.addRow("Name in this app", self.name)
        self.folder = W.QLineEdit(entry["install_dir"], readOnly=True)
        form.addRow("Server folder", self._with_button(self.folder, "Change…", self.change_folder))
        self.program = None
        if game.get("custom"):
            self._other_rows(form, game["custom"])
        self.script = None
        if "edit_script" in game:
            self.script = W.QComboBox()
            form.addRow("Start script", self._with_button(self.script, "Browse…", self.browse_script))
            help_ = ("The server gets its name, ports and similar options from this script." if game.get("needs_script")
                     else "Choose your script if it has options of its own. Otherwise the app can start the server directly.")
            label = W.QLabel(help_, objectName="muted", wordWrap=True)
            form.addRow("", label)
            self.script.currentIndexChanged.connect(lambda _: label.setText(
                "A new script has the game's default name, world and ports. If the server has a world already, set the "
                "same world on the Settings tab before you start it." if self.script.currentData() is NEW else help_))
            self.fill_scripts(entry.get("start_script", None if adding else NONE))
        self.data = None
        if "data_dir" in game:
            self.data = W.QLineEdit(entry.get("data_dir") or (self.guess_data() if adding else game["data_dir"]["default"]))
            form.addRow("Settings and worlds", self._with_button(self.data, "Browse…", self.browse_data))
            form.addRow("", W.QLabel(game["data_dir"]["help"], objectName="muted", wordWrap=True))
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Ok | W.QDialogButtonBox.Cancel)
        buttons.button(W.QDialogButtonBox.Ok).setText("Add server" if adding else "Save")
        buttons.accepted.connect(self.check)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _other_rows(self, form, custom):
        """What the app can't know about a game it has no definition for."""
        self.program = W.QComboBox(editable=True)
        self.program.addItems(other.programs(self.folder.text(), custom.get("program", "")))
        self.program.setCurrentText(custom.get("program") or self.program.itemText(0))
        self.arguments = W.QLineEdit(custom.get("arguments", ""), placeholderText="Often needed. The game's server guide lists them")
        self.closing = W.QComboBox()
        for key, label in (("ctrl_c", "Press Ctrl+C in its console"), ("window", "Close its window")):
            self.closing.addItem(label, key)
        self.closing.setCurrentIndex(max(0, self.closing.findData(custom.get("stop_method"))))
        self.log = W.QLineEdit(custom.get("log", ""), placeholderText="Optional. Adds a Log tab")
        form.addRow("Server program", self._with_button(self.program, "Browse…", self.browse_program))
        form.addRow("Options", self.arguments)
        form.addRow("To stop it", self.closing)
        form.addRow("Log file", self._with_button(self.log, "Browse…", self.browse_log))
        form.addRow("", W.QLabel("Choose the program that keeps running while the server is up, not one that only starts it. "
                                 "The options aren't used with a start script.", objectName="muted", wordWrap=True))

    def browse_inside(self, title, kinds):
        """A file in the server's folder, relative to it."""
        path, _ = W.QFileDialog.getOpenFileName(self, title, self.folder.text(), kinds)
        path, folder = os.path.normpath(path) if path else "", self.folder.text()
        if path and not os.path.normcase(path).startswith(os.path.normcase(folder) + os.sep):
            W.QMessageBox.warning(self, "Somewhere else", f"Choose a file inside {folder}.")
            return ""
        return path and os.path.relpath(path, folder)

    def browse_program(self):
        path = self.browse_inside("Choose the server's program", "Programs (*.exe)")
        if path:
            self.program.setCurrentText(path)
            console = other.is_console(os.path.join(self.folder.text(), path))
            self.closing.setCurrentIndex(self.closing.findData("ctrl_c" if console else "window"))

    def browse_log(self):
        path = self.browse_inside("Choose the log file", "Logs (*.log *.txt);;All files (*)")
        if path:
            self.log.setText(path)

    @staticmethod
    def _with_button(widget, text, clicked):
        row = W.QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(widget, 1)
        row.addWidget(W.QPushButton(text, clicked=clicked, autoDefault=False))
        return row

    def fill_scripts(self, current):
        """current is a script's name, NONE, or None for the best guess."""
        folder, box = self.folder.text(), self.script
        box.clear()
        names = deploy.start_scripts(self.game, folder)
        if current and current not in names:
            names.insert(0, current)
        stock = [s.lower() for s in self.game.get("stock_scripts", [])]
        for n in names:
            box.addItem(n + ("  (comes with the game, so updates overwrite it)" if n.lower() in stock else ""), n)
        if self.game.get("needs_script") and self.game.get("setup", {}).get("files"):
            box.addItem("Create a new one with the game's usual options", NEW)
        elif not self.game.get("needs_script"):
            box.addItem("None, start the server directly", NONE)
        box.setCurrentIndex(0 if current is None else max(0, names.index(current) if current else box.count() - 1))

    def guess_data(self):
        spec, places = self.game["data_dir"], [os.path.join(self.folder.text(), self.game["data_dir"]["default"])]
        places += [p for g in spec["usual"] for p in glob.glob(os.path.expandvars(g))]
        used = [p for p in places if os.path.isfile(os.path.join(p, spec["holds"]))]
        best = max(used, key=lambda p: os.path.getmtime(os.path.join(p, spec["holds"])), default=None)
        return best if best and best != places[0] else spec["default"]

    def browse_data(self):
        path = W.QFileDialog.getExistingDirectory(self, "Choose the folder with the server's settings",
                                                  os.path.join(self.folder.text(), self.data.text()))
        if path:
            self.data.setText(os.path.normpath(path))

    def change_folder(self):
        path = W.QFileDialog.getExistingDirectory(self, "Choose the server's folder", self.folder.text())
        if not path:
            return
        if self.game.get("custom"):
            game, folder = self.game, os.path.normpath(path)
            if not os.path.isfile(os.path.join(folder, self.program.currentText())):
                game = None
        else:
            game, folder = deploy.look_around(path, {self.game["id"]: self.game})
        if not game:
            return W.QMessageBox.warning(self, "Not found", f"There's no {self.game['name']} server in that folder. "
                                         f"It should contain {self.program.currentText() if self.program else self.game['executable']}.")
        self.folder.setText(folder)
        if self.script:
            now = self.script.currentData()
            keep = now if isinstance(now, str) and now and os.path.isfile(os.path.join(folder, now)) else None
            self.fill_scripts(NONE if now == NONE else keep)

    def browse_script(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "Choose the start script", self.folder.text(),
                                                "Scripts (*.bat *.cmd)")
        if path:
            path, folder = os.path.normpath(path), self.folder.text()
            inside = os.path.normcase(path).startswith(os.path.normcase(folder) + os.sep)
            self.fill_scripts(os.path.relpath(path, folder) if inside else path)

    def check(self):
        e = {"id": self.old["id"], "game": self.game["id"], "name": self.name.text().strip() or self.game["name"],
             "install_dir": self.folder.text()}
        if any(s.id != e["id"] and s.name.lower() == e["name"].lower() for s in self.win.servers):
            return W.QMessageBox.warning(self, "Choose another name", f"There's already a server called {e['name']}.")
        for key in ("backup_folders", "hold_build", "modpack"):  # chosen on the Backups, Update and Modpack tabs
            if self.old.get(key):
                e[key] = self.old[key]
        if self.data and self.data.text().strip() not in ("", self.game["data_dir"]["default"]):
            e["data_dir"] = os.path.normpath(self.data.text().strip())
        if self.program:
            program = os.path.normpath(self.program.currentText().strip() or "?")
            if os.path.isabs(program) or program.startswith("..") or not os.path.isfile(os.path.join(e["install_dir"], program)):
                return W.QMessageBox.warning(self, "Check the program", "Choose the server's program. It has to be in the "
                                             "server's folder.")
            e["custom"] = {**self.game["custom"], "program": program, "arguments": self.arguments.text().strip(),
                           "stop_method": self.closing.currentData(), "log": self.log.text().strip()}
        choice = self.script.currentData() if self.script else NONE
        if choice is NEW:
            try:
                e = deploy.set_up(self.game, e, values=False)
            except (OSError, ServerError, configs.ConfigError) as x:
                return W.QMessageBox.warning(self, "The script couldn't be created", str(x))
        elif choice:
            e["start_script"] = choice
            # Keeps how a server added by an older version of the app starts, unless its script is changed.
            if self.old.get("use_script") or choice != self.old.get("start_script"):
                e["use_script"] = True
        self.entry = e
        self.accept()


class AddPage(W.QWidget):
    def __init__(self, window):
        super().__init__(objectName="page")
        self.win, self.found, self.ok, self.stopped = window, [], False, False
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        area = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)  # a Minecraft server has many rows
        area.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        page = W.QWidget()
        area.setWidget(page)
        outer.addWidget(area)
        layout = W.QVBoxLayout(page)
        layout.setContentsMargins(26, 22, 26, 18)
        layout.addWidget(W.QLabel("Add a server", objectName="title"))
        names = sorted(g["name"] for g in window.games.values())
        layout.addWidget(W.QLabel("Works with " + ", ".join(names[:-1]) + " and " + names[-1] + ". Other "
                                  "Steam servers can be added by their App ID." if len(names) > 1 else "".join(names), objectName="muted", wordWrap=True))

        have = W.QGroupBox("A server you already have")
        col = W.QVBoxLayout(have)
        row = W.QHBoxLayout()
        self.find_b = W.QPushButton("Find servers on this PC", clicked=self.find)
        self.pick_b = W.QPushButton("Choose its folder…", clicked=self.pick)
        row.addWidget(self.find_b)
        row.addWidget(self.pick_b)
        row.addStretch(1)
        col.addLayout(row)
        self.results = W.QListWidget()
        self.results.setMaximumHeight(190)
        self.results.itemDoubleClicked.connect(lambda _: self.add_found())
        self.results.itemSelectionChanged.connect(self.refresh)
        self.results.hide()
        col.addWidget(self.results)
        self.note = W.QLabel(UNCHANGED, objectName="muted", wordWrap=True)
        row = W.QHBoxLayout()
        row.addWidget(self.note, 1)
        self.add_b = W.QPushButton("Add selected…", clicked=self.add_found)
        self.add_b.hide()
        row.addWidget(self.add_b)
        col.addLayout(row)
        layout.addWidget(have)

        new = W.QGroupBox("Install a new server")
        form = W.QFormLayout(new)
        form.setHorizontalSpacing(18)
        self.game = W.QComboBox()
        for g in sorted(window.games.values(), key=lambda g: g["name"].lower()):
            if (g.get("steam_app_id") or g.get("setup")) and g.get("installable", True) or g["id"] == MINECRAFT:
                self.game.addItem(g["name"], g["id"])
        self.game.addItem("Another game (Steam App ID)…", OTHER)
        self.game.setMaximumWidth(320)
        self.app, self.looked = W.QLineEdit(placeholderText="For example 258550"), None
        self.app.setMaximumWidth(180)
        self.app.setValidator(QtGui.QIntValidator(1, 2147483647, self))
        self.app.textEdited.connect(lambda _: self.forget_app())
        self.app.returnPressed.connect(self.look_up)
        self.app_b = W.QPushButton("Look up", clicked=self.look_up)
        self.app_row = W.QWidget()
        row = W.QHBoxLayout(self.app_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.app)
        row.addWidget(self.app_b)
        row.addWidget(W.QLabel("Use the dedicated server's ID, not the game's. <a href='https://steamdb.info/search/?a=app&q="
                               "dedicated%20server'>Find it on SteamDB</a>", objectName="muted", openExternalLinks=True))
        row.addStretch(1)
        self.name = W.QLineEdit()
        self.branch = W.QComboBox()
        self.branch.setMaximumWidth(320)
        self.place = W.QLineEdit(placeholderText="Choose where to install it")
        self.place.setText(self.usual_place())
        self.browse_b = W.QPushButton("Browse…", clicked=self.browse)
        row = W.QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.place, 1)
        row.addWidget(self.browse_b)
        self.goes_to = W.QLabel("", objectName="muted", wordWrap=True)
        self.install_b = W.QPushButton("Install", objectName="primary", clicked=self.install)
        self.cancel_b = W.QPushButton("Stop the download", clicked=self.cancel)
        self.cancel_b.hide()
        buttons = W.QHBoxLayout()
        buttons.addWidget(self.install_b)
        buttons.addWidget(self.cancel_b)
        buttons.addStretch(1)
        form.addRow("Game", self.game)
        form.addRow("App ID", self.app_row)
        self.app_label = form.labelForField(self.app_row)
        form.addRow("Name", self.name)
        form.addRow("Version", self.branch)
        self.branch_label = form.labelForField(self.branch)
        self._minecraft_rows(form)
        form.addRow("Install in", row)
        form.addRow("", self.goes_to)
        form.addRow("", self.eula_row)
        form.addRow("", buttons)
        layout.addWidget(new)
        self.progress = W.QLabel("", objectName="muted")
        buttons.insertWidget(2, self.progress)
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono", placeholderText="Progress appears here.")
        self.out.setMinimumHeight(90)
        layout.addWidget(self.out, 1)
        self.game.currentIndexChanged.connect(self.game_changed)
        self.name.textChanged.connect(self.preview)
        self.place.textChanged.connect(self.preview)
        self.game_changed()

    # ---- Minecraft ----
    def _minecraft_rows(self, form):
        self.mc_versions, self.mc_loaded, self.mc_rows = {}, set(), []
        self.kind = W.QComboBox()
        for key, label in minecraft_new.KINDS:
            self.kind.addItem(label, key)
        self.kind.setMaximumWidth(320)
        self.kind.currentIndexChanged.connect(self.kind_changed)
        self.mc_version = W.QComboBox()
        self.mc_version.setMinimumWidth(180)
        self.mc_note = W.QLabel("", objectName="muted")
        version_row = W.QWidget()
        row = W.QHBoxLayout(version_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.mc_version)
        row.addWidget(self.mc_note, 1)
        self.pack = W.QLineEdit(placeholderText="Its CurseForge address, such as https://www.curseforge.com/minecraft/"
                                                "modpacks/all-the-mods-10")
        self.pack.textChanged.connect(lambda _: self.preview())
        pack_row = W.QWidget()
        row = W.QHBoxLayout(pack_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(self.pack, 1)
        row.addWidget(W.QPushButton("Choose its server files…", clicked=self.browse_pack))
        self.memory = W.QSpinBox(suffix=" GB", minimum=1, maximum=64, value=4)
        self.memory.setMaximumWidth(120)
        self.eula = W.QCheckBox("I agree to the Minecraft EULA")
        self.eula.toggled.connect(lambda _: self.refresh())
        eula_row = W.QWidget()
        row = W.QHBoxLayout(eula_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.eula)
        row.addWidget(W.QLabel(f"<a href='{minecraft_new.EULA}'>Read it</a>. Every Minecraft server needs this.",
                               objectName="muted", openExternalLinks=True), 1)
        for label, widget in (("Kind", self.kind), ("Minecraft version", version_row), ("Modpack", pack_row),
                              ("Memory", self.memory)):
            form.addRow(label, widget)
            self.mc_rows.append((form.labelForField(widget), widget))
        self.version_row, self.pack_row, self.eula_row = version_row, pack_row, eula_row
        self.mc_rows.append((None, eula_row))  # put above the button once that row is there

    def minecraft(self):
        return self.game.currentData() == MINECRAFT

    def show_minecraft_rows(self):
        on, pack = self.minecraft(), self.kind.currentData() == "curseforge"
        for label, widget in self.mc_rows:
            shown = on and (widget is not self.version_row or not pack) and (widget is not self.pack_row or pack)
            widget.setVisible(shown)
            if label:
                label.setVisible(shown)

    def kind_changed(self):
        kind = self.kind.currentData()
        self.memory.setValue(8 if kind == "curseforge" else 6 if kind in loaders.NAMES else 4)
        self.show_minecraft_rows()
        self.fill_versions()
        self.preview()

    def fill_versions(self):
        kind = self.kind.currentData()
        if not self.minecraft() or kind == "curseforge":
            return
        self.mc_version.clear()
        found = self.mc_versions.get(kind)
        if not found:
            self.mc_note.setText("Getting the versions…")
            if kind not in self.mc_loaded:
                self.load_versions(kind)
            return self.refresh()
        versions, best = found
        for v in versions:
            self.mc_version.addItem(v, v)
        self.mc_version.setCurrentIndex(max(0, self.mc_version.findData(best)))
        self.mc_note.setText({"vanilla": "Newest release chosen.", "paper": "The newest with a stable Paper build is chosen."}.get(
            kind, "Check that the mods you want have a version for it."))
        self.refresh()

    def load_versions(self, kind):
        if self.win.job:  # one thing at a time: asked again when it's done, if it's still wanted
            QtCore.QTimer.singleShot(300, lambda: self.kind.currentData() == kind and self.fill_versions())
            return
        found, problem = {}, []
        self.mc_loaded.add(kind)

        def work(_):
            try:
                if kind == "vanilla":
                    versions = [v for v, _ in minecraft_new.vanilla_versions()]
                    found["v"] = (versions, versions[0] if versions else "")
                elif kind == "paper":
                    found["v"] = minecraft_new.paper_versions()
                else:
                    found["v"] = loaders.versions(kind)
            except ServerError as e:
                problem.append(str(e))

        def done():
            if "v" in found:
                self.mc_versions[kind] = found["v"]
            else:
                self.mc_loaded.discard(kind)  # tried again when it's chosen again
            if self.kind.currentData() == kind:
                if "v" in found:
                    self.fill_versions()
                else:
                    self.mc_note.setText(problem[0] if problem else "")
        self.win.run_job("Getting Minecraft versions", work, done=done)

    def browse_pack(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "Choose the pack's server files", "", "Server files (*.zip)")
        if path:
            self.pack.setText(os.path.normpath(path))

    def create_minecraft(self, folder):
        kind = self.kind.currentData()
        choice = self.pack.text().strip() if kind == "curseforge" else self.mc_version.currentData()
        if not choice:
            return W.QMessageBox.warning(self, "Not ready", "Enter the modpack's CurseForge address, or choose its server "
                                         "files." if kind == "curseforge" else "Choose a Minecraft version.")
        entry = {"id": settings.new_id(MINECRAFT), "name": self.name.text().strip(), "install_dir": folder}
        result, memory, agreed = [], self.memory.value(), self.eula.isChecked()
        self.out.clear()
        self.progress.setText("Starting…")
        self.stopped = False
        servers = list(self.win.servers)

        def work(report):
            try:
                result.append(minecraft_new.create(kind, entry, choice, memory, servers, report, agreed))
            except minecraft_new.JavaNeeded as e:
                result.append(e)

        def done():
            if not isinstance(result[0], Exception):
                return self.created(result[0])
            self.show_line(str(result[0]))
            if self.win.ask("A newer Java is needed" if minecraft_new.java_major() else "Java is needed", str(result[0]), "Open Settings"):
                self.win.show_page(self.win.java_page)
        self.win.run_job(f"Creating {entry['name']}", work, self.show_line, done=done, background=True)

    def created(self, entry):
        if entry["id"] in self.win.pages:
            entry["id"] = settings.new_id(MINECRAFT)
        if self.win.put_server(entry, show=False):
            self.eula.setChecked(False)
            self.pack.clear()
            self.game_changed()
            if self.win.ask(f"{entry['name']} is ready", "Start it from its page. The first start makes the world, which "
                            "takes a minute or two. Players join on the port shown on its Overview tab.", "Show it"):
                self.win.show_page(self.win.pages[entry["id"]])

    # ---- a server that's already there ----
    def known(self):
        return [s.dir for s in self.win.servers]

    def find(self):
        def work(_):
            self.found = deploy.find_servers(self.win.games, self.known())

        def show():
            self.results.clear()
            for game, folder in self.found:
                self.results.addItem(f"{game['name']}  –  {folder}")
            self.results.setVisible(bool(self.found))
            self.add_b.setVisible(bool(self.found))
            if self.found:
                self.results.setCurrentRow(0)
            self.note.setText("Select a server, then add it. " + UNCHANGED if self.found else
                              "No servers were found that aren't in the app already. If yours is somewhere unusual, "
                              "choose its folder.")
        self.win.run_job("Looking for servers", work, done=show)

    def add_found(self):
        row = self.results.currentRow()
        if 0 <= row < len(self.found) and self.add(*self.found[row]):
            del self.found[row]
            self.results.takeItem(row)
            self.refresh()

    def pick(self):
        path = W.QFileDialog.getExistingDirectory(self, "Choose the server's folder", self.usual_place())
        if not path:
            return
        game, folder = deploy.look_around(path, self.win.games)
        if not game:
            return self.pick_other(os.path.normpath(path))
        if os.path.normcase(folder) in map(os.path.normcase, self.known()):
            return W.QMessageBox.information(self, "Already added", f"{folder} is already in the app.")
        self.add(game, folder)

    def pick_other(self, folder):
        """Adds a server the app has no definition for, if Steam knows what it is."""
        if os.path.normcase(folder) in map(os.path.normcase, self.known()):
            return W.QMessageBox.information(self, "Already added", f"{folder} is already in the app.")
        if not other.programs(folder):
            return W.QMessageBox.warning(self, "No server found", "There's no server in that folder. Choose the folder the "
                                         "server was installed to, not the one with your own game.")
        apps = other.apps_in(folder)
        app, ok = (apps[0], True) if len(apps) == 1 else W.QInputDialog.getInt(
            self, "Which game is it?", "The app doesn't know this server. You can still add it with the Steam App ID of its "
            "dedicated server:", apps[0] if apps else 1, 1)
        if not ok:
            return

        def done(info):
            if info["app_id"] in self.built_in():
                return W.QMessageBox.warning(self, "Not complete", f"This is {info['name']}, but files are missing from that "
                                             "folder. Update it with SteamCMD first.")
            try:
                game = other.definition(deploy.choose_program(info, {"install_dir": folder})["custom"])
            except ServerError as e:
                return W.QMessageBox.warning(self, "Can't add it", str(e))
            self.add(game, folder)
        self.ask_steam(app, done)

    def built_in(self):
        return {g["steam_app_id"]: g for g in self.win.games.values() if g.get("steam_app_id")}

    def ask_steam(self, app, done):
        found = []
        self.win.run_job(f"Looking up app {app}", lambda _: found.append(other.lookup(steamcmd.find(), app)),
                         done=lambda: done(found[0]))

    def look_up(self):
        if not self.app.text() or self.win.job or self.win.download:
            return
        mine = self.built_in().get(int(self.app.text()))
        if mine:  # the app knows this one better
            return self.game.setCurrentIndex(self.game.findData(mine["id"]))
        if not self.has_steamcmd():
            return

        def done(info):
            if info["type"] == "game" and "server" not in info["name"].lower() and not self.win.ask(
                    f"Is {info['name']} a server?", "This looks like the game itself, not its dedicated server. Those "
                    "usually have an App ID of their own.", "Use it anyway"):
                return
            self.looked = info
            self.game_changed()
        self.ask_steam(int(self.app.text()), done)

    def forget_app(self):
        if self.looked:
            self.looked = None
            self.game_changed()

    def has_steamcmd(self):
        if os.path.isfile(steamcmd.find()):
            return True
        if self.win.ask("SteamCMD isn't installed", "It's Valve's tool for downloading game servers, and the app needs it "
                        "first. You can install it on the SteamCMD page.", "Go to the SteamCMD page"):
            self.win.show_page(self.win.steamcmd_page)
        return False

    def add(self, game, folder):
        entry = {"id": settings.new_id(game["id"]), "name": self.free_name(game["name"]), "install_dir": folder}
        dialog = ServerDialog(self.win, game, entry, adding=True)
        return dialog.exec_() and self.win.put_server(dialog.entry)

    def free_name(self, name):
        used, n, out = {s.name.lower() for s in self.win.servers}, 2, name
        while out.lower() in used:
            out, n = f"{name} {n}", n + 1
        return out

    # ---- a new server ----
    def usual_place(self, game=None):
        """Next to the servers that are already there: those of the same game, if there are any."""
        parents = [os.path.dirname(s.dir) for s in self.win.servers if not s.in_steam]
        same = [os.path.dirname(s.dir) for s in self.win.servers if not s.in_steam and s.d.get("id") == game]
        parents = same or parents
        return max(parents, key=parents.count) if parents else ""

    def current_game(self):
        if self.game.currentData() == OTHER:
            return self.looked and other.definition(self.looked)
        return self.win.games.get(self.game.currentData())

    def game_changed(self):
        game, choosing = self.current_game(), self.game.currentData() == OTHER
        self.app_row.setVisible(choosing)
        self.app_label.setVisible(choosing)
        self.show_minecraft_rows()
        self.fill_versions()
        if os.path.normcase(self.place.text()) in {os.path.normcase(self.usual_place(g)) for g in [None, *self.win.games]}:
            self.place.setText(self.usual_place(self.game.currentData()))
        if not game:
            self.branch.hide()
            self.branch_label.hide()
            self.name.clear()
            return self.preview()
        self.branch.clear()
        for key, label in game.get("branches", []):
            self.branch.addItem(label, key)
        self.branch.setVisible(self.branch.count() > 0)
        self.branch_label.setVisible(self.branch.count() > 0)
        self.name.setText(self.free_name(game["name"]))
        self.preview()

    def browse(self):
        path = W.QFileDialog.getExistingDirectory(self, "Choose where to install the server", self.place.text())
        if path:
            self.place.setText(os.path.normpath(path))

    def target(self):
        name = self.name.text().strip()
        if not self.current_game():
            raise ServerError("Enter the App ID of the dedicated server and click Look up.")
        if not name:
            raise ServerError("Enter a name.")
        if any(s.name.lower() == name.lower() for s in self.win.servers):
            raise ServerError(f"There's already a server called {name}. Choose another name.")
        folder = deploy.target_folder(self.place.text().strip(), self.current_game(), name)
        if os.path.normcase(folder) in map(os.path.normcase, self.known()):
            raise ServerError(f"{folder} is already in the app.")
        return folder

    def preview(self):
        """Says exactly where it will go, before anything happens."""
        try:
            folder, game = self.target(), self.current_game()
            free = deploy.free_space(folder)
            if free is None:
                raise ServerError(f"There's no drive for {folder}.")
            if self.minecraft():
                text, self.ok = f"Goes in {folder}. {free:.0f} GB is free there.", True
            else:
                text, self.ok = f"Goes in {folder}. Needs about {game['size_gb']} GB, and {free:.0f} GB is free there.", True
        except (ServerError, OSError) as e:
            text, self.ok = str(e), False
        self.goes_to.setText(text)
        self.refresh()

    def install(self):
        try:
            folder = self.target()
        except (ServerError, OSError) as e:
            return W.QMessageBox.warning(self, "Can't install there", str(e))
        if self.minecraft():
            return self.create_minecraft(folder)
        game = self.current_game()
        if game.get("steam_app_id") and not self.has_steamcmd():
            return
        branch = self.branch.currentData() if self.branch.count() else None
        entry = {"id": settings.new_id(game["id"]), "game": game["id"], "name": self.name.text().strip(),
                 "install_dir": folder}
        result = []
        self.out.clear()
        self.progress.setText("Starting…")
        self.stopped = False

        def work(report):
            try:
                result.append(deploy.install(game, entry, branch, report))
            except (ServerError, steamcmd.SteamCmdError):
                if self.stopped:
                    raise ServerError("The download was stopped. To carry on later, install it to the same folder again.")
                raise
        self.win.run_job(f"Installing {entry['name']}", work, self.show_line,
                         done=lambda: self.installed(result[0]), background=True)

    def installed(self, entry):
        if entry["id"] in self.win.pages:  # another one was added during the download
            entry["id"] = settings.new_id(entry["game"])
        if self.win.put_server(entry, show=False):
            self.game_changed()
            if entry.get("custom"):
                return self.finish_other(entry)
            if self.win.ask(f"{entry['name']} is installed", self.win.games[entry["game"]].get("after_install", ""),
                            "Show it"):
                self.win.show_page(self.win.pages[entry["id"]])

    def finish_other(self, entry):
        """It's in the app with the likeliest program already. Only the person knows which options it needs."""
        W.QMessageBox.information(self, f"{entry['name']} is installed", "Check the program, and enter the options from the "
                                  "game's server guide, such as its port and name.")
        page = self.win.pages[entry["id"]]
        self.win.show_page(page)
        self.win.edit_server(page.server)

    def show_line(self, text):
        if text.startswith("\r"):
            self.progress.setText(text[1:])
        else:
            self.out.appendPlainText(text)

    def cancel(self):
        self.stopped = True
        steamcmd.cancel()

    def refresh(self):
        busy, loading = bool(self.win.job), bool(self.win.download)
        for b in (self.find_b, self.pick_b):
            b.setEnabled(not busy)
        self.add_b.setEnabled(not busy and bool(self.results.selectedItems()))
        for w in (self.game, self.app, self.name, self.branch, self.place, self.browse_b):
            w.setEnabled(not loading)
        self.app_b.setEnabled(not loading and not busy)
        mc = self.minecraft()
        for w in (self.kind, self.mc_version, self.pack, self.memory, self.eula):
            w.setEnabled(not loading)
        self.install_b.setText("Create" if mc else "Install")
        self.install_b.setEnabled(not loading and self.ok and (not mc or self.eula.isChecked() and (
            self.kind.currentData() == "curseforge" and bool(self.pack.text().strip()) or
            self.kind.currentData() != "curseforge" and self.mc_version.count() > 0)))
        self.progress.setVisible(loading)
        self.cancel_b.setVisible(loading and bool((self.current_game() or {}).get("steam_app_id")))


def pick_nssm(win):
    """Where nssm.exe is. Asks if it can't be found."""
    path = services.find_nssm()
    if path:
        return path
    if win.ask("NSSM wasn't found", "Services are run by NSSM, a small free tool. Get it from nssm.cc and unpack it "
               "somewhere permanent, then choose its nssm.exe (the one in win64).", "Choose nssm.exe…"):
        path, _ = W.QFileDialog.getOpenFileName(win, "Choose nssm.exe", "", "NSSM (nssm.exe)")
        if path:
            try:
                settings.put("nssm", os.path.normpath(path))
            except (OSError, settings.SettingsError) as e:
                W.QMessageBox.warning(win, "Not saved", str(e))
            return os.path.normpath(path)
    return None
