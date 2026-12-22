"""Backups of servers' worlds: before updates, at scheduled restarts, every few hours, or by hand. Each backup is a zip in
the backup folder, in a folder of its own for each server. That's world-backups next to the server list unless another
folder is chosen. Each backup can be copied to another folder too, such as another drive or a network share.

Where a game keeps its worlds comes from its definition's "saves". Someone can choose other folders for a server, which
is kept in its entry in settings.json as "backup_folders"."""
import datetime
import json
import os
import re
import shutil
import time
import zipfile

from . import cancel, paths, settings

ROOT = os.path.join(paths.DATA, "world-backups")
DEFAULT = {"keep": 10, "daily": 7, "weekly": 4, "every_hours": 0, "copy_to": "", "folder": ""}
MANIFEST = "backup.json"
SAVE_WAIT = 5  # seconds for a server to write its world after being asked to save
PIECE = 2 ** 20  # bytes copied at a time, between looks whether it was cancelled


class BackupError(Exception):
    pass


def plan():
    saved = settings.get("world_backups")
    return {**DEFAULT, **(saved if isinstance(saved, dict) else {})}


def root():
    """The backup folder: the one chosen, or world-backups next to the server list."""
    return plan()["folder"] or ROOT


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _within(path, folder):
    path, folder = (os.path.normcase(os.path.abspath(p)) for p in (path, folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def save_plan(new):
    if new["copy_to"] and not os.path.isdir(new["copy_to"]):
        raise BackupError(f"The folder {new['copy_to']} isn't there. Choose a folder that exists, or leave it empty.")
    folder = (new.get("folder") or "").strip()
    if folder:
        if not os.path.isabs(folder):
            raise BackupError("Choose the backup folder with its full path, such as D:\\Backups.")
        if _same(folder, ROOT):
            folder = ""  # the usual place
        elif not os.path.isdir(folder):
            raise BackupError(f"The folder {folder} isn't there. Choose a folder that exists, or leave it empty for the "
                              "usual place.")
    if folder and new["copy_to"] and (_within(folder, new["copy_to"]) or _within(new["copy_to"], folder)):
        raise BackupError("The backup folder and the folder backups are copied to have to be apart.")
    whole = {**plan(), **new, "folder": folder}
    settings.put("world_backups", {**whole, "keep": max(1, int(whole["keep"])), "daily": max(0, int(whole["daily"])),
                                   "weekly": max(0, int(whole["weekly"]))})


# ---- moving them ----
def _server_folders(top):
    try:
        return sorted(n for n in os.listdir(top) if os.path.isdir(os.path.join(top, n)))
    except OSError:
        return []


def waiting(top):
    """[(server folder, [backup paths])] for the backups in a backup folder."""
    out = []
    for name in _server_folders(top):
        found = [b["path"] for b in listing(os.path.join(top, name))]
        if found:
            out.append((name, found))
    return out


def size_of(top):
    """(how many backups, how many bytes) there are in a backup folder."""
    count = size = 0
    for _, paths_ in waiting(top):
        for p in paths_:
            count += 1
            try:
                size += os.path.getsize(p)
            except OSError:
                pass
    return count, size


def move_all(old, new, report=lambda _: None):
    """Moves every backup from one backup folder to another, each server's into its own folder there. A file is only
    removed from the old place once its copy is complete. Returns the number moved. Raises BackupError, after moving all
    it could, if some couldn't be moved: they're still in the old place."""
    if _same(old, new):
        return 0
    if _within(new, old) or _within(old, new):
        raise BackupError("The new backup folder can't be inside the old one, or the other way round.")
    todo = waiting(old)
    total, moved, failed = sum(len(p) for _, p in todo), 0, []
    for name, found in todo:
        target = os.path.join(new, name)
        for source in found:
            to = os.path.join(target, os.path.basename(source))
            try:
                os.makedirs(target, exist_ok=True)
                if os.path.exists(to):
                    if os.path.getsize(to) != os.path.getsize(source):
                        raise OSError(f"a different {os.path.basename(to)} is already in {target}")
                else:
                    try:
                        os.replace(source, to)  # instant on the same drive
                    except OSError:
                        part = to + ".moving"
                        shutil.copy2(source, part)
                        os.replace(part, to)
                if os.path.exists(source):
                    os.remove(source)
                moved += 1
                report(f"Moved {moved} of {total}: {name}\\{os.path.basename(source)}")
            except OSError as e:
                if os.path.exists(to + ".moving"):
                    os.remove(to + ".moving")
                failed.append(f"{name}\\{os.path.basename(source)}: {getattr(e, 'strerror', None) or e}")
        try:
            os.rmdir(os.path.join(old, name))  # only if nothing else is in it
        except OSError:
            pass
    if failed:
        raise BackupError(f"{len(failed)} of {total} backups couldn't be moved, so they're still in {old}: "
                          + "; ".join(failed[:5]))
    return moved


# ---- which folders ----
def usual_folders(server):
    """The folders the game's definition says hold its worlds, filled in for this server."""
    found = []
    for spec in server.d.get("saves", []):
        value = server._setting(spec["setting"]) if spec.get("setting") else None
        if isinstance(value, str) and value.strip():
            value = os.path.expandvars(value.strip().strip('"'))
            if spec.get("parent"):
                value = os.path.dirname(value)
            if spec.get("inside"):
                value = os.path.join(value, spec["inside"])
        else:
            value = os.path.expandvars(spec["path"])
        if value:
            place = os.path.normpath(os.path.join(server.dir, value))
            found += [place] + [place + end for end in spec.get("beside", []) if os.path.isdir(place + end)]
    return list(dict.fromkeys(found))


def folders(server):
    """What's backed up: the folders chosen for this server, or else the game's usual ones."""
    chosen = server.d.get("backup_folders")
    if isinstance(chosen, list) and chosen:
        return [os.path.normpath(os.path.join(server.dir, os.path.expandvars(p))) for p in chosen]
    return usual_folders(server)


def missing(server):
    """Why this server can't be backed up yet, or ""."""
    where = folders(server)
    if not where:
        return "The app doesn't know where this game keeps its worlds. Choose the folder on the Backups tab."
    gone = [p for p in where if not os.path.isdir(p)]
    if gone:
        return (f"The save folder {gone[0]} isn't there. If the server hasn't run yet, start it once. Otherwise choose the "
                "right folder on the Backups tab.")
    return ""


# ---- making them ----
def folder_of(server, top=None):
    return os.path.join(top or root(), re.sub(r'[\\/:*?"<>|]', "_", server.id))


def ask_to_save(server):
    """Best effort for a running server, so its files on disk are recent. Returns whether it was asked."""
    asked = False
    if server.player_api:
        asked = server.player_api.save_world()
    elif server.telnet:
        asked = server.telnet.send("saveworld")
    elif server.d.get("save_command"):
        from . import remote
        asked = remote.try_run(server, server.d["save_command"])
    elif server.console:
        from . import services
        p = server.process()
        asked = bool(p) and services.run_typing(p.pid, server.console["save"])
    if asked:
        time.sleep(SAVE_WAIT)
    return asked


def _pour(src, dst):
    while piece := src.read(PIECE):
        cancel.check()
        dst.write(piece)


def _copy(source, to):
    with open(source, "rb") as src, open(to, "wb") as dst:
        _pour(src, dst)
    shutil.copystat(source, to)


def _add(z, full, inside, spare):
    """Puts a whole file in the zip, or raises OSError. It's copied first: a file that can only be read in part, because the
    game has the rest locked, would otherwise leave a cut-off piece in the zip."""
    try:
        with open(full, "rb") as src, open(spare, "wb") as dst:
            _pour(src, dst)
        at = os.stat(full).st_mtime
        os.utime(spare, (at, at))
        about = zipfile.ZipInfo.from_file(spare, inside)
        about.compress_type = z.compression
        with open(spare, "rb") as src, z.open(about, "w") as dst:
            _pour(src, dst)
    finally:
        if os.path.exists(spare):
            os.remove(spare)


def make(server, reason, report=lambda _: None, protect=None):
    """Zips the server's world folders. Returns the zip's path. Files that can't be read, such as ones the game has open
    and locked, are left out and listed in the backup."""
    problem = missing(server)
    if problem:
        raise BackupError(problem)
    from . import room
    room.before(server, report)
    pause = server.d.get("backup_commands") if server.process() else None
    if not pause:
        return _make(server, reason, report, protect)
    from . import remote
    off = remote.try_run(server, pause[0])  # so it doesn't write to the world while that's being copied

    def resume():
        nonlocal off
        was, off = off, False
        if was and not remote.try_run(server, pause[1]) and server.process():
            report(f"Couldn't turn saving on again. Send the server the command {pause[1]}, or restart it.")
    try:
        return _make(server, reason, report, protect, resume)
    finally:
        resume()


def _make(server, reason, report, protect, copied=lambda: None):
    """copied is called once the world has been read, before the backup is checked, which can take a while."""
    from . import room
    cancel.check()
    if server.process() and ask_to_save(server):
        report("Asked the server to save first.")
    where = folders(server)
    now = datetime.datetime.now()
    target = folder_of(server)
    os.makedirs(target, exist_ok=True)
    name = f"{now:%Y-%m-%d %H-%M-%S} {reason}.zip"
    path, tmp = os.path.join(target, name), os.path.join(target, name + ".tmp")
    skipped, count = [], 0
    report(f"Backing up {', '.join(where)}…")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            for n, top in enumerate(where):
                for folder, dirs, files in os.walk(top):
                    dirs.sort()
                    for f in sorted(files):
                        if f in server.d.get("backup_skip", []):
                            continue
                        full = os.path.join(folder, f)
                        inside = f"{n}/" + os.path.relpath(full, top).replace(os.sep, "/")
                        cancel.check()
                        try:
                            _add(z, full, inside, tmp + ".part")
                            count += 1
                        except (OSError, ValueError) as e:
                            if room.is_full(e):
                                raise  # leaving the file out would only hide it
                            skipped.append(full)
            build = server.installed_build() if server.d.get("steam_app_id") else None
            z.writestr(MANIFEST, json.dumps({
                "server": server.id, "name": server.name, "made": now.isoformat(timespec="seconds"), "reason": reason,
                "folders": where, "build": build and build["build"], "files": count, "skipped": skipped}, indent=2))
        if skipped and not count:
            raise BackupError("None of the world's files could be read, probably because the game has them open. Stop the "
                              "server and try again.")
        copied()
        report("Checking the backup…")
        check(tmp)
        os.replace(tmp, path)
    except BaseException as e:
        if os.path.exists(tmp):
            os.remove(tmp)
        if isinstance(e, cancel.Cancelled):
            raise cancel.Cancelled("The backup was cancelled. Nothing of it is left behind, and older backups are kept.")
        if room.is_full(e):
            drive = room.drive_of(target)
            raise room.refuse(server, drive, f"{drive} filled up while the backup was made, so it was thrown away. Make room, or "
                              "choose another backup folder on the Backups and restarts page.")
        raise
    if skipped:
        report(f"{len(skipped)} file(s) couldn't be read, probably because the game had them open: "
               + ", ".join(os.path.basename(p) for p in skipped[:5]))
    report(f"Backed up {count} files to {path}")
    prune(target, protect)
    copy_to = plan()["copy_to"]
    if copy_to:
        try:
            other = folder_of(server, copy_to)
            os.makedirs(other, exist_ok=True)
            room.check_copy(server, other, os.path.getsize(path))
            part = os.path.join(other, name + ".tmp")
            try:
                _copy(path, part)
                check(part)
                os.replace(part, os.path.join(other, name))
            finally:
                if os.path.exists(part):
                    os.remove(part)
            prune(other)
            report(f"Copied it to {other}")
        except (OSError, BackupError) as e:
            problem = BackupError(f"The backup was made, but couldn't be copied to {copy_to}: {e}")
            problem.told = getattr(e, "told", False)
            raise problem
        except cancel.Cancelled:
            raise cancel.Cancelled(f"The backup was made, but copying it to {copy_to} was cancelled.")
    return path


def worth_keeping(found, rules):
    """The paths to keep of a listing: the newest few, the last one of each of the latest days, and of the latest weeks.
    Only days and weeks that have a backup count, so a server that's been off for a while keeps its old ones."""
    keep = {b["path"] for b in found[:rules["keep"]]}
    for count, period in ((rules["daily"], lambda at: at.date()), (rules["weekly"], lambda at: at.isocalendar()[:2])):
        last = {}
        for b in found:  # newest first
            last.setdefault(period(b["made"]), b["path"])
        keep.update(list(last.values())[:count])
    return keep


def prune(folder, protect=None):
    """Deletes what isn't worth keeping, except the one being restored."""
    found = listing(folder)
    keep = worth_keeping(found, plan())
    for old in [b["path"] for b in found if b["path"] not in keep]:
        if protect and os.path.normcase(old) == os.path.normcase(protect):
            continue
        try:
            os.remove(old)
        except OSError:
            pass


# ---- looking at them ----
def listing(folder):
    """Backups in a folder, newest first: [{path, made, reason, size}]."""
    found = []
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    for name in names:
        m = re.match(r"(\d{4}-\d\d-\d\d \d\d-\d\d-\d\d) (.*)\.zip$", name)
        if not m:
            continue
        full = os.path.join(folder, name)
        try:
            size = os.path.getsize(full)
        except OSError:
            continue
        made = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H-%M-%S")
        found.append({"path": full, "made": made, "reason": m.group(2), "size": size})
    return sorted(found, key=lambda b: b["made"], reverse=True)


def backups(server):
    return listing(folder_of(server))


def newest(server):
    found = backups(server)
    return found[0]["made"] if found else None


def unchanged(server, reason):
    """Whether no world file has changed since the newest backup made for this reason. Then another would be the same."""
    found = next((b for b in backups(server) if b["reason"] == reason), None)
    if found is None:
        return False
    try:
        if left_out(found["path"]):
            return False  # another try may get everything
        check(found["path"])
    except BackupError:
        return False
    last = found["made"]
    newest_file = 0
    for top in folders(server):
        for folder, _, files in os.walk(top):
            for f in files:
                try:
                    newest_file = max(newest_file, os.path.getmtime(os.path.join(folder, f)))
                except OSError:
                    pass
    # The name only has whole seconds, so allow one.
    return datetime.datetime.fromtimestamp(newest_file) < last - datetime.timedelta(seconds=1)


def due(server, now=None):
    """Whether the every-few-hours backup should run: on, a running server, and the newest backup is old enough."""
    hours = plan()["every_hours"]
    if not hours or missing(server):
        return False
    last = newest(server)
    return last is None or (now or datetime.datetime.now()) - last >= datetime.timedelta(hours=hours)


# ---- restoring ----
def contents(path):
    try:
        with zipfile.ZipFile(path) as z:
            return json.loads(z.read(MANIFEST))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
        raise BackupError(f"{os.path.basename(path)} can't be read: {e}")


def check(path):
    """Reads a whole backup back. Raises BackupError if any of it is damaged or missing."""
    about = contents(path)
    try:
        with zipfile.ZipFile(path) as z:
            bad = None
            for item in z.infolist():
                try:
                    with z.open(item) as f:
                        while f.read(PIECE):  # compares it with its checksum at the end
                            cancel.check()
                except zipfile.BadZipFile:
                    bad = item.filename
                    break
            count = sum(not i.is_dir() and i.filename != MANIFEST for i in z.infolist())
    except Exception as e:  # zlib.error, EOFError and others, depending on where the damage is
        raise BackupError(f"The backup is damaged and can't be used: {e}")
    if bad:
        raise BackupError(f"The backup is damaged: {bad} in it can't be read.")
    if count < (about.get("files") or 0):
        raise BackupError(f"The backup is damaged: it has {count} of its {about['files']} files.")


def check_all(server, report=lambda _: None):
    """Checks every backup of a server, and the copies. Returns how many there are. Raises BackupError if any is damaged."""
    found = backups(server)
    if plan()["copy_to"]:
        found += listing(folder_of(server, plan()["copy_to"]))
    bad = []
    for n, b in enumerate(found, 1):
        cancel.check()
        try:
            check(b["path"])
            report(f"{n} of {len(found)}: {b['path']} is fine")
        except BackupError as e:
            bad.append(b["path"])
            report(f"{n} of {len(found)}: {b['path']}: {e}")
    if bad:
        raise BackupError(f"{len(bad)} of {len(found)} backups are damaged and can't be restored:\n" + "\n".join(bad[:10]))
    return len(found)


def left_out(path):
    """The files that couldn't be read when a backup was made, as full paths."""
    return list(contents(path).get("skipped") or [])


def restore(server, path, report=lambda _: None):
    """Puts a backup's folders back in place of the current ones. Call while the server is stopped. What's there now is
    backed up first, so a restore can be undone. Files the backup couldn't get stay as they are now."""
    if server.process():
        raise BackupError("Stop the server before restoring a backup.")
    about = contents(path)
    if about.get("server") != server.id:
        raise BackupError(f"This backup is of {about.get('name') or 'another server'}, not {server.name}.")
    report("Checking the backup…")
    check(path)  # before anything is touched
    skipped = {os.path.normcase(os.path.normpath(p)) for p in about.get("skipped") or []}
    if not missing(server):
        report("Backing up the current worlds first, so this can be undone…")
        make(server, "before restore", report, protect=path)
    cancel.check()  # from here on it's finished
    now = {os.path.normcase(f) for f in folders(server)}
    with zipfile.ZipFile(path) as z:
        for n, target in enumerate(about["folders"]):
            target = os.path.normpath(target)
            fresh, aside = target + ".restoring", target + ".replaced"
            for leftover in (fresh, aside):
                if os.path.exists(leftover):
                    shutil.rmtree(leftover)
            os.makedirs(fresh)
            prefix = f"{n}/"
            for item in z.infolist():
                if not item.filename.startswith(prefix) or item.is_dir():
                    continue
                if os.path.normcase(os.path.normpath(os.path.join(target, item.filename[len(prefix):]))) in skipped:
                    continue  # versions up to 1.7.1 could keep a cut-off piece of a file they couldn't read
                inside = os.path.normpath(os.path.join(fresh, item.filename[len(prefix):]))
                if os.path.commonpath([inside, fresh]) != fresh:
                    raise BackupError(f"{os.path.basename(path)} has a file that would land outside {target}.")
                os.makedirs(os.path.dirname(inside), exist_ok=True)
                with z.open(item) as src, open(inside, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            for p in about.get("skipped") or []:
                p = os.path.normpath(p)
                if os.path.normcase(p).startswith(os.path.normcase(target) + os.sep) and os.path.isfile(p):
                    kept = os.path.join(fresh, os.path.relpath(p, target))
                    os.makedirs(os.path.dirname(kept), exist_ok=True)
                    shutil.copy2(p, kept)
                    report(f"{os.path.basename(p)} isn't in this backup, so it stays as it is now.")
            if os.path.exists(target):
                os.rename(target, aside)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            os.rename(fresh, target)
            if os.path.exists(aside) and any(_within(target, f) for f in now):
                shutil.rmtree(aside, ignore_errors=True)
            elif os.path.exists(aside):  # a world the server isn't playing, so it isn't in the backup made just now
                kept = f"{target} before {datetime.datetime.now():%Y-%m-%d %H-%M-%S}"
                os.rename(aside, kept)
                report(f"What was there is kept in {kept}")
            report(f"Restored {target}")
