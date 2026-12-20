"""Finds servers that are already on this PC, and installs new ones."""
import glob
import io
import json
import os
import re
import secrets
import shutil
import time
import winreg
import zipfile

import psutil

from . import configs, other, services, steamcmd
from .servers import ServerError, make_server

SKIP = {"windows", "$recycle.bin", "system volume information", "programdata", "appdata", "node_modules", "recovery",
        "$windows.~bt", "windows.old", "perflogs"}
TERRARIA = "https://terraria.org/api/"


# ---- servers that are already there ----
def game_in(folder, games):
    """The game whose server is installed in this folder."""
    return next((g for g in games.values() if os.path.isfile(os.path.join(folder, g["executable"]))
                 and (not g.get("marker") or os.path.isfile(os.path.join(folder, g["marker"])))), None)


def _subfolders(folder):
    try:
        with os.scandir(folder) as found:
            return [e.path for e in found if e.is_dir(follow_symlinks=False) and not e.is_junction()
                    and e.name.lower() not in SKIP]
    except OSError:
        return []


def look_around(folder, games):
    """(game, folder) for a folder someone picked, even if they went one level too high or a few too deep."""
    places = [os.path.normpath(folder)]
    while os.path.dirname(places[-1]) != places[-1] and len(places) < 6:
        places.append(os.path.dirname(places[-1]))
    for place in places + _subfolders(places[0]):
        game = game_in(place, games)
        if game:
            return game, place
    return None, None


def steam_libraries():
    """The folders Steam, and SteamCMD when it isn't told where, install to."""
    places = [os.path.dirname(steamcmd.find())]
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            places.append(winreg.QueryValueEx(k, "SteamPath")[0])
        with open(os.path.join(places[-1], "steamapps", "libraryfolders.vdf"), encoding="utf-8", errors="replace") as f:
            places += [p.replace("\\\\", "\\") for p in re.findall(r'"path"\s+"([^"]+)"', f.read())]
    except OSError:
        pass
    return [os.path.join(os.path.normpath(p), "steamapps", "common") for p in places]


def find_servers(games, known=(), roots=None, seconds=25):
    """[(game, folder)] from the likely places: what NSSM runs, what's running now, Steam's libraries, and the top
    few levels of each drive. Only looks in roots if they're given."""
    found, seen, end = [], {os.path.normcase(os.path.normpath(p)) for p in known}, time.time() + seconds

    def check(folder):
        folder = os.path.normpath(folder)
        game = game_in(folder, games)
        if game and game.get("not_in") and re.search(game["not_in"], folder, re.I):
            return True  # a copy someone keeps as a backup
        if game and os.path.normcase(folder) not in seen:
            seen.add(os.path.normcase(folder))
            found.append((game, folder))
        return bool(game)

    if roots is None:
        for s in services.list_services():
            folder = look_around(s["directory"] or os.path.dirname(s["application"]), games)[1]
            if folder:
                check(folder)
        for p in psutil.process_iter(["exe"]):
            exe = os.path.normpath(p.info["exe"] or "")
            for g in games.values():
                if exe.lower().endswith("\\" + g["executable"].lower()):
                    check(exe[:-len(g["executable"])])
        for library in steam_libraries():
            for folder in _subfolders(library):
                check(folder)
        roots = [p.mountpoint for p in psutil.disk_partitions() if "fixed" in p.opts] + [os.path.expanduser("~")]
    level = list(roots)
    for _ in range(3):
        deeper = []
        for folder in level:
            if time.time() > end:
                return found
            deeper += [sub for sub in _subfolders(folder) if not check(sub)]
        level = deeper
    return found


def start_scripts(game, folder):
    """Names of the scripts in the folder that start this server, the likeliest first."""
    programs = [os.path.splitext(os.path.basename(p))[0].lower()
                for p in (game["executable"], game.get("launcher"), game.get("script_program")) if p]
    stock = [name.lower() for name in game.get("stock_scripts", [])]
    in_service = {os.path.normcase(s["application"]) for s in services.list_services()}
    found = []
    for path in (p for kind in ("*.bat", "*.cmd") for p in glob.glob(os.path.join(glob.escape(folder), kind))):
        try:
            text = configs.read_script(path)[0].lower()
            if "app_update" in text:
                continue
            for other in re.findall(r'-file\s+"?([^"\s]+\.ps1)', text):  # a .bat that only starts a .ps1
                text += configs.read_script(os.path.join(folder, other))[0].lower()
            changed = os.path.getmtime(path)
        except (OSError, ValueError, configs.ConfigError):
            continue
        if any(p in text for p in programs):
            name = os.path.basename(path)
            found.append((os.path.normcase(path) not in in_service, name.lower() in stock, -changed, name))
    return [name for *_, name in sorted(found)]


# ---- new servers ----
def folder_name(text):
    return re.sub(r'[<>:"/\\|?*%&^!\x00-\x1f]', "", text).strip(" .") or "Server"


def _is_finished(folder, game):
    """False if Steam was still downloading when it stopped."""
    app = game.get("steam_app_id")
    if not app:
        return True
    try:
        with open(os.path.join(folder, "steamapps", f"appmanifest_{app}.acf"), encoding="utf-8", errors="replace") as f:
            m = re.search(r'"StateFlags"\s+"(\d+)"', f.read())
        return not m or m.group(1) == "4"
    except OSError:
        return not os.path.isdir(os.path.join(folder, "steamapps", "downloading", str(app)))


def target_folder(chosen, game, name):
    """Where a new server goes: the chosen folder if it's empty or holds an unfinished download of the same game,
    otherwise a new folder in it."""
    if not os.path.isabs(chosen):
        raise ServerError("Choose a folder first.")

    def there(place):
        return os.path.isfile(os.path.join(place, game["executable"])) and _is_finished(place, game)

    def free(place):
        return not os.path.exists(place) or os.path.isdir(place) and (
            not os.listdir(place) or not _is_finished(place, game))
    folder = os.path.normpath(chosen)
    if os.path.dirname(folder) == folder or not free(folder) and not there(folder):
        folder = os.path.join(folder, folder_name(name))
    if not folder.isascii() or re.search(r"[%&^!]", folder):
        raise ServerError("SteamCMD and start scripts don't work in a folder with accents or the characters % & ^ ! in "
                          "its path. Choose another one.")
    if there(folder):
        raise ServerError(f"{folder} already has a {game['name']} server. Add it as a server you already have instead.")
    if not free(folder):
        raise ServerError(f"{folder} already has files in it. Choose another folder.")
    return folder


def free_space(folder):
    """Free GB on the drive a folder is or would be on, or None if there's no such drive."""
    while not os.path.isdir(folder):
        if os.path.dirname(folder) == folder:
            return None
        folder = os.path.dirname(folder)
    return shutil.disk_usage(folder).free / 2 ** 30


def install(game, entry, branch, report):
    """Downloads a server into entry["install_dir"] and sets it up. Returns the finished entry."""
    folder = entry["install_dir"]
    if game.get("installable") is False:
        raise ServerError(game.get("install_note") or f"{game['name']} can't be installed from here.")
    free = free_space(folder)
    if free is None:
        raise ServerError(f"There's no drive for {folder}.")
    if free < game.get("size_gb", 0) and not os.path.isdir(os.path.join(folder, "steamapps")):
        raise ServerError(f"{game['name']} needs about {game['size_gb']} GB, but that drive has {free:.1f} GB free.")
    try:
        os.makedirs(folder, exist_ok=True)
        probe = os.path.join(folder, ".write_test")
        with open(probe, "w"):
            pass
        os.remove(probe)
    except OSError as e:
        raise ServerError(f"Couldn't write to {folder}: {e.strerror}. Choose a folder you can write to.")
    if game.get("steam_app_id"):
        total = game.get("size_gb")

        def progress(written):  # a line starting with \r replaces the one before
            gb = written / 2 ** 30
            report(f"\rDownloading: {gb:.1f} GB" + (f" of about {total} GB" if total and gb < total else ""))
        report("Downloading with SteamCMD. Big games can take a long time.")
        for _ in range(2):
            make_server(game, entry).update(steamcmd.find(), True, report, branch, progress)
            if game.get("custom") or os.path.isfile(os.path.join(entry["install_dir"], game["executable"])):
                break  # SteamCMD skips checking the files if it was finishing an interrupted update
    else:
        _download_terraria(folder, report)
    if game.get("custom"):
        return choose_program(game["custom"], entry)
    if not os.path.isfile(os.path.join(folder, game["executable"])):
        raise ServerError(f"The download finished, but {game['executable']} isn't in {folder}.")
    report("Setting it up…")
    entry = set_up(game, entry)
    report(f"{entry['name']} is installed. {game.get('after_install', '')}".strip())
    return entry


def choose_program(custom, entry):
    """Fills in the likeliest server program of a game the app doesn't know. Returns the finished entry."""
    found = other.programs(entry["install_dir"], custom.get("program", ""))
    if not found:
        raise ServerError(f"There's no Windows program in {entry['install_dir']}, so it can't be run from here.")
    console = other.is_console(os.path.join(entry["install_dir"], found[0]))
    return {**entry, "custom": {**custom, "program": found[0], "stop_method": "ctrl_c" if console else "window"}}


def set_up(game, entry, values=True):
    """Creates the start script and first settings files, without replacing any that are there. For a new server
    (values=True), also fills in its name and the like. Returns the entry, with its start script."""
    entry, folder, spec = dict(entry), entry["install_dir"], game.get("setup", {})
    if game.get("needs_script") and not entry.get("start_script"):
        base, n = "StartServer", 2
        while any(os.path.exists(os.path.join(folder, base + end)) for end in (".bat", ".ps1")):
            base, n = f"StartServer{n}", n + 1
        entry["start_script"] = base + ".bat"
    plain = re.sub(r"[^\w .,()#+-]", "", entry["name"], flags=re.ASCII).strip(" -") or "My server"
    words = {"{name}": plain, "{file_name}": folder_name(plain),
             "{simple_name}": re.sub(r"[^A-Za-z0-9 _-]", "", plain).strip() or "My server", "{install_dir}": folder,
             "{tight_name}": re.sub(r"[^A-Za-z0-9_-]", "", plain) or "server",
             "{script}": os.path.splitext(entry.get("start_script") or "")[0],
             "{password}": "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(10))}

    def fill(v):
        for a, b in words.items() if isinstance(v, str) else ():
            v = v.replace(a, b)
        return v
    for place in spec.get("folders", []):
        os.makedirs(os.path.join(folder, place), exist_ok=True)
    for item in spec.get("files", []):
        path = os.path.join(folder, fill(item["file"]))
        if os.path.exists(path):
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if "copy" in item:
            shutil.copyfile(os.path.join(folder, item["copy"]), path)
        else:
            with open(path, "w", encoding="utf-8", newline="\r\n") as f:
                f.write("\n".join(fill(x) for x in item["lines"]) + "\n")
    if values:
        server = make_server(game, entry)
        for config_id, wanted in spec.get("values", {}).items():
            c = server.config(config_id)
            paths = {f["id"]: f["path"] for f in c.fields}
            c.save(c.files()[0], [(paths[k], fill(v)) for k, v in wanted.items()])
    return entry


def _download_terraria(folder, report):
    """Terraria's server isn't on Steam. It's a zip on the game's own site."""
    try:
        names = json.loads(steamcmd.fetch(TERRARIA + "get/dedicated-servers-names", 2 ** 20, "terraria.org"))
        name = max((n for n in names if re.fullmatch(r"terraria-server-\d+\.zip", n)),
                   key=lambda n: int(re.sub(r"\D", "", n)))
    except (ValueError, TypeError):
        raise ServerError("terraria.org didn't say which server version is the latest. Try again later.")
    report(f"Downloading {name} from terraria.org…")
    data = steamcmd.fetch(TERRARIA + "download/pc-dedicated-server/" + name, 500 * 2 ** 20, "terraria.org")
    report("Unpacking…")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                parts = info.filename.replace("\\", "/").split("/")
                if info.is_dir() or len(parts) < 3 or parts[1].lower() != "windows":
                    continue
                path = os.path.normpath(os.path.join(folder, *parts[2:]))
                if not path.startswith(os.path.normpath(folder) + os.sep):
                    raise zipfile.BadZipFile
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with z.open(info) as src, open(path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    except zipfile.BadZipFile:
        raise ServerError("The download from terraria.org was damaged. Try again.")
