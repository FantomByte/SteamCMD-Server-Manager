"""A game server built from a definition file: process, log, config files, service, updates."""
import collections
import copy
import ctypes
import glob
import json
import os
import re
import subprocess
import sys
import time

import psutil

from . import alerts, backups, builds, cancel, other, paths, room, services, settings, steamcmd
from .configs import ConfigError, ConfigFile, get_path
from .palworld_api import PalworldApi
from .satisfactory_api import SatisfactoryApi
from .sevendays_telnet import SevenDaysTelnet

NO_WINDOW = 0x08000000
ABOVE_NORMAL = 0x00008000
BASE = paths.DATA


class ServerError(Exception):
    pass


class LogFollower:
    """Reads a growing log file a piece at a time and tracks who is connected."""
    MAX_FIRST_READ = 64 * 1024 * 1024

    def __init__(self, spec, install_dir):
        paths = spec["path"] if isinstance(spec["path"], list) else [spec["path"]]
        self.path, self.patterns = os.path.join(install_dir, paths[0]), []
        if len(paths) > 1 or "*" in paths[0]:  # a new file each time the server starts
            self.patterns = [os.path.join(glob.escape(install_dir), p) for p in paths]
        self.tidy = [(re.compile(a), b) for a, b in spec.get("tidy", [])]
        self.important = re.compile(spec.get("important", "Warning|Error"))
        self.ready_re = re.compile(spec["ready"]) if spec.get("ready") else None
        self.start_line = spec.get("players_start")
        self.player_re = re.compile(spec["player"]) if spec.get("player") else None
        self.left_re = re.compile(spec["left"]) if spec.get("left") else None
        self.joined_re = re.compile(spec["joined"]) if spec.get("joined") else None
        self.empty_re = re.compile(spec["nobody"]) if spec.get("nobody") else None
        self.fact_res = [(f["label"], re.compile(f["pattern"])) for f in spec.get("facts", [])]
        self.file_id = None
        self._reset()

    def _reset(self):
        self.pos, self.tail, self.partial = 0, b"", False
        self.lines = collections.deque(maxlen=5000)
        self.key_lines = collections.deque(maxlen=5000)
        self.total = self.key_total = 0
        self.players, self.ready, self.mtime, self._collecting = [], False, 0, False
        self.joined, self.facts, self.ids = [], {}, {}

    def poll(self):
        try:
            if self.patterns:
                found = [p for pattern in self.patterns for p in glob.glob(pattern)]
                self.path = max(found, key=os.path.getmtime, default=self.path)
            st = os.stat(self.path)
            if st.st_ino != self.file_id or st.st_size < self.pos:
                self._reset()
                self.file_id = st.st_ino
                self.pos = max(0, st.st_size - self.MAX_FIRST_READ)
                self.partial = self.pos > 0  # who joined before that isn't known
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
        if m:
            # Some games only give an ID when someone leaves, so remember whose it is.
            by_id = "id" in self.joined_re.groupindex
            name = (m.group("name") if by_id else m.group(1)) or "New player"
            if name not in self.joined:
                self.joined.append(name)
            if self.left_re and name not in self.players:
                self.players.append(name)
            if by_id:
                self.ids[m.group("id")] = name
        gone = self.left_re and self.left_re.search(line)
        if gone:
            name = self.ids.pop(gone.group(1), None) if self.ids else gone.group(1)
            if name in self.players:
                self.players.remove(name)
        if self.empty_re and self.empty_re.search(line):
            self.players, self.ids = [], {}
        for label, pattern in self.fact_res:
            m = pattern.search(line)
            if m:
                self.facts[label] = ":".join(g for g in m.groups() if g)
        for pattern, replacement in self.tidy:
            line = pattern.sub(replacement, line)
        line = line.rstrip()
        self.lines.append(line)
        self.total += 1
        if self.important.search(line):
            self.key_lines.append(line)
            self.key_total += 1


def _script_option(text, name):
    """The value a start script gives an option, e.g. -logFile "x.log"."""
    lines = [x for x in text.splitlines() if not re.match(r"\s*(rem\b|::|@?echo\b|#)", x, re.I)]
    m = re.search(rf'(?<!\S){re.escape(name)}(?:=|\s+)(?:"([^"]+)"|([^\s"^]+))', "\n".join(lines), re.I)
    return m and (m.group(1) or m.group(2))


def resolve(definition):
    """Fills in the {$...} parts of a definition: the start script's name, and what that script says about where the
    server keeps its files."""
    d = copy.deepcopy(definition)
    script, folder = d.get("start_script") or "", os.path.normpath(d["install_dir"])
    values = {"start_script": script, "script": os.path.splitext(script)[0], "home": os.path.expanduser("~")}
    if "data_dir" in d:
        chosen = d["data_dir"]
        values["data_dir"] = os.path.join(folder, chosen["default"] if isinstance(chosen, dict) else chosen)
    try:
        with open(os.path.join(folder, script), encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        text = None
    for name, spec in d.pop("from_script", {}).items():
        value = re.sub(r"%~dp0\\?", "", _script_option(text or "", spec["option"]) or "", flags=re.I)
        if not value or "%" in value:
            value = os.path.expandvars(spec["default" if text is None else "absent"])
        values[name] = os.path.normpath(value.replace("{$script}", values["script"]))

    def fill(x):
        if isinstance(x, dict):
            return {k: fill(v) for k, v in x.items()}
        if isinstance(x, list):
            return [fill(v) for v in x]
        if isinstance(x, str) and "{$" in x:
            for k, v in values.items():
                x = x.replace("{$" + k + "}", v)
        return x
    return fill(d)


class Server:
    def __init__(self, definition):
        d = self.d = resolve(definition)
        self.game = d.get("game", d["id"])
        self.id, self.name, self.dir = d["id"], d["name"], os.path.normpath(d["install_dir"])
        self.usual_exe = os.path.join(self.dir, d["executable"])
        self.backups = os.path.join(BASE, "backups", self.id)
        self.configs = [ConfigFile(c, self.dir, self.backups) for c in d.get("configs", [])]
        self.log = LogFollower(d["log"], self.dir) if d.get("log") else None
        self.stop_timeout = d.get("stop_timeout", 60)
        self.stop_method = d.get("stop_method", "ctrl_c")
        self.console = d.get("console")  # commands to type, for servers that don't save on Ctrl+C
        # Some servers get their options from a start script, so they always have to be run through it.
        self.script = os.path.join(self.dir, d["start_script"]) if d.get("needs_script") and d.get("start_script") else None
        self.telnet = SevenDaysTelnet(self.configs[0]) if d.get("telnet") == "7_days" else None
        self._proc = None
        self._resume = []
        self.api = (SatisfactoryApi(os.path.join(BASE, "secrets", self.id + ".token"))
                    if d.get("api") == "satisfactory" else None)
        self.player_api = PalworldApi(self.configs[0]) if d.get("player_api") == "palworld" else None

    @property
    def exe(self):
        """The server's program. A mod tool can come with one of its own to run instead."""
        own = self.d.get("mods", {}).get("program")
        own = own and os.path.join(self.dir, own)
        return own if own and os.path.isfile(own) else self.usual_exe

    @property
    def modded(self):
        """Whether a mod tool's own program runs instead of the game's."""
        return self.exe != self.usual_exe

    def config(self, config_id):
        return next(c for c in self.configs if c.id == config_id)

    # ---- state ----
    def process(self):
        proc = self._proc
        if proc is not None and proc.is_running():
            return proc
        self._proc = None
        want = {os.path.normcase(p) for p in (self.exe, self.usual_exe)}
        names = {os.path.basename(p) for p in want}
        for p in psutil.process_iter(["name"]):
            if (p.info["name"] or "").lower() not in names:
                continue
            try:
                if os.path.normcase(p.exe()) in want:
                    self._proc = p
                    p.cpu_percent()
                    return p
            except psutil.Error:
                continue
        return None

    def find_service(self, all_services):
        """The service that runs this server: anything NSSM runs from its folder."""
        folder = os.path.normcase(self.dir) + os.sep
        script = self.script and os.path.normcase(self.script)
        mine = [s for s in all_services if os.path.normcase(s["application"]).startswith(folder)
                or os.path.normcase(s["application"]) == script]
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
                if self.log and (self.log.ready_re or self.log.joined_re):
                    current = self.log.mtime >= started
                    if current:
                        snap["players"] = list(self.log.players)
                        snap["joined"] = list(self.log.joined)
                    # Without a line that says it's ready, a log only counts for who's playing.
                    if self.log.ready_re and not (current and self.log.ready):
                        snap["state"] = "Starting"
            except psutil.Error:
                pass
        elif snap["service"] and snap["service"]["status"] not in ("stopped", "running"):
            snap["state"] = snap["service"]["status"].replace("_", " ").capitalize()
        if self.d.get("custom"):
            snap["players_unknown"] = "The app can't see who plays on this kind of server."
        if self.d.get("count_players"):
            listening, snap["online"] = self._connections() if p else (True, 0)
            if p and not listening:
                snap["state"] = "Starting"
        if self.api:
            snap["api"] = self.api.poll(snap["state"] == "Running", self.log.facts.get("Port"))
            snap["online"] = get_path(snap["api"].get("game", {}), ["NumConnectedPlayers"])
        if self.player_api:
            snap["players"], snap["players_unknown"] = self.player_api.players(snap["running"])
        return snap

    def _setting(self, spec):
        """The current value of the setting a definition points at with "config" and "field"."""
        c = self.config(spec["config"])
        try:
            return c.load(c.files()[0])[0].get(spec["field"])
        except (ConfigError, OSError, IndexError):
            return None

    def _connections(self):
        """(whether the server's port is open, how many are connected to it)."""
        port = self._setting(self.d["count_players"])
        mine = [c for c in psutil.net_connections("tcp") if c.laddr and c.laddr.port == port]
        return (any(c.status == psutil.CONN_LISTEN for c in mine),
                sum(c.status == psutil.CONN_ESTABLISHED for c in mine))

    @property
    def in_steam(self):
        """True if it's in a Steam library (steamapps/common/...), whose owner looks after its updates."""
        common = os.path.dirname(self.dir)
        return [os.path.basename(p).lower() for p in (os.path.dirname(common), common)] == ["steamapps", "common"]

    def _steam_record(self):
        """The file where SteamCMD keeps which build is installed."""
        place = os.path.dirname(os.path.dirname(self.dir)) if self.in_steam else os.path.join(self.dir, "steamapps")
        return os.path.join(place, f"appmanifest_{self.d.get('steam_app_id')}.acf")

    def installed_build(self):
        try:
            with open(self._steam_record(), encoding="utf-8", errors="replace") as f:
                found = dict(re.findall(r'"(buildid|LastUpdated|BetaKey)"\s+"([^"]*)"', f.read()))
            return {"build": found.get("buildid"), "updated": int(found.get("LastUpdated", 0)),
                    "branch": found.get("BetaKey") or "public"}
        except OSError:
            return None

    # ---- control (call from a worker thread) ----
    @property
    def arguments(self):
        return [a.replace("{install_dir}", self.dir) for a in self.d.get("arguments", [])]

    def argument(self, name):
        """The value an option has when the server starts, as in -port=8211 or -port 8211, or None. A server that's run
        through its start script only gets what's in there."""
        if self.script:
            try:
                with open(self.script, encoding="utf-8", errors="replace") as f:
                    return _script_option(f.read(), name)
            except OSError:
                return None
        args = self.arguments
        for i, a in enumerate(args):
            if a.lower() == name.lower() and i + 1 < len(args):
                return args[i + 1]
            if a.lower().startswith(name.lower() + "="):
                return a[len(name) + 1:]
        return None

    @property
    def command_line(self):
        """The arguments as one line. Ones people typed stay exactly as they are, because some games read quotes their own
        way."""
        typed = self.d.get("command_line")
        return typed if typed is not None else subprocess.list2cmdline(self.arguments)

    def missing_script(self):
        """Says what to do if the start script is gone, for example after a clean install of the game."""
        if self.script and not os.path.isfile(self.script):
            return (f"The start script {os.path.basename(self.script)} isn't in the server's folder any more. Put it back, "
                    "or click App settings and choose or create another one.")
        return ""

    def environment(self):
        """The environment variables its start script gets, or None for the app's own."""
        return None

    def start(self):
        if self.process():
            raise ServerError(f"{self.name} is already running.")
        if self.missing_script():
            raise ServerError(self.missing_script())
        if self.d.get("needs_script") and not self.script:
            raise ServerError(f"{self.name} needs a start script. Choose one under App settings on the Overview tab.")
        needed = self.d.get("needs_config") and self.config(self.d["needs_config"])
        if needed and not all(os.path.isfile(p) for p in needed.files()):
            raise ServerError(f"{self.name} isn't set up yet. Check the {needed.title} tab and click Save, then start it.")
        if self.modded and other.missing_dotnet(self.exe):
            raise ServerError(other.missing_dotnet(self.exe))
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
        elif self.script and not self.modded:
            subprocess.Popen(["cmd.exe", "/c", self.script], cwd=self.dir, env=self.environment(),
                             creationflags=subprocess.CREATE_NEW_CONSOLE)
        elif self.console:
            # It reads commands from its console, so it needs a real one.
            subprocess.Popen(f'"{self.exe}" {self.command_line}', cwd=self.dir,
                             creationflags=subprocess.CREATE_NEW_CONSOLE)
        else:
            # A child inherits "ignore Ctrl+C", which would break the clean shutdown later.
            ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
            program = os.path.join(self.dir, self.d.get("launcher") or self.exe)
            subprocess.Popen(f'"{program}" {self.command_line}', cwd=self.dir,
                             creationflags=ABOVE_NORMAL, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.time() + 20
        while not self.process():
            if time.time() > end:
                raise ServerError(f"{self.name} didn't start. Its log may say why.")
            time.sleep(0.5)

    def stop(self):
        alerts.stopping(self.id)  # so it isn't taken for a crash
        if self.player_api and self.process():
            self.player_api.save_world()
        found = services.list_services()
        service = self.find_service(found)
        active = service and service["status"] != "stopped"
        if self._stop_by_command(service if active else None):
            return
        p = self.telnet and self.process()
        if p:
            # NSSM restarts a program it runs itself as soon as that closes, so then only save here.
            direct = active and os.path.normcase(service["application"]) == os.path.normcase(self.exe)
            if self.telnet.send("saveworld" if direct else "shutdown") and not direct:
                self._wait_for_exit(p)
        if active:
            # Windows stops these too (e.g. an uptime monitor); start() brings them back.
            self._resume = services.running_dependents(service["name"], found)
            ops = [{"op": "stop", "name": service["name"], "timeout": self.stop_timeout + 30}]
            p = self.console and self.console.get("saved_file") and self.process()
            if p:
                # Its start script may restart it as soon as it closes, so save here and let the service end it.
                world = os.path.join(self.dir, self._setting(self.console["saved_file"]) or "")
                ops.insert(0, {"op": "save", "name": service["name"], "pid": p.pid, "text": self.console["save"],
                               "file": world, "timeout": self.stop_timeout})
            services.change(ops)
        p = self.process()
        if not p:
            return
        if self.console:
            if not services.run_typing(p.pid, self.console["stop"]):
                raise ServerError(f"Couldn't reach {self.name}'s window to stop it safely. If it was started as "
                                  f"administrator, restart this app as administrator, or type "
                                  f"{self.console['stop']} in the window yourself.")
            self._wait_for_exit(p)
            time.sleep(1.5)
            if self.process():
                raise ServerError(f"{self.name} saved and closed, but its start script started it again. Close the "
                                  "script's window to keep it stopped.")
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
        r = subprocess.run([sys.executable, *paths.arguments("--ctrl-c", str(p.pid))],
                           creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        if r.returncode:
            raise ServerError(f"Couldn't reach {self.name}'s window to stop it safely. If it was started as "
                              "administrator, restart this app as administrator, or close the window yourself.")
        self._wait_for_exit(p)

    def _stop_by_command(self, service):
        """For games that save and close on a command, such as ARK's DoExit over RCON. Returns whether it's stopped.
        Under a service only the save is asked for, because NSSM would restart a program that closed by itself."""
        from . import remote
        exit_command = self.d.get("exit_command")
        p = exit_command and self.process()
        if not p:
            return False
        if self.d.get("save_command") and remote.try_run(self, self.d["save_command"]):
            time.sleep(3)
        if service or not remote.try_run(self, exit_command):
            return False
        self._wait_for_exit(p)
        return True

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

    def online(self):
        """How many are playing, or None if this server can't say."""
        snap = self.snapshot(services.list_services())
        if not snap["running"]:
            return 0
        if self.d.get("count_players") or self.api:
            return snap.get("online")
        if self.player_api:
            return None if snap["players_unknown"] else len(snap["players"])
        return len(snap["players"]) if self.log and (self.log.player_re or self.log.left_re) else None

    def counted(self, snap):
        """How many are playing by a snapshot, or None unless that's certain. For decisions made while nobody watches."""
        if not snap["running"] or snap["state"] != "Running":
            return None
        if self.d.get("count_players") or self.api:
            return snap.get("online")
        if self.player_api:
            return None if snap.get("players_unknown") else len(snap["players"])
        if not self.log or not (self.log.player_re or self.log.left_re) or snap.get("players_unknown"):
            return None
        if self.log.partial or self.log.mtime < snap.get("started", 0):
            return None
        return len(snap["players"])

    def update_and_restart(self, exe, validate, report, branch=None, expected=None):
        """Stops the server if it's running, and starts it again afterwards even if the update fails. If it doesn't end up
        at the expected build, it's tried once more with a check of all files, which gets past most problems."""
        steamcmd.check_free()  # before stopping anything
        self.check_room()

        def arrived():
            have = self.installed_build()
            return not expected or bool(have) and have["build"] == expected

        def work():
            self.backup_first(report)
            builds.note(self)  # so it can go back to this build
            self.cancellable(get)

        def get():
            try:
                self.update(exe, validate, report, branch)
                again = not arrived()
            except ServerError:
                again = True
                if validate:
                    raise
            if again and not validate:
                report("That didn't work. Trying once more, checking all files…")
                self.update(exe, True, report, branch)
            if not arrived():
                raise ServerError("SteamCMD finished, but the server is still on the old build.")
        self.while_stopped(work, report)

    def program_files(self):
        """{file: (size, time)} of the server's folder, to tell whether SteamCMD has changed any. It downloads to a folder of
        its own first."""
        out = {}
        for folder, dirs, files in os.walk(self.dir):
            if os.path.normcase(folder) == os.path.normcase(self.dir):
                dirs[:] = [d for d in dirs if d.lower() != "steamapps"]
            for name in files:
                path = os.path.join(folder, name)
                try:
                    at = os.stat(path)
                    out[path] = at.st_size, at.st_mtime_ns
                except OSError:
                    pass
        return out

    def cancellable(self, work):
        """Runs an update that can be cancelled until SteamCMD starts putting new files in place. From then on it's finished,
        because the server would be left with a mix of two versions."""
        if not cancel.current():
            return work()
        before = self.program_files()
        try:
            with cancel.unless(lambda: self.program_files() != before):
                work()
        except cancel.Cancelled:
            if self.program_files() == before:
                raise cancel.Cancelled(f"The update was cancelled. {self.name} still has the version it had. What was downloaded is "
                                       "kept, so the next update carries on from there.")
            if self._is_whole():
                raise cancel.Cancelled(f"{self.name} was updated already when the rest was cancelled.")
            raise cancel.Cancelled(f"The update was cancelled while SteamCMD was changing {self.name}'s files, so the server may have a "
                                   "mix of two versions. It was left stopped. Update it again before you start it.", stays_off=True)

    def _is_whole(self):
        """Whether Steam says everything of a build is in place."""
        try:
            with open(self._steam_record(), encoding="utf-8", errors="replace") as f:
                m = re.search(r'"StateFlags"\s+"(\d+)"', f.read())
            return bool(m) and m.group(1) == "4"
        except OSError:
            return False

    def check_room(self):
        """Raises ServerError if the backup before an update won't fit. Called before anything is stopped or downloaded."""
        if backups.missing(self):
            return  # backup_first says what to do about that
        for r in room.look(self):
            if r.full and r.drive == room.drive_of(backups.root()):
                raise ServerError(f"Not updated, because the worlds have to be backed up first. {room.full_text(r)}")

    def backup_first(self, report, reason="before update"):
        """Backs up the worlds before any update: of the game, its mods or its modpack. Not updating is better than
        losing a world, so it raises ServerError if they can't be backed up."""
        where = backups.folders(self)
        if not where:
            raise ServerError("Not updated, because the worlds couldn't be backed up first: the app doesn't know where "
                              "this game keeps them. Choose the folder on the Backups tab.")
        if not any(os.path.isdir(p) for p in where):
            report("Nothing to back up yet: the server hasn't made a world.")
            return
        problem = backups.missing(self)
        if problem:
            raise ServerError(f"Not updated, because the worlds couldn't be backed up first. {problem}")
        if backups.unchanged(self, reason):
            report("Not backed up again: nothing has changed since the last backup before an update.")
            return  # e.g. tried again while SteamCMD was busy
        try:
            backups.make(self, reason, report)
        except Exception as e:
            raise ServerError(f"Not updated, because the worlds couldn't be backed up first. {e}")

    def while_stopped(self, work, report):
        """Stops the server if it's running, does the work, and starts it again even if that failed."""
        cancel.check()
        was_running = bool(self.process())
        if was_running:
            report("Stopping the server…")
            self.stop()
        try:
            cancel.check()
            work()
        except cancel.Cancelled as e:
            was_running = was_running and not e.stays_off
            raise
        finally:
            if was_running and os.path.isfile(self.exe):
                report("Starting the server…")
                self.start()

    def update(self, exe, validate, report, branch=None, progress=None):
        if self.process():
            raise ServerError("Stop the server before updating.")
        lines = self._app_update(exe, validate, report, branch, progress)
        # SteamCMD needs the file list of the installed build to see what changed. Steam no longer gives out the ones of
        # old builds, so then it has to forget what's installed and compare the files themselves.
        record = self._steam_record()
        if not self._succeeded(lines) and any("state is 0x6 " in line for line in lines) and os.path.isfile(record):
            report("Steam no longer has the details of the installed build. Comparing all files instead…")
            have = self.installed_build()["branch"]
            aside = record + ".old"
            os.replace(record, aside)
            try:
                lines = self._app_update(exe, True, report, branch or (have if have != "public" else None), progress)
            finally:
                if self._succeeded(lines):
                    os.remove(aside)
                else:
                    os.replace(aside, record)
        if not self._succeeded(lines):
            if any("No subscription" in line for line in lines):
                raise ServerError("Steam only gives this to accounts that own the game. The app downloads without signing in, "
                                  "so it can't install it.")
            said = next((line.strip() for line in reversed(lines) if line.strip().upper().startswith("ERROR")), "")
            raise ServerError(f"SteamCMD didn't report success. {said or 'Its output has the details.'}")

    def _succeeded(self, lines):
        return any(f"Success! App '{self.d['steam_app_id']}'" in line for line in lines)

    def _app_update(self, exe, validate, report, branch, progress):
        """Runs SteamCMD and returns what it said."""
        args = ["+force_install_dir", self.dir, "+login", "anonymous", "+app_update", str(self.d["steam_app_id"])]
        args += ["-beta", branch] if branch else []
        args += (["validate"] if validate else []) + ["+quit"]
        for _ in range(2):
            lines = []

            def watch(line):
                lines.append(line)
                report(line)
            steamcmd.run(exe, args, watch, progress)
            if not any("(Missing configuration)" in line for line in lines):
                break  # a freshly installed SteamCMD often fails that way the first time
        return lines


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


def load_games():
    """({game id: definition}, [errors]). The .exe has definitions inside, and also reads any next to its data."""
    games, errors = {}, []
    for path in [p for folder in dict.fromkeys((paths.APP, paths.DATA))
                 for p in sorted(glob.glob(os.path.join(folder, "definitions", "*.json")))]:
        try:
            with open(path, encoding="utf-8") as f:
                game = json.load(f)
            games[game["id"]] = game
        except Exception as e:
            errors.append(f"{os.path.basename(path)}: {type(e).__name__}: {e}")
    return games, errors


def game_for(games, entry):
    """The definition a server goes by: one of the app's own, or one made for another Steam game."""
    if entry.get("custom"):
        return other.definition(entry["custom"])
    if entry["game"] not in games:
        raise ServerError(f"there's no definition for \"{entry['game']}\"")
    return games[entry["game"]]


def make_server(game, entry):
    """A server from its game's definition and this PC's details about it (an entry in settings.json)."""
    d = {**game, "game": game["id"], "id": entry["id"], "name": entry.get("name") or game["name"],
         "game_name": game["name"],
         "install_dir": entry["install_dir"], "start_script": entry.get("start_script") or ""}
    if entry.get("data_dir"):
        d["data_dir"] = entry["data_dir"]
    if entry.get("backup_folders"):
        d["backup_folders"] = entry["backup_folders"]
    if entry.get("loader"):  # made with a mod loader by this app, so its mods aren't a modpack's
        d["loader"] = entry["loader"]
    if entry.get("modpack"):
        d["modpack"] = entry["modpack"]
    if isinstance(entry.get("arguments"), list):  # a copy of a server that has no start script, on other ports
        d["arguments"] = entry["arguments"]
    if entry.get("use_script") and d["start_script"]:
        d["needs_script"] = True
    if entry["id"] != game["id"]:  # a second server for a game can't share the first one's service
        d["service"] = {**game.get("service", {}), "name": re.sub(r"[\\/]", "-", d["name"])}
    if d.get("engine") == "minecraft":
        from .minecraft import MinecraftServer
        return MinecraftServer(d)
    return Server(d)


def load_servers(games):
    servers, errors = [], []
    try:
        entries = settings.servers()
    except (OSError, settings.SettingsError) as e:
        return [], [str(e)]
    for e in entries:
        try:
            servers.append(make_server(game_for(games, e), e))
        except Exception as x:
            errors.append(f"{e.get('name') or e.get('id') or 'A server'}: {x if isinstance(x, ServerError) else repr(x)}")
    return servers, errors
