"""A game server built from a definition file: process, log, config files, service, updates."""
import collections
import ctypes
import glob
import json
import os
import re
import subprocess
import sys
import time

import psutil

from . import services
from .configs import ConfigFile, get_path
from .palworld_api import PalworldApi
from .satisfactory_api import SatisfactoryApi
from .sevendays_telnet import SevenDaysTelnet

NO_WINDOW = 0x08000000
ABOVE_NORMAL = 0x00008000
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ServerError(Exception):
    pass


class LogFollower:
    """Reads a growing log file a piece at a time and tracks who is connected."""
    MAX_FIRST_READ = 64 * 1024 * 1024

    def __init__(self, spec, install_dir):
        self.pattern = None
        self.path = os.path.join(install_dir, spec["path"])
        if "*" in spec["path"]:  # a new file each time the server starts
            self.pattern = os.path.join(glob.escape(install_dir), spec["path"])
        self.tidy = [(re.compile(a), b) for a, b in spec.get("tidy", [])]
        self.important = re.compile(spec.get("important", "Warning|Error"))
        self.ready_re = re.compile(spec["ready"]) if spec.get("ready") else None
        self.start_line = spec.get("players_start")
        self.player_re = re.compile(spec["player"]) if spec.get("player") else None
        self.left_re = re.compile(spec["left"]) if spec.get("left") else None
        self.joined_re = re.compile(spec["joined"]) if spec.get("joined") else None
        self.fact_res = [(f["label"], re.compile(f["pattern"])) for f in spec.get("facts", [])]
        self.file_id = None
        self._reset()

    def _reset(self):
        self.pos, self.tail = 0, b""
        self.lines = collections.deque(maxlen=5000)
        self.key_lines = collections.deque(maxlen=5000)
        self.total = self.key_total = 0
        self.players, self.ready, self.mtime, self._collecting = [], False, 0, False
        self.joined, self.facts = [], {}

    def poll(self):
        try:
            if self.pattern:
                self.path = max(glob.glob(self.pattern), key=os.path.getmtime, default=self.path)
            st = os.stat(self.path)
            if st.st_ino != self.file_id or st.st_size < self.pos:
                self._reset()
                self.file_id = st.st_ino
                self.pos = max(0, st.st_size - self.MAX_FIRST_READ)
            self.mtime = st.st_mtime
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                chunk = f.read()
        except OSError:
            return
        if not chunk:
            return
        self.pos += len(chunk)
        parts = (self.tail + chunk).split(b"\n")
        self.tail = parts.pop()
        for raw in parts:
            self._line(raw.decode("utf-8", "replace").rstrip("\r").lstrip("\ufeff"))

    def _line(self, line):
        if self._collecting:
            m = self.player_re.match(line)
            if m:
                self.players.append(m.group(1))
            else:
                self._collecting = False
        if self.start_line and line.strip() == self.start_line:
            self.players, self._collecting = [], True
        if self.ready_re and self.ready_re.search(line):
            self.ready = True
        m = self.joined_re and self.joined_re.search(line)
        if m and m.group(1) not in self.joined:
            self.joined.append(m.group(1))
        if self.left_re:
            if m and m.group(1) not in self.players:
                self.players.append(m.group(1))
            gone = self.left_re.search(line)
            if gone and gone.group(1) in self.players:
                self.players.remove(gone.group(1))
        for label, pattern in self.fact_res:
            m = pattern.search(line)
            if m:
                self.facts[label] = m.group(1)
        for pattern, replacement in self.tidy:
            line = pattern.sub(replacement, line)
        line = line.rstrip()
        self.lines.append(line)
        self.total += 1
        if self.important.search(line):
            self.key_lines.append(line)
            self.key_total += 1


class Server:
    def __init__(self, definition):
        d = self.d = definition
        self.id, self.name, self.dir = d["id"], d["name"], os.path.normpath(d["install_dir"])
        self.exe = os.path.join(self.dir, d["executable"])
        self.backups = os.path.join(BASE, "backups", self.id)
        self.configs = [ConfigFile(c, self.dir, self.backups) for c in d.get("configs", [])]
        self.log = LogFollower(d["log"], self.dir) if d.get("log") else None
        self.stop_timeout = d.get("stop_timeout", 60)
        self.stop_method = d.get("stop_method", "ctrl_c")
        # Some servers get their options from a start script, so they always have to be run through it.
        self.script = os.path.join(self.dir, d["start_script"]) if d.get("needs_script") else None
        self.telnet = SevenDaysTelnet(self.configs[0]) if d.get("telnet") == "7_days" else None
        self._proc = None
        self._resume = []
        self.api = (SatisfactoryApi(os.path.join(BASE, "secrets", self.id + ".token"))
                    if d.get("api") == "satisfactory" else None)
        self.player_api = PalworldApi(self.configs[0]) if d.get("player_api") == "palworld" else None

    def config(self, config_id):
        return next(c for c in self.configs if c.id == config_id)

    # ---- state ----
    def process(self):
        proc = self._proc
        if proc is not None and proc.is_running():
            return proc
        self._proc = None
        want, name = os.path.normcase(self.exe), os.path.basename(self.exe).lower()
        for p in psutil.process_iter(["name"]):
            if (p.info["name"] or "").lower() != name:
                continue
            try:
                if os.path.normcase(p.exe()) == want:
                    self._proc = p
                    p.cpu_percent()
                    return p
            except psutil.Error:
                continue
        return None

    def find_service(self, all_services):
        """The service that runs this server: anything NSSM runs from its folder."""
        folder = os.path.normcase(self.dir) + os.sep
        mine = [s for s in all_services if os.path.normcase(s["application"]).startswith(folder)]
        wanted = self.d.get("service", {}).get("name")
        mine.sort(key=lambda s: (os.path.normcase(s["application"]) != os.path.normcase(self.exe),
                                 s["name"] != wanted))
        return mine[0] if mine else None

    def snapshot(self, all_services):
        snap = {"running": False, "state": "Stopped", "service": self.find_service(all_services),
                "players": [], "joined": [], "installed": os.path.isfile(self.exe), "build": self.installed_build()}
        if self.log:
            self.log.poll()
        p = self.process()
        if p:
            try:
                started = p.create_time()
                snap.update(running=True, started=started, memory=p.memory_info().rss,
                            cpu=p.cpu_percent() / (psutil.cpu_count() or 1), state="Running")
                if self.log and self.log.ready_re:
                    current = self.log.mtime >= started
                    if current:
                        snap["players"] = list(self.log.players)
                        snap["joined"] = list(self.log.joined)
                    if not (current and self.log.ready):
                        snap["state"] = "Starting"
            except psutil.Error:
                pass
        elif snap["service"] and snap["service"]["status"] not in ("stopped", "running"):
            snap["state"] = snap["service"]["status"].replace("_", " ").capitalize()
        if self.api:
            snap["api"] = self.api.poll(snap["state"] == "Running", self.log.facts.get("Port"))
            snap["online"] = get_path(snap["api"].get("game", {}), ["NumConnectedPlayers"])
        if self.player_api:
            snap["players"], snap["players_unknown"] = self.player_api.players(snap["running"])
        return snap

    def installed_build(self):
        path = os.path.join(self.dir, "steamapps", f"appmanifest_{self.d.get('steam_app_id')}.acf")
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                found = dict(re.findall(r'"(buildid|LastUpdated|BetaKey)"\s+"([^"]*)"', f.read()))
            return {"build": found.get("buildid"), "updated": int(found.get("LastUpdated", 0)),
                    "branch": found.get("BetaKey") or "public"}
        except OSError:
            return None

    # ---- control (call from a worker thread) ----
    def start(self):
        if self.process():
            raise ServerError(f"{self.name} is already running.")
        found = services.list_services()
        service = self.find_service(found)
        if service:
            ops = [{"op": "set_start", "name": n, "start": "demand"} for n in services.needs_enabling(service, found)]
            ops.append({"op": "start", "name": service["name"]})
            ops += [{"op": "start", "name": n} for n in self._resume]
            services.change(ops)
            self._resume = []
        elif services.is_admin() and self.d.get("start_script"):
            # Going through Explorer keeps the game server itself from running as administrator.
            subprocess.Popen(["explorer.exe", os.path.join(self.dir, self.d["start_script"])])
        elif self.script:
            subprocess.Popen(["cmd.exe", "/c", self.script], cwd=self.dir,
                             creationflags=subprocess.CREATE_NEW_CONSOLE)
        else:
            # A child inherits "ignore Ctrl+C", which would break the clean shutdown later.
            ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
            program = os.path.join(self.dir, self.d.get("launcher") or self.exe)
            subprocess.Popen([program] + self.d.get("arguments", []), cwd=self.dir,
                             creationflags=ABOVE_NORMAL, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.time() + 20
        while not self.process():
            if time.time() > end:
                raise ServerError(f"{self.name} didn't start. Its log may say why.")
            time.sleep(0.5)

    def stop(self):
        if self.player_api and self.process():
            self.player_api.save_world()
        found = services.list_services()
        service = self.find_service(found)
        active = service and service["status"] != "stopped"
        p = self.telnet and self.process()
        if p:
            # NSSM restarts a program it runs itself as soon as that closes, so then only save here.
            direct = active and os.path.normcase(service["application"]) == os.path.normcase(self.exe)
            if self.telnet.send("saveworld" if direct else "shutdown") and not direct:
                self._wait_for_exit(p)
        if active:
            # Windows stops these too (e.g. an uptime monitor); start() brings them back.
            self._resume = services.running_dependents(service["name"], found)
            services.change([{"op": "stop", "name": service["name"], "timeout": self.stop_timeout + 30}])
        p = self.process()
        if not p:
            return
        if self.stop_method == "window":
            # Same as closing the server's window. Without /f, so it's never ended by force.
            r = subprocess.run(["taskkill", "/pid", str(p.pid)], capture_output=True, creationflags=NO_WINDOW,
                               stdin=subprocess.DEVNULL)
            if r.returncode and p.is_running():
                raise ServerError(f"Couldn't ask {self.name} to close. If it was started as administrator, restart "
                                  "this app as administrator, or close the server yourself.")
            return self._wait_for_exit(p)
        # Same as pressing Ctrl+C in the server's window, which lets it save before closing.
        r = subprocess.run([sys.executable, os.path.join(BASE, "main.pyw"), "--ctrl-c", str(p.pid)],
                           creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        if r.returncode:
            raise ServerError(f"Couldn't reach {self.name}'s window to stop it safely. If it was started as "
                              "administrator, restart this app as administrator, or close the window yourself.")
        self._wait_for_exit(p)

    def _wait_for_exit(self, p):
        try:
            p.wait(self.stop_timeout)
        except psutil.TimeoutExpired:
            raise ServerError(f"{self.name} is still running {self.stop_timeout} seconds after being asked to "
                              "stop. It was not forced, to protect the save.")

    def save_config(self, config, path, changes):
        if self.process():
            raise ServerError("Settings can only be saved while the server is stopped.")
        return config.save(path, changes)

    def update(self, steamcmd, validate, report, branch=None):
        if self.process():
            raise ServerError("Stop the server before updating.")
        if any((p.info["name"] or "").lower() == "steamcmd.exe" for p in psutil.process_iter(["name"])):
            raise ServerError("SteamCMD is already running. Wait for it to finish, then try again.")
        app = str(self.d["steam_app_id"])
        args = [steamcmd, "+force_install_dir", self.dir, "+login", "anonymous", "+app_update", app]
        args += ["-beta", branch] if branch else []
        args += (["validate"] if validate else []) + ["+quit"]
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             creationflags=NO_WINDOW, text=True, encoding="utf-8", errors="replace")
        ok = False
        for line in p.stdout:
            line = re.sub(r"\x1b\[[0-9;]*m", "", line).rstrip()
            if line:
                ok = ok or f"Success! App '{app}'" in line
                report(line)
        p.wait()
        if not ok:
            raise ServerError("SteamCMD didn't report success. The output on the Update tab has the details.")


def send_ctrl_c(pid):
    """Runs in its own short-lived process, because it has to join the server's console."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.FreeConsole()
    if not k.AttachConsole(pid):
        return 1
    k.SetConsoleCtrlHandler(None, True)
    if not k.GenerateConsoleCtrlEvent(0, 0):
        return 2
    time.sleep(0.5)
    return 0


def load_servers():
    servers, errors = [], []
    for path in sorted(glob.glob(os.path.join(BASE, "definitions", "*.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                servers.append(Server(json.load(f)))
        except Exception as e:
            errors.append(f"{os.path.basename(path)}: {type(e).__name__}: {e}")
    return servers, errors


def find_steamcmd():
    try:
        with open(os.path.join(BASE, "settings.json"), encoding="utf-8") as f:
            return json.load(f)["steamcmd"]
    except (OSError, ValueError, KeyError):
        return r"D:\steamcmd\steamcmd.exe"
