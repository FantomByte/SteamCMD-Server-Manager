"""Updating Paper Minecraft servers from PaperMC's download API (fill.papermc.io, version 3).

A Paper server is a Minecraft server whose start script runs a Paper jar. An update downloads the newest stable build,
checks it against PaperMC's checksum, backs up the world, and points the start script at the new jar while the server
is stopped. The old jar stays, so the update can be undone. What the app did is noted in .server-manager-paper.json in
the server's folder.

Builds of the same Minecraft version are safe to take at any time. A newer Minecraft version upgrades the world, which
can't be undone without a backup, and plugins may need new versions too, so that's only done when someone chooses it."""
import collections
import hashlib
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from . import __version__, cancel
from .configs import atomic_write
from .servers import ServerError

API = "https://fill.papermc.io/v3/projects/paper"
HOSTS = ("fill-data.papermc.io", "fill.papermc.io")
AGENT = f"SteamCMD-Server-Manager/{__version__} (+https://github.com/FantomByte/SteamCMD-Server-Manager)"
MARK = ".server-manager-paper.json"
MAX_SIZE = 512 * 2 ** 20
Build = collections.namedtuple("Build", "version build channel name url sha256 size")


class PaperError(ServerError):
    pass


# ---- PaperMC ----
def _ask(path):
    request = urllib.request.Request(API + ("/" + path if path else ""), headers={"User-Agent": AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as r:
            return json.loads(r.read(20 * 2 ** 20))
    except urllib.error.HTTPError as e:
        raise PaperError(f"PaperMC answered with error {e.code}. Try again later.")
    except OSError as e:
        raise PaperError(f"Couldn't reach PaperMC: {getattr(e, 'reason', e)}")
    except ValueError:
        raise PaperError("PaperMC sent something unexpected. Try again later.")


def numbers(version):
    """(26, 4, 1) for 26.4.1, or None for a test version such as 26.4-rc-1."""
    return tuple(int(n) for n in version.split(".")) if re.fullmatch(r"\d+(\.\d+)+", version or "") else None


def versions():
    """Every Minecraft version Paper has, newest first."""
    found = _ask("").get("versions") or {}
    every = [v for group in found.values() for v in group if numbers(v)]
    return sorted(set(every), key=numbers, reverse=True)


def builds(version):
    """The version's builds, newest first."""
    out = []
    for b in _ask(f"versions/{urllib.parse.quote(version)}/builds"):
        d = (b.get("downloads") or {}).get("server:default") or {}
        if d.get("url") and d.get("name"):
            out.append(Build(version, int(b["id"]), (b.get("channel") or "").upper(), d["name"], d["url"],
                             (d.get("checksums") or {}).get("sha256", "").lower(), int(d.get("size") or 0)))
    return sorted(out, key=lambda b: b.build, reverse=True)


def latest(version):
    """The newest stable build of a version, or None."""
    return next((b for b in builds(version) if b.channel == "STABLE"), None)


def about(version):
    """{"supported": bool, "end": date or "", "java": the lowest Java version it runs on, or 0}."""
    v = _ask(f"versions/{urllib.parse.quote(version)}").get("version") or {}
    support = v.get("support") or {}
    return {"supported": support.get("status") != "UNSUPPORTED", "end": support.get("end") or "",
            "java": int(((v.get("java") or {}).get("version") or {}).get("minimum") or 0)}


def newer_versions(current):
    """The newest stable build of each Minecraft version newer than this one, newest first."""
    now = numbers(current)
    out = []
    for v in versions():
        if now and numbers(v) > now:
            b = latest(v)
            if b:
                out.append(b)
    return out


# ---- the server ----
_seen = {}  # (path, size, time): Minecraft version, or None if it isn't a Paper jar


def _look_in(path):
    """The Minecraft version in a Paper jar (Paperclip), or None if it isn't one. Remembered until the file changes."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (os.path.normcase(path), st.st_size, st.st_mtime_ns)
    if key not in _seen:
        found = None
        try:
            with zipfile.ZipFile(path) as z:
                names = set(z.namelist())
                if "version.json" in names and "META-INF/versions.list" in names and "paper" in \
                        z.read("META-INF/versions.list").decode("utf-8", "replace").lower():
                    found = json.loads(z.read("version.json")).get("id") or ""
        except (OSError, zipfile.BadZipFile, KeyError, ValueError):
            pass
        _seen[key] = found
    return _seen[key]


def is_jar(path):
    """Whether a file is a Paper jar: Paperclip, with the Minecraft version inside."""
    return _look_in(path) is not None


def _jar_version(path):
    return _look_in(path) or ""


def jar_java(path):
    """The Java version that a Minecraft server jar says it needs, or 0 if it doesn't say."""
    try:
        with zipfile.ZipFile(path) as z:
            return int(json.loads(z.read("version.json")).get("java_version") or 0)
    except (OSError, zipfile.BadZipFile, KeyError, ValueError, TypeError, AttributeError):
        return 0


def _script_text(server):
    try:
        with open(server.script, encoding="utf-8", errors="replace") as f:
            return f.read()
    except (OSError, TypeError):
        return ""


def _marks(server):
    try:
        with open(os.path.join(server.dir, MARK), encoding="utf-8") as f:
            found = json.load(f)
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_marks(server, marks):
    atomic_write(os.path.join(server.dir, MARK), json.dumps(marks, indent=2).encode("utf-8"))


def installed(server):
    """{"jar": path, "version": Minecraft version, "build": number or None}, or None if it isn't a Paper server."""
    if server.d.get("engine") != "minecraft":
        return None
    named = re.findall(r'-jar\s+"?([^"\r\n]+?\.jar)\b', _script_text(server), re.I)
    for name in named:
        path = os.path.normpath(os.path.join(server.dir, name))
        if os.path.isfile(path) and is_jar(path):
            break
    else:
        return None
    marks = _marks(server)
    build = marks.get("build") if os.path.normcase(marks.get("jar") or "") == os.path.normcase(os.path.basename(path)) else None
    if build is None:
        m = re.fullmatch(r"paper-.+-(\d+)\.jar", os.path.basename(path), re.I)
        build = int(m.group(1)) if m else None
    return {"jar": path, "version": _jar_version(path), "build": build}


def is_paper(server):
    return installed(server) is not None


def is_newer(have, build):
    """Whether a build is newer than what's installed. A build that can't be told is taken as older."""
    return bool(build) and (have["version"] != build.version or not have["build"] or build.build > have["build"])


# The java at the start of a line that runs a jar, such as java or "C:\\Program Files\\...\\java.exe".
COMMAND = r'^([ \t]*@?(?:call[ \t]+)?)("[^"\r\n]*javaw?(?:\.exe)?"|[^\s"@]*javaw?(?:\.exe)?)(?=[ \t][^\r\n]*-jar\s+"?{jar}["\s])'


def _command(server, jar):
    """The java that the start script runs this jar with, as it's written there, or None if the app can't tell."""
    m = re.search(COMMAND.format(jar=re.escape(os.path.relpath(jar, server.dir))), _script_text(server), re.I | re.M)
    return m.group(2) if m else None


def _java_at(server, written):
    """The java.exe that a script means, or None."""
    java = os.path.expandvars(written.strip('"'))
    if os.path.dirname(java):
        java = os.path.normpath(os.path.join(server.dir, java))
        java = java if os.path.splitext(java)[1] else java + ".exe"
        return java if os.path.isfile(java) else None
    return shutil.which(java)


def java_for(server, jar, needed, what, error):
    """The java.exe to put in the start script, because the one it runs is too old for what's coming, or None if it can
    stay. Raises error if there's none to put there."""
    have = java_version(server)
    if not needed or not have or have >= needed:
        return None
    from . import java
    found = java.pick(needed)
    if not found:
        raise error(f"{what} needs Java {needed} or newer, but the start script runs Java {have}, and there's no newer one on this "
                    "PC. Install it first, under Settings, Java.")
    if not _command(server, jar) or not server.script.lower().endswith((".bat", ".cmd")):
        raise error(f"{what} needs Java {needed} or newer, but the start script runs Java {have} in a way the app can't change. "
                    f"Have the script run this one instead: {found}")
    return found


def java_version(server):
    """The main version of the Java the start script runs, or None if it can't be told."""
    have = re.search(COMMAND.format(jar=r'[^"\r\n]+?\.jar'), _script_text(server), re.I | re.M)
    m = have or re.search(r'^\s*("?[^"\r\n]*?java(?:w)?(?:\.exe)?"?)\s', _script_text(server), re.I | re.M)
    java = _java_at(server, m.group(2 if have else 1)) if m else None
    java = java or shutil.which("java")
    if not java:
        return None
    try:
        out = subprocess.run([java, "-version"], capture_output=True, timeout=20, stdin=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'version "(\d+)(?:\.(\d+))?', (out.stderr + out.stdout).decode("utf-8", "replace"))
    if not m:
        return None
    return int(m.group(2)) if m.group(1) == "1" else int(m.group(1))  # 1.8 is Java 8


# ---- updating ----
def _check_address(url):
    place = urllib.parse.urlsplit(url)
    if place.scheme != "https" or place.hostname not in HOSTS:
        raise PaperError("PaperMC pointed the download somewhere other than its own servers, so it wasn't used.")


def download(build, folder, report=lambda _: None):
    """Downloads the build's jar into folder, checked against PaperMC's checksum. Returns its path."""
    if not re.fullmatch(r"[0-9a-f]{64}", build.sha256 or ""):
        raise PaperError("PaperMC gave no checksum for this build, so it can't be checked.")
    if not re.fullmatch(r"[\w.+-]+\.jar", build.name) or build.size > MAX_SIZE:
        raise PaperError("PaperMC described this build in a way the app doesn't trust, so it wasn't downloaded.")
    _check_address(build.url)
    path = os.path.join(folder, build.name)
    if os.path.isfile(path) and _sha256(path) == build.sha256:
        return path  # already there, such as after going back
    part, digest, done = path + ".part", hashlib.sha256(), 0
    report(f"Downloading Paper {build.version} build {build.build} ({build.size / 2 ** 20:.0f} MB)…")
    try:
        request = urllib.request.Request(build.url, headers={"User-Agent": AGENT})
        with urllib.request.urlopen(request, timeout=60) as r, open(part, "wb") as f:
            _check_address(r.geturl())
            while True:
                cancel.check()
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_SIZE:
                    raise PaperError("The download was far bigger than PaperMC said, so it was stopped.")
                digest.update(chunk)
                f.write(chunk)
        if digest.hexdigest() != build.sha256:
            raise PaperError("The download didn't match PaperMC's checksum, so it wasn't used. Try again later.")
        os.replace(part, path)
    except OSError as e:
        raise PaperError(f"The download didn't finish: {getattr(e, 'reason', None) or e}")
    finally:
        if os.path.exists(part):
            os.remove(part)
    return path


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _written(java):
    """A java.exe as a batch file names it."""
    return '"' + java.replace("%", "%%") + '"'


def _point_script_at(server, old, new, java=None):
    """Changes the jar the start script runs, and with java also what it's run with. Both or neither."""
    text = _script_text(server)
    pattern = re.compile(r'(-jar\s+"?)' + re.escape(os.path.relpath(old, server.dir)) + r'(?=["\s])', re.I)
    changed, count = pattern.subn(lambda m: m.group(1) + os.path.relpath(new, server.dir), text)
    if not count:
        raise PaperError(f"The start script doesn't run {os.path.basename(old)} in a way the app can change.")
    if java:
        changed, count = re.subn(COMMAND.format(jar=re.escape(os.path.relpath(new, server.dir))), lambda m: m.group(1) + java,
                                 changed, flags=re.I | re.M)
        if not count:
            raise PaperError("The start script names its Java in a way the app can't change.")
    with open(server.script, "rb") as f:
        raw = f.read()
    newline = "\r\n" if b"\r\n" in raw else "\n"
    atomic_write(server.script, changed.replace("\r\n", "\n").replace("\n", newline).encode("utf-8"))


def _tidy(server, marks):
    """Removes jars the app downloaded that are neither the current one nor the one before."""
    keep = {os.path.normcase(n) for n in (marks.get("jar"), marks.get("previous")) if n}
    left = []
    for name in marks.get("downloaded") or []:
        if os.path.normcase(name) in keep:
            left.append(name)
            continue
        try:
            os.remove(os.path.join(server.dir, name))
        except FileNotFoundError:
            pass
        except OSError:
            left.append(name)
    marks["downloaded"] = left


def change_script(server, old, new, java, report):
    """Points the start script at another jar, and at another java.exe if there's one. Returns what to note to undo that."""
    if not java:
        if os.path.normcase(new) != os.path.normcase(old):
            _point_script_at(server, old, new)
        return {}
    before = _command(server, old)
    _point_script_at(server, old, new, _written(java))
    report(f"The start script ran a Java that's too old for this version. It now runs {java}.")
    return {"java": _written(java), "previous_java": before}


def _java_back(server, marks, now, jar, version):
    """The Java to put back in the script with an earlier jar, or None to leave it. What it was, unless that's too old."""
    from . import java, minecraft_new
    before = marks.get("previous_java")
    if not before or _command(server, now) != marks.get("java"):
        return None  # the last update didn't change it, or someone did since
    needed, path = jar_java(jar) or java.needed_for(version), _java_at(server, before)
    major = minecraft_new.java_major(path) if path else None
    if major and major >= needed:
        return before
    found = java.pick(needed)
    return _written(found) if found else None


def update(server, build, report):
    """Updates to a build. The download and checks happen while the server runs; then it's stopped, its world is backed
    up, the start script is pointed at the new jar, and it's started again if it was running."""
    have = installed(server)
    if not have:
        raise PaperError("The start script doesn't run a Paper jar the app can find.")
    if not is_newer(have, build):
        raise PaperError("That build isn't newer than the one installed.")
    info = about(build.version)
    java = java_for(server, have["jar"], info["java"], f"Paper {build.version}", PaperError)
    server.check_room()
    new = download(build, server.dir, report)

    def work():
        server.backup_first(report)
        javas = change_script(server, have["jar"], new, java, report)
        marks = _marks(server)
        downloaded = list(dict.fromkeys((marks.get("downloaded") or []) + [os.path.basename(new)]))
        marks = {"jar": os.path.basename(new), "build": build.build, "version": build.version,
                 "previous": os.path.basename(have["jar"]), "previous_build": have["build"],
                 "previous_version": have["version"], "downloaded": downloaded, **javas}
        _tidy(server, marks)
        _save_marks(server, marks)
        report(f"Updated to Paper {build.version} build {build.build}. {os.path.basename(have['jar'])} is kept, so you can "
               "go back.")
    server.while_stopped(work, report)


def previous(server, find=None):
    """(jar name, version, build) the server can go back to, or None. find tells what's installed: Paper by default."""
    marks, have = _marks(server), (find or installed)(server)
    old = marks.get("previous")
    if not have or not old or os.path.normcase(marks.get("jar") or "") != os.path.normcase(os.path.basename(have["jar"])):
        return None
    if not os.path.isfile(os.path.join(server.dir, old)):
        return None
    return old, marks.get("previous_version") or "", marks.get("previous_build")


def go_back(server, report, find=None):
    """Points the start script back at the jar from before the last update. The world isn't changed."""
    back = previous(server, find)
    if not back:
        raise PaperError("There's no earlier jar to go back to.")
    have = (find or installed)(server)

    def work():
        marks, jar = _marks(server), os.path.join(server.dir, back[0])
        _point_script_at(server, have["jar"], jar, _java_back(server, marks, have["jar"], jar, back[1]))
        marks.pop("java", None)
        marks.pop("previous_java", None)
        marks.update(jar=back[0], build=back[2], version=back[1], previous=None, previous_build=None, previous_version=None)
        _save_marks(server, marks)
        report(f"Back on {back[0]}.")
    server.while_stopped(work, report)
