"""Servers for games the app has no definition for. Steam says what they're called and which program starts them."""
import glob
import os
import re
import struct

from . import steamcmd

SHARED = {"228980"}  # Steamworks Common Redistributables, which comes along with most servers
NOT_SERVERS = re.compile(r"crash|redist|prereq|setup|install|unins|steamcmd|steamerrorreporter|dotnet|createdump|easyanticheat|"
                         r"battleye|beservice|updater?\b|7z", re.I)


class OtherError(Exception):
    pass


def lookup(exe, app):
    """What Steam says about an app: {"app_id", "name", "size_gb", "program", "arguments", "branches", "art", "icon"}."""
    tree = steamcmd.app_info(exe, [app]).get(int(app))
    common = (tree or {}).get("common")
    if not common:
        raise OtherError(f"Steam has no app {app}, or doesn't show it to everyone. Check the App ID, for example on steamdb.info.")
    depots = tree.get("depots") if isinstance(tree.get("depots"), dict) else {}
    size, windows = 0, False
    for key, d in depots.items():
        if key.isdigit() and isinstance(d, dict):
            system = (d.get("config") or {}).get("oslist") if isinstance(d.get("config"), dict) else ""
            if not system or "windows" in system:
                public = (d.get("manifests") or {}).get("public") or {}
                size += int(public.get("size") or 0) if isinstance(public, dict) else 0
                windows = windows or bool(public) and not d.get("depotfromapp")
    if not windows:
        raise OtherError(f"{common.get('name', app)} has no files for Windows that Steam gives to everyone.")
    launch = (tree.get("config") or {}).get("launch") or {}
    starts = [x for x in launch.values() if isinstance(x, dict) and "windows" in
              ((x.get("config") or {}).get("oslist") or "windows") and (x.get("executable") or "").lower().endswith(".exe")]
    first = starts[0] if starts else {}
    branches = [[k, "Stable" if k == "public" else k] for k, b in (depots.get("branches") or {}).items()
                if isinstance(b, dict) and not b.get("pwdrequired")]
    branches.sort(key=lambda b: b[0] != "public")
    return {"app_id": int(app), "name": common.get("name") or f"Steam app {app}", "size_gb": max(1, round(size / 2 ** 30)),
            "program": os.path.normpath(first["executable"]) if first else "",
            "arguments": (first.get("arguments") or "").strip(), "branches": branches[:40],
            "type": (common.get("type") or "").lower(), "art": int(common.get("parent") or app), "icon": common.get("icon") or ""}


def apps_in(folder):
    """The App IDs that SteamCMD or Steam installed into a folder."""
    places = [os.path.join(folder, "steamapps")]
    common = os.path.dirname(folder)
    if os.path.basename(common).lower() == "common":
        places.append(os.path.dirname(common))
    found = []
    for place in places:
        for path in glob.glob(os.path.join(glob.escape(place), "appmanifest_*.acf")):
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    target = re.search(r'"installdir"\s+"([^"]*)"', f.read())
            except OSError:
                continue
            app = re.sub(r"\D", "", os.path.basename(path))
            if app not in SHARED and (place == places[0] or target and target.group(1).lower() == os.path.basename(folder).lower()):
                found.append(int(app))
    return found


def programs(folder, hint=""):
    """Programs in the folder that could be the server, the likeliest first, relative to the folder."""
    found = []
    for root, dirs, files in os.walk(folder):
        depth = len(os.path.relpath(root, folder).split(os.sep)) if root != folder else 0
        dirs[:] = [d for d in dirs if d.lower() not in ("steamapps", "_commonredist", "redist", "engine")
                   or d.lower() == "engine" and depth == 0] if depth < 5 else []
        for name in files:
            if name.lower().endswith(".exe") and not NOT_SERVERS.search(name):
                found.append(os.path.relpath(os.path.join(root, name), folder))
    hint = os.path.normcase(hint)

    def score(path):
        name = os.path.basename(path).lower()
        # Unreal games have a small program in front that only starts the real one, which is the one to watch.
        return ("-shipping" not in name, "-cmd" not in name, os.path.normcase(path) != hint, "server" not in name,
                path.count(os.sep), name)
    return sorted(found, key=score)


def is_console(path):
    """Whether a program runs in a console window, and so can be closed with Ctrl+C."""
    try:
        with open(path, "rb") as f:
            start = f.read(4096)
        at = struct.unpack_from("<I", start, 60)[0]
        return start[at:at + 4] == b"PE\0\0" and struct.unpack_from("<H", start, at + 92)[0] == 3
    except (OSError, struct.error):
        return False


def missing_dotnet(path):
    """What to tell someone whose PC lacks the .NET that a program needs, or "". Without it, its window just closes again."""
    try:
        with open(path, "rb") as f:
            m = re.search(rb'"name":\s*"Microsoft\.NETCore\.App",\s*"version":\s*"(\d+)\.(\d+)', f.read())
    except OSError:
        return ""
    if not m:
        return ""  # it brings its own, or isn't a .NET program
    need = int(m.group(1))
    home = os.environ.get("DOTNET_ROOT") or os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "dotnet")
    have = {int(re.match(r"\d+", os.path.basename(p)).group()) for p in
            glob.glob(os.path.join(glob.escape(home), "shared", "Microsoft.NETCore.App", "[0-9]*"))}
    newer = os.environ.get("DOTNET_ROLL_FORWARD", "").lower() in ("major", "latestmajor")
    if need in have or newer and any(h > need for h in have):
        return ""
    return (f"{os.path.splitext(os.path.basename(path))[0]} needs the .NET {need} Runtime (x64), which isn't on this PC. Another "
            f"version won't do. Get it from https://dotnet.microsoft.com/download/dotnet/{need}.0 and try again.")


def definition(custom):
    """The same kind of definition the app's own games have, made from what's in settings.json."""
    app, name, log = int(custom["app_id"]), custom["name"], custom.get("log")
    d = {"id": f"steam_{app}", "name": name, "custom": custom, "steam_app_id": app, "size_gb": custom.get("size_gb") or 1,
         "executable": custom.get("program") or "", "command_line": custom.get("arguments") or "",
         "stop_method": custom.get("stop_method") or "ctrl_c", "stop_timeout": 90, "edit_script": "{$start_script}",
         "branches": custom.get("branches") or [["public", "Stable"]],
         "service": {"name": re.sub(r"[\\/]", "-", name), "description": name},
         "brand": {"app": custom.get("art") or app, "icon": custom.get("icon") or "",
                   "icon_app": app}}
    if log:
        d["log"] = {"path": log, "important": "(?i)warning|error|exception"}
    return d
