"""What the app does with a server by itself: restart it when it uses too much memory or hangs, stop it when nobody has
played for a while, let friends start it, and send it messages and commands at set times (timed.py). This is the part that keeps the choices and decides; care_task.py acts.

Restarting, stopping and starting is only for servers that run as a Windows service, because a background task can't reach
windows on the desktop."""
import datetime
import subprocess
import time
from xml.sax.saxutils import escape

from . import auto_update, paths, services, settings, status

DEFAULT = {"memory_gb": 0, "hang": False, "idle_minutes": 0, "friends": False, "timed": []}  # 0 and False are off
OVER = 3 * 60  # seconds over the memory limit before it counts
SILENT, SILENT_TRIES = 5 * 60, 4  # seconds without an answer, and at least this many tries, before it counts as hanging
AGAIN = 3600  # a server is restarted at most once in this time, so that a limit that's too low can't make it loop
GAP = 120  # after a longer pause than this, such as the PC sleeping, all waiting starts over


def _saved():
    found = settings.get("care")
    return found if isinstance(found, dict) else {}


def rules(server_id):
    mine = (_saved().get("servers") or {}).get(server_id)
    return {**DEFAULT, **(mine if isinstance(mine, dict) else {})}


def discord():
    mine = _saved().get("discord")
    return {"on": False, "channel": "", **(mine if isinstance(mine, dict) else {})}


def acts(r):
    return bool(r["memory_gb"] or r["hang"] or r["idle_minutes"])


def wanted():
    """Whether the task has anything to do."""
    known = {e.get("id") for e in settings.servers()}
    return discord()["on"] or any(acts(rules(i)) or any(e.get("on") for e in rules(i)["timed"]) for i in _saved().get("servers") or {} if i in known)


def can_count(server):
    """Whether this kind of server can say how many are playing."""
    d = server.d
    if d.get("custom"):
        return False
    return bool(d.get("engine") == "minecraft" or d.get("count_players") or server.api or server.player_api or
                server.log and (server.log.player_re or server.log.left_re))


# ---- deciding ----
class Keeper:
    """Fed what a server looks like every few seconds. Says when something should be done, and why."""

    def __init__(self, clock=time.time):
        self.clock, self.runs, self.last = clock, {}, {}

    def _run(self, server, snap):
        now, run = self.clock(), self.runs.get(server.id)
        if run is None or run["started"] != snap.get("started"):
            run = self.runs[server.id] = {"started": snap.get("started"), "answered": False, "told": False, "seen": now}
            self._reset(run)
        elif now - run["seen"] > GAP:
            self._reset(run)
        run["seen"] = now
        return run

    @staticmethod
    def _reset(run):
        run.update(empty=None, over=None, silent=None, tries=0)

    def heard(self, server, answer):
        """What answers.ask() found."""
        run = self.runs.get(server.id)
        if not run or answer is None:
            return
        if answer:
            run.update(answered=True, silent=None, tries=0)
        else:
            run["silent"], run["tries"] = run["silent"] or self.clock(), run["tries"] + 1

    def judge(self, server, snap, r):
        """None, "idle", "memory" or "hang", or "again" if it needs another restart too soon after the last one."""
        if not snap["running"]:
            self.runs.pop(server.id, None)
            return None
        now, run = self.clock(), self._run(server, snap)
        run["over"] = (run["over"] or now) if r["memory_gb"] and snap.get("memory", 0) > r["memory_gb"] * 2 ** 30 else None
        # Only when it's certain that nobody is on. Not knowing starts the wait over.
        run["empty"] = (run["empty"] or now) if server.counted(snap) == 0 else None
        why = None
        if r["hang"] and run["answered"] and run["silent"] and run["tries"] >= SILENT_TRIES and now - run["silent"] >= SILENT:
            why = "hang"
        elif run["over"] and now - run["over"] >= OVER:
            why = "memory"
        if why and now - self.last.get(server.id, -AGAIN) < AGAIN:
            if run["told"]:
                return None
            run["told"] = True
            return "again"
        if not why and r["idle_minutes"] and run["empty"] and now - run["empty"] >= r["idle_minutes"] * 60:
            why = "idle"
        return why

    def acted(self, server, why):
        """Starts all waiting over, also if it didn't work, so it isn't tried again right away."""
        if why != "idle":
            self.last[server.id] = self.clock()
        if server.id in self.runs:
            self._reset(self.runs[server.id])


# ---- turning it on and off ----
def task_name():
    return auto_update.task_name() + " - Automation"


def command():
    return status.command()[0], subprocess.list2cmdline(paths.arguments("--care"))


def task_xml(sid):
    """Like the web portal's: runs also when nobody is signed in, with administrator rights, because starting and stopping a
    service needs them."""
    program, arguments = command()
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Restarts and stops game servers by the rules set in {paths.NAME}.</Description></RegistrationInfo>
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


def _change(new):
    """Saves, and tells Windows if the task is needed now or no longer is. Undone if Windows says no."""
    settings.load()  # fail before changing anything
    old, was, program = settings.get("care"), wanted(), command()[0]
    settings.put("care", new)
    try:
        now = wanted()
        if now:
            if paths.FROZEN:
                status.refresh_copy(force=True)
            if not was or new.get("program") != program:
                services.change([{"op": "schedule", "name": task_name(), "xml": task_xml(auto_update._my_sid()), "run": True}])
            settings.put("care", {**new, "program": program})
        elif was:
            services.change([{"op": "unschedule", "name": task_name()}])
    except Exception:
        settings.put("care", old)
        raise


def save_rules(server_id, new):
    """Call from a worker thread: it may wait for Windows' permission prompt."""
    saved = _saved()
    _change({**saved, "servers": {**(saved.get("servers") or {}), server_id: {**DEFAULT, **new}}})


def save_discord(new):
    _change({**_saved(), "discord": new})
