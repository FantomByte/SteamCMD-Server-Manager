"""Messages to the players and commands, sent to a running server at set times.

They're part of a server's automation rules (care.py) and sent by the same background task. That task can't type into a
window on the desktop, so it only works for games that take commands over RCON, telnet or their own API."""
import datetime
import re
import threading

from . import auto_update, history, remote

REACH = ("rcon", "telnet", "palworld_api")
LATE = 120  # seconds: what should have been sent longer ago than this, such as while the PC slept, is skipped
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
NEW = {"on": True, "kind": "message", "text": "", "days": None, "times": ["18:00"], "every": 0}  # every: minutes, 0 for times


def kinds(server):
    """Which of message and command this server can be sent by a background task."""
    say, via = server.d.get("announce") or {}, remote.how(server)
    out = ["message"] if say and (say.get("via") or via) in REACH else []
    return out + (["command"] if via in REACH else [])


def check(entry):
    """Raises ValueError with what's wrong."""
    if not entry["text"].strip():
        raise ValueError("Enter what to send.")
    if len(entry["text"]) > 400 or re.search(r"[\r\n\x00]", entry["text"]):
        raise ValueError("Use one line of at most 400 characters.")
    if entry["days"] is not None and not entry["days"]:
        raise ValueError("Choose at least one day.")


def when(entry):
    days = "every day" if entry["days"] is None else ", ".join(DAYS[d] for d in entry["days"])
    if entry["every"]:
        hours, minutes = divmod(entry["every"], 60)
        step = (f"{hours} hour{'s' if hours > 1 else ''}" if not minutes else f"{entry['every']} minutes")
        return f"Every {step}, {days}"
    return f"{', '.join(entry['times'])}, {days}"


def due(entry, since, now):
    """Whether one of its times is after since and not after now."""
    if not entry.get("on"):
        return False
    minutes = range(0, 1440, entry["every"]) if entry["every"] else [int(t[:2]) * 60 + int(t[3:]) for t in entry["times"]]
    for day in {since.date(), now.date()}:
        if entry["days"] is not None and day.weekday() not in entry["days"]:
            continue
        midnight = datetime.datetime.combine(day, datetime.time())
        if any(since < midnight + datetime.timedelta(minutes=m) <= now for m in minutes):
            return True
    return False


def send(server, entry):
    """Sends it now. Returns what the server answered. Raises RemoteError."""
    if entry["kind"] == "message":
        if not remote.say(server, entry["text"]):
            raise remote.RemoteError("The message didn't go out. " + remote.NEEDS.get(remote.how(server), ""))
        return ""
    return remote.run(server, entry["text"]) or ""


class Runner:
    def __init__(self, now=datetime.datetime.now):
        self.now, self.last, self.failing = now, now(), set()

    def look(self, servers, snaps, rules):
        """Call every few seconds. Sends what's due, each server's in order, without holding up the rest."""
        now = self.now()
        since, self.last = max(self.last, now - datetime.timedelta(seconds=LATE)), now
        started = []
        for s in servers:
            snap = snaps.get(s.id)
            if not snap or not snap["running"] or snap["state"] != "Running":
                continue
            entries = [e for e in rules(s.id)["timed"] if due(e, since, now)]
            if entries:
                t = threading.Thread(target=self.run, args=(s, entries), daemon=True)
                t.start()
                started.append(t)
        return started

    def run(self, server, entries):
        for e in entries:
            key = server.id, e["kind"], e["text"]
            try:
                send(server, e)
                self.failing.discard(key)
                if e["kind"] == "command":
                    history.note(server.id, "command", e["text"][:80])
            except Exception as x:
                if key not in self.failing:  # said once, until it works again
                    self.failing.add(key)
                    auto_update.record(f"{server.name}: the scheduled {e['kind']} \"{e['text'][:60]}\" wasn't sent. {x}")
