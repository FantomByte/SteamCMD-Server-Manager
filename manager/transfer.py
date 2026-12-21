"""Taking the app's settings to another PC, or keeping them for after Windows is installed again.

The file holds the server list and what the app does with the servers. It never holds passwords, tokens or keys: those stay on
the PC, and the import says which ones to enter again. The servers' own files and worlds aren't in it either."""
import copy
import datetime
import json
import os
import re
import sys

from . import (__version__, alerts, auto_update, backups, care, discord_bot, history, paths, portal, restarts, services,
               settings, status)
from .configs import atomic_write
from .servers import load_games, load_servers

KIND = "SteamCMD Server Manager settings"
LIMIT = 8 * 2 ** 20
# Only what's listed here is exported, so that something secret that's added later can't end up in the file by itself.
PLAIN = ("servers", "sidebar", "sidebar_width", "tray", "close_to_tray", "check_updates", "check_games", "mods_auto", "ue4ss_auto",
         "asked_builds", "world_names", "memory_check", "history", "world_backups", "schedule", "restarts", "care", "status")
PROGRAMS = ("steamcmd", "nssm")  # only used if they're in the same place on the other PC
SECRET = re.compile(r"""((?:^|\s|\?)[-+/]*[\w.:]*(?:pass|pwd|token|secret|gslt|authkey|apikey)\w*(?:\s*=\s*|\s+))("[^"]*"|[^\s"?]+)""", re.I)
ID = re.compile(r"[a-z0-9][a-z0-9_]{0,80}")


class TransferError(Exception):
    pass


# ---- taking it along ----
def _blank(value):
    """Options without the passwords in them, and whether there were any."""
    if isinstance(value, list):
        out, after = [], False
        for part in value:
            secret = after and not str(part).startswith(("-", "+"))
            after = bool(re.fullmatch(r"[-+/]*[\w.:]*(?:pass|pwd|token|secret|gslt|authkey|apikey)\w*", str(part), re.I))
            out.append("" if secret else _blank(str(part))[0])
        return out, out != [str(p) for p in value]
    new = SECRET.sub(lambda m: m.group(1) + '""', value)
    return new, new != value


def pack():
    """What goes in the file."""
    data, blanked = settings.load(), []
    out = {k: copy.deepcopy(data[k]) for k in PLAIN + PROGRAMS if k in data}
    try:
        found = services.list_services()
    except Exception:
        found = []
    as_service = [s.id for s in load_servers(load_games()[0])[0] if s.find_service(found)]
    for e in out.get("servers") or []:
        for where in (e, e.get("custom") if isinstance(e.get("custom"), dict) else {}):
            if where.get("arguments"):
                where["arguments"], hit = _blank(where["arguments"])
                if hit:
                    blanked.append(e.get("id"))
    for key in ("schedule", "restarts", "care", "status"):
        if isinstance(out.get(key), dict):
            out[key].pop("program", None)
    if isinstance(data.get("alerts"), dict):
        out["alerts"] = {k: v for k, v in data["alerts"].items() if k != "url"}  # a webhook's address works as its password
    if isinstance(data.get("portal"), dict):
        out["portal"] = {k: v for k, v in data["portal"].items() if k in ("on", "port", "network", "from")}
    return {"kind": KIND, "format": 1, "version": __version__, "made": f"{datetime.datetime.now():%Y-%m-%d %H:%M}",
            "settings": out, "as_service": as_service, "blanked": blanked}


def export(path):
    atomic_write(path, (json.dumps(pack(), indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


# ---- bringing it in ----
def read(path):
    """The file's contents, checked. Raises TransferError."""
    try:
        with open(path, "rb") as f:
            raw = f.read(LIMIT + 1)
        data = json.loads(raw.decode("utf-8-sig")) if len(raw) <= LIMIT else None
    except OSError as e:
        raise TransferError(f"The file can't be read: {e}")
    except ValueError:
        data = None
    if not isinstance(data, dict) or data.get("kind") != KIND or not isinstance(data.get("settings"), dict):
        raise TransferError("This isn't a file made with Export settings.")
    if data.get("format") != 1:
        raise TransferError("This file was made by a newer version of the app. Update this one first.")
    s = data["settings"] = {k: v for k, v in data["settings"].items() if k in PLAIN + PROGRAMS + ("alerts", "portal")}
    servers, ids = s.get("servers", []), set()
    if not isinstance(servers, list):
        raise TransferError("The file is damaged: its list of servers can't be read.")
    for e in servers:
        ok = isinstance(e, dict) and isinstance(e.get("id"), str) and ID.fullmatch(e["id"]) and e["id"] not in ids and \
            isinstance(e.get("install_dir"), str) and os.path.isabs(e["install_dir"]) and _inside(e.get("start_script") or "") and \
            (isinstance(e.get("custom"), dict) and _inside(e["custom"].get("program") or "") or isinstance(e.get("game"), str))
        if not ok:
            raise TransferError("The file is damaged: one of its servers can't be read.")
        ids.add(e["id"])
    try:
        for key in ("schedule", "restarts"):  # these end up in tasks that Windows runs
            plan = s.get(key) or {}
            times = plan.get("times", []) if key == "restarts" else [plan.get("time", "05:00")]
            if times and restarts.parse_times(", ".join(times)) != sorted(set(times)) or plan.get("day") not in (None, *range(7)) or \
                    any(type(m) is not int or not 0 <= m <= 1440 for m in plan.get("warn", [])):
                raise ValueError
        page = s.get("status") or {}
        if not 0 < int(page.get("port", 1)) < 65536 or not re.fullmatch(r"[\d.:a-fA-F/]*", page.get("from", "")):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise TransferError("The file is damaged: its schedule or Uptime Kuma settings can't be read.")
    for key, value in s.items():
        if key in ("schedule", "restarts", "care", "status", "alerts", "portal", "world_backups", "history", "memory_check") and \
                not isinstance(value, dict):
            raise TransferError(f"The file is damaged: its {key.replace('_', ' ')} settings can't be read.")
    return data


def _inside(path):
    """Whether a program or script is given relative to its server's folder."""
    return isinstance(path, str) and not os.path.isabs(path) and not os.path.splitdrive(path)[0] and \
        ".." not in re.split(r"[\\/]", path)


def moved(entry, folder):
    """The entry with its server in another folder. Paths inside the old one move along."""
    old = os.path.normpath(entry["install_dir"])

    def change(value):
        if isinstance(value, str) and os.path.normcase(os.path.normpath(value)).startswith(os.path.normcase(old) + os.sep):
            return os.path.join(folder, os.path.relpath(os.path.normpath(value), old))
        if isinstance(value, list):
            return [change(v) for v in value]
        if isinstance(value, dict):
            return {k: change(v) for k, v in value.items()}
        return value
    return {**{k: change(v) for k, v in entry.items()}, "install_dir": os.path.normpath(folder)}


def look_under(folder, entry):
    """Where a server is below another folder, going by the end of its old path, or None."""
    parts = os.path.splitdrive(os.path.normpath(entry["install_dir"]))[1].strip(os.sep).split(os.sep)
    for i in range(len(parts)):
        path = os.path.join(folder, *parts[i:])
        if os.path.isdir(path):
            return os.path.normpath(path)
    return None


def _tasks():
    """Which tasks the settings ask for now, in the order of _ops."""
    return [bool(auto_update.schedule()["on"]), bool(restarts.schedule()["on"]), status.wanted(), care.wanted()]


def _ops(was):
    """What Windows has to be told for the settings that are in settings.json by now. was: _tasks() from before."""
    sid = auto_update._my_sid()

    def task(name, on, xml, run=False):
        return {"op": "schedule", "name": name, "xml": xml(), "run": run} if on else {"op": "unschedule", "name": name}
    plan, again, page = auto_update.schedule(), restarts.schedule(), status.plan()
    ops = [task(auto_update.task_name(), plan["on"], lambda: auto_update.task_xml(plan, sid)),
           task(restarts.task_name(), again["on"], lambda: restarts.task_xml(again, sid)),
           task(status.task_name(), status.wanted(), lambda: status.task_xml(sid), True),
           task(care.task_name(), care.wanted(), lambda: care.task_xml(sid), True)]
    ops = [op for op, before in zip(ops, was) if op["op"] == "schedule" or before]
    if page["on"] and page["network"]:
        ops.append({"op": "firewall", "name": status.rule_name(), "port": int(page["port"]), "from": page["from"] or "localsubnet"})
    return ops


def bring_in(data, entries, report=lambda _: None):
    """Replaces this PC's settings with the file's, with these server entries. Everything stays as it was if that doesn't work.
    Returns what's left for the person to do. Call from a worker thread: Windows may ask for permission."""
    before, was, now, todo = settings.load(), _tasks(), copy.deepcopy(data["settings"]), []
    ids = {e["id"] for e in entries}
    now["servers"] = entries
    new = {**before, **{k: v for k, v in now.items() if k not in PROGRAMS}}
    for key in PROGRAMS:
        if isinstance(now.get(key), str) and os.path.isfile(now[key]) and not os.path.isfile(str(before.get(key) or "")):
            new[key] = now[key]
    for key in ("schedule", "restarts"):
        if isinstance(new.get(key), dict):
            chosen = new[key].get("servers")
            new[key] = {**new[key], "servers": [i for i in chosen if i in ids] if isinstance(chosen, list) else []}
    own = before.get("alerts") if isinstance(before.get("alerts"), dict) else {}
    if isinstance(now.get("alerts"), dict):
        new["alerts"] = {**now["alerts"], "url": own.get("url") or ""}
        if own.get("url"):
            new["alerts"]["kind"] = own.get("kind", "discord")
        elif now["alerts"].get("on"):
            new["alerts"]["on"] = False
            todo.append("Enter the address for alerts and turn them on, under Settings, Alerts.")
    if isinstance(now.get("portal"), dict):
        mine = portal.plan()
        if mine["password"]:
            new["portal"] = before["portal"]  # it's set up on this PC already
        else:
            new["portal"] = {**now["portal"], "on": False}
            if now["portal"].get("on"):
                todo.append("Choose a password for the web portal and turn it on, under Settings, Web portal.")
    chat = (new.get("care") or {}).get("discord")
    if isinstance(chat, dict) and chat.get("on") and not discord_bot.token():
        new["care"] = {**new["care"], "discord": {**chat, "on": False}}
        todo.append("Enter the Discord bot's token and turn it on, under Settings, Discord.")
    places = new.get("world_backups")
    if isinstance(places, dict):
        for key, name in (("folder", "backup folder"), ("copy_to", "folder for second copies of backups")):
            if places.get(key) and not os.path.isdir(places[key]):
                todo.append(f"Choose the {name} again on Backups and restarts: {places[key]} isn't on this PC.")
                places = new["world_backups"] = {**places, key: ""}
    kept = os.path.join(paths.DATA, "backups", "settings", f"{datetime.datetime.now():%Y-%m-%d_%H-%M-%S-%f}.json")
    os.makedirs(os.path.dirname(kept), exist_ok=True)
    if os.path.isfile(settings.PATH):
        with open(settings.PATH, "rb") as f:
            atomic_write(kept, f.read())

    def write(what):
        atomic_write(settings.PATH, (json.dumps(what, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    write(new)
    try:
        for plan in (auto_update.schedule, restarts.schedule, status.plan, alerts.plan, backups.plan, history.plan, care.wanted):
            plan()
        report("Setting up the scheduled tasks…")
        if paths.FROZEN and (status.wanted() or care.wanted()):
            status.refresh_copy(force=True)
        ops = _ops(was)
        if ops:
            services.change(ops)
        program = status.command()[0]
        for key, runs in (("schedule", sys.executable), ("restarts", sys.executable), ("status", program), ("care", program)):
            if isinstance(new.get(key), dict):
                new[key] = {**new[key], "program": runs}
        if status.wanted():
            new["status"] = {**status.plan(), "program": program}
        write(new)
    except Exception:
        write(before)
        raise
    names = {e["id"]: e.get("name") or e["id"] for e in entries}
    lost = [names[e["id"]] for e in entries if not os.path.isdir(e["install_dir"])]
    if lost:
        todo.insert(0, "Put these servers back in their folders, or choose their folders on their Overview tabs: " + ", ".join(lost) + ".")
    try:
        found = {os.path.normcase(s["application"]) for s in services.list_services()}
    except Exception:
        found = set()
    gone = [names[e["id"]] for e in entries if e["id"] in (data.get("as_service") or []) and not any(
        a.startswith(os.path.normcase(os.path.normpath(e["install_dir"])) + os.sep) for a in found)]
    if gone:
        todo.append("These ran as Windows services, which aren't in the file. Create them again on their Service tabs: " +
                    ", ".join(gone) + ".")
    blank = [names[i] for i in data.get("blanked") or [] if i in names]
    if blank:
        todo.append("Enter the passwords in the start options of these again: " + ", ".join(blank) + ".")
    return todo
