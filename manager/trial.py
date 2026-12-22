"""The test start after a scheduled update: does the server work with the new version? If it doesn't, the old version and the
backup made just before are put back.

Only what worked before the update is asked of it afterwards, so a server that can't be asked isn't taken for a broken one. An
update is only undone when the server keeps stopping, or no longer answers although it did before."""
import datetime
import os
import shutil
import tempfile
import time

from . import answers, backups, cancel, services, settings

LIMIT = 15 * 60  # seconds a server gets to answer. Big modpacks need several minutes to start
UP = 3 * 60  # seconds one that can't be asked has to stay up
GONE = 60  # seconds without a process before it counts as stopped
RESTARTS = 4  # as many different processes mean it's stopping and being started again by its service
EVERY = 5
sleep, clock = time.sleep, time.monotonic  # the tests have their own


def _ready(server):
    """Whether its log says it's ready."""
    log = getattr(server, "log", None)
    return bool(log and log.ready_re) and server.snapshot(services.list_services())["state"] == "Running"


def before(server):
    """What works now, for comparing. None if the server isn't running: then it isn't started for a test either."""
    if not server.process():
        return None
    ready = False
    for _ in range(3):  # the log is read a piece at a time
        ready = ready or _ready(server)
        if not ready:
            sleep(1)
    return {"answers": answers.ask(server) is True, "ready": ready, "at": datetime.datetime.now()}


def watch(server, was):
    """(True, "") if it works, (False, why) if it doesn't, or (None, why) if that can't be told."""
    start, seen, gone, since = clock(), set(), None, None
    while True:
        now, p = clock(), server.process()
        if p:
            if (p.pid, _born(p)) not in seen:
                seen.add((p.pid, _born(p)))
                since = now
            gone = None
        else:
            gone = now if gone is None else gone
            if now - gone >= GONE:
                return False, "it stopped by itself"
        if len(seen) >= RESTARTS:
            return False, "it keeps stopping"
        if p and was["answers"]:
            if answers.ask(server) is True:
                return True, ""
        elif p and was["ready"]:
            if _ready(server):
                return True, ""
        elif p and now - since >= UP:
            return True, ""
        if clock() - start >= LIMIT:
            if was["answers"]:
                return False, f"it didn't answer within {LIMIT // 60} minutes"
            return None, f"its log didn't say it was ready within {LIMIT // 60} minutes, but it's running"
        sleep(EVERY)


def _born(p):
    try:
        return p.create_time()
    except Exception:
        return None


def world_from(server, since=None):
    """The backup made before the update that began then. Its mods may have made another one after the new version had already
    opened the world, so it's the first since then. None since then means nothing had changed since the newest."""
    all_ = [b for b in backups.backups(server) if b["reason"] == "before update"]
    recent = [b for b in all_ if since and b["made"] >= since.replace(microsecond=0)]
    return recent[-1] if recent else all_[0] if all_ else None


def go_back(server, undo, report=lambda _: None, since=None):
    """Puts the old version and its worlds back, and starts it. undo raises if the version can't be put back; then the server is
    started again as it is. Whatever goes wrong after that leaves it stopped, because an old version can damage a newer world."""
    from .care_task import end_hanging
    end_hanging(server)
    if server.process():
        raise backups.BackupError("The server couldn't be stopped.")
    try:
        undo()
    except Exception:
        server.start()
        raise
    found = world_from(server, since)
    if found:
        try:
            backups.restore(server, found["path"], report)
        except Exception as e:
            raise StaysOff(f"The old version is back, but the backup of its world couldn't be restored, so the server was left stopped. {e}")
    server.start()


class StaysOff(Exception):
    pass


def test(server, was, undo, problem="", report=lambda _: None):
    """(whether the update stays, whether the old version is back, what happened). problem: why it's known not to start."""
    if was is None and not problem:
        return True, False, ""
    fine, why = (False, problem) if problem else watch(server, was)
    if fine:
        return True, False, ""
    if fine is None:
        return True, False, f"It's not certain that it works: {why}."
    try:
        with cancel.shielded():  # half of this would be worse than either version
            go_back(server, undo, report, (was or {}).get("at"))
    except StaysOff as e:
        return False, True, f"With the new version, {why}. {e}"
    except Exception as e:
        return True, False, (f"With the new version, {why}. The app couldn't go back to the old one, so have a look at it. {e}")
    fine, still = watch(server, was) if was else (None, "")
    return False, True, f"With the new version, {why}. The old version and its world are back" + (
        ", and the server works again." if fine else f", but {still}, so something else may be wrong. Have a look at it." if fine is False else ".")


# ---- versions that didn't work ----
def skipped(server):
    return (settings.get("skipped_updates") or {}).get(server.id)


def skip(server, version):
    """So the schedule doesn't try the same version every night."""
    settings.put("skipped_updates", {**(settings.get("skipped_updates") or {}), server.id: version})


# ---- plugins and loose mods ----
class Jars:
    """The jar files of a folder, to put them back as they were."""

    def __init__(self, folder):
        self.folder, self.copy = folder, tempfile.mkdtemp(prefix="server-manager-jars-")
        for n in self._names():
            shutil.copy2(os.path.join(folder, n), os.path.join(self.copy, n))

    def _names(self):
        return [n for n in os.listdir(self.folder) if n.lower().endswith(".jar")] if os.path.isdir(self.folder) else []

    def put_back(self):
        for n in self._names():
            if not os.path.isfile(os.path.join(self.copy, n)):
                os.remove(os.path.join(self.folder, n))
        for n in os.listdir(self.copy):
            shutil.copy2(os.path.join(self.copy, n), os.path.join(self.folder, n))

    def forget(self):
        shutil.rmtree(self.copy, ignore_errors=True)
