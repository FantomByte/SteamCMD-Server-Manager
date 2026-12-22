"""The Game updates page: what's out of date, the prompt about it, and the schedule."""
import threading

from PyQt5 import QtCore, QtWidgets as W

from . import auto_update, curseforge, news, paper, settings, vanilla

EVERY = 6 * 60 * 60 * 1000  # milliseconds between automatic checks


class UpdatesPage(W.QWidget):
    heard = QtCore.pyqtSignal(object)  # updates that aren't on the schedule, from news.py
    checked = QtCore.pyqtSignal(object, str, bool)  # {server id: build}, error, whether to ask about updating

    def __init__(self, win):
        super().__init__(objectName="page")
        self.win, self.latest, self.error, self.checking, self.rows = win, {}, "", False, None
        self.checked.connect(self.show_result)
        self.heard.connect(self.show_news)
        col = W.QVBoxLayout(self)
        col.setContentsMargins(26, 22, 26, 18)
        col.addWidget(W.QLabel("Game updates", objectName="title"))
        self.state = W.QLabel("Not checked yet.", objectName="muted")
        col.addWidget(self.state)
        self.alert = W.QLabel("The app has moved since the schedule was saved, so scheduled updates won't run. Click Save "
                              "schedule to fix it.", objectName="warning", wordWrap=True)
        col.addWidget(self.alert)
        self.news = W.QLabel(objectName="muted", wordWrap=True, textFormat=QtCore.Qt.PlainText)
        self.news.hide()
        col.addWidget(self.news)
        bar = W.QHBoxLayout()
        self.check_b = W.QPushButton("Check now", clicked=lambda: self.check())
        self.all_b = W.QPushButton("Update all…", objectName="primary", clicked=lambda: self.offer(self.old()))
        bar.addWidget(self.all_b)
        bar.addWidget(self.check_b)
        self.auto = W.QCheckBox("Check when the app opens and every 6 hours, and ask me about new ones")
        self.auto.setChecked(settings.get("check_games") is not False)
        self.auto.toggled.connect(self.set_auto)
        bar.addWidget(self.auto)
        bar.addStretch(1)
        col.addLayout(bar)
        self.table = W.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Server (tick to update on schedule)", "Installed", "Latest", "State"])
        self.table.setSelectionMode(W.QTableWidget.NoSelection)
        self.table.setFocusPolicy(QtCore.Qt.NoFocus)
        self.table.setEditTriggers(W.QTableWidget.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        for i in range(3):
            head.setSectionResizeMode(i, W.QHeaderView.ResizeToContents)
        head.setSectionResizeMode(3, W.QHeaderView.Stretch)
        self.table.itemChanged.connect(lambda _: self.buttons())
        col.addWidget(self.table, 3)
        col.addWidget(self._schedule())
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono", placeholderText="Updates are listed here.")
        col.addWidget(W.QLabel("History"))
        col.addWidget(self.out, 1)
        self.fill_schedule()
        self.show_history()

    def _schedule(self):
        box = W.QGroupBox("Schedule")
        col = W.QVBoxLayout(box)
        row = W.QHBoxLayout()
        self.on = W.QCheckBox("Update the ticked servers")
        self.day = W.QComboBox()
        self.day.addItem("every day", None)
        for i, name in enumerate(auto_update.DAYS):
            self.day.addItem(f"every {name}", i)
        self.time = W.QTimeEdit(displayFormat="HH:mm")
        self.time.setMinimumHeight(28)
        self.save_b = W.QPushButton("Save schedule", clicked=self.save)
        for w in (self.on, self.day, W.QLabel("at"), self.time):
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(self.save_b)
        col.addLayout(row)
        self.wait = W.QCheckBox("Wait up to 2 hours for people to stop playing, otherwise try again next time")
        col.addWidget(self.wait)
        self.test = W.QCheckBox("See whether each server works after its update, and go back to the old version if it doesn't")
        self.test.setToolTip("The app waits up to 15 minutes for the server to answer. If it keeps stopping or no longer answers, the old "
                             "version and the backup made before the update are put back, and you get an alert.")
        col.addWidget(self.test)
        col.addWidget(W.QLabel("Works while this app is closed, as long as you're signed in to Windows. Running servers are "
                               "restarted, stopped ones stay stopped. Servers that can't say who's online don't wait. The worlds are "
                               "always backed up first. Modded Minecraft servers get their modpack's newest version from "
                               "CurseForge, which needs the CurseForge API key on their Modpack tab.",
                               objectName="muted", wordWrap=True))
        for signal in (self.on.toggled, self.day.currentIndexChanged, self.time.timeChanged, self.wait.toggled, self.test.toggled):
            signal.connect(lambda _: self.buttons())
        return box

    # ---- checking ----
    def servers(self):
        """The servers the schedule can update: Steam games, and Minecraft servers with a modpack."""
        return [s for s in self.win.servers if auto_update.can_schedule(s)]

    def old(self):
        """Steam games with a new build. A new modpack version is installed on the server's Modpack tab."""
        return [s for s in self.servers() if auto_update.can_check(s) and auto_update.is_old(s, self.latest.get(s.id)) and not auto_update.is_held(s)]

    def begin(self):
        """Automatic checks, unless they're turned off."""
        timer = QtCore.QTimer(self, interval=EVERY)
        timer.timeout.connect(self.check_quietly)
        timer.start()
        self.check_quietly()

    def check_quietly(self):
        if settings.get("check_games") is not False and self.servers():
            self.check(ask=True)

    def check(self, ask=False):
        if self.checking:
            return
        self.checking, servers = True, self.servers()
        self.refresh()

        def work():
            try:
                result = auto_update.latest([s for s in servers if auto_update.can_check(s)]), ""
            except Exception as e:
                result = {}, str(e) or type(e).__name__
            releases = []
            for s in servers:
                try:
                    if not auto_update.is_pack(s) and vanilla.is_vanilla(s):
                        releases = releases or vanilla.releases()
                        result[0][s.id] = releases[0][0]
                        continue
                    if auto_update.is_pack(s) and curseforge.key():
                        result[0][s.id] = auto_update.latest_pack(s).version
                    elif not auto_update.is_pack(s) and paper.is_paper(s):
                        build = auto_update.latest_paper(s)
                        if build:
                            result[0][s.id] = f"{build.version} build {build.build}"
                except Exception:
                    pass  # shown as not known
            try:
                self.checked.emit(*result, ask)
                self.heard.emit(news.find(list(self.win.servers))[0])
            except Exception:
                pass  # the app was closed meanwhile, or that couldn't be found out
        threading.Thread(target=work, daemon=True).start()

    def show_news(self, found):
        self.news.setText("\n".join(text for _, _, text in found))
        self.news.setVisible(bool(found))

    def show_result(self, latest, error, ask):
        self.checking, self.error = False, error
        self.latest.update(latest)
        if not error:
            self.state.setText(f"Checked at {QtCore.QTime.currentTime().toString('HH:mm')}.")
        self.win.redraw()
        self.refresh()
        if ask and not error:
            self.ask_about_new()

    def ask_about_new(self):
        """Asks once about each new build, and not about servers the schedule looks after."""
        plan, told = auto_update.schedule(), settings.get("asked_builds") or {}
        new = [s for s in self.old() if told.get(s.id) != self.latest[s.id] and not (plan["on"] and s.id in plan["servers"])
               and not s.in_steam]
        if not new:
            return
        if W.QApplication.activeModalWidget() or self.win.job or self.win.download:
            return QtCore.QTimer.singleShot(60000, self.ask_about_new)
        try:
            settings.put("asked_builds", {**told, **{s.id: self.latest[s.id] for s in new}})
        except (OSError, settings.SettingsError):
            pass
        self.offer(new)

    def offer(self, servers):
        """Asks, then updates these servers one after the other."""
        if not servers or self.win.job or self.win.download:
            return
        snaps = (self.win.last or {}).get("servers", {})
        lines = []
        for s in servers:
            snap = snaps.get(s.id) or {}
            names = snap.get("players") or []
            online = snap.get("online") or len(names)
            lines.append(s.name + (f" (running, {online} online)" if online else " (running)" if snap.get("running") else ""))
        title = f"Update {servers[0].name}?" if len(servers) == 1 else f"Update {len(servers)} servers?"
        text = "A new version is available for:\n\n" + "\n".join(lines) + (
            "\n\nRunning servers are stopped, which disconnects anyone playing, and started again when they're done. Worlds "
            "may not open in an older version afterwards. Players may have to update their game too.")
        if not self.win.ask(title, text, "Update now", "Not now"):
            return
        self.win.show_page(self)
        self.out.clear()
        self.win.run_job("Updating games", lambda report: auto_update.update_all(servers, dict(self.latest), report),
                         self.out.appendPlainText, done=self.show_history, can_cancel=True)

    # ---- schedule ----
    def set_auto(self, on):
        self._put("check_games", on)

    def _put(self, key, value):
        try:
            settings.put(key, value)
        except (OSError, settings.SettingsError) as e:
            W.QMessageBox.warning(self, "Not saved", str(e))

    def fill_schedule(self):
        plan = auto_update.schedule()
        self.on.setChecked(bool(plan["on"]))
        self.day.setCurrentIndex(max(0, self.day.findData(plan["day"])))
        self.time.setTime(QtCore.QTime.fromString(plan["time"], "HH:mm"))
        self.wait.setChecked(bool(plan["wait"]))
        self.test.setChecked(bool(plan["test"]))

    def ticked(self):
        if self.rows is None:
            return auto_update.schedule()["servers"]
        cells = [self.table.item(r, 0) for r in range(self.table.rowCount())]
        return [c.data(QtCore.Qt.UserRole) for c in cells if c.checkState() == QtCore.Qt.Checked]

    def plan(self):
        return {"on": self.on.isChecked(), "day": self.day.currentData(), "time": self.time.time().toString("HH:mm"),
                "wait": self.wait.isChecked(), "test": self.test.isChecked(), "servers": self.ticked()}

    def changed(self):
        old = auto_update.schedule()
        new = self.plan()
        known = {s.id for s in self.servers()}
        return any(old[k] != new[k] for k in ("on", "day", "time", "wait", "test")) or (
            set(old["servers"]) & known != set(new["servers"]))

    def save(self):
        plan = self.plan()
        if plan["on"] and not plan["servers"]:
            return W.QMessageBox.information(self, "No servers ticked", "Tick the servers to update in the list first.")
        self.win.run_job("Saving the schedule", lambda _: auto_update.save_schedule(plan), done=self.buttons)

    # ---- refresh ----
    def show_history(self):
        self.out.setPlainText("\n".join(auto_update.history()))
        self.out.verticalScrollBar().setValue(self.out.verticalScrollBar().maximum())

    def showEvent(self, event):
        super().showEvent(event)
        if not self.win.job:
            self.show_history()

    def refresh(self):
        if self.checking:
            self.state.setText("Checking with Steam…")
        elif self.error:
            self.state.setText(f"Couldn't check: {self.error}")
        rows = []
        for s in self.servers():
            if auto_update.is_pack(s):
                have, new = auto_update.pack_version(s), self.latest.get(s.id)
                state = ("Modpack: needs a CurseForge API key to check" if not curseforge.key() else "" if not new else
                         "Modpack update available" if new != have else "Up to date")
                rows.append((s.id, s.name, have, new or "", state, True))
                continue
            if s.d.get("loader"):
                rows.append((s.id, s.name, "", "", "Only its mods, if that's on on its Mods tab", True))
                continue
            have_vanilla = vanilla.installed(s)
            if have_vanilla:
                have, new = have_vanilla["version"], self.latest.get(s.id)
                state = "" if not new else "New Minecraft release" if new != have else "Up to date"
                rows.append((s.id, s.name, have, new or "", state, True))
                continue
            have_paper = paper.installed(s)
            if have_paper:
                have, new = auto_update.paper_label(have_paper), self.latest.get(s.id)
                state = "" if not new else "Paper update available" if new != have else "Up to date"
                rows.append((s.id, s.name, have, new or "", state, True))
                continue
            have, new = s.installed_build(), self.latest.get(s.id)
            branch = f" ({have['branch']})" if have and have["branch"] != "public" else ""
            held = auto_update.is_held(s)
            state = ("Not installed through SteamCMD" if not have else "Looked after by Steam" if s.in_steam else
                     f"Held at this build{' (update available)' if new and have['build'] != new else ''}" if held else
                     "" if not new else "Update available" if have["build"] != new else "Up to date")
            rows.append((s.id, s.name, have["build"] + branch if have and have["build"] else "", new or "", state,
                         bool(have) and not s.in_steam))
        if rows != self.rows:
            ticked = self.ticked()
            self.rows = rows
            self.table.blockSignals(True)
            self.table.setRowCount(len(rows))
            for r, (key, name, have, new, state, can) in enumerate(rows):
                cells = [W.QTableWidgetItem(t) for t in (name, have, new, state)]
                cells[0].setData(QtCore.Qt.UserRole, key)
                cells[0].setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsUserCheckable if can else QtCore.Qt.NoItemFlags)
                cells[0].setCheckState(QtCore.Qt.Checked if can and key in ticked else QtCore.Qt.Unchecked)
                for c, cell in enumerate(cells):
                    self.table.setItem(r, c, cell)
            self.table.blockSignals(False)
        self.buttons()

    def buttons(self):
        free, old = not self.win.job and not self.win.download, self.old()
        self.check_b.setEnabled(free and not self.checking)
        self.all_b.setEnabled(free and bool(old))
        self.all_b.setText(f"Update {len(old)} server{'s' if len(old) != 1 else ''}…" if old else "Update all…")
        moved = auto_update.moved()
        self.alert.setVisible(moved)
        self.save_b.setEnabled(not self.win.job and (moved or self.changed()))
        item = self.win.nav_item(self)
        if item:
            item.setText(f"Game updates ({len(old)})" if old else "Game updates")
