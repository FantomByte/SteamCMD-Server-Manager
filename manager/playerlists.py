"""Lists of players that games keep in files: admins, bans, and who may join. They're shown and edited as one player per line.

A definition lists them under "player_lists": {"id", "label", "path", "help", "pattern"}. In the path, {saves} is the
game's usual save folder (see backups.usual_folders) and {$...} parts come from the definition as usual.

"format" says how the file keeps them: "lines" (the default), "names" (a JSON list), "minecraft" (JSON with each player's UUID,
which is looked up) or "7dtd" (the part of serveradmin.xml named by "section"). With "add" and "remove", the commands that do the
same, a running server is told instead, because it would write its own list over the file. "switch" is the setting that turns a
list on: {"config", "field", "label", "on", "off"}, with the commands for a running server."""
import datetime
import hashlib
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from xml.sax.saxutils import quoteattr, unescape

from . import backups, minecraft_new, remote
from .configs import atomic_write

COMMENT = re.compile(r"\s*(//|#)")
PROFILE = "https://api.minecraftservices.com/minecraft/profile/lookup/name/"
USER = re.compile(r"[ \t]*<user\b[^<>]*?/>[ \t]*\r?\n?|[ \t]*<user\b[^<>]*?>.*?</user>[ \t]*\r?\n?", re.S)
CONFIRM = 6  # seconds a running server gets to write its list down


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


def read(path, spec=None):
    """The players in a list file, as they're shown. A file that isn't there yet is an empty list."""
    kind = (spec or {}).get("format", "lines")
    if kind in ("names", "minecraft"):
        found = _json(path)
        return [e["name"] or e["uuid"] for e in found] if kind == "minecraft" else [str(n) for n in found]
    if kind == "7dtd":
        return [u["id"] + (f"  # {', '.join(filter(None, (u['name'], u['level'] and 'level ' + u['level'])))}" if u["name"] or u["level"] else "")
                for u in _users(_text(path), spec["section"])[2]]
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return []
    return [line.strip() for line in lines if line.strip() and not COMMENT.match(line)]


def _text(path):
    try:
        with open(path, encoding="utf-8-sig", errors="surrogateescape", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def _json(path):
    """A JSON list. Minecraft's entries always get a name and a uuid."""
    text = _text(path).strip()
    try:
        found = json.loads(text) if text else []
        if not isinstance(found, list):
            raise ValueError
        return [{**e, "name": str(e.get("name") or ""), "uuid": str(e.get("uuid") or "")} if isinstance(e, dict) else e for e in found]
    except ValueError:
        raise ListError(f"{os.path.basename(path)} is damaged, so it can't be read.")


def who(entry):
    """The part of a line that says which player it is: without the note after #."""
    return entry.split("#", 1)[0].strip()


def same(a, b):
    """Whether two lists hold the same players."""
    return {who(e).lower() for e in a} == {who(e).lower() for e in b}


def problems(spec, entries):
    """Entries that don't look like what the game expects."""
    pattern = spec.get("pattern")
    return [e for e in entries if pattern and not re.fullmatch(pattern, e)]


def save(server, spec, path, entries):
    """Makes the list hold these players, and returns it as it is then. Can take a while: call it from a worker thread."""
    if spec.get("format", "lines") == "lines":
        return write(server, spec, path, entries)
    new = {who(e).lower(): who(e) for e in entries if who(e)}
    bad = problems(spec, new.values())
    if bad:
        raise ListError(f"{bad[0]} doesn't look right for this list. {spec.get('help', '')}".strip())
    have = {who(e).lower(): who(e) for e in read(path, spec)}
    add, gone = [v for k, v in new.items() if k not in have], [v for k, v in have.items() if k not in new]
    if not add and not gone:
        return read(path, spec)
    if spec["format"] == "minecraft":
        for name in add:  # also because a running server gets it as part of a command
            if not re.fullmatch(r"\.?\w{1,16}", name, re.A):
                raise ListError(f"{name} isn't a Minecraft name. Those have up to 16 letters, numbers and underscores.")
    if spec.get("add") and server.process():
        return _tell(server, spec, path, new, add, gone)
    if spec["format"] == "7dtd":
        content = _edit_users(path, spec["section"], add, gone)
    else:
        found = [e for e in _json(path) if (e["name"] or e["uuid"] if isinstance(e, dict) else str(e)).lower() in new]
        found += [_minecraft_entry(server, spec, n) for n in add] if spec["format"] == "minecraft" else add
        content = json.dumps(found, indent=2, ensure_ascii=False).encode("utf-8")
    _keep_copy(server, path)
    atomic_write(path, content)
    return read(path, spec)


def _tell(server, spec, path, new, add, gone):
    """Has the running server change its list, and waits until that's in the file."""
    said = []
    for command, names in ((spec["add"], add), (spec["remove"], gone)):
        for name in names:
            try:
                said.append(remote.run(server, command.format(name=name)) or "")
            except remote.RemoteError as e:
                raise ListError(f"{e} Or stop the server first: then the app can change the list by itself.")
    end = time.monotonic() + CONFIRM
    while True:
        now = read(path, spec)
        if {who(e).lower() for e in now} == set(new):
            return now
        if time.monotonic() > end:
            break
        time.sleep(.3)
    answer = " ".join(re.sub("\u00a7.", "", s).strip() for s in said if s.strip())
    raise ListError("The server didn't take over all of it." + (f" It said: {answer[:300]}" if answer else " Its log may say why."))


# ---- Minecraft ----
def _setting(server, field, default=None):
    config = server.config("settings")
    files = config.files()
    value = config.load(files[0])[0].get(field) if files else None
    return default if value in (None, "") else value


def _minecraft_id(server, name):
    """(name as its owner writes it, UUID)."""
    if _setting(server, "online-mode", True) in (False, "false"):  # the server makes the ID from the name itself
        return name, str(uuid.UUID(bytes=hashlib.md5(("OfflinePlayer:" + name).encode()).digest(), version=3))
    try:
        request = urllib.request.Request(PROFILE + urllib.parse.quote(name), headers={"User-Agent": minecraft_new.AGENT})
        with urllib.request.urlopen(request, timeout=20) as r:
            found = json.loads(r.read(2 ** 16))
        return str(found["name"]), str(uuid.UUID(found["id"]))
    except urllib.error.HTTPError as e:
        raise ListError(f"There's no Minecraft account called {name}." if e.code == 404 else
                        f"Mojang couldn't look {name} up (error {e.code}). Try again in a few minutes.")
    except OSError as e:
        raise ListError(f"Couldn't reach Mojang to look {name} up: {getattr(e, 'reason', e)}")
    except (ValueError, KeyError, TypeError):
        raise ListError("Mojang sent something unexpected. Try again later.")


def _minecraft_entry(server, spec, name):
    name, number = _minecraft_id(server, name)
    entry = {"uuid": number, "name": name}
    if spec["id"] == "admins":
        level = re.search(r"^\s*op-permission-level\s*=\s*([1-4])\s*$", _text(os.path.join(server.dir, "server.properties")), re.M)
        entry.update(level=int(level.group(1)) if level else 4, bypassesPlayerLimit=False)
    elif spec["id"] == "banned":
        entry.update(created=f"{datetime.datetime.now().astimezone():%Y-%m-%d %H:%M:%S %z}", source="Server", expires="forever",
                     reason="Banned by an operator.")
    return entry


# ---- a list's switch ----
def is_on(server, spec):
    return _setting(server, spec["switch"]["field"], False) in (True, "true")


def turn(server, spec, on):
    """Turns a list on or off, also on a running server. Call from a worker thread."""
    s, config = spec["switch"], server.config(spec["switch"]["config"])
    files = config.files()
    if not files:
        raise ListError("The server's settings file isn't there yet. Start the server once first.")
    if server.process():
        try:
            remote.run(server, s["on" if on else "off"])
        except remote.RemoteError as e:
            raise ListError(f"{e} Or stop the server first: then the app can change it by itself.")
        end = time.monotonic() + CONFIRM
        while is_on(server, spec) != on and time.monotonic() < end:
            time.sleep(.3)
        if is_on(server, spec) == on:
            return
    field = next(f for f in config.fields if f["key"] == s["field"])
    config.save(files[0], [(field["path"], on)])  # also for a server that only changed it until its next start


# ---- 7 Days to Die ----
def _users(text, section):
    """(start, end, [{"id", "name", "level", "start", "end"}]) of a section of serveradmin.xml, without what's in comments."""
    bare = re.sub(r"<!--.*?-->", lambda m: " " * len(m.group()), text, flags=re.S)
    m = re.search(rf"<{section}\s*>(.*?)</{section}\s*>", bare, re.S)
    if not m:
        return None, None, []
    found = []
    for u in USER.finditer(bare, m.start(1), m.end(1)):
        has = {k: unescape(v[1:-1], {"&quot;": '"', "&apos;": "'"}) for k, v in re.findall(r"([\w-]+)\s*=\s*(\"[^\"]*\"|'[^']*')", u.group())}
        found.append({"id": has.get("userid", ""), "name": re.sub(r"[\r\n#]", " ", has.get("name", "")).encode("utf-8", "replace").decode(),
                      "level": has.get("permission_level", ""), "start": u.start(), "end": u.end()})
    return m.start(1), m.end(1), [u for u in found if u["id"]]


def _edit_users(path, section, add, gone):
    text = _text(path)
    if not re.search(r"<adminTools\b", text):
        raise ListError("The game's serveradmin.xml isn't there yet. Start the server once: it makes the file.")
    newline = "\r\n" if "\r\n" in text else "\n"
    text = re.sub(rf"<{section}\s*/>", lambda _: f"<{section}>{newline}  </{section}>", text)
    _, end, users = _users(text, section)
    if end is None:
        raise ListError(f"serveradmin.xml has no {section} part, so the app can't change it.")
    level = ' permission_level="0"' if section == "users" else ""
    lines = "".join(f'    <user platform="{"Steam" if n.isdigit() else "EOS"}" userid={quoteattr(n)}{level} />{newline}' for n in add)
    line = text.rfind("\n", 0, end) + 1
    at = line if not text[line:end].strip() else end  # before the closing tag's own line
    text = text[:at] + lines + text[at:]
    for u in reversed(users):
        if u["id"].lower() in {g.lower() for g in gone}:
            text = text[:u["start"]] + text[u["end"]:]
    return text.encode("utf-8-sig" if _has_mark(path) else "utf-8", errors="surrogateescape")


def _has_mark(path):
    with open(path, "rb") as f:
        return f.read(3) == b"\xef\xbb\xbf"


def _keep_copy(server, path):
    """Keeps the old file with the other settings backups."""
    if os.path.exists(path):
        os.makedirs(server.backups, exist_ok=True)
        shutil.copy2(path, os.path.join(server.backups, f"{os.path.basename(path)}.{datetime.datetime.now():%Y%m%d-%H%M%S}"))
    else:
        os.makedirs(os.path.dirname(path), exist_ok=True)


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
    _keep_copy(server, path)
    atomic_write(path, ("\n".join(comments + entries) + "\n").encode("utf-8"))
    return entries
