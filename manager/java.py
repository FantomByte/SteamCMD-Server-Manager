"""Installs and updates Java, which Minecraft servers run on: Eclipse Temurin, from Adoptium's own installer.

Servers run whichever java.exe is first on the PC's PATH. Temurin's installer uses a new folder for every version and puts
itself first, which causes trouble: services only see a changed PATH after Windows restarts, start scripts can name the old
folder, and updating Java 21 would put it before 25. So an update goes into the folder that version is already in, and the
order of the PATH stays as it was.

The first one on the PATH can be too old for a server while a newer one is installed as well: Oracle's Java 8 puts itself
first. So a server that needs more than the first one gets the closest of the others, just for itself."""
import collections
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import winreg

import psutil

from . import minecraft_new, modrinth, paper, services, steamcmd, vanilla
from .servers import ServerError

API = "https://api.adoptium.net/v3"
KEY = r"SOFTWARE\Eclipse Adoptium"
ENVIRONMENT = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
KINDS = ("JDK", "JRE")  # with or without the tools for programmers; servers need only the second
SIGNER = r"Eclipse(?:\.org)? Foundation\b"
Java = collections.namedtuple("Java", "kind major version folder")  # version: a tuple of numbers
Build = collections.namedtuple("Build", "version label url sha256 size")


class JavaError(ServerError):
    pass


# ---- what's here ----
def numbers(text):
    """25.0.5.1+2-LTS as (25, 0, 5, 1, 2), and 25.0.4+7 as (25, 0, 4, 0, 7), so that they can be compared."""
    m = re.match(r"([\d.]+)(?:\+(\d+))?", text or "")
    parts = [int(n) for n in m.group(1).split(".") if n] if m else []
    return tuple((parts + [0] * 4)[:4] + [int(m.group(2) or 0)]) if parts else ()


def label(version):
    """(25, 0, 4, 0, 7) as people know it: 25.0.4+7"""
    parts = list(version[:4])
    while len(parts) > 3 and not parts[-1]:
        parts.pop()
    return ".".join(map(str, parts)) + (f"+{version[4]}" if version[4] else "")


def _version_in(folder):
    try:
        with open(os.path.join(folder, "release"), encoding="utf-8", errors="replace") as f:
            m = re.search(r'^JAVA_RUNTIME_VERSION="([^"]+)"', f.read(), re.M)
    except OSError:
        return ()
    return numbers(m.group(1)) if m else ()


def _names(key):
    return [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]


def installed():
    """The Temurin versions that were installed for the whole PC, newest first."""
    out, access = {}, winreg.KEY_READ | winreg.KEY_WOW64_64KEY
    for kind in KINDS:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{KEY}\{kind}", 0, access) as root:
                for name in _names(root):
                    try:
                        with winreg.OpenKey(root, name + r"\hotspot\MSI", 0, access) as k:
                            folder = os.path.normpath(winreg.QueryValueEx(k, "Path")[0])
                    except OSError:
                        continue
                    version = _version_in(folder)
                    if version and os.path.isfile(os.path.join(folder, "bin", "java.exe")):
                        out[os.path.normcase(folder)] = Java(kind, version[0], version, folder)
        except OSError:
            continue
    return sorted(out.values(), key=lambda j: j.version, reverse=True)


def current():
    """The java.exe that servers run, or None."""
    return shutil.which("java")


def _within(path, folder):
    return os.path.normcase(os.path.normpath(path)).startswith(os.path.normcase(os.path.normpath(folder)) + os.sep)


def is_current(java):
    path = current()
    return bool(path and _within(path, java.folder))


def users(folder):
    """The running programs that use this Java."""
    out = []
    for p in psutil.process_iter(["name", "exe"]):
        if p.info["exe"] and _within(p.info["exe"], folder):
            out.append(p)
    return out


# ---- which one a server needs ----
def needed_for(minecraft):
    """The Java version a Minecraft version needs, or 0 if it can't be told."""
    n = paper.numbers(minecraft)
    if not n:
        return 0
    return next((java for since, java in (((26,), 25), ((1, 20, 5), 21), ((1, 18), 17), ((1, 17), 16)) if n >= since), 8)


def needed_by(server):
    """The Java version a Minecraft server needs, or 0 if it can't be told."""
    have = paper.installed(server) or vanilla.installed(server)
    if have:
        return paper.jar_java(have["jar"]) or needed_for(have["version"])
    kind = modrinth.kind(server)
    return needed_for(kind.minecraft) if kind else 0


def pick(needed):
    """The java.exe of the installed version closest to what's needed, and never older, or None. Close, because mods made
    for one Java may not work on a much newer one. Temurin goes before others, as the app keeps it up to date in its place."""
    found = [(j.major, 0, os.path.join(j.folder, "bin", "java.exe")) for j in installed()]
    for folder in os.environ.get("PATH", "").split(";"):
        path = os.path.join(folder.strip('"'), "java.exe")
        if os.path.isabs(path) and os.path.isfile(path) and not any(os.path.normcase(path) == os.path.normcase(p) for _, _, p in found):
            found.append((minecraft_new.java_major(path) or 0, 1, path))
    fits = [f for f in found if f[0] and f[0] >= needed]
    return min(fits, key=lambda f: f[:2])[2] if fits else None


def program(needed):
    """The java.exe for something that needs this version: the first one on the PATH, unless it's too old and there's
    another. None if there's no Java at all."""
    first_one = current()
    major = minecraft_new.java_major(first_one) if first_one else None
    if first_one and (not needed or major is None or major >= needed):
        return first_one
    return pick(needed) or first_one


def environment(server):
    """What to start a server's script with so that "java" in it is new enough, or None if it is already."""
    needed = needed_by(server)
    chosen = program(needed) if needed else None
    if not chosen or chosen == current():
        return None
    return {**os.environ, "PATH": os.path.dirname(chosen) + ";" + os.environ.get("PATH", "")}


# ---- what there is ----
def _get(path):
    try:
        with urllib.request.urlopen(urllib.request.Request(API + path, headers={"User-Agent": minecraft_new.AGENT}), timeout=30) as r:
            return json.loads(r.read(4 * 2 ** 20))
    except urllib.error.HTTPError as e:
        raise JavaError(f"Adoptium answered with error {e.code}. Try again later.")
    except (OSError, ValueError) as e:
        raise JavaError(f"Couldn't reach Adoptium, which makes this Java: {getattr(e, 'reason', None) or e}")


def latest(major, kind="JRE"):
    """The newest build of a Java version."""
    found = _get(f"/assets/latest/{int(major)}/hotspot?os=windows&architecture=x64&image_type={kind.lower()}&vendor=eclipse")
    try:
        b = found[0]
        m, version = b["binary"]["installer"], numbers(b["version"]["openjdk_version"])
        build = Build(version, label(version), m["link"], m["checksum"].lower(), int(m["size"]))
    except (IndexError, KeyError, TypeError, AttributeError):
        raise JavaError(f"Adoptium has no installer for Java {major} at the moment. Try again later.")
    if version[0] != int(major) or not re.fullmatch(r"[0-9a-f]{64}", build.sha256) or not re.fullmatch(
            rf"https://github\.com/adoptium/temurin{int(major)}-binaries/releases/download/[^/?#]+/[\w.+-]+\.msi", build.url):
        raise JavaError("Adoptium described this version in a way the app doesn't trust, so it wasn't downloaded.")
    return build


def wanted():
    """The Java version that the newest Minecraft needs."""
    return minecraft_new.vanilla_download(minecraft_new.vanilla_versions()[0][1])["java"]


# ---- changing it ----
def _setup(java, major, build, folder, report):
    """Downloads and checks the installer. Returns (its folder, what the administrator step has to do)."""
    work = tempfile.mkdtemp(prefix="server-manager-java-")
    try:
        msi = os.path.join(work, "java.msi")
        minecraft_new._download(build.url, msi, build.sha256, "sha256", build.size, report, f"Java {build.label} from Adoptium")
        report("Checking its signature…")
        try:
            steamcmd.check_signature(msi, SIGNER, "The download isn't signed by the Eclipse Foundation, so it wasn't run.")
        except steamcmd.SteamCmdError as e:
            raise JavaError(str(e))
        # The installer puts itself first on the PATH and opens .jar files, so an update only does what that version did before.
        features = ["FeatureMain"]
        if not java or _on_path(java.folder):
            features.append("FeatureEnvironment")
        if not java or is_current(java):
            features.append("FeatureJarFileRunWith")
        home = os.environ.get("JAVA_HOME") or ""
        if java and home and _within(os.path.join(home, "bin"), java.folder):
            features.append("FeatureJavaHome")
        return work, {"op": "java", "name": f"Java {major}", "msi": msi, "sha256": build.sha256, "folder": folder,
                      "features": features, "keep_order": bool(java)}
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def _finish(folder, build):
    refresh_path()
    if _version_in(folder) != build.version:
        raise JavaError("Java's installer said it was done, but the new version isn't there. Restart Windows, then look again.")


def install(major, report):
    """A Java version that isn't here yet. It becomes the one servers run."""
    if any(j.major == major for j in installed()):
        raise JavaError(f"Java {major} is already installed.")
    build = latest(major)
    folder = os.path.join(os.environ.get("ProgramW6432") or r"C:\Program Files", "Eclipse Adoptium", f"jre-{major}")
    if os.path.isdir(folder) and os.listdir(folder):
        raise JavaError(f"{folder} already has files in it, so nothing was installed.")
    work, op = _setup(None, major, build, folder, report)
    try:
        report("Installing it. Windows may ask for permission…")
        services.change([op])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _finish(folder, build)
    report(f"Java {build.label} is installed, and servers use it from now on. If one that runs as a Windows service doesn't start with "
           "it, restart Windows once.")


def running_on(java, servers):
    """(servers that run on this Java, names of other programs that do)"""
    pids, mine = {p.pid: p for p in users(java.folder)}, []
    for s in servers:
        p = s.process() if s.d.get("engine") == "minecraft" else None
        if p and p.pid in pids:
            mine.append(s)
            del pids[p.pid]
    return mine, sorted({f"{p.info['name']} (process {pid})" for pid, p in pids.items()})


def update(java, servers, report):
    """Puts the newest build of the same version in the same folder. The servers that run on it are stopped for that, and
    started again even if it fails."""
    build = latest(java.major, java.kind)
    if build.version <= java.version:
        report(f"Java {java.major} is already up to date.")
        return
    work, op = _setup(java, java.major, build, java.folder, report)
    try:
        mine, others = running_on(java, servers)
        if others:
            raise JavaError("Other programs are using this Java. Close them first: " + ", ".join(others))
        stopped = []
        try:
            for s in mine:
                report(f"Stopping {s.name}…")
                s.stop()
                stopped.append(s)
            report("Updating Java. Windows may ask for permission…")
            services.change([op])
            _finish(java.folder, build)
            report(f"Java {java.major} is now {build.label}.")
        finally:
            problems = []
            for s in stopped:
                report(f"Starting {s.name}…")
                try:
                    s.start()
                except Exception as e:
                    problems.append(f"{s.name} didn't start again: {e}")
            for text in problems:
                report(text)
        if problems:
            raise JavaError(" ".join(problems))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def use(java):
    """Makes it the one servers run, by putting it first on the PATH."""
    services.change([{"op": "java_first", "name": "Java", "folder": java.folder}])
    refresh_path()


# ---- the PATH ----
def _read_path(root, key):
    try:
        with winreg.OpenKey(root, key) as k:
            return winreg.QueryValueEx(k, "Path")
    except OSError:
        return "", winreg.REG_EXPAND_SZ


def _on_path(folder):
    own = os.path.normcase(os.path.join(folder, "bin"))
    return any(os.path.normcase(os.path.expandvars(p).rstrip("\\")) == own
               for p in _read_path(winreg.HKEY_LOCAL_MACHINE, ENVIRONMENT)[0].split(";"))


def refresh_path():
    """Takes over the PATH as it is now: a program keeps the one from when it was started."""
    new = []
    for root, key in ((winreg.HKEY_LOCAL_MACHINE, ENVIRONMENT), (winreg.HKEY_CURRENT_USER, "Environment")):
        new += [os.path.expandvars(p) for p in _read_path(root, key)[0].split(";") if p]
    if new:
        have = {os.path.normcase(p.rstrip("\\")) for p in new}
        new += [p for p in os.environ.get("PATH", "").split(";") if p and os.path.normcase(p.rstrip("\\")) not in have]
        os.environ["PATH"] = ";".join(new)


def reordered(path, before):
    """before, if path has the same folders in another order, or else None."""
    def folders(text):
        return sorted(os.path.normcase(p.rstrip("\\")) for p in text.split(";") if p)
    return before if path != before and folders(path) == folders(before) else None


def first(path, folder):
    """The PATH with this Java before the others."""
    own = os.path.join(folder, "bin")
    rest = [p for p in path.split(";") if os.path.normcase(p.rstrip("\\")) != os.path.normcase(own)]
    return ";".join([own] + rest)


# ---- with administrator rights, called by services.perform ----
def _write_path(value, kind):
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, ENVIRONMENT, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "Path", 0, kind, value)
    # Tells Explorer, so that programs it starts get the new one.
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, ctypes.c_wchar_p("Environment"), 2, 5000, None)


def perform(op):
    folder = os.path.normpath(op["folder"])
    if op["op"] == "java_first":
        if not os.path.isfile(os.path.join(folder, "bin", "java.exe")):
            raise services.ServiceError(f"There's no Java in {folder}.")
        value, kind = _read_path(winreg.HKEY_LOCAL_MACHINE, ENVIRONMENT)
        if value:
            _write_path(first(value, folder), kind)
        return
    if users(folder):
        raise services.ServiceError("A program started using this Java meanwhile, so nothing was changed. Try again.")
    before, kind = _read_path(winreg.HKEY_LOCAL_MACHINE, ENVIRONMENT)
    # The download is where any program can change it, so what's checked and run is a copy that only administrators can change.
    safe = tempfile.mkdtemp(prefix="server-manager-java-", dir=os.environ.get("ProgramW6432") or r"C:\Program Files")
    try:
        msi, log = os.path.join(safe, "java.msi"), os.path.join(safe, "java.log")
        shutil.copyfile(op["msi"], msi)
        with open(msi, "rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != op["sha256"]:
                raise services.ServiceError("The installer was changed after it was downloaded, so it wasn't run.")
        code = subprocess.run(command(op, msi, folder, log), stdin=subprocess.DEVNULL, creationflags=services.NO_WINDOW).returncode
        reason = _reason(log) if code else ""
    finally:
        shutil.rmtree(safe, ignore_errors=True)
    if op.get("keep_order"):
        old = reordered(_read_path(winreg.HKEY_LOCAL_MACHINE, ENVIRONMENT)[0], before)
        if old:
            _write_path(old, kind)
    if code == 3010:
        raise services.ServiceError("Java was installed, but Windows has to restart to finish it.")
    if code:
        raise services.ServiceError({1618: "Another program is being installed. Wait for it to finish, then try again."}.get(
            code, f"Java's installer failed with code {code}. {reason}").strip())


def command(op, msi, folder, log):
    """msiexec takes NAME="a value with spaces", which a list of arguments would quote the wrong way. The restart manager is
    off because it would end programs by itself."""
    features = [f for f in op["features"] if re.fullmatch(r"Feature\w+", f)]
    msiexec = os.path.join(os.environ["SystemRoot"], "System32", "msiexec.exe")
    if '"' in folder:
        raise services.ServiceError("That folder's name can't be used.")
    return (f'"{msiexec}" /i "{msi}" /qn /norestart /l* "{log}" ADDLOCAL={",".join(features)} INSTALLDIR="{folder}" '
            "ALLUSERS=1 MSIRESTARTMANAGERCONTROL=Disable REBOOT=ReallySuppress")


def _reason(log):
    try:
        with open(log, "rb") as f:
            text = f.read().decode("utf-16", "replace")
    except OSError:
        return ""
    found = re.findall(r"^(?:Error \d+\.|Product: .*? -- Error \d+\.)\s*(.+)$", text, re.M)
    return found[-1].strip()[:300] if found else ""
