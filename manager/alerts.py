"""Alerts sent to a webhook (Discord, Gotify, ntfy, or any address that takes JSON) when something happens to a server:
it crashes, keeps crashing, comes back, is updated or restarted, or a backup fails, or when a drive gets full (disks.py).

Crashes are noticed by the background task that also runs the Uptime Kuma page (see status.py), so they're seen while
the app is closed. A server stopped by this app isn't a crash: Server.stop() leaves a note in the "stopping" folder."""
import datetime
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import paths, settings

KINDS = [("discord", "Discord webhook"), ("gotify", "Gotify"), ("ntfy", "ntfy"), ("json", "Other (JSON)")]
EVENTS = [("crash", "A server stops without being stopped from this app"),
          ("loop", "A server keeps crashing (3 times in 15 minutes)"),
          ("back", "A server that crashed is running again"),
          ("update", "A scheduled update installs a new build"),
          ("failed", "A scheduled update, restart or backup fails"),
          ("restart", "A scheduled restart is done"),
          ("care", "A server is restarted automatically, over memory or because it hangs"),
          ("idle", "A server is stopped because nobody plays, or a friend starts one"),
          ("news", "Java or a mod loader has an update, which you install yourself"),
          ("disk", "A drive with servers or backups is getting full, or has no room for a backup")]
DEFAULT = {"on": False, "kind": "discord", "url": "", "events": ["crash", "loop", "back", "failed", "care", "news", "disk"], "disk_gb": 20,
           "known": [key for key, _ in EVENTS]}
URGENT = {"crash", "loop", "failed", "care", "disk"}
STOPPING = os.path.join(paths.DATA, "stopping")
INTENDED = 15 * 60  # seconds a stop from this app counts for
LOOP_COUNT, LOOP_TIME = 3, 15 * 60
TIMEOUT = 10


class AlertError(Exception):
    pass


def plan():
    saved = settings.get("alerts")
    mine = {**DEFAULT, **(saved if isinstance(saved, dict) else {})}
    if isinstance(saved, dict) and "disk_gb" not in saved and "disk" not in mine["events"]:
        mine["events"] = [*mine["events"], "disk"]  # saved before there was a disk alert, so nobody turned it off
    for key in ("care", "news"):  # added later, so nobody turned them off
        if isinstance(saved, dict) and key not in saved.get("known", ()) and key not in mine["events"]:
            mine["events"] = [*mine["events"], key]
    mine["events"] = [key for key, _ in EVENTS if key in mine["events"]]
    mine["known"] = DEFAULT["known"]
    return mine


def check(new):
    """Raises AlertError if the address can't work."""
    if new["on"] and not re.match(r"https?://[^\s/]+", new["url"] or ""):
        raise AlertError("Enter the address to send alerts to. It starts with https:// or http://.")


def save(new):
    check(new)
    settings.put("alerts", new)


# ---- sending ----
def request(kind, url, title, text, urgent):
    """The request for one alert, without sending it."""
    if kind == "discord":
        body = {"username": "Server Manager", "content": f"**{title}**\n{text}"[:2000], "allowed_mentions": {"parse": []}}
        return urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    if kind == "gotify":
        body = {"title": title, "message": text, "priority": 8 if urgent else 5}
        parts = urllib.parse.urlsplit(url)
        if not parts.path.rstrip("/").endswith("/message"):
            parts = parts._replace(path=parts.path.rstrip("/") + "/message")
        return urllib.request.Request(urllib.parse.urlunsplit(parts), json.dumps(body).encode(),
                                      {"Content-Type": "application/json"})
    if kind == "ntfy":
        headers = {"Title": title.encode("utf-8").decode("latin-1", "replace"), "Priority": "high" if urgent else "default",
                   "Tags": "warning" if urgent else "white_check_mark"}
        return urllib.request.Request(url, text.encode("utf-8"), headers)
    body = {"title": title, "message": text, "urgent": urgent, "time": datetime.datetime.now().isoformat(timespec="seconds")}
    return urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})


def post(kind, url, title, text, urgent):
    req = request(kind, url, title, text, urgent)
    req.add_header("User-Agent", f"{paths.NAME.replace(' ', '')}")
    try:
        with urllib.request.build_opener().open(req, timeout=TIMEOUT) as r:
            r.read()
    except urllib.error.HTTPError as e:
        raise AlertError(f"The address answered with error {e.code}. Check that it's right.")
    except (OSError, ValueError) as e:
        raise AlertError(f"The alert couldn't be sent: {getattr(e, 'reason', None) or e}")


def send(event, title, text):
    """Sends one alert if alerts are on and this kind is wanted. Never raises: an alert that can't go out mustn't stop
    the work that wanted to send it."""
    mine = plan()
    if not mine["on"] or event not in mine["events"]:
        return False
    try:
        post(mine["kind"], mine["url"], title, text, event in URGENT)
        return True
    except Exception:
        return False


def test(new):
    """Call from a worker thread. Raises AlertError if it didn't arrive."""
    check({**new, "on": True})
    post(new["kind"], new["url"], "Test from Server Manager", "Alerts from SteamCMD Server Manager arrive here.", False)


# ---- stops this app asked for ----
def _note(server_id):
    return os.path.join(STOPPING, re.sub(r'[\\/:*?"<>|]', "_", server_id))


def stopping(server_id):
    """Called just before the app stops a server."""
    try:
        os.makedirs(STOPPING, exist_ok=True)
        with open(_note(server_id), "w") as f:
            f.write(str(time.time()))
    except OSError:
        pass


def was_stopped(server_id, now=None, started=0):
    """Whether the app stopped it just now. A stop from before the program started was of an earlier run."""
    try:
        with open(_note(server_id)) as f:
            at = float(f.read())
        return at >= started and 0 <= (now or time.time()) - at < INTENDED
    except (OSError, ValueError):
        return False


# ---- noticing crashes ----
class CrashWatch:
    """Fed what the servers look like every few seconds. Sends an alert when one goes down that nobody stopped."""

    def __init__(self, send=send, clock=time.time, note=lambda server_id, kind: None):
        self.send, self.clock, self.note = send, clock, note  # note keeps it in the history
        self.up, self.crashes, self.down_since, self.looping = {}, {}, {}, set()
        self.started = {}  # when each server's program started

    def see(self, server, snap):
        now, was = self.clock(), self.up.get(server.id)
        up = bool(snap["running"])
        self.up[server.id] = up
        before = self.started.get(server.id, 0)
        if was and up and before and snap.get("started", 0) - before > 1:
            self.note(server.id, "restarted")  # so quickly that it was never seen stopped
        if up:
            self.started[server.id] = snap.get("started", 0)
        if was is None or was == up:
            return
        if not up:
            service = snap.get("service")
            if was_stopped(server.id, now, self.started.get(server.id, 0)) or (service and service["status"] == "stopped"):
                self.note(server.id, "stopped")
                return
            self.note(server.id, "crashed")
            times = [t for t in self.crashes.get(server.id, []) if now - t < LOOP_TIME] + [now]
            self.crashes[server.id], self.down_since[server.id] = times, now
            restarts = " NSSM starts it again." if service and service["status"] != "stopped" else ""
            if len(times) >= LOOP_COUNT:
                if server.id not in self.looping:
                    self.looping.add(server.id)
                    self.send("loop", f"{server.name} keeps crashing",
                              f"{server.name} has stopped {len(times)} times in the last {LOOP_TIME // 60} minutes. Its log "
                              "may say why.")
            else:
                self.send("crash", f"{server.name} stopped",
                          f"{server.name} stopped without being stopped from the app. It may have crashed.{restarts}")
            return
        self.note(server.id, "started")
        if server.id in self.down_since:
            gone = round(now - self.down_since.pop(server.id))
            if server.id in self.looping:
                return  # it's said once it stays up
            self.send("back", f"{server.name} is running again", f"{server.name} is running again, {gone} seconds after it stopped.")

    def settle(self, server):
        """A server that crashed in a loop and has now stayed up for a while counts as fixed."""
        times = self.crashes.get(server.id)
        if server.id in self.looping and self.up.get(server.id) and times and self.clock() - times[-1] > LOOP_TIME:
            self.looping.discard(server.id)
            self.crashes.pop(server.id, None)
            self.send("back", f"{server.name} is running again", f"{server.name} has stayed up for {LOOP_TIME // 60} "
                      "minutes after crashing repeatedly.")
