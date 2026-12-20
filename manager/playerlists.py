"""Lists of players that games keep in plain text files, one ID per line: admins, bans, and who may join.

A definition lists them under "player_lists": {"id", "label", "path", "help", "pattern"}. In the path, {saves} is the
game's usual save folder (see backups.usual_folders) and {$...} parts come from the definition as usual."""
import datetime
import os
import re
import shutil

from . import backups
from .configs import atomic_write

COMMENT = re.compile(r"\s*(//|#)")


class ListError(Exception):
    pass


def lists(server):
    """[(spec, full path)] for this server, or [] if the game has none or its save folder isn't known."""
    found = []
    for spec in server.d.get("player_lists", []):
        path = spec["path"]
        if "{saves}" in path:
            saves = backups.usual_folders(server)
            if not saves:
                continue
            path = path.replace("{saves}", saves[0])
        found.append((spec, os.path.normpath(os.path.join(server.dir, os.path.expandvars(path)))))
    return found


def read(path):
    """The IDs in a list file. A file that isn't there yet is an empty list."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return []
    return [line.strip() for line in lines if line.strip() and not COMMENT.match(line)]


def problems(spec, entries):
    """Entries that don't look like what the game expects."""
    pattern = spec.get("pattern")
    return [e for e in entries if pattern and not re.fullmatch(pattern, e)]


def write(server, spec, path, entries):
    """Saves the list, keeping the file's comments, and keeps a copy of the old one with the other settings backups."""
    entries = list(dict.fromkeys(e.strip() for e in entries if e.strip()))
    bad = problems(spec, entries)
    if bad:
        raise ListError(f"{bad[0]} doesn't look like an ID for this list. {spec.get('help', '')}".strip())
    comments = []
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            comments = [line.rstrip("\r\n") for line in f if COMMENT.match(line)]
        os.makedirs(server.backups, exist_ok=True)
        shutil.copy2(path, os.path.join(server.backups, f"{os.path.basename(path)}.{datetime.datetime.now():%Y%m%d-%H%M%S}"))
    else:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write(path, ("\n".join(comments + entries) + "\n").encode("utf-8"))
    return entries
