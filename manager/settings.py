"""What's particular to this PC: where SteamCMD is, and which servers the app manages. Kept in settings.json."""
import json
import os

from . import paths
from .configs import atomic_write

PATH = os.path.join(paths.DATA, "settings.json")


class SettingsError(Exception):
    pass


def load():
    try:
        with open(PATH, encoding="utf-8-sig") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError:
        raise SettingsError("settings.json can't be read, because it isn't valid JSON. Fix or delete it first.")
    return data if isinstance(data, dict) else {}


def get(key):
    """One value, or None. For places where a broken file shouldn't stop anything."""
    try:
        return load().get(key)
    except (OSError, SettingsError):
        return None


def put(key, value):
    data = load()
    data[key] = value
    atomic_write(PATH, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def servers():
    found = load().get("servers")
    return [e for e in found if isinstance(e, dict)] if isinstance(found, list) else []


def new_id(game_id):
    """The game's id, with a number if there's already a server for it."""
    used, n = {e.get("id") for e in servers()}, 2
    if game_id not in used:
        return game_id
    while f"{game_id}_{n}" in used:
        n += 1
    return f"{game_id}_{n}"


def put_server(entry):
    """Adds a server, or replaces the one with the same id."""
    found = servers()
    for i, e in enumerate(found):
        if e.get("id") == entry["id"]:
            found[i] = entry
            break
    else:
        found.append(entry)
    put("servers", found)


def remove_server(server_id):
    """Also forgets what the app should do with it by itself, because another server may get the same id."""
    data = load()
    if isinstance(data.get("care"), dict):
        (data["care"].get("servers") or {}).pop(server_id, None)
    if isinstance(data.get("history"), dict) and data["history"].get("players"):
        data["history"]["players"] = [i for i in data["history"]["players"] if i != server_id]
    for key in ("world_names", "skipped_updates"):
        if isinstance(data.get(key), dict):
            data[key].pop(server_id, None)
    data["servers"] = [e for e in servers() if e.get("id") != server_id]
    atomic_write(PATH, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
