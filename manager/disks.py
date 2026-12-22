"""Free space on the drives that servers and backups are on, and the alert when one is getting full. The background task
(see status.py) looks every few minutes, so this works while the app is closed."""
import json
import os
import shutil

from . import alerts, backups, paths

EVERY = 5 * 60  # seconds between looks
SAID = os.path.join(paths.DATA, "low-disks.json")  # the drives already warned about, so a restart doesn't say it again
GB = 2 ** 30


def drives(servers, network=True):
    """{drive: what's on it} for the servers, their worlds, the backups and the app's own files."""
    places = [(s.dir, s.name) for s in servers]
    for s in servers:
        try:
            places += [(p, s.name) for p in backups.folders(s)]
        except Exception:
            pass  # settings that can't be read right now; the server's own folder still counts
    places.append((backups.root(), "backups"))
    if backups.plan()["copy_to"]:
        places.append((backups.plan()["copy_to"], "copies of backups"))
    places.append((paths.DATA, "this app's files"))
    found = {}
    for place, what in places:
        drive = os.path.splitdrive(os.path.abspath(place))[0]
        if not drive or drive.startswith("\\\\") and not network:
            continue
        on_it = found.setdefault(drive if drive.startswith("\\\\") else drive.upper(), [])
        if what not in on_it:
            on_it.append(what)
    return found


def free(drive):
    """Bytes free, or None if the drive can't be reached."""
    try:
        return shutil.disk_usage(drive + "\\").free
    except OSError:
        return None


def gb(size):
    return f"{size / GB:.1f} GB" if size < 100 * GB else f"{size / GB:.0f} GB"


def _said():
    try:
        with open(SAID, encoding="utf-8") as f:
            found = json.load(f)
        return set(found) if isinstance(found, list) else set()
    except (OSError, ValueError):
        return set()


def remember(said):
    try:
        with open(SAID, "w", encoding="utf-8") as f:
            json.dump(sorted(said), f)
    except OSError:
        pass


def low(servers, space=free):
    """[(drive, bytes free)] of this PC's drives that are below the limit. Shown in the window, with or without alerts."""
    limit = alerts.plan()["disk_gb"] * GB
    found = [(d, space(d)) for d in sorted(drives(servers, network=False))]
    return [(d, left) for d, left in found if left is not None and left < limit]


def look(servers, send=alerts.send, space=free):
    """Sends an alert for each drive that has fallen below the limit: once, until it has room again."""
    limit = alerts.plan()["disk_gb"] * GB
    said = before = _said()
    for drive, what in drives(servers).items():
        left = space(drive)
        if left is None:
            continue
        if left >= limit * 1.1:  # a little over, so hovering around the limit doesn't keep sending
            said = said - {drive}
        elif left < limit and drive not in said:
            names = ", ".join(what[:6]) + (f" and {len(what) - 6} more" if len(what) > 6 else "")
            if send("disk", f"{drive} is getting full", f"{drive} has {gb(left)} free. Backups, updates and saving worlds fail "
                    f"when it's full. On it: {names}."):
                said = said | {drive}  # one that didn't arrive is tried again
    if said != before:
        remember(said)
