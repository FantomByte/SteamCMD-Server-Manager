"""Updating game servers: what's out of date, updating several in a row, and doing it on a schedule. Modded Minecraft
servers are updated to their modpack's newest version from CurseForge, which needs the CurseForge API key, and Paper
servers to the newest stable build of their Minecraft version from PaperMC. Vanilla Minecraft servers go to Mojang's
newest release.

The schedule is a Windows scheduled task that starts this app with --scheduled-update, so it works while the app is
closed. It has to run as administrator, because servers that are services can't be stopped without that."""
import csv
import datetime
import os
import shutil
import subprocess
import sys
import time
from xml.sax.saxutils import escape

from . import alerts, builds, cancel, curseforge, modpack, mods as server_mods, paper, paths, services, settings, steamcmd, trial, vanilla
from .servers import ServerError, load_games, load_servers

HISTORY = os.path.join(paths.DATA, "update-history.txt")
KEEP_LINES = 500
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
PLAYER_WAIT, STEAM_WAIT, RETRY = 2 * 60 * 60, 30 * 60, 5 * 60  # seconds
DEFAULT = {"on": False, "day": None, "time": "05:00", "wait": True, "test": True, "servers": []}


# ---- what's out of date ----
def can_check(server):
    return bool(server.d.get("steam_app_id"))


def is_pack(server):
    """A Minecraft server with a modpack, which is updated from CurseForge instead of Steam."""
    return server.d.get("engine") == "minecraft" and not server.d.get("loader") and os.path.isdir(os.path.join(server.dir, "mods"))


def can_schedule(server):
    return can_check(server) or is_pack(server) or paper.is_paper(server) or vanilla.is_vanilla(server) or bool(server.d.get("loader"))


def paper_label(have):
    return f"{have['version']} build {have['build']}" if have.get("build") else have["version"] or "unknown"


def latest_paper(server):
    """The newest stable build of the Minecraft version the Paper server is on. Raises ServerError if that can't be
    found out, and returns None if there's no stable build."""
    return paper.latest(paper.installed(server)["version"])


def pack_version(server):
    return modpack.installed(server.dir)[1]


def latest_pack(server):
    """The newest version of the server's modpack on CurseForge. Raises ServerError if that can't be found out."""
    if not curseforge.key():
        raise ServerError("Checking for a new version of its modpack needs a CurseForge API key. Enter it on its Modpack tab.")
    slug = modpack.options(server)["slug"]
    if not slug:
        raise ServerError("The app doesn't know its modpack's CurseForge page. Enter it on its Modpack tab.")
    try:
        return curseforge.latest(slug)
    except curseforge.Error as e:
        raise ServerError(str(e))


def update_pack(server, pack, report):
    """Downloads the pack's server files and updates to them. The worlds are backed up first, and the server is
    restarted if it was running."""
    if not pack.url:
        raise ServerError(f"{pack.version} can only be downloaded in a browser, so update it on its Modpack tab.")
    server.check_room()
    folder = os.path.join(server.dir, ".download")
    try:
        path = curseforge.download(pack, folder, report)
        modpack.update(server, path, report)
    except curseforge.Error as e:
        raise ServerError(str(e))
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def latest(servers):
    """{server id: build} for the version each server is on. A version Steam doesn't list is left out."""
    installed = {s.id: s.installed_build() for s in servers if can_check(s)}
    wanted = [s for s in servers if installed.get(s.id)]
    if not wanted:
        return {}
    found = steamcmd.latest_builds(steamcmd.find(), sorted({int(s.d["steam_app_id"]) for s in wanted}))
    out = {s.id: found.get(int(s.d["steam_app_id"]), {}).get(installed[s.id]["branch"]) for s in wanted}
    return {k: v for k, v in out.items() if v}


def is_held(server):
    return bool(builds.held(server))


def is_old(server, newest):
    """Whether Steam has another build than the installed one."""
    have = server.installed_build()
    return bool(newest and have and have["build"] != newest)


def update(server, newest, report):
    """Updates a server to the newest build of the version it's on, restarting it if it was running."""
    have = server.installed_build()
    branch = have["branch"] if server.d.get("branches") or have["branch"] != "public" else None
    server.update_and_restart(steamcmd.find(), False, report, branch, newest)


def update_mods(server, plan, report):
    """Updates the mod tool and mods if they're due. The game's own update has worked by now, so a problem here is only noted."""
    done = []
    try:
        if plan:
            server.while_stopped(lambda: server_mods.update(server, plan, report, done), report)
    except Exception as e:
        record(f"{server.name}: not all mods were updated. {e}")
    finally:
        if done:
            record(f"{server.name}: mods updated to {', '.join(done)}")


def mods_due(server):
    try:
        return server_mods.due(server)
    except Exception as e:
        record(f"{server.name}: couldn't check for mod updates. {e}")
        return None


def plugins_due(server):
    """(kind, {file: newer version}) for the plugins or loose mods of a Minecraft server, or None if there are none or they
    aren't wanted. A modpack's mods are updated with the pack."""
    from . import modrinth
    try:
        kind = modrinth.kind(server) if server_mods.automatic(server) else None
        found = kind and not kind.pack and modrinth.newer(server, kind)
        return (kind, found) if found else None
    except Exception as e:
        record(f"{server.name}: couldn't check Modrinth for updates. {e}")
        return None


def plugins_key(due):
    return "plugins " + " ".join(sorted(str(v.get("id")) for v in due[1].values()))


def update_plugins(server, due, was=None):
    """The server's own update has worked by now. Raises if this doesn't. Returns whether the update stays."""
    from . import modrinth
    was = was and {**was, "at": datetime.datetime.now()}  # Paper may have been updated just before
    kind, found = due
    done, jars = [], trial.Jars(kind.folder) if was else None
    try:
        problem = _attempt(server, was, lambda: server.while_stopped(
            lambda: done.extend(modrinth.update(server, kind, found, lambda _: None)), lambda _: None), lambda: bool(done))
        return settle(server, was, f"updated {', '.join(done)}", jars and jars.put_back, plugins_key(due), problem=problem)
    finally:
        if jars:
            jars.forget()


# ---- seeing whether it works ----
def _attempt(server, was, work, changed):
    """Does an update. Returns why the server didn't start with it, or "". Raises if nothing was updated."""
    try:
        work()
        return ""
    except Exception as e:
        if was is None or server.process() or not changed():
            raise
        return f"it didn't start ({e})"


def settle(server, was, said, undo, version=None, more="", problem="", left=""):
    """Notes an update once the server works with it, and undoes it if it doesn't. Returns whether it stays."""
    stays, back, text = trial.test(server, was, undo, problem)
    if stays and not text:
        record(f"{server.name}: {said}.")
        alerts.send("update", f"{server.name} updated", f"{server.name}: {said}.{more}")
        return True
    if back and left:
        text += " " + left
    if back and version:
        trial.skip(server, version)
        text += " That version is skipped from now on. The next one is tried again."
    record(f"{server.name}: {said}. {text}")
    alerts.send("failed", f"{server.name}: update undone" if back else f"{server.name} may not work after its update",
                f"{server.name}: {said}. {text}")
    return stays


def _wanted(server, version):
    if trial.skipped(server) != version:
        return True
    record(f"{server.name}: {version if not version.startswith('plugins ') else 'the newest plugins or mods'} didn't work last time, so not updated.")
    return False


def has_pack(server):
    """Whether its mods belong to a modpack, rather than being chosen one by one."""
    from . import modrinth
    kind = modrinth.kind(server)
    return is_pack(server) and (kind is None or kind.pack)


def update_all(servers, newest, report):
    """Updates one after the other. One that fails doesn't stop the rest."""
    failed = []
    for s in servers:
        cancel.check()
        report(f"---- {s.name} ----")
        try:
            update(s, newest[s.id], report)
            record(f"{s.name}: updated to build {s.installed_build()['build']}")
            update_mods(s, mods_due(s), report)
        except cancel.Cancelled as e:
            record(f"{s.name}: {e}")
            raise
        except Exception as e:
            record(f"{s.name}: not updated. {e}")
            failed.append(f"{s.name}: {e}")
    if failed:
        raise ServerError("\n\n".join(failed))


# ---- history ----
def history():
    try:
        with open(HISTORY, encoding="utf-8") as f:
            return f.read().splitlines()
    except OSError:
        return []


def record(text):
    lines = history()[-KEEP_LINES + 1:] + [f"{datetime.datetime.now():%Y-%m-%d %H:%M}  " + " ".join(text.split())]
    try:
        with open(HISTORY, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError:
        pass


# ---- schedule ----
def schedule():
    saved = settings.get("schedule")
    return {**DEFAULT, **(saved if isinstance(saved, dict) else {})}


def task_name():
    return f"{paths.NAME} - {os.environ.get('USERNAME', 'user')}" + ("" if paths.FROZEN else " (from source)")


def _my_sid():
    out = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, stdin=subprocess.DEVNULL,
                         creationflags=subprocess.CREATE_NO_WINDOW).stdout.decode("oem", "replace")
    return next(csv.reader([out.strip()]))[1]


def task_xml(plan, sid):
    """The task. It only runs while this person is signed in, as servers with a window can't work otherwise."""
    days = DAYS if plan["day"] is None else [DAYS[plan["day"]]]
    start = f"{datetime.date.today():%Y-%m-%d}T{plan['time']}:00"
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Updates the game servers chosen in {paths.NAME}.</Description></RegistrationInfo>
  <Triggers><CalendarTrigger><StartBoundary>{start}</StartBoundary><Enabled>true</Enabled>
    <ScheduleByWeek><DaysOfWeek>{"".join(f"<{d} />" for d in days)}</DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek>
  </CalendarTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{escape(sid)}</UserId><LogonType>InteractiveToken</LogonType>
    <RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>false</StartWhenAvailable><ExecutionTimeLimit>PT12H</ExecutionTimeLimit></Settings>
  <Actions Context="Author"><Exec><Command>{escape(sys.executable)}</Command>
    <Arguments>{escape(subprocess.list2cmdline(paths.arguments("--scheduled-update")))}</Arguments></Exec></Actions>
</Task>
"""


def needs_task_change(plan):
    """Whether Windows has to be told. Which servers are included is only read when the task runs."""
    old = schedule()
    if not plan["on"]:
        return old["on"]
    return not old["on"] or moved() or any(old[k] != plan[k] for k in ("day", "time"))


def moved():
    """True if the task would start the app from where it no longer is."""
    old = schedule()
    return bool(old["on"]) and os.path.normcase(old.get("program") or "") != os.path.normcase(sys.executable)


def save_schedule(plan):
    """Call from a worker thread: it may wait for Windows' permission prompt."""
    plan = {**plan, "program": sys.executable}
    settings.load()  # fail before changing anything
    if needs_task_change(plan):
        services.change([{"op": "schedule", "name": task_name(), "xml": task_xml(plan, _my_sid())} if plan["on"]
                         else {"op": "unschedule", "name": task_name()}])
    settings.put("schedule", plan)


def _patiently(work, seconds):
    """SteamCMD can only run once at a time, so wait for another one to finish."""
    end = time.time() + seconds
    while True:
        try:
            return work()
        except steamcmd.Busy:
            if time.time() >= end:
                raise
            cancel.sleep(30)


def _allowed(server):
    """Nobody is there to answer Windows' permission prompt."""
    active = server.find_service(services.list_services())
    if active and active["status"] != "stopped" and not services.is_admin():
        raise ServerError("It runs as a service, and this account isn't allowed to stop it.")


def _old_build(server, build):
    old = builds.previous(server)
    if not old or old["build"] != build:
        raise ServerError("The app doesn't have the details of the build it had before.")
    _patiently(lambda: builds.roll_back(server, old, lambda _: None), STEAM_WAIT)


def run_scheduled():
    """What the scheduled task does. There's no window, so everything goes in the history. The app can cancel it."""
    plan = schedule()
    if not plan["on"]:
        return 0
    with cancel.shared("Scheduled update"):
        try:
            return _run_scheduled(plan)
        except cancel.Cancelled:
            record("The scheduled update was cancelled. It's tried again next time.")
            return 0


def _run_scheduled(plan):
    try:
        servers, errors = load_servers(load_games()[0])
        for e in errors:
            record(e)
        chosen = [s for s in servers if s.id in plan["servers"]]
        waiting = [s for s in chosen if can_check(s) and not s.in_steam]
        for s in [s for s in waiting if is_held(s)]:
            record(f"{s.name}: held at build {builds.held(s)}, so not updated.")
        waiting = [s for s in waiting if not is_held(s)]
    except Exception as e:
        record(f"Couldn't check for updates. {e}")
        return 1
    failed = False
    try:
        newest = _patiently(lambda: latest(waiting), STEAM_WAIT) if waiting else {}
    except Exception as e:
        record(f"Couldn't check Steam for updates. {e}")
        newest, waiting, failed = {}, [], True
    for s in waiting:
        if s.id not in newest:
            record(f"{s.name}: couldn't tell which build is the latest.")
    mods = {s.id: mods_due(s) for s in waiting}
    waiting = [s for s in waiting if is_old(s, newest.get(s.id)) or mods[s.id]]
    packs, papers, vanillas = {}, {}, {}
    for s in [s for s in chosen if has_pack(s)]:
        try:
            pack = latest_pack(s)
        except Exception as e:
            failed = True
            record(f"{s.name}: couldn't check for a new version of its modpack. {e}")
            continue
        if pack.version != pack_version(s) and _wanted(s, pack.version):
            packs[s.id] = pack
            waiting.append(s)
    for s in [s for s in chosen if not is_pack(s) and paper.is_paper(s)]:
        try:
            build = latest_paper(s)
        except Exception as e:
            failed = True
            record(f"{s.name}: couldn't check PaperMC for a new build. {e}")
            continue
        if paper.is_newer(paper.installed(s), build) and _wanted(s, f"{build.version} build {build.build}"):
            papers[s.id] = build
            waiting.append(s)
    plain = [s for s in chosen if not is_pack(s) and vanilla.is_vanilla(s)]
    if plain:
        try:
            newest_release = vanilla.releases()[0]
        except Exception as e:
            failed, newest_release = True, None
            record(f"Couldn't check Mojang for a new Minecraft release. {e}")
        for s in plain if newest_release else []:
            if vanilla.newer(vanilla.installed(s), [newest_release]) and _wanted(s, newest_release[0]):
                vanillas[s.id] = newest_release
                waiting.append(s)
    plugins = {s.id: due for s in chosen if s.id not in packs and s.d.get("engine") == "minecraft" and (due := plugins_due(s))
               and _wanted(s, plugins_key(due))}
    waiting += [s for s in chosen if s.id in plugins and s not in waiting]
    if not waiting:
        record("Checked for updates. Nothing new.")
    end, told = time.time() + PLAYER_WAIT, set()
    while waiting:
        later = []
        for s in waiting:
            cancel.check()
            try:
                online = s.online() if plan["wait"] else 0
                if online and time.time() < end:
                    later.append(s)
                    if s.id not in told:
                        told.add(s.id)
                        record(f"{s.name}: an update is ready. Waiting, because {online} online.")
                    continue
                if online:
                    record(f"{s.name}: not updated, because people were still playing. It's tried again next time.")
                    continue
                _allowed(s)
                cancel.say(f"Scheduled update of {s.name}")
                was, quiet = trial.before(s) if plan["test"] else None, lambda _: None
                if s.id in packs:
                    had, new = pack_version(s), packs[s.id].version
                    problem = _attempt(s, was, lambda: update_pack(s, packs[s.id], quiet), lambda: pack_version(s) != had)
                    failed |= not settle(s, was, f"modpack updated from {had or 'the version it had'} to {new}",
                                         lambda: modpack.undo(s, modpack.previous(s)[0][0], quiet), new, problem=problem)
                    continue
                if s.id in vanillas:
                    before = vanilla.installed(s)["version"]
                    problem = _attempt(s, was, lambda: vanilla.update(s, *vanillas[s.id], quiet),
                                       lambda: vanilla.installed(s)["version"] != before)
                    failed |= not settle(s, was, f"Minecraft updated from {before} to {vanillas[s.id][0]}", lambda: vanilla.go_back(s, quiet),
                                         vanillas[s.id][0], " Players need the same version to join.", problem)
                    continue
                if s.id in papers:
                    before = paper_label(paper.installed(s))
                    after = f"{papers[s.id].version} build {papers[s.id].build}"
                    problem = _attempt(s, was, lambda: paper.update(s, papers[s.id], quiet),
                                       lambda: paper_label(paper.installed(s)) != before)
                    if not settle(s, was, f"Paper updated from {before} to {after}", lambda: paper.go_back(s, quiet), after, problem=problem):
                        failed = True
                        continue  # it's been restarted enough for one night
                if s.id in plugins:
                    failed |= not update_plugins(s, plugins[s.id], was)
                if s.d.get("engine") == "minecraft":
                    continue
                if not is_old(s, newest.get(s.id)):
                    update_mods(s, mods[s.id], quiet)
                    fine, why = trial.watch(s, was) if was and mods[s.id] else (True, "")
                    if fine is False:
                        failed = True
                        record(f"{s.name}: with the updated mods, {why}.")
                        alerts.send("failed", f"{s.name} may not work after its mods were updated", f"{s.name}: with the updated mods, {why}. "
                                    "The mods it had are in the server's backups folder. Have a look at it.")
                    continue
                before = s.installed_build()["build"]
                problem = _attempt(s, was, lambda: _patiently(lambda: update(s, newest[s.id], quiet), STEAM_WAIT),
                                   lambda: s.installed_build()["build"] != before)
                if not problem:
                    update_mods(s, mods[s.id], quiet)  # first, because mods often have to match the game
                # Going back also holds the server at the old build, so the same one isn't tried again.
                failed |= not settle(s, was, f"updated from build {before} to {s.installed_build()['build']}", lambda: _old_build(s, before),
                                     problem=problem, left="Its mods weren't put back. The ones it had are in the server's backups folder."
                                     if mods[s.id] and not problem else "")
            except cancel.Cancelled as e:
                record(f"{s.name}: {e}")
                if e.stays_off:
                    alerts.send("failed", f"{s.name} was left stopped", str(e))
                raise
            except Exception as e:
                failed = True
                record(f"{s.name}: not updated. {e}")
                alerts.send("failed", f"{s.name}: update failed", f"{s.name} wasn't updated on schedule. {e}")
        waiting = later
        if waiting:
            cancel.say("Scheduled update, waiting for people to stop playing")
            cancel.sleep(min(RETRY, max(1, end - time.time())))
    return 1 if failed else 0
