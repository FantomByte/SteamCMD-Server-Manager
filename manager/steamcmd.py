"""Installs, updates and runs SteamCMD."""
import glob
import io
import json
import os
import re
import subprocess
import urllib.request
import zipfile

import psutil

from .configs import atomic_write

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS = os.path.join(BASE, "settings.json")
DOWNLOAD = "https://steamcdn-a.akamaihd.net/client/installer/steamcmd.zip"
VERSIONS = "https://client-update.steamstatic.com/steam_cmd_"  # + win32 or win64
MAX_DOWNLOAD = 50 * 2 ** 20


class SteamCmdError(Exception):
    pass


def _settings():
    try:
        with open(SETTINGS, encoding="utf-8-sig") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError:
        raise SteamCmdError("settings.json can't be read, because it isn't valid JSON. Fix or delete it first.")
    return data if isinstance(data, dict) else {}


def find():
    try:
        return _settings().get("steamcmd") or r"D:\steamcmd\steamcmd.exe"
    except (OSError, SteamCmdError):
        return r"D:\steamcmd\steamcmd.exe"


def use(exe):
    """Remembers where steamcmd.exe is."""
    data = _settings()
    data["steamcmd"] = os.path.normpath(exe)
    atomic_write(SETTINGS, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def _version(text):
    m = re.search(r'"version"\s+"(\d+)"', text)
    return int(m.group(1)) if m else 0


def installed_version(exe):
    """(version, platform), or None if it's missing or has never finished setting itself up.
    The version is the Unix time of the build."""
    if not os.path.isfile(exe):
        return None
    found = []
    # An older copy that moved from 32 to 64 bits still has both files; the newest is the one in use.
    for path in glob.glob(os.path.join(glob.escape(os.path.dirname(exe)), "package", "steam_cmd_win*.manifest")):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                found.append((_version(f.read()), os.path.basename(path)[len("steam_cmd_"):-len(".manifest")]))
        except OSError:
            pass
    return max(found, default=None)


def _get(url, limit):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=15) as r:
            data = r.read(limit + 1)
    except OSError as e:
        raise SteamCmdError(f"Couldn't reach Valve's download server: {getattr(e, 'reason', e)}")
    if len(data) > limit:
        raise SteamCmdError("Valve's download server sent something unexpected. Nothing was changed.")
    return data


def latest_version(platform="win64"):
    version = _version(_get(VERSIONS + platform, 2 ** 20).decode("utf-8", "replace"))
    if not version:
        raise SteamCmdError("Valve's download server didn't say which version is the latest.")
    return version


def check_free():
    if any((p.info["name"] or "").lower() == "steamcmd.exe" for p in psutil.process_iter(["name"])):
        raise SteamCmdError("SteamCMD is already running. Wait for it to finish, then try again.")


def run(exe, args, report):
    """Runs SteamCMD to the end, reporting each line it prints."""
    check_free()
    p = subprocess.Popen([exe] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         cwd=os.path.dirname(exe), creationflags=subprocess.CREATE_NO_WINDOW, text=True,
                         encoding="utf-8", errors="replace")
    for line in p.stdout:
        line = re.sub(r"\x1b\[[0-9;]*m", "", line).rstrip()
        if line:
            report(line)
    return p.wait()


def update(exe, report):
    """SteamCMD updates itself whenever it starts, so starting it is all it takes."""
    if not os.path.isfile(exe):
        raise SteamCmdError(f"There's no file at {exe}.")
    before = installed_version(exe)
    code = run(exe, ["+quit"], report)
    after = installed_version(exe)
    if not after:
        raise SteamCmdError(f"SteamCMD didn't finish setting itself up (exit code {code}). The output has the details.")
    try:
        latest = latest_version(after[1])
    except SteamCmdError:
        latest = 0  # it ran, which is what matters
    if after[0] < latest:
        raise SteamCmdError("SteamCMD ran, but it's still not the latest version. The output has the details.")
    report("SteamCMD was already up to date." if before == after else "SteamCMD is up to date.")


def target_folder(chosen):
    """Where an install into the chosen folder goes: straight in if it's empty, otherwise a new subfolder."""
    folder = os.path.normpath(chosen)
    if os.path.isdir(folder) and os.listdir(folder):
        folder = os.path.join(folder, "steamcmd")
    if not folder.isascii():
        raise SteamCmdError("SteamCMD doesn't work in a folder with accents or other special letters in its path. "
                            "Choose another one.")
    if os.path.isfile(folder) or os.path.isdir(folder) and os.listdir(folder):
        raise SteamCmdError(f"{folder} already has files in it. Choose another folder.")
    return folder


def _check_signature(path):
    """Only run what Valve signed."""
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}  # PowerShell 7's breaks version 5
    env["CHECK_FILE"] = path
    script = ("$s = Get-AuthenticodeSignature -LiteralPath $env:CHECK_FILE; "
              "\"$($s.Status)|$($s.SignerCertificate.Subject)\"")
    powershell = os.path.join(os.environ["SystemRoot"], r"System32\WindowsPowerShell\v1.0\powershell.exe")
    out = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", script], env=env, text=True,
                         stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
                         creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()
    status, _, signer = out.partition("|")
    if status != "Valid" or not re.search(r'(^|, )O="?Valve\b', signer):
        raise SteamCmdError("The download isn't signed by Valve, so it wasn't run.")


def install(folder, report):
    """Downloads SteamCMD into an empty or new folder, lets it set itself up, and starts using it."""
    check_free()
    _settings()  # fail now rather than after the download
    if os.path.isdir(folder) and os.listdir(folder):
        raise SteamCmdError(f"{folder} already has files in it. Choose another folder.")
    report("Downloading SteamCMD from Valve…")
    try:
        with zipfile.ZipFile(io.BytesIO(_get(DOWNLOAD, MAX_DOWNLOAD))) as z:
            if z.getinfo("steamcmd.exe").file_size > MAX_DOWNLOAD:
                raise ValueError
            program = z.read("steamcmd.exe")
    except (zipfile.BadZipFile, KeyError, ValueError):
        raise SteamCmdError("The download wasn't a SteamCMD package. Nothing was installed.")
    exe, existed = os.path.join(folder, "steamcmd.exe"), os.path.isdir(folder)
    try:
        os.makedirs(folder, exist_ok=True)
        with open(exe, "wb") as f:
            f.write(program)
    except OSError as e:
        raise SteamCmdError(f"Couldn't write to {folder}: {e.strerror}. Choose a folder you can write to.")
    try:
        _check_signature(exe)
    except Exception:
        os.remove(exe)
        if not existed:
            os.rmdir(folder)
        raise
    report("Setting it up. SteamCMD downloads the rest of itself now…")
    use(exe)  # if setting up fails, Update can finish it
    update(exe, report)
