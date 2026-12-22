"""Finds and downloads a modpack's server files on CurseForge, through its official API.

That needs a free key, which each person gets for themselves at console.curseforge.com. It's kept in a file of its own with
the app's data, and only ever sent to api.curseforge.com. Without one, people download the file in their browser."""
import collections
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from . import cancel, paths
from .configs import atomic_write

API = "https://api.curseforge.com/v1/"
KEY_FILE = os.path.join(paths.DATA, "secrets", "curseforge.key")
MINECRAFT, MODPACKS = 432, 4471
HOSTS = (".forgecdn.net", ".curseforge.com")
MAX_SIZE = 6 * 2 ** 30
Pack = collections.namedtuple("Pack", "file_id version name size url sha1 page")


class Error(Exception):
    pass


def key():
    try:
        with open(KEY_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def save_key(text):
    text = "".join(text.split())
    if not text:
        if os.path.exists(KEY_FILE):
            os.remove(KEY_FILE)
        return
    os.makedirs(os.path.dirname(KEY_FILE), exist_ok=True)
    atomic_write(KEY_FILE, text.encode("utf-8"))


def slug(address):
    """The pack's short name from the address of its page, or ""."""
    m = re.search(r"curseforge\.com/minecraft/modpacks/([\w-]+)", address)
    return m.group(1).lower() if m else ""


def page(name):
    return f"https://www.curseforge.com/minecraft/modpacks/{name}/files/all?showAlphaFiles=hide"


class _SameSite(urllib.request.HTTPRedirectHandler):
    """Follows a download only to CurseForge's own servers."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_address(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # the key goes nowhere else


def _check_address(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not ("." + (parts.hostname or "")).endswith(HOSTS):
        raise Error("CurseForge pointed to a download on another site, so it wasn't used.")


def _ask(path, **query):
    if not key():
        raise Error("Enter your CurseForge API key first.")
    request = urllib.request.Request(API + path + ("?" + urllib.parse.urlencode(query) if query else ""),
                                     headers={"x-api-key": key(), "Accept": "application/json", "User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=20) as r:
            return json.loads(r.read(20 * 2 ** 20))["data"]
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise Error("CurseForge didn't accept the API key. Check it, or make a new one at console.curseforge.com.")
        raise Error(f"CurseForge answered with error {e.code}. Try again later.")
    except OSError as e:
        raise Error(f"Couldn't reach CurseForge: {getattr(e, 'reason', e)}")
    except (ValueError, KeyError, TypeError):
        raise Error("CurseForge sent something unexpected. Try again later.")


def version_in(name):
    """The version in a file's name, such as 0.17.0-beta from ServerFiles-0.17.0-beta.zip."""
    m = re.search(r"(?<![\d.])v?(\d+(?:\.\d+)+(?:-(?:alpha|beta|rc|pre)[\d.]*)?)", re.sub(r"\.zip$", "", name, flags=re.I), re.I)
    return m.group(1) if m else ""


def logo(name):
    """The address of the pack's logo on CurseForge, or ""."""
    found = [m for m in _ask("mods/search", gameId=MINECRAFT, classId=MODPACKS, slug=name) if m.get("slug") == name]
    picture = (found[0].get("logo") or {}) if found else {}
    return picture.get("thumbnailUrl") or picture.get("url") or ""


def latest(name):
    """The newest server files of the pack with this short name."""
    found = [m for m in _ask("mods/search", gameId=MINECRAFT, classId=MODPACKS, slug=name) if m.get("slug") == name]
    if not found:
        raise Error("CurseForge has no modpack at that address.")
    project = int(found[0]["id"])
    files = [f for f in _ask(f"mods/{project}/files", pageSize=50) if f.get("isAvailable", True) and f.get("serverPackFileId")]
    files = [f for f in files if f.get("releaseType") == 1] or files
    if not files:
        raise Error("This pack has no server files on CurseForge.")
    main = max(files, key=lambda f: f.get("fileDate") or "")
    f = _ask(f"mods/{project}/files/{int(main['serverPackFileId'])}")
    sha1 = next((h["value"].lower() for h in f.get("hashes", []) if h.get("algo") == 1), "")
    return Pack(int(f["id"]), version_in(f["fileName"]) or version_in(main.get("displayName", "")) or f["fileName"], f["fileName"],
                int(f.get("fileLength") or 0), f.get("downloadUrl") or "", sha1,
                f"https://www.curseforge.com/minecraft/modpacks/{name}/files/{int(f['id'])}")


def download(pack, folder, report=lambda _: None):
    """Downloads the files into folder and checks them. Returns the path."""
    if not pack.url:
        raise Error("This pack's makers only allow downloads in a browser. Open its page, download the server files, and "
                    "choose the zip here.")
    if not pack.sha1:
        raise Error("CurseForge gave no checksum for the download, so it can't be checked. Download it in your browser instead.")
    _check_address(pack.url)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, re.sub(r"[^\w.() +-]", "_", os.path.basename(pack.name)).strip(". ") or "server.zip")
    part, done, digest, shown = path + ".part", 0, hashlib.sha1(), -1
    url = urllib.parse.quote(pack.url, safe=":/?&=%+")
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.build_opener(_SameSite).open(request, timeout=60) as r, open(part, "wb") as f:
            while True:
                cancel.check()
                chunk = r.read(2 ** 20)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_SIZE:
                    raise Error("The download is far bigger than expected, so it was stopped.")
                digest.update(chunk)
                f.write(chunk)
                mb = done // (25 * 2 ** 20) * 25
                if mb != shown:
                    shown = mb
                    report(f"\rDownloading {pack.name}: {mb} MB" + (f" of {pack.size / 2 ** 20:.0f} MB" if pack.size else ""))
        if digest.hexdigest() != pack.sha1:
            raise Error("The download was damaged: it doesn't match CurseForge's checksum. Try again.")
        os.replace(part, path)
    except OSError as e:
        raise Error(f"The download didn't finish: {getattr(e, 'reason', None) or e}")
    finally:
        if os.path.exists(part):
            os.remove(part)
    return path
