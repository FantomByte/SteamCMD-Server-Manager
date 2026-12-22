"""Encrypted copies of the world backups in the cloud, so that a fire, a theft or ransomware can't take every copy.

rclone (https://rclone.org) does the work. It's downloaded when this is turned on. It encrypts each file on this PC before it's
sent, with a recovery key that the app makes and the person keeps: without it nobody can read the backups, and with it plain
rclone can, without this app.

The background task (status.py) uploads, so a server never waits for an upload. A server's newest backup is sent once enough
time has passed since the last one. What's in the cloud is kept by rules of its own: a backup that's deleted here stays there."""
import datetime
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile

from . import alerts, backups, cancel, minecraft_new, paths, settings
from .servers import ServerError

KINDS = [("b2", "Backblaze B2"), ("s3", "S3-compatible storage"), ("onedrive", "OneDrive"), ("dropbox", "Dropbox")]
SIGN_IN = ("onedrive", "dropbox")  # these ask in the browser instead of having keys
DEFAULT = {"on": False, "kind": "b2", "place": "", "hours": 24, "keep": 5, "daily": 7, "weekly": 4, "limit": 1.0}
SECRETS = os.path.join(paths.DATA, "secrets")
TOOL = os.path.join(paths.DATA, "rclone", "rclone.exe")
STATE = os.path.join(paths.DATA, "cloud-backups.json")
RELEASE = "https://api.github.com/repos/rclone/rclone/releases/latest"
LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CHECK, SETTINGS = "server-manager-check.txt", "app-settings"
EVERY, RETRY = 5 * 60, 30 * 60  # seconds between looks, and before a server that failed is tried again
KEEP_SETTINGS = 10
NOT_THERE = (3, 4)  # what rclone ends with when a folder or file doesn't exist

_running, _stopped, _lock, _uploading = set(), set(), threading.Lock(), threading.Lock()


class CloudError(ServerError):
    def __init__(self, text, code=1):
        super().__init__(text)
        self.code = code


class Stopped(CloudError):
    """The background task is ending, so this isn't a problem with the storage."""


def plan():
    saved = settings.get("cloud")
    return {**DEFAULT, **(saved if isinstance(saved, dict) else {})}


def _config():
    return os.path.join(SECRETS, "cloud.conf")


def _key_file():
    return os.path.join(SECRETS, "cloud-recovery-key.txt")


# ---- the recovery key ----
def new_key():
    return "-".join("".join(secrets.choice(LETTERS) for _ in range(5)) for _ in range(8))


def tidy_key(text):
    """A key as it was typed, the way it was made. Raises CloudError if it can't be one."""
    plain = re.sub(r"[\s-]", "", text or "").upper()
    if len(plain) != 40 or set(plain) - set(LETTERS):
        raise CloudError("That isn't a recovery key. It has 8 groups of 5 letters and numbers.")
    return "-".join(plain[i:i + 5] for i in range(0, 40, 5))


def key():
    try:
        with open(_key_file(), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


# ---- rclone ----
def install_tool(report):
    """Gets rclone from its own releases, unless it's there."""
    if os.path.isfile(TOOL):
        return
    try:
        request = urllib.request.Request(RELEASE, headers={"User-Agent": minecraft_new.AGENT})
        with urllib.request.urlopen(request, timeout=30) as r:
            found = json.loads(r.read(4 * 2 ** 20))
        asset = next(a for a in found["assets"] if re.fullmatch(r"rclone-v[\d.]+-windows-amd64\.zip", a["name"]))
        url, sha, size = asset["browser_download_url"], asset["digest"].removeprefix("sha256:"), int(asset["size"])
    except (OSError, ValueError) as e:
        raise CloudError(f"Couldn't reach GitHub to get rclone: {getattr(e, 'reason', None) or e}")
    except (StopIteration, KeyError, TypeError, AttributeError):
        raise CloudError("rclone's newest release has no download the app can check. Try again later.")
    if not re.fullmatch(r"[0-9a-f]{64}", sha) or not url.startswith("https://github.com/rclone/rclone/releases/download/"):
        raise CloudError("rclone's release was described in a way the app doesn't trust, so it wasn't downloaded.")
    work = tempfile.mkdtemp(prefix="server-manager-rclone-")
    try:
        path = os.path.join(work, "rclone.zip")
        minecraft_new._download(url, path, sha, "sha256", size, report, "rclone")
        with zipfile.ZipFile(path) as z:
            inside = next((n for n in z.namelist() if n.endswith("/rclone.exe")), None)
            if not inside:
                raise CloudError("rclone's download has no rclone.exe in it.")
            os.makedirs(os.path.dirname(TOOL), exist_ok=True)
            with z.open(inside) as src, open(TOOL + ".new", "wb") as dst:
                shutil.copyfileobj(src, dst)
        os.replace(TOOL + ".new", TOOL)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _program():
    return [TOOL]


# What rclone's messages mean, tried in this order.
MEANINGS = [
    (r"authenticate decrypted block|bad password", "The file there is damaged, or was made with another recovery key."),
    (r"no such host|refused|timeout|timed out|unreachable|forcibly closed|TLS|certificate|StatusCode: 0\b",
     "It couldn't be reached. Check this PC's internet connection, and the endpoint if you entered one."),
    (r"NoSuchBucket|bucket \S* ?(?:not found|does(?:n't| not) exist)", "There's no bucket with that name."),
    (r"SignatureDoesNotMatch|InvalidAccessKeyId|AccessDenied|StatusCode: 40[13]\b|\(40[13]\b|unauthorized|bad_auth_token",
     "It didn't accept the keys. Check them, and that they may read and write there."),
    (r"invalid_grant|token.*expired|empty token", "The sign-in isn't valid any more. Connect it again under Settings, Cloud backups."),
]


def _explain(said):
    text = "\n".join(said)
    for pattern, meaning in MEANINGS:
        if re.search(pattern, text, re.I):
            return meaning
    lines = [t for x in said if (t := re.sub(r"^(?:(?:ERROR|CRITICAL|NOTICE|Fatal error)\s*:\s*)+", "", x).strip())]
    why = next((x for x in reversed(lines) if re.search(r"error|failed|fatal", x, re.I)), lines[-1] if lines else "")
    return re.sub(r"(?:RequestID|HostID): [^,]*, ", "", why)[:300]


def _run(args, config=None, text=None, timeout=None, report=None):
    """Runs rclone and returns what it printed. Keys are never given as arguments, because other programs can see those."""
    if not os.path.isfile(TOOL):
        raise CloudError("rclone isn't there any more. Connect the storage again under Settings, Cloud backups.")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RCLONE_")}
    command = [*_program(), *args, "--config", config or _config(), "--ask-password=false", "--retries", "3", "--stats", "0"]
    if not report:  # an upload has more patience
        command += ["--low-level-retries", "3"]
    if report:
        command += ["--stats", "5s", "--stats-one-line", "--stats-log-level", "NOTICE"]
    try:
        p = subprocess.Popen(command, stdin=subprocess.PIPE if text is not None else subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=env, encoding="utf-8", errors="replace",
                             creationflags=minecraft_new.NO_WINDOW)
    except OSError as e:
        raise CloudError(f"rclone couldn't be started: {e}")
    with _lock:
        _running.add(p)
    said, late = [], []

    def listen():
        for line in p.stderr:
            line = re.sub(r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d\s*", "", line.strip())
            said.append(line)
            del said[:-30]
            if report and "ETA" in line:
                report("\r" + re.sub(r"^NOTICE:\s*", "", line))

    def end():
        late.append(True)
        p.kill()
    reader, timer = threading.Thread(target=listen, daemon=True), threading.Timer(timeout or 24 * 3600, end)
    reader.start()
    timer.start()
    ended = []
    try:
        with cancel.stopping(lambda: (ended.append(True), p.kill())):
            if text is not None:
                try:
                    p.stdin.write(text)
                    p.stdin.close()
                except OSError:
                    pass  # it ended already, and says why
            out = p.stdout.read()
            code = p.wait()
            reader.join(5)
        if ended:
            raise cancel.Cancelled
    finally:
        timer.cancel()
        with _lock:
            _running.discard(p)
            stopped = p in _stopped
            _stopped.discard(p)
    if stopped:
        raise Stopped("The upload was stopped.")
    if late:
        raise CloudError("The storage took too long to answer, so it was given up.")
    if code:
        raise CloudError(f"The storage couldn't be used. {_explain(said)}".strip(), code)
    return out


def stop():
    """Ends uploads that are going on. They're done again the next time."""
    with _lock:
        for p in list(_running):
            _stopped.add(p)
            p.kill()


# ---- connecting ----
FIELDS = {"b2": [("account", "Key ID"), ("key", "Application key"), ("bucket", "Bucket")],
          "s3": [("endpoint", "Endpoint"), ("access_key_id", "Access key"), ("secret_access_key", "Secret key"), ("region", "Region"),
                 ("bucket", "Bucket")],
          "onedrive": [], "dropbox": []}
OPTIONAL = ("region",)


def _store(kind, values):
    """The lines of rclone's settings for a storage with keys."""
    values = {k: (values.get(k) or "").strip() for k, _ in FIELDS[kind]}
    for k, name in FIELDS[kind]:
        if not values[k] and k not in OPTIONAL:
            raise CloudError(f"Enter the {name.lower()}.")
        if re.search(r"[\r\n\0]", values[k]):
            raise CloudError(f"The {name.lower()} has a line break in it.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{2,62}", values["bucket"]):
        raise CloudError("Enter the bucket's name as it is at your storage provider. It has only letters, numbers, dots and dashes.")
    if kind == "s3" and not re.fullmatch(r"(https://)?[\w.-]+(:\d+)?/?", values["endpoint"]):
        raise CloudError("Enter the endpoint your storage provider gives, such as s3.eu-central-1.example.com.")
    lines = {"b2": ["type = b2", "hard_delete = true"], "s3": ["type = s3", "provider = Other", "no_check_bucket = true"]}[kind]
    return lines + [f"{k} = {values[k]}" for k, _ in FIELDS[kind] if k != "bucket" and values[k]]


def connect(new, values, recovery, report):
    """Sets the storage up, tries it, and turns the uploads on. Nothing changes if it doesn't work. Call from a worker thread."""
    from . import status
    kind, folder = new["kind"], (new.get("place") or "").strip().strip("/\\")
    if folder and not re.fullmatch(r"[\w .-]+(/[\w .-]+)*", folder) or ".." in folder:
        raise CloudError("The folder's name can only have letters, numbers, spaces, dots and dashes.")
    folder, recovery = folder or "Game server backups", tidy_key(recovery)
    lines = _store(kind, values) if kind not in SIGN_IN else []
    install_tool(report)
    os.makedirs(SECRETS, exist_ok=True)
    fresh = _config() + ".new"
    try:
        with open(fresh, "w", encoding="utf-8") as f:
            f.write("[store]\n" + "\n".join(lines) + "\n\n" if lines else "")
        if kind in SIGN_IN:
            report(f"Sign in to {dict(KINDS)[kind]} in the browser window that opens. It waits for 5 minutes…")
            _run(["config", "create", "store", kind], fresh, timeout=300)
        bucket = (values.get("bucket") or "").strip() + "/" if kind not in SIGN_IN else ""
        top = f"store:{bucket}{folder}"
        hidden = _run(["obscure", "-"], fresh, recovery + "\n", 30).strip()
        with open(fresh, "a", encoding="utf-8") as f:
            f.write(f"\n[backups]\ntype = crypt\nremote = {top}\npassword = {hidden}\n")
        report("Trying the storage…")
        raw, readable = _list(top, fresh), _list("backups:", fresh)
        if raw and not readable:
            raise CloudError(f"The folder {folder} there already has files that this recovery key can't open. Enter the key they were "
                             "made with, or choose another folder.")
        work, word = tempfile.mkdtemp(prefix="server-manager-cloud-"), secrets.token_hex(16)
        try:
            path = os.path.join(work, CHECK)
            with open(path, "w", encoding="utf-8") as f:
                f.write(word)
            _run(["copyto", path, f"backups:{CHECK}"], fresh, timeout=300)
            if _run(["cat", f"backups:{CHECK}"], fresh, timeout=300).strip() != word:
                raise CloudError("A small test file didn't come back from the storage as it was sent.")
        finally:
            shutil.rmtree(work, ignore_errors=True)
        old, before, was = settings.get("cloud"), _read(_config()), _read(_key_file())
        moved = old and (plan()["kind"], plan()["place"], plan().get("bucket")) != (kind, folder, bucket.rstrip("/"))
        os.replace(fresh, _config())
        _write(_key_file(), recovery)

        def undo():
            settings.put("cloud", old or {})
            _write(_config(), before)
            _write(_key_file(), was)
        status.changing(lambda: settings.put("cloud", {**plan(), **new, "place": folder, "bucket": bucket.rstrip("/"), "on": True}), undo)
        if moved or was != recovery:
            _save({})  # nothing has been sent to this one yet
    finally:
        if os.path.exists(fresh):
            os.remove(fresh)
    report("Connected. The first backups are sent within a few minutes.")


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def _write(path, text):
    if text is None:
        if os.path.exists(path):
            os.remove(path)
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def save_rules(new):
    from . import status
    old = settings.get("cloud") or {}
    status.changing(lambda: settings.put("cloud", {**plan(), **new}), lambda: settings.put("cloud", old))


def turn_off():
    """Stops the uploads and forgets how to get in. What's in the cloud stays there, and so does the recovery key here."""
    save_rules({"on": False})
    stop()
    _write(_config(), None)


# ---- what's there ----
def _list(where, config=None):
    try:
        found = json.loads(_run(["lsjson", where], config, timeout=600) or "[]")
    except CloudError as e:
        if e.code in NOT_THERE:
            return []
        raise
    except ValueError:
        raise CloudError("rclone answered with something unexpected.")
    return found


def folder_of(server):
    return re.sub(r'[\\/:*?"<>|]', "_", server.id)


def listing(server):
    """A server's backups in the cloud, newest first, like backups.listing()."""
    found = []
    for item in _list(f"backups:{folder_of(server)}"):
        m = re.fullmatch(r"(\d{4}-\d\d-\d\d \d\d-\d\d-\d\d) (.*)\.zip", item.get("Name") or "")
        if m and not item.get("IsDir"):
            found.append({"path": item["Name"], "made": datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H-%M-%S"),
                          "reason": m.group(2), "size": int(item.get("Size") or 0)})
    return sorted(found, key=lambda b: b["made"], reverse=True)


def download(server, name, report):
    """Gets a backup back, to the server's other backups. Returns its path."""
    if os.path.basename(name) != name:
        raise CloudError("That isn't the name of a backup.")
    target = backups.folder_of(server)
    os.makedirs(target, exist_ok=True)
    path = os.path.join(target, name)
    part = path + ".tmp"
    if os.path.exists(path):
        report("That backup is on this PC already.")
        return path
    report(f"Downloading {name}…")
    try:
        _run(["copyto", f"backups:{folder_of(server)}/{name}", part], report=report)
        report("Checking the backup…")
        backups.check(part)
        os.replace(part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)
    report(f"Downloaded it to {path}")
    return path


def download_settings(path, report):
    """Gets the newest copy of the app's settings, to import on another PC."""
    found = sorted((i["Name"] for i in _list(f"backups:{SETTINGS}") if i.get("Name", "").endswith(".json")), reverse=True)
    if not found:
        raise CloudError("There's no copy of the app's settings there yet.")
    _run(["copyto", f"backups:{SETTINGS}/{found[0]}", path], timeout=600)
    report(f"Saved the settings of {found[0][:10]} to {path}")


# ---- sending ----
def state():
    try:
        with open(STATE, encoding="utf-8") as f:
            found = json.load(f)
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(new):
    with open(STATE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(new, f, indent=2)
    os.replace(STATE + ".tmp", STATE)


def _note(who, **changes):
    now = state()
    _save({**now, who: {**(now.get(who) or {}), **changes}})


def due(server, now=None):
    """The backup to send now, or None."""
    found, mine = backups.backups(server), state().get(server.id) or {}
    if not found or (now or time.time()) < mine.get("again", 0):
        return None
    last = mine.get("made") and datetime.datetime.fromisoformat(mine["made"])
    # Half an hour early counts, so that a backup every 6 hours doesn't make a day of 24 hours last 30.
    if last and found[0]["made"] - last < datetime.timedelta(hours=plan()["hours"]) - datetime.timedelta(minutes=30):
        return None
    return found[0] if not last or found[0]["made"] > last else None


def _speed():
    return ["--bwlimit", f"{plan()['limit']}M"] if plan()["limit"] else []


def send(server, backup, report=lambda _: None):
    """Uploads one backup, checks that it's there, and deletes the ones there that aren't worth keeping."""
    name, where = os.path.basename(backup["path"]), f"backups:{folder_of(server)}"
    report(f"{server.name}: sending {name} ({backup['size'] / 2 ** 20:.0f} MB)…")
    _run(["copyto", backup["path"], f"{where}/{name}", "--transfers", "1", *_speed()], report=report)
    there = listing(server)
    if not any(b["path"] == name and b["size"] == backup["size"] for b in there):
        raise CloudError("The backup was sent, but it isn't there in full.")
    _note(server.id, made=backup["made"].isoformat(), sent=time.time(), error="", tries=0, again=0)
    report(f"{server.name}: sent.")
    keep = backups.worth_keeping(there, plan()) | {name}
    try:
        for old in there:
            if old["path"] not in keep:
                _run(["deletefile", f"{where}/{old['path']}"], timeout=600)
    except CloudError as e:
        _note(server.id, error=f"Sent, but older ones there couldn't be deleted. {e}")
        report(f"{server.name}: older ones there couldn't be deleted. {e}")


def send_settings():
    """The app's settings too, without passwords, so that a new PC knows which servers there were."""
    from . import transfer
    work = tempfile.mkdtemp(prefix="server-manager-cloud-")
    try:
        path = os.path.join(work, "settings.json")
        transfer.export(path)
        _run(["copyto", path, f"backups:{SETTINGS}/{datetime.datetime.now():%Y-%m-%d %H-%M-%S}.json"], timeout=600)
        found = sorted((i["Name"] for i in _list(f"backups:{SETTINGS}")), reverse=True)
        for name in found[KEEP_SETTINGS:]:
            _run(["deletefile", f"backups:{SETTINGS}/{name}"], timeout=600)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def look(servers, report=lambda _: None, now=None, all_=False):
    """Sends what's due, one after the other. Returns the problems. all_ also sends what isn't due yet."""
    if not plan()["on"] or not _uploading.acquire(blocking=False):
        return []
    problems, sent = [], 0
    try:
        for s in servers:
            found = backups.backups(s)
            mine = state().get(s.id) or {}
            backup = found[0] if all_ and found and found[0]["made"].isoformat() != mine.get("made") else None if all_ else due(s, now)
            if not backup:
                continue
            here = cancel.current()
            try:
                with cancel.shared(f"Sending {s.name}'s backup to the cloud"):
                    send(s, backup, report)
                sent += 1
            except cancel.Cancelled:
                if here:
                    raise cancel.Cancelled("The upload was cancelled. The backup is still on this PC.")
                _note(s.id, again=time.time() + plan()["hours"] * 3600)  # not straight away again
            except Stopped:
                report("Stopped. It's sent the next time.")
                return problems
            except Exception as e:
                tries = mine.get("tries", 0) + 1
                _note(s.id, error=str(e), tries=tries, again=time.time() + RETRY)
                problems.append(f"{s.name}: {e}")
                report(problems[-1])
                if tries == 3:  # not for a short hiccup, and only once
                    alerts.send("failed", f"{s.name}: backup not in the cloud", f"{s.name}'s newest backup couldn't be sent to the cloud, "
                                f"after 3 tries. It's still on this PC. {e}")
        if (sent or all_) and not problems and (now or time.time()) - (state().get(SETTINGS) or {}).get("sent", 0) > 20 * 3600:
            try:
                send_settings()
                _note(SETTINGS, sent=time.time())
            except Exception as e:
                report(f"The app's settings couldn't be sent. {e}")
    finally:
        _uploading.release()
    return problems
