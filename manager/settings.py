"""What's particular to this PC: where SteamCMD is, and which servers the app manages. Kept in settings.json."""
import json
import os

from .configs import atomic_write

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(BASE, "settings.json")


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
    put("servers", [e for e in servers() if e.get("id") != server_id])
