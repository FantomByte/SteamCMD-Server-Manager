"""The web portal: see and control the servers from a browser on another PC or a phone.

Like the status page, it runs as a Windows task from the moment the PC starts, so it works while the app is closed and when
nobody is signed in. Unlike the status page it can change things, so it needs a password, and it runs with administrator
rights, because starting and stopping a Windows service needs them.

That task can't reach windows on the desktop. So servers are only started, stopped, restarted and updated from the portal
when they run as a Windows service (see the Service tab); for the others it shows their state and log, backs them up, and
sends commands that go through RCON, telnet or an API.

It speaks plain HTTP. Use it in your own network or over a VPN, or put a reverse proxy with HTTPS in front of it. Don't
forward its port on your router."""
import collections
import datetime
import hashlib
import hmac
import http.server
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from xml.sax.saxutils import escape

from . import alerts, auto_update, backups, cancel, care, history, memory, paths, remote, services, settings, status, steamcmd
from .servers import load_games, load_servers

DEFAULT = {"on": False, "port": 8770, "network": True, "from": "", "password": None, "friends": None}
ITERATIONS = 310_000
MIN_PASSWORD = 10
COOKIE = "portal_session"
IDLE, LONGEST = 12 * 3600, 7 * 86400  # sessions end after this long unused, or this long in all
TRIES, TRIES_TIME, ALL_TRIES = 5, 600, 30  # wrong passwords allowed per address, in this many seconds, and from everyone
EVERY = 3
BODY_LIMIT = 64 * 1024
ASSETS = os.path.join(paths.APP, "manager", "web")
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".png": "image/png"}  # not from the registry


class PortalError(Exception):
    pass


class LowMemory(PortalError):
    """Starting it could make the PC run out of memory. The owner may do it anyway."""


def plan():
    saved = settings.get("portal")
    return {**DEFAULT, **(saved if isinstance(saved, dict) else {})}


def settings_part(p):
    """What the running portal goes by. It ends when this changes, and the task starts it again within a minute."""
    return {k: p[k] for k in ("on", "port", "network", "from", "password", "friends")}


# ---- passwords ----
def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)
    return {"salt": salt.hex(), "hash": digest.hex(), "iterations": ITERATIONS}


def check_password(stored, password):
    if not stored or not isinstance(password, str):
        return False
    try:
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(stored["salt"]),
                                     int(stored["iterations"]))
        return hmac.compare_digest(digest.hex(), stored["hash"])
    except (KeyError, ValueError, TypeError):
        return False


class Sessions:
    def __init__(self, clock=time.time):
        self.clock, self.lock, self.open, self.failures = clock, threading.Lock(), {}, collections.defaultdict(list)

    def claim(self, address):
        """Seconds until this address may try a password again, or 0. When it may, the try counts as wrong right away, until
        begin() takes it back: otherwise many guesses sent at the same moment would all get in before one is counted."""
        now = self.clock()
        with self.lock:
            for key in list(self.failures):
                self.failures[key] = [t for t in self.failures[key] if now - t < TRIES_TIME]
                if not self.failures[key]:
                    del self.failures[key]
            everyone = sorted(t for times in self.failures.values() for t in times)
            mine = self.failures.get(address, [])
            if len(mine) >= TRIES:
                return int(mine[0] + TRIES_TIME - now) + 1
            if len(everyone) >= ALL_TRIES:
                return int(everyone[-ALL_TRIES] + TRIES_TIME - now) + 1
            self.failures[address].append(now)
        return 0

    def begin(self, address, friend=False):
        token, now = secrets.token_urlsafe(32), self.clock()
        with self.lock:
            if friend:  # only takes its own try back, or friends could go on guessing the real password
                if self.failures.get(address):
                    self.failures[address].pop()
            else:
                self.failures.pop(address, None)
            self.open[token] = {"made": now, "used": now, "friend": friend}
        return token

    def valid(self, token):
        now = self.clock()
        with self.lock:
            found = token and self.open.get(token)
            if not found:
                return False
            if now - found["used"] > IDLE or now - found["made"] > LONGEST:
                del self.open[token]
                return False
            found["used"] = now
            return True

    def is_friend(self, token):
        with self.lock:
            return bool((self.open.get(token) or {"friend": True})["friend"])

    def end(self, token):
        with self.lock:
            self.open.pop(token, None)


# ---- what the servers are doing ----
class Jobs:
    """At most one action at a time per server, in its own thread, keeping what it reported."""

    def __init__(self):
        self.lock, self.found = threading.Lock(), {}

    def start(self, server_id, title, work):
        with self.lock:
            now = self.found.get(server_id)
            if now and now["running"]:
                raise PortalError(f"Wait until “{now['title']}” has finished.")
            job = {"title": title, "running": True, "error": None, "lines": collections.deque(maxlen=300),
                   "started": time.time(), "ended": None}
            self.found[server_id] = job

        def run():
            try:
                work(lambda line: job["lines"].append(str(line)))
            except (Exception, cancel.Cancelled) as e:
                job["error"] = str(e) or type(e).__name__
            finally:
                job["running"], job["ended"] = False, time.time()
        threading.Thread(target=run, daemon=True).start()
        return job

    def show(self, server_id, lines=False):
        with self.lock:
            job = self.found.get(server_id)
        if not job:
            return None
        out = {k: job[k] for k in ("title", "running", "error", "started", "ended")}
        if lines:
            out["lines"] = list(job["lines"])
        return out


class State:
    """Keeps an up-to-date picture of every server in settings.json."""

    def __init__(self):
        self.lock, self.servers, self.snaps, self.at, self.seen, self.entries = threading.Lock(), [], {}, 0, None, None
        self.latest, self.jobs, self.promised, self.starting = {}, Jobs(), {}, threading.Lock()

    def _reload(self):
        changed = os.stat(settings.PATH).st_mtime_ns
        if changed != self.seen:
            entries = settings.servers()
            if entries != self.entries:
                servers = load_servers(load_games()[0])[0]
                with self.lock:
                    self.servers = servers
            self.entries, self.seen = entries, changed

    def look(self):
        self._reload()
        try:
            found = services.list_services()
        except Exception:
            found = []
        snaps = {}
        for s in list(self.servers):
            try:
                snaps[s.id] = s.snapshot(found)
            except Exception as e:
                snaps[s.id] = {"running": False, "state": f"Couldn't be checked ({type(e).__name__})", "service": None,
                               "players": [], "joined": [], "installed": False, "build": None}
        with self.lock:
            self.snaps, self.at = snaps, time.time()

    def server(self, server_id):
        with self.lock:
            found = next((s for s in self.servers if s.id == server_id), None)
            return found, self.snaps.get(server_id)

    def claim_memory(self, server):
        """What's missing to start it, or None. If it fits, it's counted from now on, also before its program runs."""
        with self.starting:
            short = memory.shortage(server, list(self.servers), self.snaps, self.promised)
            if not short:
                self.promised[server.id] = time.time()
            return short

    def describe(self, s, snap):
        service = snap.get("service")
        controlled = bool(service)
        tracks = bool(s.player_api or s.log and (s.log.player_re or s.log.left_re))
        out = {"id": s.id, "name": s.name, "game": s.d.get("game_name") or s.d.get("name", ""),
               "color": (s.d.get("brand") or {}).get("color"),
               "state": snap["state"], "running": bool(snap["running"]), "installed": bool(snap.get("installed")),
               "uptime": round(time.time() - snap["started"]) if snap["running"] and snap.get("started") else None,
               "cpu": round(snap.get("cpu", 0), 1) if snap["running"] else None,
               "memory": round(snap.get("memory", 0) / 2 ** 30, 2) if snap["running"] else None,
               "players": list(snap.get("players") or []) if tracks else None,
               "online": snap.get("online") if snap.get("online") is not None else
               (len(snap.get("players") or []) if tracks and snap["running"] else None),
               "players_note": snap.get("players_unknown"),
               "build": (snap.get("build") or {}).get("build"), "latest": self.latest.get(s.id),
               "service": service["status"] if service else None,
               "can_control": controlled,
               "control_note": "" if controlled else "Run it as a Windows service (on its Service tab in the app) to start, "
                                                     "stop and update it from here.",
               "can_command": remote.can_command(s) and remote.how(s) != "console",
               "examples": (s.d.get("commands") or {}).get("examples", []),
               "player_actions": remote.player_actions(s) if s.player_api or remote.how(s) != "console" else [],
               "can_update": bool(s.d.get("steam_app_id")) and not s.in_steam,
               "has_log": bool(s.log), "job": self.jobs.show(s.id)}
        return out

    def everything(self):
        with self.lock:
            pairs = [(s, self.snaps.get(s.id)) for s in self.servers]
            at = self.at
        return {"checked": at, "servers": [self.describe(s, snap) for s, snap in pairs if snap]}

    def for_friends(self):
        """Only the servers friends may start, and only what they need: no logs, names of players, builds or errors."""
        with self.lock:
            pairs = [(s, self.snaps.get(s.id)) for s in self.servers]
            at = self.at
        out = []
        for s, snap in pairs:
            if not snap or not care.rules(s.id)["friends"]:
                continue
            job = self.jobs.show(s.id)
            out.append({"id": s.id, "name": s.name, "game": s.d.get("game_name") or s.d.get("name", ""), "friend": True,
                        "color": (s.d.get("brand") or {}).get("color"), "state": snap["state"], "running": bool(snap["running"]),
                        "installed": bool(snap.get("installed")), "online": s.counted(snap),
                        "can_control": bool(snap.get("service")),
                        "job": job and {"title": job["title"], "running": job["running"],
                                        "error": job["error"] and "That didn't work. Ask the person who runs the servers."}})
        return {"checked": at, "servers": out}


# ---- actions ----
def _need_control(server, snap):
    if not snap or not snap.get("service"):
        raise PortalError(f"{server.name} doesn't run as a Windows service, so it can't be started or stopped from the "
                          "portal. Make it a service on its Service tab in the app.")


def act(state, server_id, action, body):
    """Starts an action. Returns a short message. Raises PortalError."""
    s, snap = state.server(server_id)
    if not s:
        raise PortalError("There's no such server.")
    if action in ("start", "stop", "restart"):
        _need_control(s, snap)
        if action == "start" and snap["running"]:
            raise PortalError(f"{s.name} is already running.")
        if action in ("stop", "restart") and not snap["running"] and snap["service"]["status"] == "stopped":
            raise PortalError(f"{s.name} isn't running.")
        if action == "start" and body.get("anyway") is not True:
            short = state.claim_memory(s)
            if short:
                raise LowMemory(memory.explain(s, short))

        def work(report):
            if action in ("stop", "restart"):
                report(f"Stopping {s.name}…")
                s.stop()
            if action in ("start", "restart"):
                report(f"Starting {s.name}…")
                try:
                    s.start()
                except Exception:
                    state.promised.pop(s.id, None)  # it takes no memory after all
                    raise
            report("Done.")
        state.jobs.start(s.id, action.capitalize(), work)
        return f"{action.capitalize()}ing {s.name}."
    if action == "backup":
        def work(report):
            problem = backups.missing(s)
            if problem:
                raise PortalError(problem)
            with cancel.shared(f"Backing up {s.name} from the web portal"):
                path = backups.make(s, "by hand", report)
            report(f"Backed up to {os.path.basename(path)}.")
        state.jobs.start(s.id, "Back up", work)
        return f"Backing up {s.name}."
    if action == "check_update":
        if not s.d.get("steam_app_id") or s.in_steam:
            raise PortalError(f"{s.name} isn't updated through SteamCMD.")

        def work(report):
            found = auto_update.latest([s])
            if s.id not in found:
                raise PortalError("Steam didn't say which build is the latest.")
            state.latest[s.id] = found[s.id]
            have = (s.installed_build() or {}).get("build")
            report(f"Installed build {have}, latest build {found[s.id]}." +
                   (" An update is available." if have != found[s.id] else " It's up to date."))
        state.jobs.start(s.id, "Check for updates", work)
        return "Asking Steam."
    if action == "update":
        newest = state.latest.get(s.id)
        if not newest:
            raise PortalError("Check for updates first.")
        if snap["running"]:
            _need_control(s, snap)
        if auto_update.is_held(s):
            raise PortalError(f"{s.name} is held at its build. Let it go on its Update tab in the app first.")
        if not os.path.isfile(steamcmd.find()):
            raise PortalError("SteamCMD isn't installed.")

        def work(report):
            with cancel.shared(f"Updating {s.name} from the web portal"):
                auto_update.update(s, newest, report)
        state.jobs.start(s.id, "Update", work)
        return f"Updating {s.name}. It starts again afterwards if it was running."
    if action == "command":
        text = str(body.get("text", ""))[:500]
        if remote.how(s) == "console":
            raise PortalError("This server takes commands in its window, which the portal can't reach.")
        try:
            return remote.run(s, text) or "(no answer)"
        except remote.RemoteError as e:
            raise PortalError(str(e))
    if action in ("kick", "ban"):
        name = str(body.get("name", ""))[:100]
        if action not in remote.player_actions(s) or not s.player_api and remote.how(s) == "console":
            raise PortalError(f"Players can't be {action}ed from the portal on this server.")
        try:
            remote.act(s, action, name)
        except remote.RemoteError as e:
            raise PortalError(str(e))
        return f"{name} was {'kicked' if action == 'kick' else 'banned'}."
    raise PortalError("Unknown action.")


def friend_start(state, server_id, where):
    """Starts a server for a friend, if they may. Raises PortalError."""
    s, snap = state.server(server_id)
    if not s or not snap or not care.rules(server_id)["friends"]:
        raise PortalError("There's no such server.")
    if not snap.get("service"):
        raise PortalError(f"{s.name} can't be started from here.")
    try:
        message = act(state, server_id, "start", {})
    except LowMemory as e:
        auto_update.record(f"{s.name}: a friend couldn't start it from {where}. {e}")
        raise PortalError(f"The PC doesn't have enough free memory for {s.name} right now. Another server has to stop first.")
    history.note(server_id, "asked", where)
    auto_update.record(f"{s.name}: started by a friend, from {where}.")
    threading.Thread(target=alerts.send, daemon=True, args=("idle", f"{s.name} is starting", f"A friend started {s.name} from "
                                                            f"{where}.")).start()
    return message


def log_lines(state, server_id, everything):
    s, _ = state.server(server_id)
    if not s:
        raise PortalError("There's no such server.")
    if not s.log:
        return []
    return list(s.log.lines if everything else s.log.key_lines)[-400:]


# ---- the web server ----
SECURITY = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; "
                                       "base-uri 'none'", "Cache-Control": "no-store"}


def same_origin(headers):
    """A browser says where a request comes from. It must be this portal, so other sites can't act in your name."""
    origin = headers.get("Origin")
    if not origin:
        return True  # not a browser, or an old one; the cookie is SameSite=Strict anyway
    hosts = {h.strip().lower() for h in (headers.get("Host"), headers.get("X-Forwarded-Host")) if h}
    m = re.fullmatch(r"https?://([^/]+)", origin.strip().lower())
    return bool(m) and m.group(1) in hosts


def make_web_server(state, sessions, p):
    stored, friends = p["password"], p.get("friends")

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version, sys_version = "ServerManager", ""
        protocol_version = "HTTP/1.1"
        timeout = 20

        # ---- answering ----
        def send(self, code, body, kind="application/json", headers=None):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", kind + ("; charset=utf-8" if kind.startswith(("text", "application/j")) else ""))
            self.send_header("Content-Length", str(len(data)))
            for k, v in {**SECURITY, **(headers or {})}.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def token(self):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == COOKIE:
                    return v
            return None

        def signed_in(self):
            return sessions.valid(self.token())

        def friend(self):
            return sessions.is_friend(self.token())

        def cookie(self, value, age):
            secure = "; Secure" if (self.headers.get("X-Forwarded-Proto") or "").lower() == "https" else ""
            return f"{COOKIE}={value}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}{secure}"

        def body(self):
            size = int(self.headers.get("Content-Length") or 0)
            if size > BODY_LIMIT:
                raise PortalError("That's too much.")
            raw = self.rfile.read(size) if size else b"{}"
            try:
                found = json.loads(raw or b"{}")
            except ValueError:
                raise PortalError("That wasn't understood.")
            return found if isinstance(found, dict) else {}

        # ---- reading ----
        def do_GET(self):
            path = self.path.split("?")[0]
            query = self.path.partition("?")[2]
            if path in ("/", "/index.html"):
                return self.asset("index.html")
            if path in ("/portal.js", "/portal.css", "/icon.png"):
                return self.asset(path[1:])
            if path == "/api/ping":
                return self.send(200, {"ok": True, "signed_in": self.signed_in()})
            if not path.startswith("/api/"):
                return self.send(404, {"error": "There's nothing here."})
            if not self.signed_in():
                return self.send(401, {"error": "Sign in first."})
            if self.friend():
                return self.send(200, state.for_friends()) if path == "/api/servers" else \
                    self.send(403, {"error": "Not for friends."})
            if path == "/api/servers":
                return self.send(200, state.everything())
            m = re.fullmatch(r"/api/servers/([^/]+)/(log|job)", path)
            if m:
                try:
                    if m.group(2) == "log":
                        return self.send(200, {"lines": log_lines(state, m.group(1), "all=1" in query)})
                    return self.send(200, {"job": state.jobs.show(m.group(1), lines=True)})
                except PortalError as e:
                    return self.send(404, {"error": str(e)})
            return self.send(404, {"error": "There's nothing here."})
        do_HEAD = do_GET

        def asset(self, name):
            try:
                with open(os.path.join(ASSETS, name), "rb") as f:
                    data = f.read()
            except OSError:
                return self.send(404, {"error": "There's nothing here."})
            self.send(200, data, TYPES[os.path.splitext(name)[1]])

        # ---- changing ----
        def do_POST(self):
            path, address = self.path.split("?")[0], self.client_address[0]
            if self.headers.get("X-Portal") != "1" or not same_origin(self.headers):
                return self.send(403, {"error": "Not from this page."})
            try:
                body = self.body()
            except PortalError as e:
                return self.send(400, {"error": str(e)})
            if path == "/api/login":
                wait = sessions.claim(address)
                if wait:
                    return self.send(429, {"error": f"Too many wrong passwords. Try again in {wait // 60 + 1} minutes."})
                if not check_password(stored, body.get("password")):
                    if check_password(friends, body.get("password")):
                        return self.send(200, {"ok": True}, headers={
                            "Set-Cookie": self.cookie(sessions.begin(address, friend=True), LONGEST)})
                    time.sleep(1)
                    return self.send(401, {"error": "That password isn't right."})
                return self.send(200, {"ok": True}, headers={"Set-Cookie": self.cookie(sessions.begin(address), LONGEST)})
            if path == "/api/logout":
                sessions.end(self.token())
                return self.send(200, {"ok": True}, headers={"Set-Cookie": self.cookie("", 0)})
            if not self.signed_in():
                return self.send(401, {"error": "Sign in first."})
            m = re.fullmatch(r"/api/servers/([^/]+)/(\w+)", path)
            if not m:
                return self.send(404, {"error": "There's nothing here."})
            try:
                if self.friend():
                    if m.group(2) != "start":
                        return self.send(403, {"error": "Not for friends."})
                    return self.send(200, {"ok": True, "message": friend_start(state, m.group(1), "the web portal")})
                return self.send(200, {"ok": True, "message": act(state, m.group(1), m.group(2), body)})
            except PortalError as e:
                return self.send(409, {"error": str(e), "can_insist": isinstance(e, LowMemory)})
            except Exception as e:
                return self.send(500, {"error": f"That didn't work: {e}"})

        def log_message(self, *args):
            pass

    class Web(http.server.ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = False

        def handle_error(self, request, address):
            pass
    return Web(("0.0.0.0" if p["network"] else "127.0.0.1", p["port"]), Handler)


def serve():
    """What the task runs. Ends when it's turned off, changed or replaced, and the task starts it again within a minute."""
    mine, program = settings_part(plan()), status._identity(sys.executable)
    if not mine["on"] or not mine["password"]:
        return 0
    state, sessions = State(), Sessions()
    try:
        web = make_web_server(state, sessions, mine)
    except OSError:
        return 1  # something else has the port; the task tries again within a minute
    threading.Thread(target=web.serve_forever, daemon=True).start()
    try:
        while True:
            try:
                state.look()
            except Exception:
                pass
            time.sleep(EVERY)
            if status._identity(sys.executable) != program or settings_part(plan()) != mine:
                busy = any((state.jobs.show(s.id) or {}).get("running") for s in state.servers)
                if not busy:
                    return 0
    finally:
        web.shutdown()
        web.server_close()


# ---- turning it on and off ----
def task_name():
    return auto_update.task_name() + " - Web portal"


def rule_name():
    return f"{paths.NAME} web portal"


def task_xml(sid):
    """Runs as this person without needing a password, also when nobody is signed in, with administrator rights so it can
    start and stop services. Trying again every minute brings it back if it ended."""
    program, _ = status.command()
    arguments = subprocess.list2cmdline(paths.arguments("--web-portal"))
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>The web portal of {paths.NAME}.</Description></RegistrationInfo>
  <Triggers><TimeTrigger><Repetition><Interval>PT1M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    <StartBoundary>{datetime.date.today():%Y-%m-%d}T00:00:00</StartBoundary><Enabled>true</Enabled></TimeTrigger>
    <BootTrigger><Enabled>true</Enabled></BootTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{escape(sid)}</UserId><LogonType>S4U</LogonType>
    <RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable><ExecutionTimeLimit>PT0S</ExecutionTimeLimit></Settings>
  <Actions Context="Author"><Exec><Command>{escape(program)}</Command><Arguments>{escape(arguments)}</Arguments></Exec></Actions>
</Task>
"""


def save(new, password="", friends=None):
    """new: {on, port, network, from}. password: a new one, or "" to keep the one there is. friends: the password friends
    sign in with, None to keep it, or "" to have none.
    Call from a worker thread: it may wait for Windows' permission prompt."""
    old = plan()
    new = {**old, **new}
    if password:
        if len(password) < MIN_PASSWORD:
            raise PortalError(f"Use a password of at least {MIN_PASSWORD} characters.")
        new["password"] = hash_password(password)
    if friends:
        if len(friends) < MIN_PASSWORD:
            raise PortalError(f"Use a password of at least {MIN_PASSWORD} characters for friends too.")
        if check_password(new["password"], friends):
            raise PortalError("Friends need another password than yours, or they could do everything.")
        new["friends"] = hash_password(friends)
    elif friends == "":
        new["friends"] = None
    elif password and check_password(new["friends"], password):
        raise PortalError("Friends already use that password. Choose another one for yourself.")
    if new["on"] and not new["password"]:
        raise PortalError("Choose a password first.")
    if new["on"] and new["network"] and new["from"]:
        try:
            new["from"] = ",".join(str(ipaddress.ip_network(part.strip(), strict=False))
                                   for part in new["from"].split(",") if part.strip())
        except ValueError:
            raise PortalError("Enter addresses such as 192.168.1.20 or 10.8.0.0/24, separated by commas, or leave it empty.")
    program = status.command()[0]
    ops = []
    if any(old[k] != new[k] for k in ("network", "from", "port", "on")) and (old["on"] and old["network"] or
                                                                           new["on"] and new["network"]):
        ops.append({"op": "firewall", "name": rule_name(), "port": new["port"] if new["on"] and new["network"] else None,
                    "from": new["from"] or "localsubnet"})
    if new["on"]:
        if paths.FROZEN:
            status.refresh_copy(force=True)
        if not old["on"] or old.get("program") != program:
            ops.append({"op": "schedule", "name": task_name(), "xml": task_xml(auto_update._my_sid()), "run": True})
    elif old["on"]:
        ops.append({"op": "unschedule", "name": task_name()})
    settings.put("portal", {**new, "program": program if new["on"] else old.get("program")})
    try:
        if ops:
            services.change(ops)
    except Exception:
        settings.put("portal", old)
        raise


def ask(port):
    """What the portal says about itself, or None if it isn't running."""
    return status.ask(port, "/api/ping")
