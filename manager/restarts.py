"""Restarting servers on a schedule, with warnings in the game beforehand, and a backup while they're stopped.

Like scheduled updates, this is a Windows scheduled task that starts the app with --scheduled-restart, as administrator,
because services can't be stopped without that. The task starts as many minutes early as the first warning, sends the
warnings, then restarts the ticked servers that are running. Stopped servers stay stopped."""
import datetime
import os
import re
import subprocess
import sys
import time
from xml.sax.saxutils import escape

from . import alerts, auto_update, backups, paths, rcon, services, settings
from .servers import load_games, load_servers

DEFAULT = {"on": False, "day": None, "times": ["05:00"], "servers": [], "warn": [15, 5, 1],
           "message": "The server restarts in {minutes} minute(s).", "backup": True}


# ---- warnings ----
def can_warn(server):
    return bool(server.d.get("announce"))


def announce(server, message):
    """Shows a message to the players. True if it went out. Never raises."""
    how = server.d.get("announce") or {}
    try:
        if how.get("via") == "palworld_api" and server.player_api:
            return server.player_api.announce(message)
        if how.get("via") == "telnet" and server.telnet:
            return server.telnet.say(message)
        if how.get("via") == "console":
            p = server.process()
            return bool(p) and services.run_typing(p.pid, how["command"].format(message=message))
        if how.get("via") == "rcon":
            values = server.config(how["config"])
            found = values.load(values.files()[0])[0]
            if not found.get(how["enabled"]):
                return False
            rcon.command(found.get(how["port"]) or how.get("default_port", 25575), found.get(how["password"]),
                         how["command"].format(message=message))
            return True
    except Exception:
        return False
    return False


def warning_note(server):
    """For the page: whether players can be warned, and what that needs."""
    return {"palworld_api": "Yes, if its REST API is on", "telnet": "Yes, if telnet is on", "rcon": "Yes, if RCON is on",
            "console": "Yes, unless it runs as a service"}.get((server.d.get("announce") or {}).get("via"),
                                                              "Can't be sent messages")


def warning_text(plan, minutes):
    return plan["message"].replace("{minutes}", str(minutes))


# ---- schedule ----
def schedule():
    saved = settings.get("restarts")
    return {**DEFAULT, **(saved if isinstance(saved, dict) else {})}


def parse_times(text):
    """'04:00, 16:30' -> ['04:00', '16:30']. Raises ValueError for anything else."""
    found = []
    for part in re.split(r"[,;\s]+", text.strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d{1,2}):(\d\d)", part)
        if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
            raise ValueError(f'"{part}" isn\'t a time. Use 24-hour times such as 04:00, separated by commas.')
        found.append(f"{int(m.group(1)):02}:{m.group(2)}")
    if not found:
        raise ValueError("Enter at least one time, such as 04:00.")
    return sorted(set(found))


def lead(plan):
    return max(plan["warn"] or [0])


def task_name():
    return auto_update.task_name() + " - Restarts"


def task_xml(plan, sid):
    """One trigger per time, as many minutes early as the first warning."""
    today, triggers = datetime.date.today(), ""
    for t in plan["times"]:
        at = datetime.datetime.combine(today, datetime.time(*map(int, t.split(":"))))
        start = at - datetime.timedelta(minutes=lead(plan))
        # A warning before midnight starts on the day before the restart.
        shift = (start.date() - today).days
        days = auto_update.DAYS if plan["day"] is None else [auto_update.DAYS[(plan["day"] + shift) % 7]]
        triggers += (f"<CalendarTrigger><StartBoundary>{start:%Y-%m-%dT%H:%M:%S}</StartBoundary><Enabled>true</Enabled>"
                     f"<ScheduleByWeek><DaysOfWeek>{''.join(f'<{d} />' for d in days)}</DaysOfWeek>"
                     "<WeeksInterval>1</WeeksInterval></ScheduleByWeek></CalendarTrigger>")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Restarts the game servers chosen in {paths.NAME}.</Description></RegistrationInfo>
  <Triggers>{triggers}</Triggers>
  <Principals><Principal id="Author"><UserId>{escape(sid)}</UserId><LogonType>InteractiveToken</LogonType>
    <RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>false</StartWhenAvailable><ExecutionTimeLimit>PT2H</ExecutionTimeLimit></Settings>
  <Actions Context="Author"><Exec><Command>{escape(sys.executable)}</Command>
    <Arguments>{escape(subprocess.list2cmdline(paths.arguments("--scheduled-restart")))}</Arguments></Exec></Actions>
</Task>
"""


def moved():
    old = schedule()
    return bool(old["on"]) and os.path.normcase(old.get("program") or "") != os.path.normcase(sys.executable)


def needs_task_change(plan):
    old = schedule()
    if not plan["on"]:
        return old["on"]
    return not old["on"] or moved() or any(old[k] != plan[k] for k in ("day", "times", "warn"))


def save_schedule(plan):
    """Call from a worker thread: it may wait for Windows' permission prompt."""
    plan = {**plan, "program": sys.executable}
    settings.load()
    if needs_task_change(plan):
        services.change([{"op": "schedule", "name": task_name(), "xml": task_xml(plan, auto_update._my_sid())}
                         if plan["on"] else {"op": "unschedule", "name": task_name()}])
    settings.put("restarts", plan)


# ---- running ----
def next_restart(plan, now):
    """The restart this run is for: the first scheduled time from now on, within the warning time and a few minutes."""
    best = None
    for t in plan["times"]:
        h, m = map(int, t.split(":"))
        for day in (0, 1):
            at = datetime.datetime.combine(now.date() + datetime.timedelta(days=day), datetime.time(h, m))
            if at >= now - datetime.timedelta(minutes=2) and (best is None or at < best):
                best = at
    if best is None or best - now > datetime.timedelta(minutes=lead(plan) + 10):
        return None
    return best


def restart(server, plan, report=lambda _: None):
    """Stops a running server, backs it up while it's stopped, and starts it again."""
    def work():
        if plan["backup"] and not backups.missing(server):
            try:
                backups.make(server, "scheduled restart", report)
            except Exception as e:
                auto_update.record(f"{server.name}: not backed up at its restart. {e}")
                alerts.send("failed", f"{server.name}: backup failed", f"{server.name} wasn't backed up at its scheduled "
                            f"restart. {e}")
    server.while_stopped(work, report)


def run_scheduled(sleep=time.sleep, now=datetime.datetime.now):
    """What the scheduled task does. Nobody is watching, so everything goes in the history."""
    plan = schedule()
    if not plan["on"]:
        return 0
    at = next_restart(plan, now())
    if at is None:
        auto_update.record("A scheduled restart started at an unexpected time, so nothing was restarted.")
        return 1
    try:
        found, errors = load_servers(load_games()[0])
    except Exception as e:
        auto_update.record(f"Couldn't restart servers. {e}")
        return 1
    for e in errors:
        auto_update.record(e)
    chosen = [s for s in found if s.id in plan["servers"]]
    for minutes in sorted({m for m in plan["warn"] if m > 0}, reverse=True):
        wait = (at - datetime.timedelta(minutes=minutes) - now()).total_seconds()
        if wait < -30:
            continue  # started late; skip warnings that would be wrong
        sleep(max(0, wait))
        for s in chosen:
            if s.process() and can_warn(s):
                announce(s, warning_text(plan, minutes))
    sleep(max(0, (at - now()).total_seconds()))
    failed = False
    for s in chosen:
        if not s.process():
            continue
        try:
            auto_update._allowed(s)
            restart(s, plan)
            auto_update.record(f"{s.name}: restarted on schedule.")
            alerts.send("restart", f"{s.name} restarted", f"{s.name} was restarted on schedule.")
        except Exception as e:
            failed = True
            auto_update.record(f"{s.name}: not restarted. {e}")
            alerts.send("failed", f"{s.name}: restart failed", f"{s.name} wasn't restarted on schedule. {e}")
    return 1 if failed else 0
