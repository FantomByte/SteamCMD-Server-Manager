"""Updates that aren't installed on the schedule, because someone should choose the moment: Java, which stops every server that
runs on it, and mod loaders, which mods may not be ready for. The background task (status.py) looks twice a day and sends an
alert, once for each new version. The Game updates page shows them too."""
import json
import os

from . import alerts, java, loaders, paths

EVERY = 12 * 60 * 60  # seconds between looks
RETRY = 60 * 60
TOLD = os.path.join(paths.DATA, "update-news.json")  # {what: the version an alert was sent for}


def find(servers):
    """([(key, version, text)], whether everything could be checked)."""
    out, sure, seen = [], True, {}
    for j in java.installed():
        try:
            new = java.latest(j.major, j.kind)
        except Exception:
            sure = False
            continue
        if new.version > j.version:
            out.append((f"java:{os.path.normcase(j.folder)}", new.label,
                        f"Java {j.major} has an update: {new.label}, and this PC has {java.label(j.version)}. Install it under "
                        "Settings, Java. Servers that run on it are stopped for that, then started again."))
    for s in servers:
        try:
            have = loaders.installed(s) if s.d.get("engine") == "minecraft" else None
            if not have:
                continue
            key = have["loader"], have["minecraft"]
            if key not in seen:
                seen[key] = loaders.builds(*key)
            new = next((v for v in seen[key] if loaders.numbers(v) > loaders.numbers(have["version"])), None)
        except Exception:
            sure = False
            continue
        if new:
            name = loaders.NAMES[have["loader"]]
            out.append((f"loader:{s.id}", new, f"{s.name}: {name} {new} is out, and it has {have['version']}. Install it on the "
                        f"server's {name} tab."))
    return out, sure


def _told():
    try:
        with open(TOLD, encoding="utf-8") as f:
            found = json.load(f)
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def look(servers, send=alerts.send):
    """Sends one alert with what's new since the last one. Returns whether everything could be checked."""
    found, sure = find(servers)
    told = _told()
    new = [(key, version, text) for key, version, text in found if told.get(key) != version]
    if new and send("news", "Updates to install yourself" if len(new) > 1 else "An update to install yourself",
                    "\n".join(text for _, _, text in new)):
        told = {**told, **{key: version for key, version, _ in new}}
        try:
            with open(TOLD, "w", encoding="utf-8") as f:
                json.dump(told, f)
        except OSError:
            pass
    return sure
