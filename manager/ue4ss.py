"""Installs and updates UE4SS, the mod loader for Unreal Engine games, in servers whose definition has a "ue4ss" part.

Everything that was there is copied to the server's backups first. Your own mods, which ones are on, and your settings
are carried over. Old custom signatures aren't, because they're what stops UE4SS after a game update."""
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import urllib.error
import zipfile

from . import settings, updates
from .configs import atomic_write

NAME, LOADER, OFF = "ue4ss", "dwmapi.dll", "dwmapi.dll.off"
MARK = "server-manager.json"  # which release the app installed
LIMIT, UNPACKED_LIMIT = 100 * 2 ** 20, 500 * 2 ** 20
# Where versions before 4 kept their files: straight next to the game's program.
OLD_FILES = ["UE4SS.dll", "UE4SS-settings.ini", "UE4SS.log", "UE4SS.pdb", "Mods", "UE4SS_Signatures", "VTableLayout.ini",
             "MemberVariableLayout.ini", "VTableLayoutTemplates", "MemberVarLayoutTemplates", "xinput1_3.dll"]


class Ue4ssError(Exception):
    pass


def supported(server):
    return bool(server.d.get("ue4ss"))


def place(server):
    return os.path.join(server.dir, server.d["ue4ss"]["folder"])


def home(server):
    """The folder with UE4SS's own files and mods, or None if it isn't installed."""
    return next((p for p in (os.path.join(place(server), NAME), place(server))
                 if os.path.isfile(os.path.join(p, "UE4SS.dll"))), None)


def state(server):
    """The version is only certain if the app installed it. "about" is what its log says, "problem" why it last failed."""
    at = home(server)
    out = {"installed": bool(at), "on": os.path.isfile(os.path.join(place(server), LOADER)), "version": None, "about": "",
           "problem": ""}
    if at:
        try:
            with open(os.path.join(at, MARK), encoding="utf-8") as f:
                mark = json.load(f)
            if mark["dll"] == _hash(os.path.join(at, "UE4SS.dll")):
                out["version"] = mark["version"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        try:
            with open(os.path.join(at, "UE4SS.log"), encoding="utf-8", errors="replace") as f:
                log = f.read(5 * 2 ** 20)
            m = re.search(r"UE4SS - (v[\d.]+).*?SHA #(\w+)", log)
            out["about"] = f"{m.group(1)} ({m.group(2)})" if m else ""
            m = re.search(r"Fatal Error: (.*(?:\n(?!\[).+)*)", log)
            out["problem"] = " ".join(m.group(1).split()) if m else ""
        except OSError:
            pass
    return out


def _hash(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def latest(server):
    spec = server.d["ue4ss"]
    try:
        with updates._open(f"https://api.github.com/repos/{spec['repo']}/releases/latest") as r:
            data = json.loads(r.read(2 ** 21))
    except urllib.error.HTTPError as e:
        raise Ue4ssError(f"GitHub couldn't answer right now (error {e.code}). Try again later.")
    except (OSError, ValueError) as e:
        raise Ue4ssError(f"Couldn't reach GitHub: {getattr(e, 'reason', e)}")
    asset = next((a for a in data.get("assets", []) if re.fullmatch(spec["asset"], a.get("name") or "")), {})
    digest = re.fullmatch(r"sha256:([0-9a-f]{64})", asset.get("digest") or "")
    url = asset.get("browser_download_url") or ""
    if not digest or not url.startswith(f"https://github.com/{spec['repo']}/releases/download/"):
        raise Ue4ssError("The latest UE4SS release has no download this app can check.")
    return updates.Release(data["tag_name"], data.get("body") or "", url, digest.group(1), asset.get("size") or 0)


def _download(release, report):
    report(f"Downloading UE4SS {release.version}…")
    try:
        with updates._open(release.url) as r:
            data = r.read(LIMIT + 1)
    except OSError as e:
        raise Ue4ssError(f"The download didn't finish: {getattr(e, 'reason', None) or e}")
    if hashlib.sha256(data).hexdigest() != release.sha256:
        raise Ue4ssError("The download doesn't match the release, so it wasn't used. Try again later.")
    return data


def _unpack(data, folder):
    """Into an empty folder. Only accepts the loader and the ue4ss folder."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            files = [i for i in z.infolist() if not i.is_dir()]
            names = [i.filename.replace("\\", "/") for i in files]
            if not {LOADER, f"{NAME}/UE4SS.dll"} <= set(names) or sum(i.file_size for i in files) > UNPACKED_LIMIT:
                raise Ue4ssError("The UE4SS release is laid out in a way this app doesn't know, so it wasn't installed.")
            for info, name in zip(files, names):
                path = os.path.normpath(os.path.join(folder, *name.split("/")))
                if not path.startswith(os.path.normpath(folder) + os.sep) or ":" in name:
                    raise Ue4ssError("The UE4SS release has unsafe file names, so it wasn't installed.")
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with z.open(info) as src, open(path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    except zipfile.BadZipFile:
        raise Ue4ssError("The UE4SS download was damaged. Try again.")


def _read(path):
    try:
        with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
            return f.read()
    except OSError:
        return ""


def merge_mods(new, old):
    """The new mods.txt, with each mod on or off as before and your own ones added. Keybinds has to stay last."""
    line = re.compile(r"(?m)^([ \t]*)([^;:\r\n]+?)([ \t]*:[ \t]*)([01])")
    before = {m.group(2).lower(): (m.group(2), m.group(4)) for m in line.finditer(old)}
    text = line.sub(lambda m: m.group(1) + m.group(2) + m.group(3) + before.get(m.group(2).lower(), (0, m.group(4)))[1], new)
    have = {m.group(2).lower() for m in line.finditer(new)}
    extra = "".join(f"{name} : {on}\r\n" for key, (name, on) in before.items() if key not in have)
    last = re.search(r"(?m)^[ \t]*(?:;[^\r\n]*[Kk]eybind[^\r\n]*\r?\n\s*)?Keybinds[ \t]*:", text)
    at = last.start() if last else len(text)
    if extra and at and text[at - 1] != "\n":
        extra = "\r\n" + extra
    return text[:at] + extra + text[at:]


def merge_json(new, old):
    """The same for mods.json, a list of {"mod_name", "mod_enabled"}. The file is left as it came if it's anything else."""
    try:
        fresh, before = json.loads(new), json.loads(old)
        was = {m["mod_name"].lower(): m for m in before}
        for m in fresh:
            m["mod_enabled"] = was.pop(m["mod_name"].lower(), m)["mod_enabled"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return new
    last = [m for m in fresh if m["mod_name"] == "Keybinds"]
    return json.dumps([m for m in fresh if m not in last] + list(was.values()) + last, indent=4)


def program_mods(server):
    """Mods with a DLL of their own. Those are made for one version of UE4SS."""
    mods = os.path.join(home(server) or "", "Mods")
    if not os.path.isdir(mods):
        return []
    return sorted(n for n in os.listdir(mods) if os.path.isfile(os.path.join(mods, n, "dlls", "main.dll")))


def set_values(text, values):
    """Changes settings that are in the file. values: {key: text}."""
    for key, value in values.items():
        text = re.sub(rf"(?mi)^([ \t]*{re.escape(key)}[ \t]*=)[^\r\n]*", lambda m: f"{m.group(1)} {value}", text)
    return text


def _values(text):
    return {m.group(1): m.group(2).strip() for m in re.finditer(r"(?m)^[ \t]*(\w+)[ \t]*=([^\r\n]*)", text)}


def _carry_over(old, new, spec, same_layout):
    """Takes the person's mods and settings along into the freshly unpacked folder."""
    path = os.path.join(new, "UE4SS-settings.ini")
    text = _read(path)
    if text:
        # Settings from before version 4 can hold what made it fail, so those start afresh.
        kept = _values(_read(os.path.join(old, "UE4SS-settings.ini"))) if old and same_layout else spec.get("settings", {})
        atomic_write(path, set_values(text, kept).encode("utf-8"))
    mods, target = os.path.join(old or "", "Mods"), os.path.join(new, "Mods")
    if not old or not os.path.isdir(mods):
        return
    os.makedirs(target, exist_ok=True)
    ours = {n.lower() for n in os.listdir(target)}
    for name in os.listdir(mods):
        source, to = os.path.join(mods, name), os.path.join(target, name)
        if name.lower() not in ours:
            (shutil.copytree if os.path.isdir(source) else shutil.copy2)(source, to)
        elif name.lower() == "shared":  # libraries that mods add to
            for root, _, files in os.walk(source):
                for f in files:
                    copy = os.path.join(to, os.path.relpath(os.path.join(root, f), source))
                    if not os.path.exists(copy):
                        os.makedirs(os.path.dirname(copy), exist_ok=True)
                        shutil.copy2(os.path.join(root, f), copy)
    for name, merge in (("mods.txt", merge_mods), ("mods.json", merge_json)):
        was, now = _read(os.path.join(mods, name)), _read(os.path.join(target, name))
        if was and now:
            atomic_write(os.path.join(target, name), merge(now, was).encode("utf-8"))


def _delete(path):
    shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)


def install(server, release, report):
    """Installs or updates UE4SS. The server has to be stopped. Returns the backup's folder, or None."""
    if server.process():
        raise Ue4ssError("Stop the server before changing UE4SS.")
    base, old = place(server), home(server)
    if not os.path.isdir(base):
        raise Ue4ssError(f"There's no folder {base}. Install the server first.")
    data, off = _download(release, report), old and not state(server)["on"]
    same_layout = bool(old) and old != base
    fresh = os.path.join(base, NAME + ".new")
    if os.path.isdir(fresh):
        shutil.rmtree(fresh)  # left by an attempt that was cut off
    try:
        report("Unpacking…")
        _unpack(data, fresh)
        inside = os.path.join(fresh, NAME)
        _carry_over(old, inside, server.d["ue4ss"], same_layout)
        mark = {"version": release.version, "dll": _hash(os.path.join(inside, "UE4SS.dll"))}
        atomic_write(os.path.join(inside, MARK), json.dumps(mark).encode())
        present = [n for n in [NAME, LOADER, OFF, *(OLD_FILES if old == base else [])] if os.path.exists(os.path.join(base, n))]
        backup = None
        if present:
            report("Backing up the current UE4SS and mods…")
            backup = os.path.join(server.backups, f"{datetime.datetime.now():%Y-%m-%d_%H-%M-%S-%f}_ue4ss")
            os.makedirs(backup)
            for n in present:
                source = os.path.join(base, n)
                (shutil.copytree if os.path.isdir(source) else shutil.copy2)(source, os.path.join(backup, n))
        report("Putting the new version in place…")
        try:
            for n in present:
                _delete(os.path.join(base, n))
            os.replace(inside, os.path.join(base, NAME))
            os.replace(os.path.join(fresh, LOADER), os.path.join(base, OFF if off else LOADER))
        except OSError as e:
            for n in {NAME, LOADER, OFF, *present}:
                if os.path.exists(os.path.join(base, n)):
                    _delete(os.path.join(base, n))
            for n in present:
                source = os.path.join(backup, n)
                (shutil.copytree if os.path.isdir(source) else shutil.copy2)(source, os.path.join(base, n))
            raise Ue4ssError(f"UE4SS couldn't be replaced, so the previous one was put back: {e.strerror or e}")
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
    report(f"UE4SS {release.version} is installed." + (" It's still turned off." if off else ""))
    return backup


def turn(server, on):
    """Without its loader, UE4SS and its mods don't start. Everything else stays."""
    if server.process():
        raise Ue4ssError("Stop the server before changing UE4SS.")
    here, there = (os.path.join(place(server), n) for n in ((OFF, LOADER) if on else (LOADER, OFF)))
    if os.path.isfile(here):
        os.replace(here, there)


# ---- along with the game ----
def automatic(server):
    return server.id in (settings.get("ue4ss_auto") or [])


def set_automatic(server, on):
    chosen = [i for i in settings.get("ue4ss_auto") or [] if i != server.id]
    settings.put("ue4ss_auto", chosen + ([server.id] if on else []))


def due(server):
    """The release to install, if this server's UE4SS should be kept up to date and isn't."""
    if not supported(server) or not automatic(server) or not home(server):
        return None
    release = latest(server)
    return release if state(server)["version"] != release.version else None
