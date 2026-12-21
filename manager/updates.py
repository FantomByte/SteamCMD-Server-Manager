"""Updates this app from its GitHub releases. Only the .exe can replace itself; from source, it only tells."""
import collections
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from . import __version__, paths

REPO = "FantomByte/SteamCMD-Server-Manager"
ASSET = "SteamCMD-Server-Manager.exe"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOADS = f"https://github.com/{REPO}/releases/download/"
PAGE = f"https://github.com/{REPO}/releases/latest"
LIMIT = 300 * 2 ** 20
NO_WINDOW = 0x08000000

Release = collections.namedtuple("Release", "version notes url sha256 size")


class UpdateError(Exception):
    pass


def numbers(version):
    """(1, 2, 3) for "v1.2.3", or None."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", version or "")
    return tuple(map(int, m.groups())) if m else None


def _open(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "SteamCMD-Server-Manager"}),
                                  timeout=20)


def check():
    """The newest release if it's newer than this version, or None."""
    try:
        with _open(LATEST) as r:
            data = json.loads(r.read(2 ** 20))
    except urllib.error.HTTPError as e:
        raise UpdateError("No releases could be found on GitHub. They may not be public." if e.code == 404 else
                          f"GitHub couldn't answer right now (error {e.code}). Try again later.")
    except (OSError, ValueError) as e:
        raise UpdateError(f"Couldn't reach GitHub: {getattr(e, 'reason', e)}")
    version = numbers(data.get("tag_name"))
    if not version or version <= numbers(__version__):
        return None
    asset = next((a for a in data.get("assets", []) if a.get("name") == ASSET), {})
    digest = re.fullmatch(r"sha256:([0-9a-f]{64})", asset.get("digest") or "")
    url = asset.get("browser_download_url") or ""
    if not digest or not url.startswith(DOWNLOADS):
        raise UpdateError("There's a newer release, but it has no download this app can check. See the release page.")
    return Release(".".join(map(str, version)), data.get("body") or "", url, digest.group(1), asset.get("size") or 0)


def _beside(exe, word):
    return f"{os.path.splitext(exe)[0]}.{word}.exe"


def fresh_environment():
    """For starting another copy of the .exe that mustn't share this one's unpacked files."""
    return {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}


def download(release, report, exe=None):
    """Downloads a release next to the running .exe and makes sure it's intact and works. Returns its path."""
    new = _beside(exe or sys.executable, "new")
    digest, got = hashlib.sha256(), 0
    try:
        with open(new, "wb") as f:
            try:
                with _open(release.url) as r:
                    while chunk := r.read(2 ** 18):
                        got += len(chunk)
                        if got > LIMIT:
                            raise UpdateError("The download is far larger than expected, so it was stopped.")
                        f.write(chunk)
                        digest.update(chunk)
                        report(f"Downloading: {got / 2 ** 20:.0f} of {release.size / 2 ** 20:.0f} MB")
            except OSError as e:
                raise UpdateError(f"The download didn't finish: {getattr(e, 'reason', None) or e}")
        if digest.hexdigest() != release.sha256:
            raise UpdateError("The download doesn't match the release, so it wasn't used. Try again later.")
        report("Checking that it works…")
        _try_out(new, release.version)
    except BaseException as e:
        _remove(new)
        if isinstance(e, OSError):
            raise UpdateError(f"Couldn't write to {os.path.dirname(new)}: {e.strerror}. Move the app to a folder you can "
                              "write to, or download the new version yourself.")
        raise
    return new


def _try_out(exe, version):
    fd, report = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    try:
        code = subprocess.run([exe, "--self-test", report], env=fresh_environment(), stdin=subprocess.DEVNULL,
                              creationflags=NO_WINDOW, timeout=120).returncode
        with open(report, encoding="utf-8") as f:
            found = json.loads(f.read() or "{}").get("version")
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise UpdateError(f"The new version didn't start on this PC, so it wasn't used: {e}")
    finally:
        _remove(report)
    if code or found != version:
        raise UpdateError("The new version didn't pass its own check on this PC, so it wasn't used.")


def swap(new, exe=None):
    """Puts the new .exe in place of the running one, which Windows allows to be renamed but not replaced."""
    exe = exe or sys.executable
    old = _beside(exe, "old")
    try:
        os.replace(exe, old)
        try:
            os.replace(new, exe)
        except OSError:
            os.replace(old, exe)
            raise
    except OSError as e:
        _remove(new)
        raise UpdateError(f"Couldn't replace {exe}: {e.strerror}. The current version is still in place.")


def restart():
    subprocess.Popen([sys.executable, *paths.arguments("--replacing")], env=fresh_environment(),
                     cwd=os.path.dirname(sys.executable))


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        return not os.path.exists(path)
    return True


def clean_up(exe=None, tries=20):
    """Deletes the previous version, once it has finished closing."""
    for _ in range(tries):
        if _remove(_beside(exe or sys.executable, "old")):
            return
        time.sleep(1)


def can_update():
    return paths.FROZEN
