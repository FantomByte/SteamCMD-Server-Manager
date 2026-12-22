"""A small web page that tells Uptime Kuma, or anything else that can read one, which servers are up. The same background
task also sends alerts when a server crashes (alerts.py) or a drive gets full (disks.py), makes the every-few-hours world backups
(backups.py), sends them to the cloud (cloud.py), looks for updates that aren't
on the schedule (news.py), and records what the servers do (history.py).

It runs on its own as a Windows task from the moment the PC starts, so it works while the app is closed. The .exe runs a
copy of itself for that, kept with the app's data, so that the app can still be replaced. It only ever answers questions:
nothing can be changed through it, and it doesn't give out names, passwords or addresses."""
import datetime
import html
import http.server
import ipaddress
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from xml.sax.saxutils import escape

from . import alerts, auto_update, backups, cancel, cloud, disks, history, news, paths, services, settings
from .servers import load_games, load_servers

DEFAULT = {"on": False, "port": 8765, "network": False, "from": ""}
EVERY, STALE = 5, 60  # seconds between looks at the servers, and how old an answer may get
COPY = os.path.join(paths.DATA, "SteamCMD Server Manager Status.exe")


def plan():
    saved = settings.get("status")
    return {**DEFAULT, **(saved if isinstance(saved, dict) else {})}


def wanted(page=None, alert=None, backup=None, past=None, away=None):
    """Whether the background task should run: for the status page, alerts, backups every few hours or to the cloud, or the history.
    The history is recorded whenever it runs."""
    page, alert, backup, past = page or plan(), alert or alerts.plan(), backup or backups.plan(), past or history.plan()
    away = away or cloud.plan()
    return bool(page["on"] or alert["on"] or backup["every_hours"] or past["on"] or away["on"])


def everything():
    """What the running task goes by. It ends when this changes, and the task starts it again within a minute."""
    return plan(), alerts.plan(), backups.plan(), history.plan(), cloud.plan()


def describe(server, snap):
    """What's shown about one server. Up means its program is running."""
    out = {"id": server.id, "name": server.name, "up": bool(snap["running"]), "state": snap["state"].lower(),
           "players": None, "uptime": None, "build": (snap.get("build") or {}).get("build")}
    if snap["running"]:
        out["uptime"] = max(0, round(time.time() - snap.get("started", time.time())))
        if snap.get("online") is not None:
            out["players"] = snap["online"]
        elif not snap.get("players_unknown") and (server.player_api or server.log and (server.log.player_re or server.log.left_re)):
            out["players"] = len(snap["players"])
    return out


class Watcher:
    """Keeps an up-to-date answer for every server in settings.json."""

    def __init__(self, crashes=None, recorder=None):
        self.recorder = recorder
        self.servers, self.seen, self.found, self.at, self.lock = [], None, {}, 0, threading.Lock()
        self.crashes = crashes

    def _reload(self):
        changed = os.stat(settings.PATH).st_mtime_ns
        if changed != self.seen:
            entries = settings.servers()
            if self.seen is None or entries != self.entries:
                self.servers = load_servers(load_games()[0])[0]
            self.entries, self.seen = entries, changed

    def look(self):
        self._reload()
        try:
            running = services.list_services()
        except Exception:
            running = []  # Windows may not show services to a task while nobody is signed in. The programs still tell.
        found = {}
        for s in self.servers:
            try:
                snap = s.snapshot(running)
                found[s.id] = describe(s, snap)
                if self.crashes:
                    self.crashes.see(s, snap)
                    self.crashes.settle(s)
                if self.recorder:
                    self.recorder.add(s, snap)
            except Exception as e:
                found[s.id] = {"id": s.id, "name": s.name, "up": False, "state": f"couldn't be checked ({type(e).__name__})",
                               "players": None, "uptime": None, "build": None}
        if self.recorder:
            self.recorder.save()
        with self.lock:
            self.found, self.at = found, time.monotonic()

    def answer(self, path):
        """(HTTP status, dict) for a path, or None if there's nothing there."""
        with self.lock:
            found, age = self.found, time.monotonic() - self.at
        if not self.at or age > STALE:
            return 503, {"up": False, "state": "unknown", "error": "The servers couldn't be checked."}
        if path == "/status":
            return 200, {"up": sum(s["up"] for s in found.values()), "total": len(found), "servers": list(found.values())}
        one = found.get(path[len("/status/"):]) if path.startswith("/status/") else None
        return one and (200 if one["up"] else 503, one)


def page(servers):
    rows = "".join(f"<tr><td>{'🟢' if s['up'] else '🔴'}</td><td>{html.escape(s['name'])}</td><td>{html.escape(s['state'])}</td>"
                   f"<td>{'' if s['players'] is None else s['players']}</td><td><a href='/status/{s['id']}'>/status/{s['id']}"
                   "</a></td></tr>" for s in servers)
    return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'><meta http-equiv=refresh "
            "content=15><title>Game servers</title><style>body{font:16px system-ui;margin:2em;color-scheme:light dark}"
            "td,th{padding:.4em 1em .4em 0;text-align:left}</style><h1>Game servers</h1><table><tr><th></th><th>Server</th>"
            f"<th>State</th><th>Players</th><th>For Uptime Kuma</th></tr>{rows}</table>")


def make_web_server(watcher, port, network):
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version, sys_version = "ServerManager", ""
        timeout = 10

        def do_GET(self):
            path = self.path.split("?")[0].rstrip("/")
            if path:
                code, body = watcher.answer(path) or (404, {"error": "There's no such server."})
                body, kind = json.dumps(body, ensure_ascii=False).encode("utf-8"), "application/json"
            else:
                code, body = watcher.answer("/status")
                body, kind = page(body.get("servers", [])).encode("utf-8"), "text/html"
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        do_HEAD = do_GET

        def log_message(self, *args):
            pass

    class Web(http.server.ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = False  # on Windows that would let two programs share the port

        def handle_error(self, request, address):
            pass  # someone hung up
    return Web(("0.0.0.0" if network else "127.0.0.1", port), Handler)


def serve():
    """What the task runs. Ends when it's turned off, changed or replaced. The task starts the new one within a minute."""
    mine, program = everything(), _identity(sys.executable)
    if not wanted(*mine):
        return 0
    page = mine[0]
    watcher, web, tried = Watcher(alerts.CrashWatch(note=history.note), history.Recorder()), None, 0
    backing_up, looking, looked = threading.Event(), threading.Event(), None
    chores = Chores()
    while True:
        if page["on"] and not web and time.monotonic() - tried > 60:
            tried = time.monotonic()
            try:
                web = make_web_server(watcher, page["port"], page["network"])
                threading.Thread(target=web.serve_forever, daemon=True).start()
            except OSError:
                if not (mine[1]["on"] or mine[2]["every_hours"] or mine[3]["on"] or mine[4]["on"]):
                    return 1  # something else has the port; the task tries again within a minute
                # alerts and backups still work; the port is tried again in a minute
        try:
            watcher.look()
        except Exception:
            pass  # the answer gets too old, and then says so
        if mine[2]["every_hours"] and not backing_up.is_set():
            due = [s for s in watcher.servers if (watcher.found.get(s.id) or {}).get("up") and backups.due(s)
                   and time.time() >= _left_alone.get(s.id, 0)]
            if due:
                backing_up.set()
                threading.Thread(target=_back_up, args=(due, backing_up), daemon=True).start()
        if mine[1]["on"] and "disk" in mine[1]["events"] and watcher.at and not looking.is_set() and (
                looked is None or time.monotonic() - looked > disks.EVERY):
            looked = time.monotonic()
            looking.set()
            threading.Thread(target=_look_at_disks, args=(watcher.servers, looking), daemon=True).start()
        if mine[4]["on"] and watcher.at:
            chores.run("cloud", cloud.EVERY, lambda: cloud.look(watcher.servers))
        if mine[1]["on"] and "news" in mine[1]["events"] and watcher.at:
            chores.run("news", news.EVERY, lambda: news.look(watcher.servers), news.RETRY)
        time.sleep(EVERY)
        if _identity(sys.executable) != program or everything() != mine:
            if web:
                web.shutdown()
                web.server_close()
            cloud.stop()
            return 0


class Chores:
    """Slow things done every so often, each on a thread of its own and never twice at once."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.next, self.busy = clock, {}, set()

    def run(self, name, every, work, retry=None):
        """retry: how soon it's done again if work raises or returns False."""
        if name in self.busy or self.clock() < self.next.get(name, 0):
            return None
        self.busy.add(name)

        def go():
            fine = False
            try:
                fine = work() is not False
            except Exception:
                pass
            finally:
                self.next[name] = self.clock() + (every if fine or not retry else retry)
                self.busy.discard(name)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t


def _look_at_disks(servers, done):
    """On its own thread, because a network share that's off can take long to answer."""
    try:
        disks.look(servers)
    except Exception:
        pass  # tried again in a few minutes
    finally:
        done.clear()


_left_alone = {}  # {server id: when its backups go on}, after one was cancelled


def _back_up(servers, done):
    """The every-few-hours backups, one server after the other."""
    try:
        for s in servers:
            try:
                with cancel.shared(f"Backing up {s.name}"):
                    backups.make(s, "every few hours")
            except cancel.Cancelled as e:
                auto_update.record(f"{s.name}: {e}")
                _left_alone[s.id] = time.time() + backups.plan()["every_hours"] * 3600  # or it would start again at once
            except Exception as e:
                auto_update.record(f"{s.name}: not backed up. {e}")
                if not getattr(e, "told", False):  # then the alert about the full drive said so
                    alerts.send("failed", f"{s.name}: backup failed", f"{s.name} couldn't be backed up. {e}")
    finally:
        done.clear()


def _identity(path):
    try:
        s = os.stat(path)
        return s.st_size, s.st_mtime_ns
    except OSError:
        return None


# ---- turning it on and off ----
def task_name():
    return auto_update.task_name() + " - Status"


def rule_name():
    return f"{paths.NAME} status page"


def command():
    """(program, arguments) of the task."""
    return (COPY if paths.FROZEN else sys.executable), subprocess.list2cmdline(paths.arguments("--status-server"))


def task_xml(sid):
    """Runs as this person without needing a password, but also when nobody is signed in, and without administrator rights.
    Trying again every minute brings it back if it ended."""
    program, arguments = command()
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Tells Uptime Kuma which game servers are up, sends alerts and makes backups, for {paths.NAME}.</Description></RegistrationInfo>
  <Triggers><TimeTrigger><Repetition><Interval>PT1M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    <StartBoundary>{datetime.date.today():%Y-%m-%d}T00:00:00</StartBoundary><Enabled>true</Enabled></TimeTrigger>
    <BootTrigger><Enabled>true</Enabled></BootTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{escape(sid)}</UserId><LogonType>S4U</LogonType>
    <RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable><ExecutionTimeLimit>PT0S</ExecutionTimeLimit></Settings>
  <Actions Context="Author"><Exec><Command>{escape(program)}</Command><Arguments>{escape(arguments)}</Arguments></Exec></Actions>
</Task>
"""


def save(new):
    """Call from a worker thread: it may wait for Windows' permission prompt."""
    old = plan()
    new = {**new, "program": old.get("program")}
    if new["on"] and new["network"] and new["from"]:
        try:
            new["from"] = str(ipaddress.ip_network(new["from"], strict=False))
        except ValueError:
            raise services.ServiceError("Enter Uptime Kuma's IP address, such as 192.168.1.20, or leave it empty.")
    firewall = ("network", "from", "port", "on")
    ops = []
    if any(old[k] != new[k] for k in firewall) and (old["on"] and old["network"] or new["on"] and new["network"]):
        ops.append({"op": "firewall", "name": rule_name(), "port": new["port"] if new["on"] and new["network"] else None,
                    "from": new["from"] or "localsubnet"})
    changing(lambda: settings.put("status", new), lambda: settings.put("status", old), ops)


def changing(put, undo, ops=()):
    """Saves a setting that may turn the background task on or off, and tells Windows. Undone if Windows says no.
    Call from a worker thread."""
    was, before = wanted(), plan().get("program")
    put()
    now, program = wanted(), command()[0]
    ops = list(ops)
    if now:
        if paths.FROZEN:
            refresh_copy(force=True)
        if not was or before != program:
            ops.append({"op": "schedule", "name": task_name(), "xml": task_xml(auto_update._my_sid()), "run": True})
    elif was:
        ops.append({"op": "unschedule", "name": task_name()})
    try:
        if ops:
            services.change(ops)
        if now:
            settings.put("status", {**plan(), "program": program})
    except Exception:
        undo()
        raise


def copy_needed():
    """The tasks of the web portal and of the automatic restarts run the same copy."""
    from . import care
    portal = settings.get("portal")
    return wanted() or care.wanted() or bool(isinstance(portal, dict) and portal.get("on"))


def refresh_copy(force=False):
    """Gives the task the same version as the app. A running copy can be renamed but not replaced, and ends by itself."""
    if not paths.FROZEN or not (force or copy_needed()) or _identity(sys.executable) == _identity(COPY):
        return
    new, old = COPY + ".new", COPY + ".old"
    shutil.copy2(sys.executable, new)
    if os.path.exists(old):
        os.remove(old)
    if os.path.exists(COPY):
        os.rename(COPY, old)
    os.rename(new, COPY)


def keep_current():
    """For when the app opens: it may have been updated. If the last copy is still in use, the next time will do."""
    try:
        refresh_copy()
    except (OSError, settings.SettingsError):
        pass


def ask(port, path="/status"):
    """What the status page says right now, or None if it isn't running."""
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{port}{path}", timeout=3) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except ValueError:
            return None
    except (OSError, ValueError):
        return None
