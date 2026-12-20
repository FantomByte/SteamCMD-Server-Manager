"""Holding a server at its build, and going back to the build it had before an update.

Before each update, the build and the manifest of each of its depots are noted in builds/<server>.json, from the file
where SteamCMD keeps what's installed. Going back downloads those exact manifests with SteamCMD's download_depot, copies
them over the server's folder, and writes the old build back into that file so later updates start from the right place.
Steam keeps old manifests, but only gives them to accounts allowed to download the app, which for most dedicated servers
includes anonymous ones."""
import datetime
import json
import os
import re
import shutil

from . import paths, settings, steamcmd
from .configs import atomic_write

ROOT = os.path.join(paths.DATA, "builds")
KEEP = 5


class BuildError(Exception):
    pass


# ---- holding ----
def held(server):
    """The build a server is held at, or None."""
    entry = next((e for e in settings.servers() if e.get("id") == server.id), {})
    return entry.get("hold_build")


def hold(server, on):
    entry = next((e for e in settings.servers() if e.get("id") == server.id), None)
    if entry is None:
        raise BuildError("The server isn't in settings.json any more.")
    have = server.installed_build()
    if on:
        entry["hold_build"] = have["build"] if have else "?"
    else:
        entry.pop("hold_build", None)
    settings.put_server(entry)


# ---- what's installed ----
def _record(server):
    try:
        with open(server._steam_record(), encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def depots(server, text=None):
    """{depot: manifest} of what's installed, from SteamCMD's appmanifest file."""
    text = _record(server) if text is None else text
    start, end = _section(text)
    return dict(re.findall(r'"(\d+)"\s*\{[^{}]*?"manifest"\s*"(\d+)"', text[start:end]))


def _section(text, name="InstalledDepots"):
    """(start, end) of the inside of a section of a Valve key-value file, or (0, 0)."""
    m = re.search(rf'"{name}"\s*\{{', text)
    if not m:
        return 0, 0
    depth = 1
    for i in range(m.end(), len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if not depth:
            return m.end(), i
    return 0, 0


def _file(server):
    return os.path.join(ROOT, re.sub(r'[\\/:*?"<>|]', "_", server.id) + ".json")


def history(server):
    """Builds this server had before its updates, newest first: [{build, depots, replaced}]."""
    try:
        with open(_file(server), encoding="utf-8") as f:
            found = json.load(f)
        return found if isinstance(found, list) else []
    except (OSError, ValueError):
        return []


def note(server):
    """Called before an update. Remembers what's installed now."""
    text = _record(server)
    build, found = re.search(r'"buildid"\s*"(\d+)"', text), depots(server, text)
    if not build or not found:
        return
    branch = re.search(r'"BetaKey"\s*"([^"]*)"', text)
    have = {"build": build.group(1), "branch": branch.group(1) if branch else "public"}
    earlier = [h for h in history(server) if h.get("build") != have["build"]]
    entry = {"build": have["build"], "branch": have["branch"], "depots": found,
             "replaced": datetime.datetime.now().isoformat(timespec="minutes")}
    os.makedirs(ROOT, exist_ok=True)
    atomic_write(_file(server), json.dumps([entry] + earlier[:KEEP - 1], indent=2).encode("utf-8"))


def previous(server):
    """The newest build in the history that isn't the one installed now, or None."""
    have = server.installed_build()
    return next((h for h in history(server) if not have or h["build"] != have["build"]), None)


# ---- going back ----
def _download(exe, app, depot, manifest, report):
    """Runs download_depot. Returns the folder SteamCMD put the files in."""
    lines = []

    def watch(line):
        lines.append(line)
        report(line)
    steamcmd.run(exe, ["+login", "anonymous", "+download_depot", str(app), str(depot), str(manifest), "+quit"], watch)
    for line in reversed(lines):
        m = re.search(r'Depot download complete\s*:\s*"([^"]+)"', line)
        if m:
            return m.group(1)
    said = next((line.strip() for line in reversed(lines) if "fail" in line.lower() or "error" in line.lower()), "")
    raise BuildError(f"SteamCMD couldn't download depot {depot} of that build. {said}".strip())


def _rewrite_record(server, old):
    """Writes the old build and manifests into SteamCMD's appmanifest file, keeping a copy of how it was."""
    path = server._steam_record()
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    shutil.copy2(path, path + ".before-rollback")
    text = re.sub(r'("buildid"\s*")\d+(")', lambda m: m.group(1) + old["build"] + m.group(2), text, count=1)
    start, end = _section(text)
    inside = text[start:end]
    for depot, manifest in old["depots"].items():
        inside = re.sub(rf'("{depot}"\s*\{{[^{{}}]*?"manifest"\s*")\d+(")',
                        lambda m: m.group(1) + manifest + m.group(2), inside, count=1)
    text = text[:start] + inside + text[end:]
    atomic_write(path, text.encode("utf-8"))


def roll_back(server, old, report):
    """Puts the files of an earlier build in place. Call while the server is stopped; holds it at that build after."""
    if server.process():
        raise BuildError("Stop the server first.")
    exe = steamcmd.find()
    if not os.path.isfile(exe):
        raise BuildError("SteamCMD isn't installed. Install it on the SteamCMD page.")
    app = server.d["steam_app_id"]
    folders = []
    for depot, manifest in old["depots"].items():
        report(f"Downloading depot {depot}, manifest {manifest}…")
        folders.append(_download(exe, app, depot, manifest, report))
    report("Copying the files into the server's folder…")
    for folder in folders:
        shutil.copytree(folder, server.dir, dirs_exist_ok=True)
    _rewrite_record(server, old)
    for folder in folders:
        shutil.rmtree(folder, ignore_errors=True)
    hold(server, True)
    report(f"Back on build {old['build']}. It's held there, so it isn't updated until you let it.")
