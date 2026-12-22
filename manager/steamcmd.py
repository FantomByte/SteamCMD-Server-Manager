"""Installs, updates and runs SteamCMD."""
import glob
import io
import os
import re
import shutil
import subprocess
import threading
import urllib.request
import zipfile

import psutil

from . import cancel, settings

DOWNLOAD = "https://steamcdn-a.akamaihd.net/client/installer/steamcmd.zip"
VERSIONS = "https://client-update.steamstatic.com/steam_cmd_"  # + win32 or win64
MAX_DOWNLOAD = 50 * 2 ** 20
_lock = threading.RLock()  # held while this app uses SteamCMD, so a quick check and an update take turns


class SteamCmdError(Exception):
    pass


class Busy(SteamCmdError):
    pass


def find():
    """Where steamcmd.exe is, or where it would usually be."""
    chosen = settings.get("steamcmd")
    if chosen:
        return chosen
    usual = [os.path.join(p.mountpoint, "steamcmd", "steamcmd.exe") for p in psutil.disk_partitions() if "fixed" in p.opts]
    usual.append(shutil.which("steamcmd.exe"))
    return next((p for p in usual if p and os.path.isfile(p)), r"C:\steamcmd\steamcmd.exe")


def use(exe):
    """Remembers where steamcmd.exe is."""
    settings.put("steamcmd", os.path.normpath(exe))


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


def fetch(url, limit, site="Valve's download server"):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=15) as r:
            data = cancel.read(r, limit + 1)
    except OSError as e:
        raise SteamCmdError(f"Couldn't reach {site}: {getattr(e, 'reason', e)}")
    if len(data) > limit:
        raise SteamCmdError(f"{site} sent something unexpected. Nothing was changed.")
    return data


def latest_version(platform="win64"):
    version = _version(fetch(VERSIONS + platform, 2 ** 20).decode("utf-8", "replace"))
    if not version:
        raise SteamCmdError("Valve's download server didn't say which version is the latest.")
    return version


def check_free():
    with _lock:
        if any((p.info["name"] or "").lower() == "steamcmd.exe" for p in psutil.process_iter(["name"])):
            raise Busy("SteamCMD is already running. Wait for it to finish, then try again.")


def run(exe, args, report, progress=None):
    """Runs SteamCMD to the end, reporting each line it prints. It holds most of them back until it's done, so progress
    is told every few seconds how many bytes it has written."""
    with _lock:
        return _run(exe, args, report, progress)


def _run(exe, args, report, progress):
    check_free()
    p = subprocess.Popen([exe] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         cwd=os.path.dirname(exe), creationflags=subprocess.CREATE_NO_WINDOW, text=True,
                         encoding="utf-8", errors="replace")
    done = threading.Event()

    def watch():
        while not done.wait(2):
            try:
                progress(psutil.Process(p.pid).io_counters().write_bytes)
            except psutil.Error:
                return
    ended = []

    def end():
        ended.append(True)
        cancel.end_tree(p.pid)
    if progress:
        threading.Thread(target=watch, daemon=True).start()
    try:
        with cancel.stopping(end):
            for line in p.stdout:
                line = re.sub(r"\x1b\[[0-9;]*m", "", line).rstrip()
                if line:
                    report(line)
            code = p.wait()
    finally:
        done.set()
    if ended:
        raise cancel.Cancelled
    return code


def _read_vdf(text):
    """Valve's text format as nested dicts."""
    top = {}
    stack, key = [top], None
    for m in re.finditer(r'"((?:\\.|[^"\\])*)"|([{}])', text):
        word, brace = m.groups()
        if brace == "{":
            stack.append(stack[-1].setdefault(key, {}) if key is not None else {})
            key = None
        elif brace:
            if len(stack) == 1:
                break
            stack.pop()
            key = None
            if len(stack) == 1:
                break
        elif key is None:
            key = word
        else:
            stack[-1][key] = word
            key = None
    return top


def app_info(exe, apps):
    """{app id: everything Steam tells anyone about it}. Nothing is installed or changed."""
    if not os.path.isfile(exe):
        raise SteamCmdError(f"There's no SteamCMD at {exe}. Install it, or choose where it is, on the SteamCMD page.")
    args = ["+login", "anonymous", "+app_info_update", "1"]
    for app in apps:
        args += ["+app_info_print", str(app)]
    out = {}
    for _ in range(2):  # a freshly installed SteamCMD can come back empty the first time
        lines = []
        run(exe, args + ["+quit"], lines.append)
        for part in re.split(r"(?m)^AppID : (?=\d+)", "\n".join(lines))[1:]:
            app, _, rest = part.partition(",")
            tree = _read_vdf(rest[rest.find("\n"):]).get(app)
            if isinstance(tree, dict) and tree:
                out[int(app)] = tree
        if out:
            break
    return out


def latest_builds(exe, apps):
    """{app id: {branch: build}}, as Steam has them now."""
    out = {}
    for app, tree in app_info(exe, apps).items():
        branches = tree.get("depots", {}).get("branches", {}) if isinstance(tree.get("depots", {}), dict) else {}
        found = {name: b["buildid"] for name, b in branches.items() if isinstance(b, dict) and b.get("buildid")}
        if found:
            out[app] = found
    if not out:
        raise SteamCmdError("Steam didn't say which builds are the latest. Try again later.")
    return out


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
    check_signature(path, r"Valve\b", "The download isn't signed by Valve, so it wasn't run.")


def check_signature(path, signer_re, problem):
    """Raises SteamCmdError with the problem unless Windows trusts the file's signature and it's by that organization."""
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}  # PowerShell 7's breaks version 5
    env["CHECK_FILE"] = path
    script = ("$s = Get-AuthenticodeSignature -LiteralPath $env:CHECK_FILE; "
              "\"$($s.Status)|$($s.SignerCertificate.Subject)\"")
    powershell = os.path.join(os.environ["SystemRoot"], r"System32\WindowsPowerShell\v1.0\powershell.exe")
    out = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", script], env=env, text=True,
                         stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
                         creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()
    status, _, signer = out.partition("|")
    if status != "Valid" or not re.search(r'(^|, )O="?' + signer_re, signer):
        raise SteamCmdError(problem)


def install(folder, report):
    """Downloads SteamCMD into an empty or new folder, lets it set itself up, and starts using it."""
    check_free()
    settings.load()  # fail now rather than after the download
    if os.path.isdir(folder) and os.listdir(folder):
        raise SteamCmdError(f"{folder} already has files in it. Choose another folder.")
    report("Downloading SteamCMD from Valve…")
    try:
        with zipfile.ZipFile(io.BytesIO(fetch(DOWNLOAD, MAX_DOWNLOAD))) as z:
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
