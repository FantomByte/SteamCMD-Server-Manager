"""The page under Settings that installs and updates Java."""
from PyQt5 import QtCore, QtWidgets as W

from . import java, minecraft_new
from .servers import ServerError


class JavaPage(W.QWidget):
    def __init__(self, window):
        super().__init__(objectName="page")
        self.win, self.found, self.newest, self.needed, self.problem, self.checked = window, [], {}, None, "", False
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 18)
        layout.addWidget(W.QLabel("Java", objectName="title"))
        layout.addWidget(W.QLabel("Minecraft servers run on Java. The app installs Eclipse Temurin, a free Java from Adoptium.",
                                  objectName="muted", wordWrap=True))
        self.state = W.QLabel(wordWrap=True)
        layout.addWidget(self.state)
        self.table = W.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Java", "Newest", "Folder", ""])
        self.table.setSelectionBehavior(W.QTableWidget.SelectRows)
        self.table.setSelectionMode(W.QTableWidget.SingleSelection)
        self.table.setEditTriggers(W.QTableWidget.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(130)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(QtCore.Qt.ElideMiddle)
        head = self.table.horizontalHeader()
        head.setHighlightSections(False)
        head.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        for c in range(4):
            head.setSectionResizeMode(c, W.QHeaderView.Stretch if c == 2 else W.QHeaderView.ResizeToContents)
        self.table.itemSelectionChanged.connect(self.refresh)
        layout.addWidget(self.table, 1)
        row = W.QHBoxLayout()
        self.update_b = W.QPushButton("Update…", clicked=self.update_it)
        self.use_b = W.QPushButton("Use for servers", clicked=self.use)
        self.check_b = W.QPushButton("Check for updates", clicked=self.check)
        self.install_b = W.QPushButton("Install Java…", clicked=self.install)
        for b in (self.update_b, self.use_b, self.check_b):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.install_b)
        layout.addLayout(row)
        layout.addWidget(W.QLabel(
            "An update stays in the same folder, so start scripts and services keep working. Servers running on it are stopped while "
            "it's replaced, then started again. Java from other makers isn't updated here.", objectName="muted", wordWrap=True))
        self.out = W.QPlainTextEdit(readOnly=True, objectName="mono", placeholderText="Progress appears here.")
        self.out.setMinimumHeight(90)
        layout.addWidget(self.out, 1)
        self.running = self.major = None

    def showEvent(self, event):
        super().showEvent(event)
        if not self.checked:
            self.look()
            if not self.win.job:
                self.check()

    def look(self):
        """What's on this PC, without asking anyone."""
        self.found, self.running = java.installed(), java.current()
        self.major = minecraft_new.java_major(self.running)
        self.fill()

    def fill(self):
        chosen, rows = self.chosen(), []
        for j in self.found:
            new = self.newest.get((j.major, j.kind))
            newer = bool(new and new.version > j.version)
            notes = ["Used by servers"] if java.is_current(j) else []
            notes += ["Update available" if newer else "Up to date"] if new else []
            rows.append((f"{java.label(j.version)} ({j.kind})", new.label if new else "", j.folder, ", ".join(notes)))
        if self.running and not any(java.is_current(j) for j in self.found):
            rows.append((f"Java {self.major or '?'}", "", self.running, "Used by servers, from another maker"))
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                item = W.QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(r, c, item)
        if self.found:
            self.table.selectRow(self.found.index(chosen) if chosen in self.found else 0)
        self.table.blockSignals(False)
        need = self.needed
        old = bool(self.running and need and (self.major or 0) < need)
        other = old and any(j.major >= need for j in self.found)
        self.state.setText(
            "Java isn't installed, or Windows can't find it. Minecraft servers can't run without it." if not self.running else
            f"Servers run on Java {self.major}. Ones that need a newer Java get the closest one below when the app starts or "
            "updates them." if other else
            f"Servers run on Java {self.major}, and the newest Minecraft needs Java {need}." if need and (self.major or 0) < need else
            f"Servers run on Java {self.major}, which is new enough for every Minecraft version." if need else
            f"Servers run on Java {self.major}.")
        self.state.setObjectName("warning" if not self.running or old and not other else "")
        self.state.style().unpolish(self.state)
        self.state.style().polish(self.state)
        if self.problem:
            self.state.setText(f"{self.state.text()} {self.problem}")
        self.refresh()

    def chosen(self):
        row = self.table.currentRow()
        return self.found[row] if 0 <= row < len(self.found) else None

    def refresh(self):
        free, j = not (self.win.job or self.win.download), self.chosen()
        new = self.newest.get((j.major, j.kind)) if j else None
        self.update_b.setEnabled(bool(free and new and new.version > j.version))
        self.use_b.setEnabled(bool(free and j and not java.is_current(j)))
        self.check_b.setEnabled(free)
        need = self.needed
        self.install_b.setText(f"Install Java {need}…" if need else "Install Java…")
        self.install_b.setEnabled(bool(free and need and not any(k.major == need for k in self.found)))

    def check(self):
        self.checked, result = True, {}

        def work(_):
            result["found"] = java.installed()
            newest, problem = {}, ""
            try:
                result["needed"] = java.wanted()
            except ServerError as e:
                problem = str(e)
            for j in result["found"]:
                try:
                    newest[j.major, j.kind] = java.latest(j.major, j.kind)
                except ServerError as e:
                    problem = str(e)
            result.update(newest=newest, problem=problem)

        def done():
            self.newest, self.problem = result["newest"], result["problem"]
            self.needed = result.get("needed") or self.needed
            self.look()
        self.win.run_job("Checking for Java updates", work, done=done)

    def run(self, title, work):
        self.out.clear()

        def after():
            self.look()
            self.check()
        self.win.run_job(title, work, self.out.appendPlainText, done=after, failed=self.look)

    def install(self):
        need = self.needed
        text = f"Eclipse Temurin Java {need} for the whole PC, downloaded from Adoptium. Servers use it from then on."
        if self.running:
            text += (f" Now they run on Java {self.major}, which stays installed. Servers for older Minecraft versions with mods "
                     "may not work on a newer Java.")
        if self.win.ask(f"Install Java {need}?", text, "Install"):
            self.run(f"Installing Java {need}", lambda report: java.install(need, report))

    def update_it(self):
        j = self.chosen()
        new, servers = self.newest[j.major, j.kind], list(self.win.servers)
        mine, others = java.running_on(j, servers)
        if others:
            return W.QMessageBox.information(self, "Not now", "Other programs are using this Java. Close them first: " + ", ".join(others))
        text = f"From {java.label(j.version)}, in the same folder."
        if mine:
            text += (f"\n\nThese servers are stopped for it, and started again afterwards: {', '.join(s.name for s in mine)}. "
                     "Anyone who's playing is disconnected. Windows may ask for permission several times.")
        if self.win.ask(f"Update Java {j.major} to {new.label}?", text, "Update"):
            self.run(f"Updating Java {j.major}", lambda report: java.update(j, servers, report))

    def use(self):
        j = self.chosen()
        if self.win.ask(f"Run servers on Java {j.major}?", "This puts it first on this PC's PATH, so other programs that look for Java there "
                        "use it too. Servers change over the next time they start. For ones that run as a Windows service, restart "
                        "Windows first.", "Use it"):
            self.run(f"Changing to Java {j.major}", lambda _: java.use(j))
