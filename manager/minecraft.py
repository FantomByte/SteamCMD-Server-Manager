"""Minecraft Java servers: vanilla, Paper, and ones with a mod loader such as NeoForge.

They differ from the other games in two ways. They all run as the same java.exe, so a server is told apart by the folder it
runs in, or by its service when that runs under another account. And many start scripts start the server again as soon as it
closes, so stopping one also has to end its script."""
import copy
import json
import os
import re
import shutil
import socket
import struct
import time

import psutil

from . import alerts, rcon, services
from .servers import Server, ServerError

JAVA = ("java.exe", "javaw.exe")
MEMORY = re.compile(r"(?<!\S)-Xmx\d", re.I)


def memory_file(folder, script):
    """The file that says how much memory Java gets: the mod loader's own, or else the start script. "" if neither does."""
    for name in ("user_jvm_args.txt", script):
        try:
            with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
                if name and any(MEMORY.search(line) for line in f if not re.match(r"\s*(#|rem\b|::)", line, re.I)):
                    return name
        except OSError:
            pass
    return ""


def _number(n):
    out = b""
    while True:
        n, low = n >> 7, n & 127
        out += bytes([low | (128 if n else 0)])
        if not n:
            return out


def _read_number(f):
    value = 0
    for i in range(5):
        byte = f.read(1)
        if not byte:
            raise ValueError("the server hung up")
        value |= (byte[0] & 127) << 7 * i
        if not byte[0] & 128:
            return value
    raise ValueError("not a Minecraft server")


def ping(port, host="127.0.0.1", timeout=1.5):
    """What the game's own server list asks: (how many are online, some of their names, version). Raises OSError or
    ValueError if it doesn't answer, as while it starts."""
    place = host.encode()
    hello = _number(0) + _number(0) + _number(len(place)) + place + struct.pack(">H", port) + _number(1)
    with socket.create_connection((host, port), timeout=timeout) as s, s.makefile("rb") as f:
        s.sendall(_number(len(hello)) + hello + b"\x01\x00")
        _read_number(f)
        if _read_number(f):
            raise ValueError("not a Minecraft server")
        size = _read_number(f)
        if size > 4 * 2 ** 20:
            raise ValueError("the answer is too long")
        data = json.loads(f.read(size).decode("utf-8", "replace"))
    people = data.get("players") or {}
    names = [p["name"] for p in people.get("sample") or [] if re.fullmatch(r"[.*]?\w{1,32}", str(p.get("name")))]
    return int(people.get("online") or 0), names, str((data.get("version") or {}).get("name") or "")


def _fill(value, name):
    if isinstance(value, str):
        return value.replace("{memory_file}", name)
    return value


class MinecraftServer(Server):
    def __init__(self, definition):
        d = copy.deepcopy(definition)
        name = memory_file(d["install_dir"], d.get("start_script") or "")
        d["configs"] = [{k: _fill(v, name) for k, v in c.items()} for c in d["configs"] if name or c["id"] != "memory"]
        super().__init__(d)
        self.properties = os.path.join(self.dir, "server.properties")
        self._answer, self._asked, self._answered = None, 0, None

    @property
    def exe(self):
        """Java, if the server is there."""
        if not os.path.isfile(self.usual_exe):
            return self.usual_exe
        try:
            return self._proc.exe() if self._proc else shutil.which("java") or self.usual_exe
        except psutil.Error:
            return self.usual_exe

    @property
    def modded(self):
        return False  # a mod loader has no program of its own here: the start script says what to run

    def process(self):
        proc = self._proc
        if proc is not None and proc.is_running():
            return proc
        self._proc, hidden = None, []
        for p in psutil.process_iter(["name"]):
            if (p.info["name"] or "").lower() not in JAVA:
                continue
            try:
                if os.path.normcase(os.path.normpath(p.cwd())) == os.path.normcase(self.dir):
                    return self._found(p)
            except psutil.AccessDenied:
                hidden.append(p)
            except (psutil.Error, OSError):
                continue
        return self._behind_service(hidden) or self._on_port(hidden) if hidden else None

    def _found(self, p):
        self._proc = p
        try:
            p.cpu_percent()
        except psutil.Error:
            pass
        return p

    def _behind_service(self, candidates):
        """Windows doesn't say where another account's program runs, but it does say what started it."""
        service = self.find_service(services.list_services())
        if not service or service["status"] == "stopped":
            return None
        try:
            pid = psutil.win_service_get(service["name"]).pid()
        except (psutil.Error, OSError):
            return None
        for p in candidates:
            try:
                if pid and pid in [q.pid for q in p.parents()]:
                    return self._found(p)
            except psutil.Error:
                continue
        return None

    def _on_port(self, candidates):
        """One that was started as administrator by hand: by the port it listens on. Not one that a service runs, because
        servers that take turns often have the same port."""
        port = self._setting({"config": "settings", "field": "server-port"})
        pids = {c.pid for c in psutil.net_connections("tcp") if c.status == psutil.CONN_LISTEN and c.laddr.port == port}
        return next((self._found(p) for p in candidates if p.pid in pids and not self._has_service(p)), None)

    @staticmethod
    def _has_service(p):
        try:
            return any(q.name().lower().startswith("nssm") for q in p.parents())
        except psutil.Error:
            return True

    # ---- state ----
    def snapshot(self, all_services):
        """Asks the server itself who's on. Its log starts over every day, so that doesn't always say."""
        snap = super().snapshot(all_services)
        if not snap["running"]:
            self._answer = None
            return snap
        if snap["started"] != self._answered:  # started again since, so what the last run said doesn't count
            self._answer, self._asked, self._answered = None, 0, snap["started"]
        if time.time() - self._asked > 8:
            try:
                self._answer = ping(int(self._setting({"config": "settings", "field": "server-port"}) or 25565))
            except (OSError, ValueError, TypeError, KeyError):
                self._answer = None
            self._asked = time.time()
        if self._answer is None:
            snap.update(state="Starting", players=[])
            return snap
        online, names, version = self._answer
        known = names + [n for n in snap["players"] if n not in names]
        snap.update(state="Running", online=online, players=known[:online])
        if version:
            self.log.facts["Minecraft version"] = version
        return snap

    def online(self):
        snap = self.snapshot(services.list_services())
        return snap.get("online") if snap["running"] else 0

    def counted(self, snap):
        return snap.get("online") if snap["running"] and snap["state"] == "Running" else None

    def environment(self):
        """Makes sure the script finds a Java that's new enough for this server, if there's one on the PC."""
        from . import java
        return java.environment(self)

    # ---- stopping ----
    def stop(self):
        alerts.stopping(self.id)  # so it isn't taken for a crash
        found = services.list_services()
        service = self.find_service(found)
        p = self.process()
        if service and service["status"] != "stopped":
            self._resume = services.running_dependents(service["name"], found)
            ops = [{"op": "stop", "name": service["name"], "timeout": self.stop_timeout + 30}]
            if p:
                # In one step, because the start script may start the server again a few seconds after it closes.
                ops.insert(0, {"op": "close", "name": service["name"], "pid": p.pid, "text": self.console["stop"],
                               "properties": self.properties, "timeout": self.stop_timeout})
            services.change(ops)
            p = self.process()
        if not p:
            return
        window = self._window(p)
        if not close(p.pid, self.properties, self.console["stop"]):
            raise ServerError(f"Couldn't reach {self.name} to stop it safely. Type stop in its window yourself, or turn on RCON "
                              "on the Settings tab so that the app can always reach it.")
        self._wait_for_exit(p)
        for q in window:
            try:
                q.kill()
            except psutil.Error:
                pass
        end = time.time() + 3
        while time.time() < end:
            if self.process():
                raise ServerError(f"{self.name} saved and closed, but something started it again. Close its window to keep it "
                                  "stopped.")
            time.sleep(0.5)

    def _window(self, p):
        """The command prompt running this server's start script, which would start the server again or wait for a key."""
        try:
            parent = p.parent()
            if parent and parent.name().lower() == "cmd.exe" and self.script and \
                    os.path.basename(self.script).lower() in " ".join(parent.cmdline()).lower():
                return [parent]
        except psutil.Error:
            pass
        return []

    def installed_build(self):
        """The modpack's version, if it has one. There's no Steam build."""
        from . import modpack
        version = modpack.installed(self.dir)[1]
        return {"build": version, "updated": 0, "branch": "public"} if version else None


def close(pid, properties, text):
    """Asks a server to save and close: through RCON if it's on, or else by typing in its window."""
    access = rcon.from_properties(properties)
    if access:
        try:
            rcon.command(*access, text, closing=True)
            return True
        except (OSError, rcon.RconError):
            pass  # turned on since the server started, for example
    return services.run_typing(pid, text)
