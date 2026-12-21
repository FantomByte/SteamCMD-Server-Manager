"""Several worlds for one server: switching between them, starting a new one, and bringing one in from elsewhere.

A definition says how with "worlds":
  "in": the folder that holds the worlds. {saves} is the game's usual save folder. A * matches the newest version's folder.
  "has": a file that every world has, such as level.dat. Without "files", each world is a folder with that file in it.
  "files": the endings of the files that make up a world, for games that keep each one as files next to each other.
  "setting": {"config", "field"}, the setting that says which world is played, by "value": its "name" or its "path".
  "ini": {"file", "key"}: the same, for a file that the app has no form for.
  "swap": true, for games that always play the world in their save folder. The others wait in a folder next to it.
  "name": "keep" if a world only works under the name it was made with, "id" if the game wants 32 characters instead of a name.
  "beside": the endings of folders that belong to a world and are next to it. "skip": a pattern for folders that aren't worlds.
  "pattern": what a name may look like. "find", "help" and "note" are shown to the person.

A backup is made before each change, and a world that's no longer played stays where it is. Nothing here deletes one."""
import datetime
import fnmatch
import gzip
import os
import re
import secrets
import shutil
import struct
import tempfile
import zipfile

from . import backups, configs, deploy, modpack, modrinth, paper, settings, vanilla
from .servers import ServerError

NAME = r"[A-Za-z0-9](?:[A-Za-z0-9 ._-]{0,38}[A-Za-z0-9_-])?"
RESERVED = re.compile(r"(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?", re.I)
OTHERS = " - other worlds"
IGNORE = shutil.ignore_patterns("session.lock", ".importing-*")


class WorldError(ServerError):
    pass


def can(server):
    return bool(server.d.get("worlds"))


# ---- where they are ----
def _map(server):
    m = re.search(r"\b(\w+_WP)\b", paper._script_text(server)) if server.d.get("needs_script") or server.d.get("start_script") else None
    return m.group(1) if m else ""


def place(server):
    """The folder that holds the worlds, or for a "swap" game the played world itself. Raises WorldError."""
    where = server.d["worlds"]["in"]
    if "{map}" in where:
        name = _map(server)
        if not name:
            raise WorldError("The start script doesn't say which map it plays, so the app can't tell which world that is.")
        where = where.replace("{map}", name)
    if "{saves}" in where:
        usual = backups.usual_folders(server)
        if not usual:
            raise WorldError("The app doesn't know where this server keeps its worlds.")
        where = where.replace("{saves}", usual[0])
    where = os.path.normpath(os.path.join(server.dir, where))
    if where.endswith("*"):
        top, start = os.path.dirname(where), os.path.basename(where)[:-1]
        found = [n for n in (os.listdir(top) if os.path.isdir(top) else []) if re.fullmatch(re.escape(start) + r"\d+", n)]
        if not found:
            raise WorldError("The server hasn't made a world yet. Start it once first.")
        where = os.path.join(top, max(found, key=lambda n: int(n[len(start):])))
    return where


def _swapped(server):
    """Where a "swap" game's other worlds wait: next to the save folder, so they aren't in every backup."""
    return os.path.join(backups.usual_folders(server)[0] + OTHERS, os.path.basename(place(server)))


def _labels(server):
    found = (settings.get("world_names") or {}).get(server.id)
    return found if isinstance(found, dict) else {}


def _label(server, key, text):
    """Remembers what someone calls a world that the game knows by something else."""
    every = settings.get("world_names") or {}
    settings.put("world_names", {**every, server.id: {**_labels(server), key: text}})


def _swap_key(server):
    return os.path.basename(place(server))


def _setting(server):
    """(config, file, path of the field, value) of the setting that says which world is played."""
    spec = server.d["worlds"]["setting"]
    config = server.config(spec["config"])
    files = config.files()
    if not files:
        raise WorldError("The server's settings file isn't there yet.")
    values = config.load(files[0])[0]
    field = next(f for f in config.fields if f["key"] == spec["field"])
    value = values.get(spec["field"])
    return config, files[0], field["path"], str(value if value not in (None, "") else field.get("default", ""))


def _ini(server):
    spec = server.d["worlds"]["ini"]
    path = os.path.join(server.dir, spec["file"])
    try:
        with open(path, encoding="utf-8-sig", errors="surrogateescape", newline="") as f:
            text = f.read()
    except OSError:
        raise WorldError("The server hasn't made its settings yet. Start it once first.")
    m = re.search(rf"^{spec['key']}=([^\r\n]*)", text, re.M)
    if not m:
        raise WorldError("The server hasn't made a world yet. Start it once first.")
    return path, text, m


def current(server):
    """The name of the world that's played, as its folder or file is called."""
    w = server.d["worlds"]
    if w.get("swap"):
        return _labels(server).get(_swap_key(server)) or "First world"
    if w.get("ini"):
        return _ini(server)[2].group(1).strip()
    value = _setting(server)[3].strip().strip('"')
    if w.get("value") == "path":
        return os.path.splitext(os.path.basename(value))[0]
    return os.path.basename(os.path.normpath(value)) if value else ""


def path_of(server, name):
    """The folder of a world, or its first file."""
    w = server.d["worlds"]
    if w.get("swap"):
        return place(server) if name == current(server) else os.path.join(_swapped(server), name)
    if w.get("files"):
        return os.path.join(place(server), name + w["files"][0])
    return os.path.join(place(server), name)


def _has(folder, w):
    try:
        return any(fnmatch.fnmatch(n.lower(), w["has"].lower()) for n in os.listdir(folder))
    except OSError:
        return False


def _parts(server, name):
    """Everything a world is made of: its folder and those beside it, or its files."""
    w, first = server.d["worlds"], path_of(server, name)
    if w.get("files") and not os.path.isdir(os.path.join(place(server), name)):
        return [p for p in (first[:-len(w["files"][0])] + end for end in w["files"]) if os.path.isfile(p)]
    if w.get("files"):
        first = os.path.join(place(server), name)  # Valheim keeps newer worlds in folders, and still reads the old files
    return [p for p in [first] + [first + end for end in w.get("beside", [])] if os.path.isdir(p)]


def _measure(paths):
    size, newest = 0, 0
    for p in paths:
        for folder, _, files in os.walk(p) if os.path.isdir(p) else [(os.path.dirname(p), [], [os.path.basename(p)])]:
            for f in files:
                try:
                    about = os.stat(os.path.join(folder, f))
                    size, newest = size + about.st_size, max(newest, about.st_mtime)
                except OSError:
                    pass
    return size, newest


def found(server):
    """[{"name", "label", "played", "size", "changed", "version"}], the played one first. Can take a while with big worlds."""
    w, names = server.d["worlds"], []
    top = _swapped(server) if w.get("swap") else place(server)
    playing = current(server)
    for n in sorted(os.listdir(top), key=str.lower) if os.path.isdir(top) else []:
        full = os.path.join(top, n)
        if n.startswith(".importing-") or w.get("skip") and re.search(w["skip"], n):
            continue
        if os.path.isdir(full):
            if _has(full, w) and not any(n.endswith(end) and _has(os.path.join(top, n[:-len(end)]), w) for end in w.get("beside", [])):
                names.append(n)
        elif w.get("files") and n.lower().endswith(w["files"][0]):
            names.append(n[:-len(w["files"][0])])
    if playing:
        names = [playing] + [n for n in dict.fromkeys(names) if n.lower() != playing.lower()]
    out, labels = [], {} if w.get("swap") else _labels(server)
    for n in names:
        size, changed = _measure(_parts(server, n))
        out.append({"name": n, "label": labels.get(n) or n, "played": n == playing, "size": size, "changed": changed,
                    "version": version(path_of(server, n)) if w["has"] == "level.dat" else ""})
    return out


# ---- Minecraft's versions ----
def _nbt(data):
    """Minecraft's level.dat as a dict: lists and arrays are left out, because nothing here needs them."""
    at = 0

    def take(form):
        nonlocal at
        value = struct.unpack_from(">" + form, data, at)
        at += struct.calcsize(">" + form)
        return value[0]

    def text():
        nonlocal at
        length = take("H")
        at += length
        return data[at - length:at].decode("utf-8", "replace")

    def value(kind, depth):
        nonlocal at
        if depth > 64:
            raise ValueError
        if kind in (1, 2, 3, 4, 5, 6):
            return take("_bhiqfd"[kind])
        if kind in (7, 11, 12):
            count = take("i")  # not in the same line as "at +=", which would read at before this moves it
            at += count * {7: 1, 11: 4, 12: 8}[kind]
        elif kind == 8:
            return text()
        elif kind == 9:
            inside, count = take("b"), take("i")
            for _ in range(count if inside else 0):
                value(inside, depth + 1)
        elif kind == 10:
            out = {}
            while True:
                inside = take("b")
                if inside == 0:
                    return out
                name = text()
                out[name] = value(inside, depth + 1)
        else:
            raise ValueError
        return None
    if take("b") != 10:
        raise ValueError
    text()
    return value(10, 0)


def version(folder):
    """The Minecraft version a world was last opened with, or ""."""
    try:
        with gzip.open(os.path.join(folder, "level.dat")) as f:
            found = _nbt(f.read(64 * 2 ** 20))
        return str(((found.get("Data") or {}).get("Version") or {}).get("Name") or "")
    except (OSError, EOFError, ValueError, KeyError, AttributeError, struct.error, IndexError):
        return ""


def _server_version(server):
    try:
        have = vanilla.installed(server) or paper.installed(server)
        return have["version"] if have else getattr(modrinth.kind(server), "minecraft", "") or ""
    except Exception:
        return ""


def _numbers(text):
    return tuple(int(n) for n in text.split(".")) if re.fullmatch(r"\d+(\.\d+)+", text or "") else None


def _check_version(server, folder):
    """A world can't go back to an older Minecraft: it would be damaged, or not open."""
    if server.d["worlds"]["has"] != "level.dat":
        return
    world, mine = _numbers(version(folder)), _numbers(_server_version(server))
    if world and mine and world > mine:
        raise WorldError(f"That world was last played in Minecraft {version(folder)}, and this server runs {_server_version(server)}. An "
                         "older version can damage it. Update the server first.")


# ---- changing ----
def _check_name(server, name):
    w = server.d["worlds"]
    name = name.strip()
    if not re.fullmatch(w.get("pattern") or NAME, name) or not re.fullmatch(NAME, name) or RESERVED.fullmatch(name):
        raise WorldError("Choose another name. It can have up to 40 letters, numbers, spaces, dots and dashes, without accents." if not
                         w.get("pattern") else "Choose another name. It can only have letters, numbers, _ and -.")
    return name


def _is_free(server, name):
    top = _swapped(server) if server.d["worlds"].get("swap") else place(server)
    taken = {n.lower() for n in os.listdir(top)} if os.path.isdir(top) else set()
    ends = ["", *server.d["worlds"].get("files", []), *server.d["worlds"].get("beside", [])]
    return name.lower() != current(server).lower() and not any((name + end).lower() in taken for end in ends)


def _covered(server, name):
    """Refuses a change that couldn't be backed up first."""
    where = backups.folders(server)
    for p in _parts(server, name)[:1]:  # not the ones beside it: a change leaves those alone
        if not any(backups._within(p, f) for f in where):
            raise WorldError("The backup folders chosen for this server don't have the world it plays in them, so it couldn't be backed up "
                             "first. Choose the folder on the Backups tab.")


def _used_elsewhere(server, name):
    """Refuses a world that another server plays, because two would write to it."""
    from .servers import load_games, load_servers
    mine = os.path.normcase(path_of(server, name))
    for s in load_servers(load_games()[0])[0]:
        if s.id == server.id or not can(s) or s.d["worlds"] != server.d["worlds"]:
            continue
        try:
            if os.path.normcase(path_of(s, current(s))) == mine:
                raise WorldError(f"{s.name} plays that world. Two servers can't share one.")
        except WorldError as e:
            if "plays that world" in str(e):
                raise
        except Exception:
            pass


def _choose(server, name, more=None):
    """Sets which world is played. For a "swap" game that moves the folders."""
    w, was = server.d["worlds"], current(server)
    if w.get("swap"):
        here, there = place(server), _swapped(server)
        aside, coming = os.path.join(there, was), os.path.join(there, name)
        os.makedirs(there, exist_ok=True)
        if os.path.exists(aside):
            raise WorldError(f"There are two worlds called {was}. Rename one of them in {there} first.")
        moved = os.path.isdir(here)
        if moved:
            os.rename(here, aside)
        try:
            if os.path.isdir(coming):
                os.rename(coming, here)
            _label(server, _swap_key(server), name)
        except Exception:
            if os.path.isdir(here) and not os.path.isdir(coming):
                os.rename(here, coming)
            if moved:
                os.rename(aside, here)
            raise
        return
    if w.get("ini"):
        path, text, m = _ini(server)
        os.makedirs(server.backups, exist_ok=True)
        shutil.copy2(path, os.path.join(server.backups, f"{os.path.basename(path)}.{datetime.datetime.now():%Y%m%d-%H%M%S}"))
        mark = b"\xef\xbb\xbf" if _start_of(path) == b"\xef\xbb\xbf" else b""
        configs.atomic_write(path, mark + (text[:m.start(1)] + name + text[m.end(1):]).encode("utf-8", "surrogateescape"))
        return
    config, file, field, value = _setting(server)
    new = path_of(server, name) if w.get("value") == "path" else name
    if w.get("value") != "path" and os.path.dirname(value):
        new = os.path.join(os.path.dirname(value), name).replace("\\", "/")  # worlds kept in a folder of their own
    changes = [(field, new)] + [([*field[:-1], k], v) for k, v in (more or {}).items()]
    server.save_config(config, file, changes)


def _start_of(path):
    with open(path, "rb") as f:
        return f.read(3)


def _follow(server, was):
    """Backup folders that were chosen as the old world itself follow to the new one."""
    chosen = server.d.get("backup_folders") or []
    old = {os.path.normcase(p) for p in was}
    left = [f for f in chosen if os.path.normcase(os.path.normpath(f)) not in old]
    if not chosen or len(left) == len(chosen):
        return
    new = left + backups.usual_folders(server) if left else []
    entry = next((e for e in settings.servers() if e.get("id") == server.id), None)
    if entry is None:
        return
    entry.pop("backup_folders", None)
    server.d.pop("backup_folders", None)
    if new:
        entry["backup_folders"] = server.d["backup_folders"] = new
    settings.put_server(entry)


def _change(server, name, report, more=None):
    if server.process():
        raise WorldError("Stop the server before changing its world.")
    was = current(server)
    parts = _parts(server, was)
    if parts:
        backups.make(server, "before changing world", report)
    _choose(server, name, more)
    _follow(server, parts)


def switch(server, name, report):
    """Plays another of its worlds. The one it plays now is backed up first."""
    if name not in [f["name"] for f in found(server)]:
        raise WorldError("That world isn't there any more.")
    if name == current(server):
        raise WorldError("The server plays that world already.")
    _covered(server, current(server))
    _used_elsewhere(server, name)
    if not server.d["worlds"].get("files"):
        _check_version(server, path_of(server, name))
    server.while_stopped(lambda: _change(server, name, report), report)
    report(f"{server.name} plays {_labels(server).get(name) or name} now.")


def fresh(server, name, report, seed=""):
    """Starts a new world, which the server makes the next time it starts. The one it plays now stays."""
    w = server.d["worlds"]
    label = name = _check_name(server, name)
    if w.get("name") == "id":
        name = secrets.token_hex(16).upper()
    if not _is_free(server, name) or label.lower() in {f["label"].lower() for f in found(server)}:
        raise WorldError(f"There already is something called {label}. Choose another name.")
    if re.search(r"[\r\n]", seed) or len(seed) > 100:
        raise WorldError("The seed has to be one line of at most 100 characters.")
    _covered(server, current(server))
    more = {"level-seed": seed.strip()} if w.get("seed") else {"worldname": name} if w.get("value") == "path" else None
    if w.get("name") == "id":
        _label(server, name, label)
    server.while_stopped(lambda: _change(server, name, report, more), report)
    report(f"{server.name} makes {label} when it starts.")


# ---- bringing one in ----
def _look_in(folder, w):
    """The worlds in a folder, those nearest to its top: [folder or first file]."""
    level = [folder]
    for _ in range(6):
        hits = [d for d in level if _has(d, w)] if "files" not in w or w["has"] else []
        if w.get("files"):
            hits += [os.path.join(d, n) for d in level for n in os.listdir(d) if n.lower().endswith(w["files"][0]) and
                     not re.search(w.get("skip") or "$^", n)]
        if hits:
            return hits
        level = [e.path for d in level for e in os.scandir(d) if e.is_dir(follow_symlinks=False)]
    return []


def bring_in(server, source, name, report):
    """Copies a world from a folder, a zip or a file to this server's worlds. Its own worlds aren't touched, and it can go on
    running. Returns the name it has here."""
    w = server.d["worlds"]
    top = _swapped(server) if w.get("swap") else place(server)
    os.makedirs(top, exist_ok=True)
    work = tempfile.mkdtemp(prefix=".importing-", dir=top)
    try:
        if zipfile.is_zipfile(source):
            with zipfile.ZipFile(source) as z:
                size = sum(i.file_size for i in z.infolist())
            _room(top, size * 2)
            report(f"Unpacking {os.path.basename(source)}…")
            out = os.path.join(work, "zip")
            os.makedirs(out)
            try:
                modpack._unpack(source, "", out, report)
            except (modpack.PackError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as e:
                raise WorldError(f"The zip can't be used: {e}")
            source, given = out, os.path.splitext(os.path.basename(source))[0]
        else:
            given = ""
            if backups._within(top, source):
                raise WorldError("That folder has this server's own worlds in it. Choose the folder of one world somewhere else.")
        if os.path.isfile(source):
            if not w.get("files") or os.path.splitext(source)[1].lower() not in w["files"]:
                raise WorldError(f"That isn't a world of this game. {w['find']}")
            hits = [os.path.splitext(source)[0] + w["files"][0]]
        else:
            hits = _look_in(source, w)
        if not hits:
            raise WorldError(f"There's no world in there. {w['find']}")
        if len(hits) > 1:
            raise WorldError("There's more than one world in there: " + ", ".join(sorted(os.path.basename(h) for h in hits)[:6]) +
                             ". Choose the folder or file of the one you want.")
        world = hits[0]
        if w["has"] == "level.dat":
            _check_version(server, world)
        own = os.path.splitext(os.path.basename(world))[0] if os.path.isfile(world) else os.path.basename(world)
        label = _check_name(server, name or (given if own == "zip" else own))
        name = label
        if w.get("name") == "keep":
            if own != "zip":
                name = label = own  # it's written inside the world too
        elif w.get("name") == "id":
            name = own if re.fullmatch(r"[0-9A-Fa-f]{32}", own) else secrets.token_hex(16).upper()
        if not _is_free(server, name):
            raise WorldError(f"There already is something called {name}. " + ("The game only accepts this world under its own name, so "
                             "rename the one that's there first." if w.get("name") in ("keep", "id") else "Choose another name."))
        parts = _files_of(world, w) if os.path.isfile(world) else [world]
        _room(top, _measure(parts)[0])
        report("Copying the world…")
        ready = os.path.join(work, "ready")
        os.makedirs(ready)
        if os.path.isfile(world):
            for p in parts:
                shutil.copy2(p, os.path.join(ready, name + os.path.splitext(p)[1].lower()))
        else:
            shutil.copytree(world, os.path.join(ready, name), ignore=IGNORE)
            if w.get("beside"):
                _dimensions(server, world, os.path.join(ready, name))
        for n in os.listdir(ready):
            os.rename(os.path.join(ready, n), os.path.join(top, n))
        if w.get("name") == "id":
            _label(server, name, label)
    except shutil.Error as e:
        raise WorldError(f"Some of the world's files couldn't be read, so nothing was brought in. Close the game that has it open. "
                         f"{e.args[0][0][2] if e.args and e.args[0] else ''}".strip())
    finally:
        shutil.rmtree(work, ignore_errors=True)
    report(f"{label} is with this server's worlds now. Choose it and click Switch to it to play it.")
    return name


def _files_of(first, w):
    stem = os.path.splitext(first)[0]
    found = [stem + end for end in w["files"] if os.path.isfile(stem + end)]
    if len(found) < len(w["files"]):
        gone = next(end for end in w["files"] if not os.path.isfile(stem + end))
        raise WorldError(f"{os.path.basename(stem)}{gone} is missing. The world needs it too.")
    return found


def _room(top, size):
    free = deploy.free_space(top)
    if free is not None and free < size / 2 ** 30 + 1:
        raise WorldError(f"The world needs about {size / 2 ** 30 + 1:.0f} GB, and that drive has {free:.1f} GB free.")


def _dimensions(server, source, target):
    """Paper kept the nether and the end in folders next to the world, and other servers inside it. Paper moves the ones inside by
    itself, the others don't do the opposite."""
    for end, inside in (("_nether", "DIM-1"), ("_the_end", "DIM1")):
        beside = source + end
        if not os.path.isdir(beside):
            continue
        if paper.is_paper(server):
            shutil.copytree(beside, target + end, ignore=IGNORE)
        elif os.path.isdir(os.path.join(beside, inside)) and not os.path.exists(os.path.join(target, inside)):
            shutil.copytree(os.path.join(beside, inside), os.path.join(target, inside), ignore=IGNORE)
