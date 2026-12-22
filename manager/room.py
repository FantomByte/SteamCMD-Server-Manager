"""Whether a backup fits, looked at before it's made. One that would fill the drive isn't made, and one that leaves less than
the limit on the Alerts page is made with a warning. Both send the alert about full drives."""
import collections
import datetime
import os
import shutil
import zipfile

from . import alerts, backups

GB = 2 ** 30
FLOOR = GB // 2  # what always has to stay free: a full drive can cost a world that's being saved
Room = collections.namedtuple("Room", "drive need free after full low")


class NoRoom(backups.BackupError):
    told = False  # whether the alert about the drive went out


def size(n):
    return f"{n / GB:.1f} GB" if n >= GB / 10 else f"{max(1, n // 2 ** 20)} MB"


def free_at(folder):
    """Bytes free where a folder is or will be, or None if that can't be reached."""
    folder = os.path.abspath(folder)
    while not os.path.isdir(folder):
        if os.path.dirname(folder) == folder:
            return None
        folder = os.path.dirname(folder)
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return None


def drive_of(folder):
    drive = os.path.splitdrive(os.path.abspath(folder))[0]
    return drive if drive.startswith("\\\\") else drive.upper()


def is_full(error):
    return isinstance(error, OSError) and (error.errno == 28 or getattr(error, "winerror", None) in (39, 112))


def measure(server):
    """(bytes in the world folders, bytes in the largest file)"""
    total = largest = 0
    for top in backups.folders(server):
        for folder, _, files in os.walk(top):
            for name in files:
                if name not in server.d.get("backup_skip", []):
                    try:
                        n = os.path.getsize(os.path.join(folder, name))
                    except OSError:
                        continue
                    total, largest = total + n, max(largest, n)
    return total, largest


def expected(total, found):
    """How big the next backup gets, going by how well the newest one was compressed, with some to spare."""
    try:
        with zipfile.ZipFile(found[0]["path"]) as z:
            whole = sum(i.file_size for i in z.infolist())
        return min(total, int(total * found[0]["size"] / max(1, whole) * 1.15))
    except (IndexError, OSError, zipfile.BadZipFile):
        return total


def _freed(found, need):
    """Bytes of old backups that are deleted once this one is there."""
    new = {"path": None, "made": datetime.datetime.now(), "size": need}
    keep = backups.worth_keeping([new, *found], backups.plan())
    return sum(b["size"] for b in found if b["path"] not in keep)


def look(server):
    """A Room for each drive the server's next backup goes to. The backup folder's comes first."""
    found = backups.backups(server)
    total, largest = measure(server)
    need, limit = expected(total, found), alerts.plan()["disk_gb"] * GB
    places = {}
    main, copy_to = backups.root(), backups.plan()["copy_to"]
    places[drive_of(main)] = [main, need, need + largest, _freed(found, need)]  # each file is copied before it's packed
    if copy_to:
        freed = _freed(backups.listing(backups.folder_of(server, copy_to)), need)
        at = places.setdefault(drive_of(copy_to), [copy_to, 0, 0, 0])
        at[1], at[2], at[3] = at[1] + need, max(at[2], at[1] + need), at[3] + freed
    out = []
    for drive, (place, lasting, peak, freed) in places.items():
        free = free_at(place)
        if free is None:
            continue  # trying says what's wrong
        after = free - lasting + freed
        # A drive that was low already, and hardly changes, has its own alert.
        low = after < limit and (free >= limit or lasting > free * 0.02)
        out.append(Room(drive, lasting, free, after, free - peak < FLOOR, low))
    return out


def full_text(r):
    return (f"There isn't enough room on {r.drive} for the backup. It needs about {size(r.need)}, and {size(r.free)} is free. "
            "Make room, keep fewer backups, or choose another backup folder on the Backups and restarts page.")


def low_text(r):
    return f"After this backup, {r.drive} has about {size(max(0, r.after))} free. It needs about {size(r.need)}."


def tell(key, title, text):
    """Sends the alert once, until there's room again. Returns whether it went out."""
    from . import disks
    if key in disks._said() or not alerts.send("disk", title, text):
        return False
    disks.remember(disks._said() | {key})
    return True


def refuse(server, drive, text):
    e = NoRoom(text)
    e.told = tell(f"backup {drive}", f"{drive} is too full for a backup", f"{server.name}: {text}")
    return e


def before(server, report):
    """Called before each backup. Raises NoRoom if the backup folder's drive would be full."""
    from . import disks
    main = drive_of(backups.root())
    for r in look(server):
        if r.full and r.drive == main:
            raise refuse(server, r.drive, full_text(r))
        if r.low:
            report(low_text(r))
            tell(r.drive, f"{r.drive} is getting full", f"{server.name}: {low_text(r)}")
        said = disks._said()
        if not r.full and f"backup {r.drive}" in said:
            disks.remember(said - {f"backup {r.drive}"})


def check_copy(server, folder, bytes_):
    """Raises NoRoom if a finished backup doesn't fit in the folder for second copies."""
    free = free_at(folder)
    if free is not None and free - bytes_ < FLOOR:
        drive = drive_of(folder)
        raise refuse(server, drive, f"There isn't enough room on {drive}. It needs {size(bytes_)}, and {size(free)} is free.")
