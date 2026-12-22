"""Main window."""
import datetime
import json
import os
import ssl
import subprocess
import sys
import threading
import time
import traceback
import winreg

from PyQt5 import QtCore, QtGui, QtWidgets as W

from . import (__version__, accounts, art, auto_update, backups, cancel, clone, configs, disks, paper, paths, services, settings, sidebar, status,
               steamcmd, vanilla)
from .account_fields import AccountFields, change_account
from .add_page import AddPage, ServerDialog, pick_nssm
from .alerts_page import AlertsPage
from .cloud_page import CloudPage
from .worlds_tab import WorldsTab
from .backups_tab import BackupsTab
from .care_tab import CareTab
from .discord_page import DiscordPage
from .history_tab import HistoryTab
from .loader_tab import LoaderTab
from .modrinth_tab import ModrinthTab
from .api_page import ApiPage
from .config_form import ConfigForm
from .servers import BASE, ServerError, game_for, load_games, load_servers, make_server
from .steamcmd_page import SteamCmdPage
from .java_page import JavaPage
from .modpack_tab import ModpackTab
from .paper_tab import PaperTab
from .vanilla_tab import VanillaTab
from .mods_page import ModsPage
from .schedule_page import SchedulePage
from .clone_dialog import CopyDialog
from .flow import FlowLayout
from .server_tabs import BuildBox, CommandBox, PlayersTab, ReachDialog, wants_players_tab
from . import builds, history, loaders, memory, modrinth, remote, worlds
from .portal_page import PortalPage
from .settings_page import SettingsPage
from . import startup
from .status_page import StatusPage
from .update_dialog import UpdateButton
from .updates_page import UpdatesPage

LIGHT = dict(bg="#f4f5f6", panel="#ffffff", text="#1c2226", muted="#5c6870", line="#d5dade", accent="#1f6f78",
             accent_text="#ffffff", select="#dcebed", warn_bg="#fdf0d5", warn_text="#6b4700")
DARK = dict(bg="#171b1e", panel="#20262a", text="#e6eaec", muted="#9aa7ae", line="#364047", accent="#57b3bd",
            accent_text="#0d1517", select="#29434a", warn_bg="#40331a", warn_text="#f3d9a4")
STATE_COLORS = {"Running": "#2e9e5b", "Starting": "#d08a1d", "Stopped": "#8b969c", "Paused": "#d08a1d"}


def theme():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return LIGHT if winreg.QueryValueEx(k, "AppsUseLightTheme")[0] else DARK
    except OSError:
        return LIGHT


STYLE = """
* {{ font-family: 'Segoe UI'; font-size: 10pt; color: {text}; }}
QMainWindow, QDialog, QMessageBox, QWidget#page {{ background: {bg}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
QWidget#side {{ background: {panel}; border-right: 1px solid {line}; }}
QListWidget#nav, QTreeWidget#nav {{ background: transparent; border: none; outline: none; show-decoration-selected: 0; }}
QListWidget#nav::item, QTreeWidget#nav::item {{ padding: 9px 4px; border-radius: 5px; }}
QListWidget#nav::item {{ padding-left: 10px; }}
QListWidget#nav::item:selected, QTreeWidget#nav::item:selected {{ background: {select}; color: {text}; }}
QTreeWidget#nav::branch, QTreeWidget#nav::branch:selected {{ background: transparent; }}
QSplitter#sides::handle {{ background: {line}; }}
QSplitter#sides::handle:hover {{ background: {accent}; }}
QLabel#title {{ font-size: 19pt; font-weight: 600; }}
QLabel#muted {{ color: {muted}; font-size: 9pt; }}
QLabel#warning {{ background: {warn_bg}; color: {warn_text}; padding: 9px 12px; border-radius: 5px; }}
QGroupBox {{ background: {panel}; border: 1px solid {line}; border-radius: 6px; margin-top: 26px; padding: 12px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 2px; padding: 0 0 5px 0; font-weight: 600; }}
QPushButton {{ background: {panel}; border: 1px solid {line}; border-radius: 5px; padding: 6px 14px; }}
QPushButton:hover {{ border-color: {accent}; }}
QPushButton:focus {{ border: 1px solid {accent}; }}
QPushButton:disabled {{ color: {muted}; background: {bg}; }}
QPushButton#primary:enabled {{ background: {accent}; color: {accent_text}; border-color: {accent}; }}
QLineEdit, QPlainTextEdit {{ background: {panel}; border: 1px solid {line};
    border-radius: 4px; padding: 5px 7px; selection-background-color: {accent}; selection-color: {accent_text}; }}
QLineEdit:focus {{ border-color: {accent}; }}
QComboBox, QSpinBox, QDoubleSpinBox {{ min-height: 26px; }}
QComboBox QAbstractItemView {{ background: {panel}; selection-background-color: {select}; selection-color: {text}; }}
QTabWidget::pane {{ border: none; border-top: 1px solid {line}; }}
QTabBar::tab {{ padding: 9px 14px; background: transparent; color: {muted}; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {text}; border-bottom-color: {accent}; }}
QTableWidget {{ background: {panel}; border: 1px solid {line}; border-radius: 6px; outline: none;
    selection-background-color: {select}; selection-color: {text}; }}
QTableWidget::item {{ padding: 4px 8px; }}
QHeaderView::section {{ background: {panel}; color: {muted}; border: none; border-bottom: 1px solid {line};
    padding: 7px 8px; }}
QPlainTextEdit#mono {{ font-family: Consolas; font-size: 9pt; }}
QScrollBar {{ background: transparent; border: none; }}
QScrollBar:vertical {{ width: 11px; }}
QScrollBar:horizontal {{ height: 11px; }}
QScrollBar::handle {{ background: {line}; border-radius: 4px; margin: 2px; }}
QScrollBar::handle:vertical {{ min-height: 30px; }}
QScrollBar::handle:horizontal {{ min-width: 30px; }}
QScrollBar::handle:hover {{ background: {muted}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QStatusBar {{ background: {panel}; border-top: 1px solid {line}; }}
QToolTip {{ background: {panel}; color: {text}; border: 1px solid {line}; }}
"""


def dot(color):
    pix = QtGui.QPixmap(24, 24)
    pix.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setBrush(QtGui.QColor(color))
    p.setPen(QtCore.Qt.NoPen)
    p.drawEllipse(6, 6, 12, 12)
    p.end()
    return QtGui.QIcon(pix)


def app_icon():
    pix = QtGui.QPixmap(64, 64)
    pix.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setPen(QtCore.Qt.NoPen)
    for y in (8, 26, 44):
        p.setBrush(QtGui.QColor("#1f6f78"))
        p.drawRoundedRect(6, y, 52, 14, 4, 4)
        p.setBrush(QtGui.QColor("#8fe3b4"))
        p.drawEllipse(46, y + 4, 6, 6)
    p.end()
    return QtGui.QIcon(pix)


def duration(seconds):
    minutes = int(seconds // 60)
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


def open_path(path):
    if os.path.exists(path):
        os.startfile(path)


def status_text(status):
    return status.replace("_", " ").capitalize()


class Poller(QtCore.QThread):
    """Reads server and service state in the background, so the window never stalls."""
    ready = QtCore.pyqtSignal(object)

    def __init__(self, servers):
        super().__init__()
        self.servers = servers
        self.wake = QtCore.QSemaphore()
        self.stopping = False

    def run(self):
        while not self.stopping:
            try:
                found = services.list_services()
                self.ready.emit({"services": found, "servers": {s.id: s.snapshot(found) for s in self.servers}})
            except Exception as e:
                self.ready.emit({"error": f"Couldn't read the current state: {e}"})
            self.wake.tryAcquire(1, 2000)

    def stop(self):
        self.stopping = True
        self.wake.release()
        self.wait(5000)


class Job(QtCore.QThread):
    progress = QtCore.pyqtSignal(str)
    finished_ok = QtCore.pyqtSignal()
    failed = QtCore.pyqtSignal(str)
    cancelled = QtCore.pyqtSignal(str, bool)  # what came of it, and whether that needs attention

    def __init__(self, work, title="", can_cancel=False):
        super().__init__()
        self.work, self.token = work, cancel.Token(title) if can_cancel else None

    def run(self):
        try:
            with cancel.using(self.token):
                self.work(self.progress.emit)
        except cancel.Cancelled as e:
            self.cancelled.emit(str(e), e.stays_off)
        except Exception as e:
            self.failed.emit(str(e) or type(e).__name__)
        else:
            self.finished_ok.emit()


class ScriptDialog(W.QDialog):
    def __init__(self, parent, path, backups):
        super().__init__(parent)
        self.path, self.backups = path, backups
        self.setWindowTitle(os.path.basename(path))
        self.resize(820, 520)
        text, self.enc, self.newline = configs.read_script(path)
        layout = W.QVBoxLayout(self)
        layout.addWidget(W.QLabel(path, objectName="muted"))
        self.edit = W.QPlainTextEdit(text, objectName="mono", lineWrapMode=W.QPlainTextEdit.NoWrap)
        layout.addWidget(self.edit, 1)
        layout.addWidget(W.QLabel("Changes take effect the next time the service starts. "
                                  "The previous version is kept in the backups folder.", objectName="muted"))
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Save | W.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def save(self):
        try:
            configs.write_script(self.path, self.edit.toPlainText(), self.enc, self.newline, self.backups)
        except (OSError, UnicodeEncodeError) as e:
            W.QMessageBox.warning(self, "Script not saved", str(e))
        else:
            self.accept()


class NewServiceDialog(W.QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("New service")
        self.setMinimumWidth(560)
        form = W.QFormLayout(self)
        self.name = W.QLineEdit()
        self.app = W.QLineEdit()
        browse = W.QPushButton("Browse…", clicked=self.browse)
        row = W.QHBoxLayout()
        row.addWidget(self.app, 1)
        row.addWidget(browse)
        self.folder = W.QLineEdit()
        self.args = W.QLineEdit()
        self.start = start_combo("auto")
        for label, w in (("Name", self.name), ("Program or script", row), ("Run in folder", self.folder),
                         ("Arguments", self.args), ("Startup", self.start)):
            form.addRow(label, w)
        self.account = AccountFields(form)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Ok | W.QDialogButtonBox.Cancel)
        buttons.button(W.QDialogButtonBox.Ok).setText("Create service")
        buttons.accepted.connect(self.check)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def browse(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "Choose a program or script", self.folder.text(),
                                                "Programs and scripts (*.exe *.bat *.cmd)")
        if path:
            path = os.path.normpath(path)
            self.app.setText(path)
            self.folder.setText(os.path.dirname(path))
            if not self.name.text():
                self.name.setText(os.path.basename(os.path.dirname(path)))

    def check(self):
        name = self.name.text().strip()
        if not name or "/" in name or "\\" in name:
            problem = "Enter a service name without slashes."
        elif not os.path.isfile(self.app.text()):
            problem = "That program or script doesn't exist."
        elif not os.path.isdir(self.folder.text()):
            problem = "That folder doesn't exist."
        elif self.account.problem():
            problem = self.account.problem()
        else:
            return self.accept()
        W.QMessageBox.warning(self, "Check the details", problem)


def start_combo(current):
    box = W.QComboBox()
    for key, label in services.START_LABELS.items():
        box.addItem(label, key)
    box.setCurrentIndex(box.findData(current))
    return box


class ServicesPage(W.QWidget):
    def __init__(self, window):
        super().__init__(objectName="page")
        self.win, self.items, self.running_names = window, [], set()
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 18)
        layout.addWidget(W.QLabel("All services", objectName="title"))
        layout.addWidget(W.QLabel("Everything on this PC that runs through NSSM.", objectName="muted"))
        bar = W.QHBoxLayout()
        self.start_b = W.QPushButton("Start", clicked=lambda: self.act("start"))
        self.stop_b = W.QPushButton("Stop", clicked=lambda: self.act("stop"))
        self.restart_b = W.QPushButton("Restart", clicked=lambda: self.act("restart"))
        self.mode = W.QPushButton("Startup")
        menu = W.QMenu(self.mode)
        for key, label in services.START_LABELS.items():
            menu.addAction(label, lambda k=key: self.set_start(k))
        self.mode.setMenu(menu)
        self.script_b = W.QPushButton("Edit script", clicked=self.edit_script)
        self.folder_b = W.QPushButton("Open folder", clicked=lambda: open_path(self.current()["directory"]))
        self.remove_b = W.QPushButton("Remove", clicked=self.remove)
        new = W.QPushButton("New service…", clicked=self.create)
        self.account_b = W.QPushButton("Account…", clicked=self.set_account)
        for b in (self.start_b, self.stop_b, self.restart_b, self.mode, self.account_b, self.script_b, self.folder_b, self.remove_b):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(new)
        layout.addLayout(bar)
        self.table = W.QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Service", "Status", "Startup", "Account", "Runs"])
        self.table.setSelectionBehavior(W.QTableWidget.SelectRows)
        self.table.setSelectionMode(W.QTableWidget.SingleSelection)
        self.table.setEditTriggers(W.QTableWidget.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        for i in range(4):
            head.setSectionResizeMode(i, W.QHeaderView.ResizeToContents)
        head.setSectionResizeMode(4, W.QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self.buttons)
        layout.addWidget(self.table, 1)
        self.buttons()

    def current(self):
        row = self.table.currentRow()
        return self.items[row] if self.table.selectedItems() and row < len(self.items) else None

    def refresh(self, items):
        items = sorted(items, key=lambda s: (s["status"] != "running", s["display"].lower()))
        if items != self.items:
            selected = self.current()
            self.items = items
            self.table.blockSignals(True)
            self.table.clearSelection()
            self.table.setRowCount(len(items))
            for r, s in enumerate(items):
                state = status_text(s["status"])
                cells = [s["display"], state, services.START_LABELS[s["start"]],
                         accounts.label(s["account"]), s["application"]]
                for c, text in enumerate(cells):
                    cell = W.QTableWidgetItem(text)
                    cell.setToolTip(text)
                    if c == 1:
                        cell.setIcon(dot(STATE_COLORS.get(state, "#d08a1d")))
                    self.table.setItem(r, c, cell)
                if selected and s["name"] == selected["name"]:
                    self.table.selectRow(r)
            self.table.blockSignals(False)
        self.buttons()

    def buttons(self):
        s = self.current()
        free = bool(s) and not self.win.job
        self.start_b.setEnabled(free and s["status"] == "stopped")
        self.stop_b.setEnabled(free and s["status"] in ("running", "paused"))
        self.restart_b.setEnabled(free and s["status"] == "running")
        self.mode.setEnabled(free)
        self.remove_b.setEnabled(free and s["status"] == "stopped")
        self.account_b.setEnabled(free and s["status"] == "stopped")
        self.account_b.setToolTip("Which Windows account it runs as. Stop it first." if s and s["status"] != "stopped" else
                                  "Which Windows account it runs as.")
        self.script_b.setEnabled(bool(s) and s["application"].lower().endswith((".bat", ".cmd")))
        self.folder_b.setEnabled(bool(s))

    def act(self, what):
        s = self.current()
        name, ops = s["name"], []
        if what == "start":
            enable = services.needs_enabling(s, self.items)
        owner = next((v for v in self.win.servers if v.find_service([s])), None)
        if what == "start":
            if owner and owner.process():
                return W.QMessageBox.information(self, "Already running",
                                                 f"{owner.name} is already running outside its service. Stop it first.")
            if enable:
                if not self.win.ask("Start a disabled service?", services.enable_question(s, enable),
                                    "Set to Manual and start"):
                    return
                ops += [{"op": "set_start", "name": n, "start": "demand"} for n in enable]
        else:
            also = ", ".join(services.running_dependents(name, self.items))
            extra = f"\n\nThis also {what}s {also}, which depends on it." if also else ""
            if not self.win.ask(f"{what.capitalize()} {s['display']}?",
                                "Anyone connected will be disconnected." + extra, what.capitalize()):
                return
            ops.append({"op": "stop", "name": name, "timeout": 120})
        if what != "stop":
            ops.append({"op": "start", "name": name})
        if what == "restart":
            ops += [{"op": "start", "name": n} for n in services.running_dependents(name, self.items)]
        verb = {"start": "Starting", "stop": "Stopping", "restart": "Restarting"}[what]
        self.win.run_job(f"{verb} {s['display']}", lambda _: services.change(ops))

    def set_start(self, key):
        s = self.current()
        self.win.run_job(f"Changing startup for {s['display']}",
                         lambda _: services.change([{"op": "set_start", "name": s["name"], "start": key}]))

    def set_account(self):
        s = self.current()
        change_account(self.win, s, next((v for v in self.win.servers if v.find_service([s])), None))

    def edit_script(self):
        path = self.current()["application"]
        try:
            ScriptDialog(self, path, os.path.join(BASE, "backups", "scripts")).exec_()
        except OSError as e:
            W.QMessageBox.warning(self, "Script couldn't be opened", str(e))

    def remove(self):
        self.win.remove_service(self.current())

    def create(self):
        nssm = pick_nssm(self.win)
        d = nssm and NewServiceDialog(self)
        if d and d.exec_():
            op = {"op": "install", "nssm": nssm, "name": d.name.text().strip(),
                  "application": d.app.text(), "directory": d.folder.text(), "arguments": d.args.text(),
                  "start": d.start.currentData(), "account": d.account.account()}
            password = d.account.password()
            self.win.run_job(f"Creating {op['name']}", lambda _: services.change_as(op, password))


class ServerPage(W.QWidget):
    def __init__(self, window, server):
        super().__init__(objectName="page")
        self.win, self.server, self.snap = window, server, None
        self.log_seen, self.log_file = 0, None
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 18)
        head = W.QHBoxLayout()
        head.setSpacing(16)
        self.brand, self.picture = window.brand(server), W.QLabel()
        head.addWidget(self.picture, 0, QtCore.Qt.AlignTop)
        self.setStyleSheet(art.style(art.color_of(self.brand, server.name), theme()["bg"]))
        self.show_art()
        names = W.QVBoxLayout()
        names.addWidget(W.QLabel(server.name, objectName="title"))
        self.status = W.QLabel("Checking…", objectName="muted", wordWrap=True)
        names.addWidget(self.status)
        head.addLayout(names, 1)
        self.start_b = W.QPushButton("Start", objectName="primary", clicked=self.start)
        self.stop_b = W.QPushButton("Stop", clicked=self.stop)
        self.restart_b = W.QPushButton("Restart", clicked=self.restart)
        for b in (self.start_b, self.stop_b, self.restart_b):
            head.addWidget(b, 0, QtCore.Qt.AlignTop)
        layout.addLayout(head)
        self.tabs = W.QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.tabs.addTab(self._overview(), "Overview")
        self.forms = []
        for c in server.configs:
            form = ConfigForm(server, c)
            form.save_requested.connect(lambda f=form: self.save(f))
            self.forms.append(form)
            self.tabs.addTab(form, c.title)
        self.api_page = ApiPage(window, server) if server.api else None
        if self.api_page:
            self.tabs.addTab(self.api_page, "In-game settings")
        self.command_box = CommandBox(server, self, tall=not server.log) if remote.can_command(server) else None
        if server.log:
            self.tabs.addTab(self._log(), "Log")
        elif self.command_box:
            console = W.QWidget()
            inner = W.QVBoxLayout(console)
            inner.setContentsMargins(0, 12, 0, 0)
            inner.addWidget(self.command_box)
            self.tabs.addTab(console, "Console")
        self.players_tab = PlayersTab(window, server, self) if wants_players_tab(server) else None
        if self.players_tab:
            self.tabs.addTab(self.players_tab, "Players")
        self.mods_page = ModsPage(window, server, self) if server.d.get("mods") else None
        if self.mods_page:
            self.tabs.addTab(self.mods_page, "Mods")
        self.modpack_tab = (ModpackTab(window, server, self) if server.d.get("engine") == "minecraft" and not server.d.get("loader") and
                            os.path.isdir(os.path.join(server.dir, "mods")) else None)
        if self.modpack_tab:
            self.tabs.addTab(self.modpack_tab, "Modpack")
        self.paper_tab = (PaperTab(window, server, self) if not self.modpack_tab and server.d.get("engine") == "minecraft"
                          and paper.is_paper(server) else None)
        if self.paper_tab:
            self.tabs.addTab(self.paper_tab, "Paper")
        self.vanilla_tab = (VanillaTab(window, server, self) if not self.modpack_tab and not self.paper_tab and
                            server.d.get("engine") == "minecraft" and vanilla.is_vanilla(server) else None)
        if self.vanilla_tab:
            self.tabs.addTab(self.vanilla_tab, "Minecraft")
        have = loaders.installed(server)
        self.loader_tab = LoaderTab(window, server, self, have) if have else None
        if have:
            self.tabs.addTab(self.loader_tab, loaders.NAMES[have["loader"]])
        kind = modrinth.kind(server)
        self.modrinth_tab = ModrinthTab(window, server, self, kind) if kind else None
        if kind:
            self.tabs.addTab(self.modrinth_tab, "Plugins" if kind.loader == "paper" else "Mods")
        self.history_tab = HistoryTab(window, server, theme())
        self.tabs.addTab(self.history_tab, "History")
        self.backups_tab = BackupsTab(window, server, self)
        self.tabs.addTab(self.backups_tab, "Backups")
        self.worlds_tab = WorldsTab(window, server, self) if worlds.can(server) else None
        if self.worlds_tab:
            self.tabs.insertTab(self.tabs.indexOf(self.backups_tab), self.worlds_tab, "Worlds")
        self.care_tab = CareTab(window, server)
        self.tabs.addTab(self.care_tab, "Automation")
        self.tabs.addTab(self._service(), "Service")
        if server.d.get("steam_app_id"):
            self.tabs.addTab(self._update(), "Update")
        self.tabs.currentChanged.connect(lambda _: self.show_log())
        self.set_buttons()

    def show_art(self):
        self.brand = self.win.brand(self.server)
        self.picture.setPixmap(art.header(self.brand, self.server.name, self.devicePixelRatioF()))

    # ---- overview ----
    def _overview(self):
        page = W.QWidget()
        col = W.QVBoxLayout(page)
        col.setContentsMargins(0, 12, 0, 0)
        self.alert = W.QLabel(objectName="warning", wordWrap=True)
        self.alert.hide()
        col.addWidget(self.alert)
        box = W.QGroupBox("Details")
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(24)
        self.facts = []
        for item in self.server.d.get("overview", []):
            row = W.QHBoxLayout()
            row.setSpacing(14)
            value = W.QLabel("")
            value.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            row.addWidget(value)
            copy = None
            if item.get("copy"):
                copy = W.QPushButton("Copy")
                copy.clicked.connect(lambda _, v=value, n=item["label"]: self.copy(v.text(), n))
                row.addWidget(copy)
            row.addStretch(1)
            label = W.QLabel(item["label"])
            label.setMinimumWidth(130)
            form.addRow(label, row)
            self.facts.append((item, label, value, copy))
        col.addWidget(box)
        box.setVisible(bool(self.facts))
        log = self.server.log
        self.counts_players = bool(self.server.d.get("count_players"))
        self.tracks_players = not self.counts_players and (not log or "custom" in self.server.d or bool(log.player_re or log.left_re))
        players = W.QGroupBox("Players online" if self.tracks_players or self.counts_players else "Joined since the server started")
        pl = W.QVBoxLayout(players)
        self.players = W.QLabel("", wordWrap=True, textFormat=QtCore.Qt.PlainText)
        pl.addWidget(self.players)
        col.addWidget(players)
        row = FlowLayout()
        row.addWidget(W.QPushButton("Open server folder", clicked=lambda: open_path(self.server.dir)))
        row.addWidget(W.QPushButton("Open settings backups", clicked=self.open_backups))
        for item in self.server.d.get("folders", []):
            if item.get("saves"):  # wherever its settings say its saves are
                row.addWidget(W.QPushButton(item["label"], clicked=lambda: open_path(backups.usual_folders(self.server)[0])))
                continue
            path = os.path.join(self.server.dir, os.path.expandvars(item["path"]))
            row.addWidget(W.QPushButton(item["label"], clicked=lambda _, p=path: open_path(p)))
        if self.server.d.get("edit_script"):
            row.addWidget(W.QPushButton("Edit start script", clicked=self.edit_script))
        if self.server.d.get("reach"):
            row.addWidget(W.QPushButton("Can players reach it?", clicked=lambda: ReachDialog(self.win, self.server).exec_()))
        row.addWidget(W.QPushButton("Make a copy…", clicked=lambda: self.win.copy_server(self.server)))
        row.addWidget(W.QPushButton("App settings…", clicked=lambda: self.win.edit_server(self.server)))
        row.addWidget(W.QPushButton("Remove from app", clicked=lambda: self.win.drop_server(self.server)))
        col.addLayout(row)
        col.addStretch(1)
        return page

    def edit_script(self):
        path = os.path.join(self.server.dir, self.server.d["edit_script"])
        try:
            ScriptDialog(self, path, os.path.join(BASE, "backups", "scripts")).exec_()
        except OSError as e:
            W.QMessageBox.warning(self, "Script couldn't be opened", str(e))

    def open_backups(self):
        os.makedirs(self.server.backups, exist_ok=True)
        open_path(self.server.backups)

    def copy(self, text, name):
        W.QApplication.clipboard().setText(text)
        self.win.statusBar().showMessage(f"{name} copied", 3000)

    def fill_overview(self):
        loaded, alerts = {}, []
        for c in self.server.configs:
            if "path" in c.spec and c.files():
                try:
                    values, _ = c.load(c.files()[0])
                    alerts += c.problems(values) + c.notices(c.files()[0])
                    loaded[c.id] = {f["id"]: f.get("default") if values[f["id"]] is None else values[f["id"]]
                                    for f in c.fields}
                except (configs.ConfigError, OSError) as e:
                    alerts.append(str(e))
        for item, label, value, copy in self.facts:
            v = loaded.get(item.get("config"), {})
            try:
                if item.get("from_log"):
                    text = self.server.log.facts.get(item["label"], "Unknown until the server has run")
                else:
                    text = item["template"].format(**v) if v else "Not created yet"
            except KeyError:
                text = "Not set"
            show = not item.get("when") or bool(v.get(item["when"]))
            value.setText(text or "Not set")
            for w in (label, value, copy):
                if w:
                    w.setVisible(show)
        if not self.snap["installed"]:
            alerts.insert(0, f"The server program wasn't found at {self.server.exe}")
        elif self.server.missing_script():
            alerts.insert(0, self.server.missing_script())
        self.alert.setText("\n".join(alerts))
        self.alert.setVisible(bool(alerts))
        names = self.snap["players" if self.tracks_players else "joined"]
        nobody = "Nobody is connected." if self.tracks_players else "Nobody yet."
        nobody = self.snap.get("players_unknown") or nobody
        text = "\n".join(names) if names else nobody if self.snap["running"] else "The server is stopped."
        if names and not self.tracks_players:
            text += "\n\nThe log doesn't say when people leave, so some of them may have gone."
        if self.counts_players and self.snap["running"]:
            n = self.snap["online"]
            text = (f"{n} player{'s' if n != 1 else ''} connected. This server doesn't share their names with the app."
                    if n else "Nobody is connected.")
        self.players.setText(text)

    # ---- log ----
    def _log(self):
        page = W.QWidget()
        col = W.QVBoxLayout(page)
        col.setContentsMargins(0, 12, 0, 0)
        row = W.QHBoxLayout()
        self.filter = W.QLineEdit(placeholderText="Show lines containing…", clearButtonEnabled=True)
        self.important = W.QCheckBox("Key events only")
        self.important.setChecked(True)
        self.filter.textChanged.connect(lambda: self.show_log(True))
        self.important.toggled.connect(lambda: self.show_log(True))
        row.addWidget(self.filter, 1)
        row.addWidget(self.important)
        row.addWidget(W.QPushButton("Open log folder",
                                    clicked=lambda: open_path(os.path.dirname(self.server.log.path))))
        col.addLayout(row)
        self.log_view = W.QPlainTextEdit(readOnly=True, objectName="mono", lineWrapMode=W.QPlainTextEdit.NoWrap,
                                         maximumBlockCount=5000)
        col.addWidget(self.log_view, 1)
        if self.server.d["log"].get("note"):
            col.addWidget(W.QLabel(self.server.d["log"]["note"], objectName="muted"))
        if self.command_box:
            col.addWidget(self.command_box)
        self.log_page = page
        return page

    def show_log(self, everything=False):
        log = self.server.log
        if not log or self.tabs.currentWidget() is not self.log_page:
            return
        key = self.important.isChecked()
        lines = list(log.key_lines if key else log.lines)
        total = log.key_total if key else log.total
        if everything or log.file_id != self.log_file or total < self.log_seen:
            self.log_view.clear()
            self.log_seen, self.log_file = 0, log.file_id
        new = min(total - self.log_seen, len(lines))
        self.log_seen = total
        if not new:
            return
        needle = self.filter.text().lower()
        keep = [x for x in lines[-new:] if needle in x.lower()]
        if keep:
            bar = self.log_view.verticalScrollBar()
            at_end = bar.value() >= bar.maximum() - 2
            self.log_view.appendPlainText("\n".join(keep))
            if at_end:
                bar.setValue(bar.maximum())

    # ---- service ----
    def _service(self):
        page = W.QWidget()
        col = W.QVBoxLayout(page)
        col.setContentsMargins(0, 12, 0, 0)
        self.svc_new = W.QGroupBox("Run as a Windows service")
        new = W.QFormLayout(self.svc_new)
        spec = self.server.d.get("service", {})
        new.addRow(W.QLabel("A service starts with Windows, keeps running when nobody is signed in, and restarts the "
                            "server if it crashes.", wordWrap=True))
        self.svc_name = W.QLineEdit(spec.get("name", self.server.name))
        self.svc_start = start_combo("auto")
        new.addRow("Service name", self.svc_name)
        new.addRow("Startup", self.svc_start)
        self.svc_account = AccountFields(new, self.server)
        if spec.get("note"):
            new.addRow(W.QLabel(spec["note"], objectName="muted", wordWrap=True))
        self.can_create = spec.get("create", True)
        self.svc_create = W.QPushButton("Create service", objectName="primary", clicked=self.create_service)
        new.addRow("", self._left(self.svc_create))
        col.addWidget(self.svc_new)
        self.svc_box = W.QGroupBox("Windows service")
        form = W.QFormLayout(self.svc_box)
        self.svc_info = W.QLabel("", wordWrap=True)
        self.svc_mode = start_combo("auto")
        self.svc_mode.activated.connect(self.change_start)
        self.svc_remove = W.QPushButton("Remove service",
                                        clicked=lambda: self.win.remove_service(self.snap["service"]))
        form.addRow(self.svc_info)
        self.wait_note = W.QLabel(objectName="warning", wordWrap=True)
        self.wait_fix = W.QPushButton(f"Allow {self.server.stop_timeout} seconds", clicked=self.fix_wait)
        form.addRow(self.wait_note)
        form.addRow("", self._left(self.wait_fix))
        form.addRow("Startup", self.svc_mode)
        self.svc_who = W.QLabel("", textFormat=QtCore.Qt.PlainText)
        self.svc_who_b = W.QPushButton("Change account…", clicked=self.change_account)
        who = W.QHBoxLayout()
        who.addWidget(self.svc_who)
        who.addWidget(self.svc_who_b)
        who.addStretch(1)
        form.addRow("Runs as", who)
        form.addRow("", self._left(self.svc_remove))
        col.addWidget(self.svc_box)
        col.addStretch(1)
        self.svc_box.hide()
        return page

    @staticmethod
    def _left(widget):
        row = W.QHBoxLayout()
        row.addWidget(widget)
        row.addStretch(1)
        return row

    def create_service(self):
        d, s = self.server.d, self.server
        name = self.svc_name.text().strip()
        if not name or "/" in name or "\\" in name:
            return W.QMessageBox.warning(self, "Check the name", "Enter a service name without slashes.")
        if self.svc_account.problem():
            return W.QMessageBox.warning(self, "Check the account", self.svc_account.problem())
        nssm = pick_nssm(self.win)
        if not nssm:
            return
        op = {"op": "install", "nssm": nssm, "name": name, "account": self.svc_account.account(), "application": s.exe if s.modded else s.script or s.exe,
              "directory": s.dir, "arguments": "" if s.script and not s.modded else s.command_line,
              "description": d.get("service", {}).get("description"), "start": self.svc_start.currentData(),
              "stop_timeout": None if s.console else s.stop_timeout, "stop_method": s.stop_method, "priority": "ABOVE_NORMAL_PRIORITY_CLASS"}
        password = self.svc_account.password()
        self.win.run_job(f"Creating the {name} service", lambda _: services.change_as(op, password), done=self.svc_account.clear)

    def fix_wait(self):
        s = self.snap["service"]
        op = {"op": "set_stop_wait", "name": s["name"], "nssm": s["nssm"], "seconds": self.server.stop_timeout,
              "stop_method": self.server.stop_method}
        self.win.run_job("Changing the shutdown wait", lambda _: services.change([op]))

    def change_start(self):
        op = {"op": "set_start", "name": self.snap["service"]["name"], "start": self.svc_mode.currentData()}
        self.win.run_job("Changing startup", lambda _: services.change([op]))

    def change_account(self):
        change_account(self.win, self.snap["service"], self.server)

    def fill_service(self):
        s = self.snap["service"]
        self.svc_new.setVisible(not s)
        self.svc_box.setVisible(bool(s))
        self.svc_create.setEnabled(self.can_create and not self.win.job)
        if s:
            text = f"{s['display']}: {status_text(s['status']).lower()}\nRuns {s['application']} {s['arguments']}"
            if self.snap["running"] and s["status"] == "stopped":
                text += ("\n\nThe server is running on its own right now, not through the service. "
                         "Restart it to switch over.")
            self.svc_info.setText(text)
            wait = s["stop_wait"][services.STOP_SETTINGS[self.server.stop_method]]
            short = wait < self.server.stop_timeout * 1000 and not self.server.console
            self.wait_note.setText(f"NSSM gives this server {wait / 1000:g} seconds to save and close before "
                                   "ending it by force. A longer wait protects your save. It applies from the next "
                                   "time the service starts, and stopping may then take that long.")
            note = self.server.d.get("service", {}).get("stop_note")
            if note:
                self.wait_note.setText(note)
            self.wait_note.setVisible(short or bool(note))
            self.wait_fix.setVisible(short)
            self.wait_fix.setEnabled(not self.win.job)
            if not self.svc_mode.view().isVisible() and not self.win.job:
                self.svc_mode.setCurrentIndex(self.svc_mode.findData(s["start"]))
            self.svc_mode.setEnabled(not self.win.job)
            self.svc_who.setText(accounts.label(s["account"]))
            for b in (self.svc_remove, self.svc_who_b):
                b.setEnabled(not self.win.job and s["status"] == "stopped")
            self.svc_who_b.setToolTip("" if s["status"] == "stopped" else "Stop the server first.")

    # ---- update ----
    def _update(self):
        page = W.QWidget()
        col = W.QVBoxLayout(page)
        col.setContentsMargins(0, 12, 0, 0)
        self.build = W.QLabel("")
        col.addWidget(self.build)
        row = W.QHBoxLayout()
        self.update_b = W.QPushButton("Update", objectName="primary", clicked=self.update_server)
        self.validate = W.QCheckBox("Check all files (slower, repairs damage)")
        self.validate.setChecked(True)
        self.branch = None
        if self.server.d.get("branches"):
            self.branch = W.QComboBox()
            for key, label in self.server.d["branches"]:
                self.branch.addItem(label, key)
            self.branch_set = False
            row.addWidget(W.QLabel("Version"))
            row.addWidget(self.branch)
        row.addWidget(self.update_b)
        row.addWidget(self.validate)
        row.addStretch(1)
        col.addLayout(row)
        self.build_box = BuildBox(self.win, self.server, self)
        col.addWidget(self.build_box)
        self.update_out = W.QPlainTextEdit(readOnly=True, objectName="mono",
                                           placeholderText="SteamCMD's output appears here, mostly once it finishes.")
        col.addWidget(self.update_out, 1)
        return page

    def update_server(self):
        """Looks for a new build first, then asks."""
        exe = steamcmd.find()
        if not os.path.isfile(exe):
            return W.QMessageBox.warning(self, "SteamCMD not found", f"There's no file at {exe}. Install it, or "
                                         "choose where it is, on the SteamCMD page.")
        if self.server.in_steam and not self.win.ask(
                "Update it with SteamCMD?", "This server is in a Steam library. If you installed it with Steam, update it "
                "there instead, or Steam may lose track of it.", "Update with SteamCMD"):
            return
        if auto_update.is_held(self.server):
            if not self.win.ask("Stop holding it?", f"{self.server.name} is held at build {builds.held(self.server)}. "
                                "Updating lets it go, so it's updated as usual from then on.", "Let it go and continue"):
                return
            builds.hold(self.server, False)
        branch = self.branch.currentData() if self.branch else None
        now = self.snap["build"] and self.snap["build"]["branch"]
        if branch and now and branch != now:
            if self.win.ask(f"Switch to {self.branch.currentText()}?", "Everyone who plays has to switch their game to the "
                            "same version. Saves from a newer version may not open in an older one, so back up your saves "
                            "first.", "Switch version") and self.may_interrupt():
                self.run_update(exe, branch)
            return
        found = {}

        def work(_):
            try:
                found.update(auto_update.latest([self.server]))
            except steamcmd.SteamCmdError as e:
                found["error"] = str(e)
        self.win.run_job(f"Checking for {self.server.name} updates", work,
                         done=lambda: self.offer_update(exe, branch, found))

    def offer_update(self, exe, branch, found):
        new, have = found.get(self.server.id), self.snap["build"]
        if new:
            self.win.updates_page.latest[self.server.id] = new
            self.win.redraw()
        if new and have and have["build"] == new:
            title, text = "It's already up to date", "Update anyway to check its files and repair any that are damaged?"
            action = "Check the files"
        elif new:
            title, action = f"An update is available for {self.server.name}", "Update now"
            text = (f"Installed: build {have['build']}\nLatest: build {new}\n\nWorlds may not open in an older version "
                    "afterwards, and players may have to update their game too.")
        else:
            title, action = "Update without checking?", "Update"
            text = found.get("error") or "Steam doesn't say which build is the latest for this server."
        if self.snap["running"]:
            text += f"\n\n{self.who_is_on()} It starts again when the update finishes."
        if self.win.ask(title, text, action):
            self.run_update(exe, branch)

    def may_interrupt(self):
        return not self.snap["running"] or self.confirm_interrupt("Update", "It starts again when the update finishes.")

    def run_update(self, exe, branch):
        self.update_out.clear()
        s, validate = self.server, self.validate.isChecked()

        def work(report):
            s.update_and_restart(exe, validate, report, branch)
        self.win.run_job(f"Updating {s.name}", work, self.update_out.appendPlainText, can_cancel=True)

    # ---- actions ----
    def who_is_on(self):
        names = self.snap["players"]
        if not self.tracks_players:
            online = self.snap.get("online")
            if online is not None:
                return (f"{online} player{'s' if online != 1 else ''} will be disconnected." if online
                        else "Nobody is connected right now.")
            joined = self.snap["joined"]
            return ("Anyone still connected will be disconnected. Joined since it started: " + ", ".join(joined) + "."
                    if joined else "Nobody has joined since it started.")
        return (f"{len(names)} player{'s' if len(names) > 1 else ''} will be disconnected: {', '.join(names)}."
                if names else "Anyone connected will be disconnected." if self.snap.get("players_unknown")
                else "Nobody is connected right now.")

    def confirm_interrupt(self, verb, detail=""):
        return self.win.ask(f"{verb} {self.server.name}?", f"{self.who_is_on()} {detail}".strip(), verb)

    def start(self):
        service = self.snap["service"]
        enable = services.needs_enabling(service, self.win.last["services"]) if service else []
        if enable and not self.win.ask("Start a disabled service?", services.enable_question(service, enable),
                                       "Set to Manual and start"):
            return
        short = memory.shortage(self.server, self.win.servers, self.win.last["servers"])
        if short and not self.win.ask(f"Start {self.server.name} with little memory free?", memory.explain(self.server, short) +
                                      " Stop another server first, or start it anyway.", "Start anyway"):
            return
        self.win.run_job(f"Starting {self.server.name}", lambda _: self.server.start())

    def stop(self):
        if self.confirm_interrupt("Stop"):
            self.win.run_job(f"Stopping {self.server.name}", lambda _: self.server.stop())

    def restart(self):
        if self.confirm_interrupt("Restart"):
            def work(_):
                self.server.stop()
                self.server.start()
            self.win.run_job(f"Restarting {self.server.name}", work)

    def save(self, form):
        changes, s = form.changes(), self.server
        if not (changes or form.is_new) or form.problems():
            return
        if self.snap["running"] and not self.confirm_interrupt("Restart", "Your changes are saved while it's stopped."):
            return

        def work(_):
            was_running = bool(s.process())
            if was_running:
                s.stop()
            try:
                s.save_config(form.config, form.path, changes)
            finally:
                if was_running:
                    s.start()
        self.win.run_job("Saving settings", work, done=form.reload)

    # ---- refresh ----
    def set_buttons(self):
        ok = self.snap is not None and not self.win.job and self.snap["installed"]
        running = ok and self.snap["running"]
        service = self.snap and self.snap["service"]
        self.start_b.setEnabled(bool(ok and not running))
        # A service can be up (or crash-looping) while the game itself isn't.
        self.stop_b.setEnabled(bool(running or (ok and service and service["status"] in ("running", "paused"))))
        self.restart_b.setEnabled(bool(running))

    def refresh(self, snap):
        self.snap = snap
        bits = [snap["state"]]
        if snap["running"]:
            service = snap["service"]
            bits = [f"{snap['state']} for {duration(time.time() - snap['started'])}",
                    *([] if snap.get("players_unknown") else
                      [f"{snap.get('online') if snap.get('online') is not None else len(snap['players'])} online"] if self.tracks_players else
                      [f"{snap['online']} online"] if snap.get("online") is not None else []), f"{snap['memory'] / 2**30:.1f} GB memory",
                    f"{snap['cpu']:.0f}% CPU",
                    "as a service" if service and service["status"] == "running" else "not as a service"]
        self.status.setText("  ·  ".join(bits))
        self.fill_overview()
        self.fill_service()
        for f in self.forms:
            f.set_state(snap["running"], bool(self.win.job))
        if self.api_page:
            self.api_page.set_state(snap["api"], bool(self.win.job))
        if self.mods_page and (self.mods_page.isVisible() or not self.win.job):
            self.mods_page.refresh()
        if self.modpack_tab:
            self.modpack_tab.refresh()
        if self.paper_tab:
            self.paper_tab.refresh()
        if self.vanilla_tab:
            self.vanilla_tab.refresh()
        self.backups_tab.buttons()
        if self.worlds_tab:
            self.worlds_tab.buttons()
        self.care_tab.refresh(snap)
        for tab in (self.modrinth_tab, self.loader_tab):
            if tab:
                tab.buttons()
        if self.command_box:
            self.command_box.buttons()
        if self.players_tab:
            self.players_tab.refresh(snap)
        if self.server.d.get("steam_app_id"):
            b = snap["build"]
            when = datetime.datetime.fromtimestamp(b["updated"]).strftime("%d %B %Y, %H:%M") if b else ""
            if self.branch and b and not self.branch_set:
                if self.branch.findData(b["branch"]) < 0:
                    self.branch.addItem(b["branch"], b["branch"])
                self.branch.setCurrentIndex(self.branch.findData(b["branch"]))
                self.branch_set = True
            branch = f" ({self.branch.itemText(self.branch.findData(b['branch']))})" if self.branch and b else ""
            old = auto_update.is_old(self.server, self.win.updates_page.latest.get(self.server.id))
            held = auto_update.is_held(self.server)
            self.build.setText((f"Installed build {b['build']}{branch}, updated {when}" if b else
                                "Not installed through SteamCMD") + ("  ·  Held at this build" if held else "") +
                               ("  ·  Update available" if old else ""))
            self.build_box.refresh()
            self.tabs.setTabText(self.tabs.count() - 1, "Update available" if old else "Update")
            self.update_b.setEnabled(not self.win.job and not self.win.download)
        self.show_log()
        self.set_buttons()


class Working(W.QWidget):
    """What can be cancelled right now, each with a button: this window's work, and what runs in the background."""

    def __init__(self, win):
        super().__init__()
        self.win, self.shown = win, None
        self.row = W.QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 6, 0)
        self.hide()

    def found(self):
        """[(key, title, whether it was asked to stop, what asks)]"""
        mine = [(j.token, j.token.title, j.token.event.is_set(), j.token.ask) for j in (self.win.job, self.win.download)
                if j and j.token and j is not self.win.add_page.own]
        return mine + [(note, title, asked, lambda n=note: cancel.ask_other(n)) for note, title, asked in cancel.others()]

    def refresh(self):
        found = self.found()
        look = [f[:3] for f in found]
        if look == self.shown:
            return
        self.shown = look
        while self.row.count():
            old = self.row.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        for _, title, asked, ask in found:
            self.row.addWidget(W.QLabel(title, textFormat=QtCore.Qt.PlainText))
            b = W.QPushButton("Cancelling…" if asked else "Cancel", enabled=not asked)
            b.setToolTip("It stops at the next point where that's safe." if asked else f"Cancel: {title}")
            b.clicked.connect(lambda _=False, a=ask: self.press(a))
            self.row.addWidget(b)
        self.setVisible(bool(found))

    def press(self, ask):
        try:
            ask()
        except OSError:
            pass  # it has just finished
        self.refresh()


class Window(W.QMainWindow):
    space_seen = QtCore.pyqtSignal(object)  # drives that are low, from another thread

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Server Manager {__version__}")
        self.setWindowIcon(app_icon())
        self.resize(1120, 780)
        self.setMinimumSize(900, 560)
        self.job = self.download = None
        self.last, self.quitting, self.tray_icon, self.told_tray = None, False, None, False
        self.games, errors = load_games()
        self.servers, more = load_servers(self.games)
        errors += more
        root = W.QWidget(objectName="page")
        self.setCentralWidget(root)
        row = W.QHBoxLayout(root)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.sides = W.QSplitter(QtCore.Qt.Horizontal, objectName="sides", childrenCollapsible=False, handleWidth=3)
        row.addWidget(self.sides)
        side = W.QWidget(objectName="side")
        side.setMinimumWidth(sidebar.NARROWEST)
        side.setMaximumWidth(sidebar.WIDEST)
        col = W.QVBoxLayout(side)
        col.setContentsMargins(10, 16, 10, 12)
        self.icons, self.brands, self.edge = {}, {}, theme()["panel"]
        self.tree = sidebar.ServerTree()
        self.tree.setToolTip("Drag servers to change their order. Right-click for folders.")
        self.tree.chosen.connect(lambda i: self._show(self.pages[i]))
        self.tree.changed.connect(self.save_sidebar)
        col.addWidget(self.tree, 1)
        self.nav = W.QListWidget(objectName="nav")
        self.nav.setIconSize(QtCore.QSize(26, 26))
        self.nav.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.nav_pages = []
        col.addWidget(self.nav)
        if services.is_admin():
            col.addWidget(W.QLabel("Running as administrator", objectName="muted"))
        else:
            b = W.QPushButton("Run as administrator", clicked=self.relaunch)
            b.setToolTip("Without this, Windows asks for permission each time you change a service.")
            col.addWidget(b)
        self.update_button = UpdateButton(self)
        col.addWidget(self.update_button)
        self.sides.addWidget(side)
        self.stack = W.QStackedWidget()
        self.stack.setMinimumWidth(600)  # its pages ask for more than they need, which would leave no room for the sidebar
        self.sides.addWidget(self.stack)
        self.sides.setStretchFactor(1, 1)
        self.sized = False
        self.sides.splitterMoved.connect(lambda *_: self.width_timer.start())
        self.width_timer = QtCore.QTimer(self, singleShot=True, interval=600, timeout=self.save_width)
        self.pages = {}
        for s in self.servers:
            self.pages[s.id] = page = ServerPage(self, s)
            self.stack.addWidget(page)
        self.tree.build(sidebar.saved_layout([s.id for s in self.servers]), {s.id: s.name for s in self.servers},
                        {s.id: self.icon(s, "Stopped") for s in self.servers})
        self.services_page = ServicesPage(self)
        self.updates_page = UpdatesPage(self)
        self.schedule_page = SchedulePage(self)
        self.alerts_page = AlertsPage(self)
        self.cloud_page = CloudPage(self)
        self.status_page = StatusPage(self)
        self.portal_page = PortalPage(self)
        self.discord_page = DiscordPage(self)
        self.steamcmd_page, self.java_page = SteamCmdPage(self), JavaPage(self)
        self.add_page = AddPage(self)
        self.settings_page = SettingsPage(self, [("SteamCMD", self.steamcmd_page), ("Java", self.java_page), ("Alerts", self.alerts_page), ("Cloud backups", self.cloud_page),
                                                 ("Uptime Kuma", self.status_page), ("Web portal", self.portal_page),
                                                 ("Discord", self.discord_page)])
        for page, name in ((self.services_page, "All services"), (self.updates_page, "Game updates"),
                           (self.schedule_page, "Backups and restarts"), (self.add_page, "Add a server"),
                           (self.settings_page, "Settings")):
            self.nav.addItem(name)
            self.nav_pages.append(page)
            self.stack.addWidget(page)
        self.nav.setFixedHeight(sum(self.nav.sizeHintForRow(r) for r in range(self.nav.count())) + 4)
        self.nav.currentRowChanged.connect(lambda r: r >= 0 and self._show(self.nav_pages[r]))
        first = sidebar.order(self.tree.layout())
        self.show_page(self.pages[first[0]] if first else self.add_page)
        self.art = art.Loader()
        self.art.ready.connect(self.new_art)
        self.working = Working(self)
        self.low_space = W.QLabel(objectName="warning")
        self.low_space.setToolTip("Backups, updates and saving worlds fail when a drive is full. The limit is set under Settings, Alerts.")
        self.low_space.hide()
        self.statusBar().addPermanentWidget(self.low_space)
        self.statusBar().addPermanentWidget(self.working)
        self.looking_at_space = False
        self.space_seen.connect(self.show_space)
        self.space_timer = QtCore.QTimer(self, interval=disks.EVERY * 1000, timeout=self.check_space)
        self.poller = Poller(self.servers)
        self.poller.ready.connect(self.refresh)
        self.poller.start()
        self.apply_tray()
        if errors:
            QtCore.QTimer.singleShot(0, lambda: W.QMessageBox.warning(
                self, "Some servers couldn't be loaded", "\n".join(errors)))

    def brand(self, server):
        """The server's brand, worked out once: a Minecraft server's depends on its files."""
        if server.id not in self.brands:
            self.brands[server.id] = art.brand_of(server)
        return self.brands[server.id]

    def icon(self, server, state):
        brand = self.brand(server)
        key = server.id, server.name, art.ident(brand), STATE_COLORS.get(state, "#d08a1d")
        if key not in self.icons:
            self.icons[key] = art.icon(brand, server.name, key[3], self.edge)
        return self.icons[key]

    def load_art(self):
        self.brands.clear()
        self.art.load([self.brand(s) for s in self.servers])
        self.new_art("")

    def new_art(self, _):
        self.icons.clear()
        for page in self.pages.values():
            page.show_art()
        self.redraw()

    def relaunch(self):
        try:
            services.run_elevated(["--replacing"], wait=False)
        except services.Cancelled:
            return
        except services.ServiceError as e:
            W.QMessageBox.warning(self, "Not restarted", str(e))
            return
        self.quit_app()

    # ---- the notification area ----
    def apply_tray(self):
        """Shows or hides the icon in the notification area, as the settings say."""
        want = startup.tray_on() and W.QSystemTrayIcon.isSystemTrayAvailable()
        if want and not self.tray_icon:
            self.tray_icon = W.QSystemTrayIcon(self.windowIcon(), self)
            self.tray_menu = W.QMenu(self)
            self.tray_icon.setContextMenu(self.tray_menu)
            self.tray_icon.activated.connect(self.tray_clicked)
            self.fill_tray()
            self.tray_icon.show()
        elif not want and self.tray_icon:
            self.tray_icon.hide()
            self.tray_icon.deleteLater()
            self.tray_icon = None
            if not self.isVisible():
                self.bring_back()

    def tray_clicked(self, reason):
        if reason in (W.QSystemTrayIcon.Trigger, W.QSystemTrayIcon.DoubleClick):
            self.bring_back()

    def bring_back(self):
        if self.isMinimized() or not self.isVisible():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def fill_tray(self):
        """The icon's menu: the window, each server and how it is, and quitting."""
        if not self.tray_icon:
            return
        snaps = (self.last or {}).get("servers", {})
        states = [(s, snaps.get(s.id, {}).get("state", "…")) for s in self.servers]
        running = sum(1 for s in self.servers if snaps.get(s.id, {}).get("running"))
        self.tray_icon.setToolTip(f"{paths.NAME}\n{running} of {len(self.servers)} servers running")
        menu = self.tray_menu
        if menu.isVisible():
            return  # it's open: it's brought up to date next time
        menu.clear()
        menu.addAction(f"Open {paths.NAME}", self.bring_back)
        menu.addSeparator()
        for s, state in states:
            act = menu.addAction(self.icon(s, state), f"{s.name}  ·  {state}")
            act.triggered.connect(lambda _=False, i=s.id: (self.bring_back(), self.show_page(self.pages[i])))
        menu.addSeparator()
        menu.addAction("Quit", self.quit_app)

    def quit_app(self):
        """Closes the app for good, rather than to the notification area."""
        self.quitting = True
        if not self.close():
            self.quitting = False

    def ask(self, title, text, action, no="Cancel"):
        box = W.QMessageBox(W.QMessageBox.Question, title, f"{title}\n\n{text}", parent=self)
        yes = box.addButton(action, W.QMessageBox.AcceptRole)
        box.setDefaultButton(box.addButton(no, W.QMessageBox.RejectRole))
        box.exec_()
        return box.clickedButton() is yes

    # ---- the list of servers ----
    def _show(self, page):
        """Shows a page, and marks it in the sidebar and nowhere else."""
        self.stack.setCurrentWidget(page)
        server = next((i for i, p in self.pages.items() if p is page), None)
        if server:
            self.nav.blockSignals(True)
            self.nav.setCurrentRow(-1)
            self.nav.blockSignals(False)
        else:
            self.tree.unchoose()

    def show_page(self, page):
        server = next((i for i, p in self.pages.items() if p is page), None)
        if server:
            self.tree.choose(server)
        elif self.settings_page.holds(page):
            self.settings_page.open(page)
            page = self.settings_page
        if page in self.nav_pages:
            self.nav.setCurrentRow(self.nav_pages.index(page))
        self._show(page)

    def nav_item(self, page):
        """The sidebar's line for one of the app's own pages."""
        return self.nav.item(self.nav_pages.index(page)) if page in self.nav_pages else None

    def save_sidebar(self):
        try:
            settings.put(sidebar.KEY, self.tree.layout())
        except (OSError, settings.SettingsError) as e:
            self.statusBar().showMessage(f"The sidebar's order couldn't be saved: {e}", 8000)

    def save_width(self):
        try:
            settings.put(sidebar.WIDTH_KEY, self.sides.sizes()[0])
        except (OSError, settings.SettingsError):
            pass  # only a preference

    def _take_out(self, server_id, keep_place=False):
        """Takes a server's page out of the window. Returns where it was in the list of servers, or None."""
        row = next((i for i, s in enumerate(self.servers) if s.id == server_id), None)
        if row is not None:
            page = self.pages.pop(server_id)
            self.servers = self.servers[:row] + self.servers[row + 1:]
            if not keep_place:
                self.tree.take(server_id)
            self.stack.removeWidget(page)
            page.deleteLater()
        return row

    def put_server(self, entry, show=True):
        """Saves a new or changed server and shows it. Returns whether that worked."""
        try:
            server = make_server(game_for(self.games, entry), entry)
            settings.put_server(entry)
        except (OSError, settings.SettingsError, configs.ConfigError, ServerError) as e:
            W.QMessageBox.warning(self, "Not saved", str(e))
            return False
        current = self.stack.currentWidget()
        old = self.pages.get(server.id)
        row = self._take_out(server.id, keep_place=True)
        row = len(self.servers) if row is None else row
        self.servers = self.servers[:row] + [server] + self.servers[row:]
        self.pages[server.id] = page = ServerPage(self, server)
        self.stack.insertWidget(row, page)
        self.tree.put(server.id, server.name, self.icon(server, "Stopped"))
        self._after_change(page if show or current is old else current)
        self.load_art()
        return True

    def _after_change(self, page):
        self.poller.servers = self.servers
        self.show_page(page)
        self.poller.wake.release()
        self.redraw()

    def edit_server(self, server):
        page = self.pages[server.id]
        if self.job or any(f.changes() for f in page.forms):
            return W.QMessageBox.information(self, "Not now", "Save or discard your changes to this server first."
                                             if not self.job else "Wait for the current step to finish first.")
        entry = next((e for e in settings.servers() if e.get("id") == server.id), None)
        if entry:
            dialog = ServerDialog(self, game_for(self.games, entry), {**entry, "name": server.name}, adding=False)
            if dialog.exec_():
                self.put_server(dialog.entry)

    def copy_server(self, server):
        """A test copy of a server on other ports, or a fresh one set up like it."""
        if self.job:
            return W.QMessageBox.information(self, "Not now", "Wait for the current step to finish first.")
        entry = next((e for e in settings.servers() if e.get("id") == server.id), None)
        why = clone.refusal(server)
        if why or not entry:
            return W.QMessageBox.information(self, "Can't make a copy", why or "Save the server's settings first.")
        others = [s for s in self.servers if s.id != server.id]
        dialog = CopyDialog(self, server, others)
        if not dialog.exec_():
            return
        name, folder, move_by, world = dialog.choices()
        game, made = game_for(self.games, entry), {}

        def work(report):
            made["entry"], made["notes"] = clone.make_copy(game, server, entry, name, folder, move_by, world, report)

        def done():
            if self.put_server(made["entry"]):
                text = f"{name} is in {folder}. Check its settings, then start it."
                W.QMessageBox.information(self, "Copy made", "\n\n".join([text] + made["notes"]))
        self.run_job(f"Copying {server.name}", work, report=lambda m: self.statusBar().showMessage(m), done=done)

    def drop_server(self, server):
        if self.job:
            return
        if self.ask(f"Remove {server.name} from the app?", "The server itself, its worlds and its service stay as they "
                    "are. You can add it again at any time.", "Remove from app"):
            try:
                settings.remove_server(server.id)
            except (OSError, settings.SettingsError) as e:
                return W.QMessageBox.warning(self, "Not removed", str(e))
            history.forget(server.id)
            order = sidebar.order(self.tree.layout())
            at = order.index(server.id)
            self._take_out(server.id)
            rest = [i for i in order if i != server.id]
            self._after_change(self.pages[rest[min(at, len(rest) - 1)]] if rest else self.add_page)

    def remove_service(self, s):
        if self.ask(f"Remove the {s['display']} service?", "The server's files and saves stay where they are. "
                    "To get the service back you'd have to create it again.", "Remove service"):
            op = {"op": "remove", "name": s["name"], "nssm": s["nssm"]}
            self.run_job(f"Removing {s['display']}", lambda _: services.change([op]))

    def run_job(self, title, work, report=None, done=None, background=False, failed=None, can_cancel=False):
        """Runs one thing at a time. A long download goes in the background, so servers can still be used. With can_cancel,
        there's a Cancel button at the bottom of the window meanwhile."""
        slot = "download" if background else "job"
        if getattr(self, slot):
            return
        job = Job(work, title, can_cancel)
        setattr(self, slot, job)
        self.statusBar().showMessage(title + "…")
        if report:
            job.progress.connect(report)

        def end(message, error=None, cancelled=None):
            job.wait()
            setattr(self, slot, None)
            self.statusBar().showMessage(message, 8000)
            if done and not error and cancelled is None:
                done()
            self.redraw()
            self.check_space()
            self.poller.wake.release()
            if cancelled is not None:
                text, serious = cancelled
                if report:
                    report(text)
                if serious:
                    W.QMessageBox.warning(self, title, text)
                if failed or done:
                    (failed or done)()
            if error:
                W.QMessageBox.warning(self, title, error)
                if failed:
                    failed()
        job.finished_ok.connect(lambda: end(f"{title}: it was too late to cancel, so it's done" if job.token and job.token.event.is_set()
                                            else f"{title}: done"))
        job.cancelled.connect(lambda text, serious: end(f"{title}: cancelled", cancelled=(text, serious)))
        job.failed.connect(lambda e: end(f"{title}: didn't finish", e))
        job.start()
        self.redraw()

    def refresh(self, data):
        if "error" in data:
            self.statusBar().showMessage(data["error"], 4000)
            return
        self.last = data
        self.redraw()

    def redraw(self):
        if not self.last:
            return
        for i, s in enumerate(self.servers):
            snap = self.last["servers"].get(s.id)
            if not snap:
                continue  # just added
            self.pages[s.id].refresh(snap)
            item = self.tree.items.get(s.id)
            if item:
                item.setIcon(0, self.icon(s, snap["state"]))
                item.setToolTip(0, snap["state"])
        self.services_page.refresh(self.last["services"])
        self.updates_page.refresh()
        self.schedule_page.buttons()
        self.alerts_page.buttons()
        self.cloud_page.buttons()
        self.status_page.buttons()
        self.portal_page.buttons()
        self.discord_page.buttons()
        self.steamcmd_page.refresh()
        self.java_page.refresh()
        self.add_page.refresh()
        self.fill_tray()
        self.working.refresh()

    def check_space(self):
        """Looks for drives that are nearly full, now and then and after everything that's done."""
        if self.looking_at_space:
            return
        self.looking_at_space, servers = True, list(self.servers)

        def work():
            try:
                found = disks.low(servers)
            except Exception:
                found = []
            try:
                self.space_seen.emit(found)
            except RuntimeError:
                pass  # the window was closed meanwhile
        threading.Thread(target=work, daemon=True).start()

    def show_space(self, found):
        self.looking_at_space = False
        self.low_space.setText("Low on space: " + ", ".join(f"{d} {disks.gb(left)} free" for d, left in found))
        self.low_space.setVisible(bool(found))

    def unsaved(self):
        return any(f.changes() for p in self.pages.values() for f in p.forms + [p.api_page] if f) or any(
            p.players_tab and p.players_tab.unsaved() for p in self.pages.values())

    def showEvent(self, event):
        super().showEvent(event)
        if not self.sized:  # the splitter only knows its width once it's on screen
            self.sized = True
            QtCore.QTimer.singleShot(0, lambda: self.sides.setSizes(
                [sidebar.width(), max(1, self.sides.width() - sidebar.width())]))

    def closeEvent(self, event):
        if not self.quitting and self.tray_icon and startup.close_to_tray():
            event.ignore()
            self.hide()
            if not self.told_tray:
                self.told_tray = True
                self.tray_icon.showMessage(paths.NAME, "Still running in the notification area. Right-click its icon to "
                                           "quit.", W.QSystemTrayIcon.Information, 4000)
            return
        if self.job or self.download:
            can = any(j and j.token for j in (self.job, self.download))
            W.QMessageBox.information(self, "Still working", "Wait for the current step to finish, or cancel it at the bottom of the "
                                      "window, then close." if can else "Wait for the current step to finish, then close.")
            return event.ignore()
        if self.unsaved() and not self.ask("Close without saving?", "Your unsaved settings will be lost.", "Close"):
            return event.ignore()
        self.poller.stop()
        self.save_width()
        if self.tray_icon:
            self.tray_icon.hide()
        event.accept()
        W.QApplication.instance().quit()


def start(only_one=False):
    """(app, window). With only_one, a copy that's already running is asked to show itself instead, and window is None."""
    os.makedirs(paths.DATA, exist_ok=True)
    W.QApplication.setAttribute(QtCore.Qt.AA_EnableHighDpiScaling)
    W.QApplication.setAttribute(QtCore.Qt.AA_UseHighDpiPixmaps)
    app = W.QApplication(sys.argv)
    app.setStyle("Fusion")
    colors = theme()
    pal = app.palette()
    for role, key in ((QtGui.QPalette.Window, "bg"), (QtGui.QPalette.Base, "panel"), (QtGui.QPalette.Button, "panel"),
                      (QtGui.QPalette.Text, "text"), (QtGui.QPalette.WindowText, "text"),
                      (QtGui.QPalette.ButtonText, "text"), (QtGui.QPalette.Highlight, "accent"),
                      (QtGui.QPalette.PlaceholderText, "muted"), (QtGui.QPalette.Link, "accent")):
        pal.setColor(role, QtGui.QColor(colors[key]))
    app.setPalette(pal)
    app.setStyleSheet(STYLE.format(**colors))
    app.setWindowIcon(QtGui.QIcon(os.path.join(paths.APP, "manager", "icon.ico")))
    app.setQuitOnLastWindowClosed(False)  # closing to the notification area hides the only window; quitting is explicit
    if only_one and "--replacing" not in sys.argv and already_running():
        return app, None
    window = Window()
    paths.leave_children_alone()
    return app, window


def instance_name():
    return f"{paths.NAME} {os.environ.get('USERNAME', '')}".replace("\\", "-")


def already_running():
    """Asks a copy that's already running to show its window. True if there is one."""
    from PyQt5 import QtNetwork
    sock = QtNetwork.QLocalSocket()
    sock.connectToServer(instance_name())
    if not sock.waitForConnected(500):
        return False
    sock.write(b"show")
    sock.flush()
    sock.waitForBytesWritten(500)
    sock.disconnectFromServer()
    return True


def listen(window, tries=15):
    """Lets a copy started later bring this one's window up instead. A copy that replaces this one, after an update or
    to run as administrator, takes over once this one has closed."""
    from PyQt5 import QtNetwork
    server = QtNetwork.QLocalServer(window)
    server.newConnection.connect(lambda: (server.nextPendingConnection(), window.bring_back()))
    if not server.listen(instance_name()):
        QtNetwork.QLocalServer.removeServer(instance_name())
        if not server.listen(instance_name()) and tries:
            QtCore.QTimer.singleShot(1000, lambda: listen(window, tries - 1))
            return
    window.instance_server = server


def run():
    app, window = start(only_one=True)
    if not window:
        return 0
    listen(window)
    if not (startup.TRAY_ARG in sys.argv and window.tray_icon):  # started with Windows, it's only the icon
        window.show()
    window.load_art()
    threading.Thread(target=status.keep_current, daemon=True).start()
    window.update_button.begin()
    window.updates_page.begin()
    window.space_timer.start()
    window.check_space()
    return app.exec_()


def self_test(report):
    """Checks that a build has everything it needs, without showing a window. Returns the exit code."""
    result = {"version": __version__}
    try:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app, window = start()
        window.poller.stop()
        helper = subprocess.run([sys.executable, *paths.arguments("--ctrl-c", "0")], stdin=subprocess.DEVNULL)
        from PyQt5 import QtNetwork
        result["one_copy"] = QtNetwork.QLocalServer is not None
        import sqlite3
        from . import care_task
        with sqlite3.connect(":memory:") as db:  # for History, and what the Automation task runs
            result["history"], result["automation"] = db.execute("SELECT sqlite_version()").fetchone()[0], callable(care_task.serve)
        result.update(games=sorted(window.games), servers=len(window.servers), data=paths.DATA, helper=helper.returncode,
                      icon=not app.windowIcon().isNull(), ssl=ssl.OPENSSL_VERSION,
                      pictures=b"jpg" in QtGui.QImageReader.supportedImageFormats())
        ok = result["games"] and result["icon"] and result["pictures"] and helper.returncode == 1  # there's no process 0 to reach
    except Exception:
        result["error"], ok = traceback.format_exc(), False
    with open(report, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    return 0 if ok else 1
