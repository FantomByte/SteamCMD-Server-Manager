"""Make a copy of a server: a test copy of a live server, with its settings, mods and world, on other ports. Or, without
its world, a fresh server set up like it (a template).

The server's folder is copied, and then the copy is made to stand on its own: paths in its settings and start script
that point into the first server's folder are moved to the copy's, worlds kept outside the folder are copied into it,
and its ports and name are changed. The first server isn't changed.

A definition says what changes with "clone": {
  "ports": [{"setting": {"config", "field"} | "argument": "-port", "default"}]: moved by the same amount. 0 or unset
      with no default means the game picks it, so it's left alone.
  "span": how many ports each one takes, when the game also uses the ones after it.
  "name": [{"config", "field"}]: set to the copy's name.
  "data": [{"setting", "path", "to"}]: a folder outside the server's folder that a setting can move ("path" when the
      setting is empty). It's copied to "to" in the copy. Saves with a "setting" are handled the same way.
  "rename": {"from_script", "files", "world"}: for games that tell servers apart by a name in the start script.
  "world": [patterns]: the world, when it isn't the whole saves folder.
  "set": [{"config", "field", "value"}]: "{code}" is a new random code.
  "forget": [files the game makes new for each server].
  "template": why it can't be copied without its world. "refuse": why it can't be copied at all. "note"}
"""
import copy
import glob
import json
import os
import re
import secrets
import shutil

from . import backups, deploy, reach, settings
from .configs import ConfigError
from .servers import _script_option, make_server

MAX_PORT = 65535


class CloneError(Exception):
    pass


def spec(server):
    return server.d.get("clone") or {}


def refusal(server):
    """Why this server can't be copied, or ""."""
    if spec(server).get("refuse"):
        return spec(server)["refuse"]
    if server.in_steam:
        return "This server is part of your Steam library, which looks after it. Copy a server that the app installed."
    return ""


def _key(path):
    return os.path.normcase(os.path.abspath(path))


def _inside(path, folder):
    path, folder = _key(path), _key(folder)
    return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)


# ---- ports ----
def _label(server, port):
    if port.get("argument"):
        return f"Start option {port['argument']}"
    try:
        c = server.config(port["setting"]["config"])
        return next(f.get("label") or f["id"] for f in c.fields if f["id"] == port["setting"]["field"])
    except (StopIteration, KeyError):
        return port["setting"]["field"]


def _port(server, port):
    """The port's value now, or None if the game picks it."""
    found = server.argument(port["argument"]) if port.get("argument") else server._setting(port["setting"])
    try:
        value = int(found) if found not in (None, "") else port.get("default")
    except (TypeError, ValueError):
        value = port.get("default")
    return value or None


def ports(server):
    """[(label, port)] that a copy moves."""
    return [(_label(server, p), v) for p in spec(server).get("ports", []) for v in [_port(server, p)] if v]


def _used(servers):
    used = set()
    for s in servers:
        for first, last, _ in reach.ports(s):
            used.update(range(first, last + 1))
        for _, v in ports(s):
            used.update(range(v, v + spec(s).get("span", 1)))
    return used


def offset(server, others):
    """How far to move the copy's ports so they're clear of every server the app knows: a round number."""
    mine, span = [v for _, v in ports(server)], spec(server).get("span", 1)
    used = _used([server] + list(others))
    for n in range(10, MAX_PORT, 10):
        wanted = {p for v in mine for p in range(v + n, v + n + span)}
        if not wanted & used and all(v + n + span - 1 <= MAX_PORT for v in mine):
            return n
    return 0


# ---- the start script ----
def _set_option(text, option, value, program):
    """The script with an option set, added to the line that runs the program if it isn't there."""
    quoted = f'"{value}"' if re.search(r'[\s%]', value) else value
    pattern = rf'((?<!\S){re.escape(option)})(=|\s+)(?:"[^"]*"|[^\s"^]+)'
    if re.search(pattern, text, re.I):
        return re.sub(pattern, lambda m: m.group(1) + m.group(2) + quoted, text, count=1, flags=re.I)
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if program and program.lower() in line.lower() and not re.match(r"\s*(rem\b|::|@?echo\b)", line, re.I):
            end = len(line.rstrip("\r"))
            lines[i] = line[:end] + f" {option} {quoted}" + line[end:]
            return "\n".join(lines)
    raise CloneError(f"Couldn't find where the start script runs the server, to add {option} to it.")


def _set_port(text, option, value, programs):
    """The script with -option=value set. If it isn't there, it goes right after the program, before its other options."""
    if _script_option(text, option):
        return _set_option(text, option, str(value), None)
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if re.match(r"\s*(rem\b|::|@?echo\b)", line, re.I):
            continue
        for program in programs:
            m = re.search(re.escape(program) + r'\.exe"?(?=\s|$)', line, re.I)
            if m:
                lines[i] = f"{line[:m.end()]} {option}={value}{line[m.end():]}"
                return "\n".join(lines)
    raise CloneError(f"Couldn't find where the start script runs the server, to give the copy its own port with {option}.")


def _move_in_script(text, name, move_by):
    """Some start scripts set a port that's also in the settings, as in --RCONPort=8213. It has to move too."""
    return re.sub(rf'((?<!\S)--?{re.escape(name)}="?)(\d+)', lambda m: m.group(1) + str(int(m.group(2)) + move_by), text,
                  flags=re.I)


def _edit_script(path, change):
    with open(path, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-8", errors="surrogateescape")
    new = change(text)
    if new != text:
        with open(path, "wb") as f:
            f.write(new.encode("utf-8", errors="surrogateescape"))


def _script_value(game, folder, script, name):
    """What the start script says for one of the definition's "from_script" values, as the app reads it."""
    fs = game["from_script"][name]
    try:
        with open(os.path.join(folder, script), encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        text = None
    value = re.sub(r"%~dp0\\?", "", _script_option(text or "", fs["option"]) or "", flags=re.I)
    if not value or "%" in value:
        value = os.path.expandvars(fs["default" if text is None else "absent"])
    return os.path.normpath(value.replace("{$script}", os.path.splitext(script)[0]))


def _programs(game):
    """The names a start script can run the server by."""
    return [os.path.splitext(re.split(r"[\\/]", p)[-1])[0] for p in (game.get("script_program"), game.get("launcher"),
                                                                    game.get("executable")) if p]


def _program(game):
    return game.get("script_program") or os.path.splitext(os.path.basename(game.get("executable", "")))[0]


# ---- files ----
def _size(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


class _Copier:
    """Copies folders with progress. Files that can't be read, such as ones a running game keeps locked, are listed
    instead of stopping the copy."""

    def __init__(self, total, report):
        self.total, self.done, self.report, self.failed, self.shown = max(total, 1), 0, report, [], -1

    def tree(self, source, target, skip=frozenset()):
        if os.path.isfile(source):
            return self.file(source, target)
        for root, dirs, files in os.walk(source):
            dirs[:] = [d for d in dirs if _key(os.path.join(root, d)) not in skip]
            rel = os.path.relpath(root, source)
            place = target if rel == "." else os.path.join(target, rel)
            os.makedirs(place, exist_ok=True)
            for f in files:
                if _key(os.path.join(root, f)) not in skip:
                    self.file(os.path.join(root, f), os.path.join(place, f))

    def file(self, source, target):
        os.makedirs(os.path.dirname(target), exist_ok=True)
        try:
            shutil.copy2(source, target)
            self.done += os.path.getsize(source)
        except OSError:
            self.failed.append(source)
        percent = int(self.done * 100 / self.total)
        if percent != self.shown:
            self.shown = percent
            self.report(f"Copying files… {min(percent, 100)}%")


def _world(server):
    """The paths that are its world."""
    patterns = spec(server).get("world")
    if patterns:
        return {_key(p) for pat in patterns for p in glob.glob(os.path.join(glob.escape(server.dir), pat))}
    return {_key(p) for p in backups.usual_folders(server)}


def _rewrite(path, old, new):
    """Changes paths into the first server's folder into paths into the copy, as plain text so nothing else changes.
    JSON doubles its backslashes, and some games write forward slashes."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return
    before = data
    pairs = [(old, new), (old.replace("\\", "\\\\"), new.replace("\\", "\\\\")), (old.replace("\\", "/"), new.replace("\\", "/"))]
    for o, n in dict(pairs).items():
        if o:
            data = re.sub(re.escape(o.encode("utf-8")) + rb"(?![\w.\-])", lambda _, n=n: n.encode("utf-8"), data, flags=re.I)
    if data != before:
        with open(path, "wb") as f:
            f.write(data)


def _moved(value, old, new):
    """An entry with its paths into the first server's folder changed to the copy's."""
    if isinstance(value, dict):
        return {k: _moved(v, old, new) for k, v in value.items()}
    if isinstance(value, list):
        return [_moved(v, old, new) for v in value]
    if isinstance(value, str) and os.path.isabs(value) and _inside(value, old):
        return os.path.join(new, os.path.relpath(value, old))
    return value


# ---- the copy ----
def _outside(game, server, folder):
    """The data that a setting, a start option or the app's settings keep outside the server's folder:
    [{"from", "to", and "setting" | "option" | "entry", "file" for one world file}]."""
    out, s = [], spec(server)
    covered = [d["setting"] for d in s.get("data", [])]
    for item in s.get("data", []) + [x for x in server.d.get("saves", []) if x.get("setting") and x["setting"] not in covered]:
        value = server._setting(item["setting"])
        if isinstance(value, str) and value.strip():
            path = os.path.join(server.dir, os.path.expandvars(value.strip().strip('"')))
        elif item.get("parent"):
            continue  # no world chosen yet: the game makes one where it's told to
        else:
            path = os.path.expandvars(item["path"])
        path = os.path.normpath(path)
        if _inside(path, server.dir):
            continue
        to = os.path.join(folder, item.get("to") or ("Worlds" if item.get("parent") else "Saves"))
        if item.get("parent"):
            out.append({"setting": item["setting"], "from": os.path.dirname(path), "to": to, "file": os.path.basename(path)})
        else:
            out.append({"setting": item["setting"], "from": path, "to": to})
    text = json.dumps([game.get("saves", []), game.get("configs", [])])
    for name, fs in game.get("from_script", {}).items():
        is_folder = any("{$" + name + "}" + sep in text for sep in ("\\\\", "/"))
        if not is_folder or name == s.get("rename", {}).get("from_script"):
            continue
        path = os.path.join(server.dir, _script_value(game, server.dir, server.d.get("start_script") or "", name))
        if not _inside(path, server.dir):
            leaf = fs["default"] if not os.path.isabs(fs["default"]) and "%" not in fs["default"] else os.path.basename(path)
            out.append({"option": fs["option"], "from": path, "to": os.path.join(folder, leaf), "leaf": leaf})
    if game.get("data_dir"):
        path = os.path.join(server.dir, server.d["data_dir"] if isinstance(server.d.get("data_dir"), str)
                            else game["data_dir"]["default"])
        if not _inside(path, server.dir):
            out.append({"entry": "data_dir", "from": path, "to": os.path.join(folder, game["data_dir"]["default"])})
    return out


def _rename(game, server, name):
    """For games that tell servers apart by a name: (option, old name, new name, [(old path, new path)], [world pairs])."""
    rs = (game.get("clone") or {}).get("rename")  # as written: the server's own copy has its names filled in
    if not rs:
        return None
    option = game["from_script"][rs["from_script"]]["option"]
    script = server.d.get("start_script") or ""
    with open(os.path.join(server.dir, script), encoding="utf-8", errors="replace") as f:
        if not _script_option(f.read(), option):
            raise CloneError(f"{server.name}'s start script doesn't give the server a name with {option}, so a copy "
                             f"would share its settings. Add {option} and a name to the script with Edit start script.")
    old = _script_value(game, server.dir, script, rs["from_script"])
    home = os.path.expanduser("~")

    def where(pattern, value):
        return os.path.normpath(pattern.replace("{$home}", home).replace("{$" + rs["from_script"] + "}", value))
    base = re.sub(r"[^A-Za-z0-9_-]", "", name) or "server"
    for n in range(1, 1000):
        new = base if n == 1 else f"{base}{n}"
        if new.lower() != old.lower() and not any(os.path.exists(where(p, new)) for p in rs["files"] + rs.get("world", [])):
            break
    else:
        raise CloneError("Choose another name for the copy.")
    return (option, old, new, [(where(p, old), where(p, new)) for p in rs["files"]],
            [(where(p, old), where(p, new)) for p in rs.get("world", [])])


def _save(server, folder, config, values, notes, allowed=()):
    """Sets values in one of the copy's settings files, but never in a file outside the copy."""
    c = server.config(config)
    files = [p for p in c.files() if _inside(p, folder) or _key(p) in allowed]
    if not files:
        notes.append(f"Couldn't change {', '.join(map(str, values))} in the copy's settings. Check them before you start it.")
        return
    paths = {f["id"]: f["path"] for f in c.fields}
    c.save(files[0], [(paths[k], v) for k, v in values.items()])


def make_copy(game, server, entry, name, folder, move_by, world=True, report=lambda _: None):
    """Copies a server. Returns (the copy's entry for settings.json, [notes for the person])."""
    s, notes = spec(server), []
    why = refusal(server) or (not world and s.get("template"))
    if why:
        raise CloneError(why)
    name, folder = name.strip(), os.path.normpath(os.path.abspath(folder))
    if not name:
        raise CloneError("Give the copy a name.")
    if _inside(folder, server.dir) or _inside(server.dir, folder):
        raise CloneError("Choose a folder outside the server's folder.")
    if os.path.exists(folder) and (not os.path.isdir(folder) or os.listdir(folder)):
        raise CloneError(f"{folder} already has files in it. Choose a new folder.")
    mine, span = [v for _, v in ports(server)], s.get("span", 1)
    if mine and abs(move_by) < span:
        raise CloneError(f"Move the ports by at least {span}" + (
            f", because the game also uses the {'port' if span == 2 else str(span - 1) + ' ports'} after each one."
            if span > 1 else "."))
    if any(v + move_by + span - 1 > MAX_PORT or v + move_by < 1 for v in mine):
        raise CloneError("Moving the ports that far would take them past 65535. Choose a smaller number.")
    renaming = _rename(game, server, name)
    outside = _outside(game, server, folder)
    skip = frozenset() if world else _world(server)
    total = _size(server.dir) + sum(_size(o["from"]) for o in outside if os.path.exists(o["from"]))
    free = deploy.free_space(folder)
    if free is not None and total / 2 ** 30 > free - 1:
        raise CloneError(f"The copy needs about {total / 2 ** 30:.1f} GB, and that drive has {free:.1f} GB free.")

    made = []  # outside the copy's folder
    try:
        if server.process():
            report(f"Asking {server.name} to save…")
            backups.ask_to_save(server)
        copier = _Copier(total, report)
        copier.tree(server.dir, folder, skip)
        for c in server.configs if not world else []:  # settings kept in the world's folders stay with the copy
            for p in c.files():
                if os.path.isfile(p) and _inside(p, server.dir) and any(_inside(p, w) for w in skip):
                    copier.file(p, os.path.join(folder, os.path.relpath(p, server.dir)))

        new = _moved(copy.deepcopy(entry), server.dir, folder)
        new.update(id=settings.new_id(entry.get("game") or server.game), name=name, install_dir=folder)
        chosen = new.get("backup_folders") or []
        if any(not _inside(os.path.join(folder, os.path.expandvars(p)), folder) for p in chosen):
            del new["backup_folders"]  # they'd be the first server's worlds
        script = os.path.join(folder, new["start_script"]) if new.get("start_script") else None
        program = _program(game)
        if script and os.path.isfile(script):
            _rewrite(script, server.dir, folder)
            for o in [o for o in outside if "option" in o]:
                _edit_script(script, lambda t, o=o: _set_option(t, o["option"], "%~dp0" + o["leaf"], program))
            if renaming:
                _edit_script(script, lambda t: _set_option(t, renaming[0], renaming[2], program))
        elif any("option" in o for o in outside) or renaming:
            raise CloneError("The server's start script is missing, so the copy can't be told where to keep its files.")

        copied = make_server(game, new)
        for c in copied.configs:
            for p in c.files():
                if os.path.isfile(p) and _inside(p, folder):
                    _rewrite(p, server.dir, folder)

        allowed = set()
        for o in outside:
            if os.path.exists(o["from"]):
                if "file" in o:
                    if world:
                        stem = os.path.splitext(o["file"])[0]
                        for p in glob.glob(os.path.join(glob.escape(o["from"]), glob.escape(stem) + ".*")):
                            copier.file(p, os.path.join(o["to"], os.path.basename(p)))
                else:
                    copier.tree(o["from"], o["to"], skip)
            os.makedirs(o["to"], exist_ok=True)
            if "setting" in o:
                _save(copied, folder, o["setting"]["config"], {o["setting"]["field"]: os.path.join(o["to"], o.get("file", ""))
                                                               .rstrip("\\/")}, notes)
            elif "entry" in o:
                new[o["entry"]] = o["to"]
        if renaming:
            for old, to in renaming[3] + (renaming[4] if world else []):
                if os.path.exists(old):
                    copier.tree(old, to)
                    allowed.add(_key(to))
                    made.append(to)
        if copier.failed:
            shown = [os.path.basename(p) for p in copier.failed[:5]]
            notes.append(f"{len(copier.failed)} file(s) couldn't be read and weren't copied, probably because the running "
                         f"server had them open: {', '.join(shown)}{'…' if len(copier.failed) > 5 else ''}.")

        copied = make_server(game, new)
        changes = {}
        for p in s.get("ports", []):
            value = _port(server, p)
            if not value:
                continue
            if p.get("argument") and copied.script:
                _edit_script(copied.script, lambda t, p=p, v=value + move_by: _set_port(t, p["argument"], v, _programs(game)))
            elif p.get("argument"):
                new["arguments"] = _with_argument(new.get("arguments", game.get("arguments", [])), p["argument"], value + move_by)
            else:
                changes.setdefault(p["setting"]["config"], {})[p["setting"]["field"]] = value + move_by
                own = {os.path.normcase(os.path.abspath(f)) for f in copied.config(p["setting"]["config"]).files()}
                if copied.script and _key(copied.script) not in own:  # otherwise the settings page changes it there
                    _edit_script(copied.script, lambda t, p=p: _move_in_script(t, p["setting"]["field"], move_by))
        for n in s.get("name", []):
            changes.setdefault(n["config"], {})[n["field"]] = name
        for x in s.get("set", []):
            value = x["value"]
            if value == "{code}":
                value = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))
            changes.setdefault(x["config"], {})[x["field"]] = value
        for config, values in changes.items():
            try:
                _save(copied, folder, config, values, notes, allowed)
            except (ConfigError, OSError) as e:
                notes.append(f"Couldn't change the copy's {config} settings: {e}")
        for f in s.get("forget", []):
            for p in glob.glob(os.path.join(glob.escape(folder), f)):
                os.remove(p)
        copied = make_server(game, new)
        if copied.log:  # a new server's log starts empty, so the first server's players don't show
            logs = [x for pat in copied.log.patterns for x in glob.glob(pat)] if copied.log.patterns else [copied.log.path]
            for p in logs:
                if os.path.isfile(p) and _inside(p, folder):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
        if s.get("note"):
            notes.append(s["note"])
        if not s.get("ports"):
            notes.append("The app doesn't know this game's ports. Change them in the copy's settings before you start both.")
        return new, notes

    except BaseException:  # nothing half-made stays behind
        shutil.rmtree(folder, ignore_errors=True)
        for p in made:
            shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
        raise

def _with_argument(args, option, value):
    args, low = list(args), option.lower()
    for i, a in enumerate(args):
        if a.lower() == low and i + 1 < len(args):
            args[i + 1] = str(value)
            return args
        if a.lower().startswith(low + "="):
            args[i] = f"{option}={value}"
            return args
    return args + [f"{option}={value}"]

