"""The program a game needs before it can load mods: UE4SS, BepInEx, Satisfactory Mod Loader and so on.

A definition's "mods" part says which one, where it comes from and where it goes. UE4SS has its own module. The others are
packages that get unpacked over a folder of the server. What was there is copied to the server's backups first, and your own
mods and settings are never replaced."""
import datetime
import fnmatch
import glob
import hashlib
import io
import json
import os
import re
import shutil
import urllib.error
import urllib.request
import zipfile

from . import cancel, other, services, ue4ss, updates
from .configs import atomic_write

Error, Release = ue4ss.Ue4ssError, updates.Release
MARK = "server-manager.json"  # which release the app installed, and its files
LIMIT, UNPACKED_LIMIT = 400 * 2 ** 20, 2 ** 31
FICSIT = "https://api.ficsit.app"


# ---- downloads ----
def ask_json(url, data=None, site="The site"):
    request = urllib.request.Request(url, data=data and json.dumps(data).encode(), headers={
        "User-Agent": "SteamCMD-Server-Manager", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as r:
            return json.loads(r.read(20 * 2 ** 20))
    except urllib.error.HTTPError as e:
        raise Error(f"{site} doesn't have that." if e.code == 404 else
                    f"{site} couldn't answer right now (error {e.code}). Try again later.")
    except (OSError, ValueError) as e:
        raise Error(f"Couldn't reach {site}: {getattr(e, 'reason', e)}")


def download(release, report, name):
    report(f"Downloading {name} {release.version}…")
    try:
        with updates._open(release.url) as r:
            data = cancel.read(r, LIMIT + 1)
    except OSError as e:
        raise Error(f"The download didn't finish: {getattr(e, 'reason', None) or e}")
    if len(data) > LIMIT or release.sha256 and hashlib.sha256(data).hexdigest() != release.sha256:
        raise Error("The download doesn't match the release, so it wasn't used. Try again later.")
    return data


def unpack(data, folder):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            files = [i for i in z.infolist() if not i.is_dir() and not i.filename.endswith("\\")]
            if sum(i.file_size for i in files) > UNPACKED_LIMIT:
                raise Error("The download is far larger than expected, so it wasn't installed.")
            for info in files:
                name = info.filename.replace("\\", "/")
                path = os.path.normpath(os.path.join(folder, *name.split("/")))
                if not path.startswith(os.path.normpath(folder) + os.sep) or ":" in name:
                    raise Error("The download has unsafe file names, so it wasn't installed.")
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with z.open(info) as src, open(path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    except zipfile.BadZipFile:
        raise Error("The download was damaged. Try again.")


def thunderstore_release(owner, name):
    """(release, [dependencies]) of a Thunderstore package. Thunderstore doesn't publish checksums."""
    data = ask_json(f"https://thunderstore.io/api/experimental/package/{owner}/{name}/", site="Thunderstore")
    latest = data.get("latest") or {}
    url = latest.get("download_url") or ""
    if not url.startswith("https://thunderstore.io/package/download/"):
        raise Error("Thunderstore has no download for it.")
    return Release(latest["version_number"], "", url, None, 0), latest.get("dependencies") or []


def ficsit_release(server, reference, sml=None):
    """(release, {mod it needs: versions that will do}) for the newest one that fits this Satisfactory server."""
    query = ("query($r: ModReference!) { mod: getModByReference(modReference: $r) { name versions(filter: {limit: 40}) { version "
             "stability game_version dependencies { mod_id condition optional } targets { targetName link size hash } } } }")
    data = ask_json(FICSIT + "/v2/query", {"query": query, "variables": {"r": reference}}, "ficsit.app")
    mod = (data.get("data") or {}).get("mod")
    if not mod:
        raise Error(f"ficsit.app has no mod called {reference}.")
    build, found = game_version(server), []
    for v in mod["versions"]:
        target = next((t for t in v["targets"] if t["targetName"] == "WindowsServer"), None)
        needs = {d["mod_id"]: d["condition"] for d in v["dependencies"] if not d["optional"]}
        if (target and re.fullmatch("[0-9a-f]{64}", target["hash"] or "") and (not build or fits(build, v["game_version"]))
                and (not sml or fits(sml, needs.get("SML", "*")))):
            found.append((v["stability"], Release(v["version"], "", FICSIT + target["link"], target["hash"], target["size"]), needs))
    for wanted in ("release", "beta"):  # some mods never call anything a release
        for stability, release, needs in found:
            if stability == wanted:
                return release, needs
    raise Error(f"{mod['name']} has no version for Windows servers that fits this version of the game.")


def game_version(server):
    """The game's own build number, which Satisfactory mods say they need."""
    for path in glob.glob(os.path.join(glob.escape(server.dir), "Engine", "Binaries", "Win64", "*Server*.version")):
        try:
            with open(path, encoding="utf-8") as f:
                number = json.load(f).get("Changelist")
            if number:
                return str(number)
        except (OSError, ValueError, AttributeError):
            pass
    return None


def numbers(version):
    return tuple(int(n) for n in re.findall(r"\d+", (version or "").split("-")[0].split("+")[0])[:4])


def fits(version, condition):
    """Whether a version meets a condition such as "^3.12.1" or ">=1.0 <2.0"."""
    have = (numbers(version) + (0, 0, 0))[:3]
    for option in (condition or "*").split("||"):
        ok = True
        for sign, wanted in re.findall(r"(\^|~|>=|<=|>|<|=)?\s*v?([\dxX*][\w.*+-]*)", option):
            if wanted[0] in "xX*":
                continue
            want = (numbers(wanted) + (0, 0, 0))[:3]
            if sign == "^":
                first = next((i for i, n in enumerate(want) if n), 2)
                ok = ok and have >= want and have[:first + 1] == want[:first + 1]
            elif sign == "~":
                ok = ok and have >= want and have[:2] == want[:2]
            else:
                ok = ok and {">=": have >= want, "<=": have <= want, ">": have > want, "<": have < want}.get(sign, have == want)
        if ok:
            return True
    return False


# ---- files ----
def sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def copy(source, to):
    os.makedirs(os.path.dirname(to), exist_ok=True)
    (shutil.copytree if os.path.isdir(source) else shutil.copy2)(source, to)


def delete(path):
    if os.path.isdir(path):
        shutil.rmtree(path)
    elif os.path.exists(path):
        os.remove(path)


def tree(folder):
    """Every file in a folder, relative to it."""
    return [os.path.relpath(os.path.join(r, f), folder) for r, _, files in os.walk(folder) for f in files]


def backup_folder(server, what):
    return os.path.join(server.backups, f"{datetime.datetime.now():%Y-%m-%d_%H-%M-%S-%f}_{what}")


def new_folder(server):
    """An empty place to unpack to. A longer name can make paths too long for Windows."""
    path = os.path.join(server.dir, ".new")
    if os.path.isdir(path):
        shutil.rmtree(path)  # left by an attempt that was cut off
    return path


def safely(base, names, backup, work):
    """Copies these things to a backup, does the work, and puts them back if it fails. Returns the backup, if there is one."""
    there = [n for n in names if os.path.exists(os.path.join(base, n))]
    for n in there:
        copy(os.path.join(base, n), os.path.join(backup, n))
    try:
        work()
    except OSError as e:
        why = e.strerror or e
        try:
            for n in names:
                delete(os.path.join(base, n))
            for n in there:
                copy(os.path.join(backup, n), os.path.join(base, n))
        except OSError:
            raise Error(f"Files couldn't be replaced ({why}), and not everything could be put back. The previous files are in {backup}")
        raise Error(f"Files couldn't be replaced, so the previous ones were put back: {why}")
    return backup if there else None


# ---- the tools ----
class Ue4ss:
    def __init__(self, server):
        self.server, self.name = server, "UE4SS"

    def state(self):
        return ue4ss.state(self.server)

    def latest(self):
        return ue4ss.latest(self.server)

    def install(self, release, report):
        return ue4ss.install(self.server, release, report)

    def turn(self, on):
        ue4ss.turn(self.server, on)


class Package:
    """A tool that gets unpacked over a folder of the server."""

    def __init__(self, server):
        self.server, self.spec = server, server.d["mods"]
        self.name = self.spec["name"]
        self.base = os.path.join(server.dir, self.spec.get("folder", ""))

    def _at(self, relative):
        """Where a file is, also while the tool is turned off by having a file or folder renamed."""
        path, switch = os.path.join(self.server.dir, relative), self.spec["switch"]
        if not os.path.exists(path) and (relative + os.sep).startswith(switch + os.sep):
            return os.path.join(self.server.dir, switch + ".off" + relative[len(switch):])
        return path

    def _mark(self):
        return os.path.join(os.path.dirname(self._at(self.spec["check"])), MARK)

    def _read_mark(self):
        try:
            with open(self._mark(), encoding="utf-8") as f:
                mark = json.load(f)
            return mark if isinstance(mark.get("files"), dict) else {}
        except (OSError, ValueError, AttributeError):
            return {}

    def state(self):
        check = self._at(self.spec["check"])
        out = {"installed": os.path.isfile(check), "on": False, "version": None, "about": "", "problem": ""}
        if not out["installed"]:
            return out
        out["on"] = os.path.exists(os.path.join(self.server.dir, self.spec["switch"]))
        try:
            mark = self._read_mark()
            if mark and mark["check"] == sha(check):
                out["version"] = mark["version"]
        except (OSError, KeyError):
            pass
        told = self.spec.get("version_in")
        if told and not out["version"]:
            try:
                with open(self._at(told["file"]), encoding="utf-8", errors="replace") as f:
                    m = re.search(told["pattern"], f.read(2 ** 20))
                out["about"] = m.group(1) if m else ""
            except OSError:
                pass
        return out

    def latest(self):
        if self.spec["source"] == "ficsit":
            return ficsit_release(self.server, self.spec["package"])[0]
        if self.spec["source"] == "thunderstore":
            return thunderstore_release(*self.spec["package"].split("/"))[0]
        return ue4ss.latest(self.server)  # GitHub

    def _may_change(self):
        if self.server.process():
            raise Error(f"Stop the server before changing {self.name}.")
        if self.spec.get("program") and self.server.find_service(services.list_services()):
            raise Error(f"{self.name} is a server program of its own, and the Windows service runs the normal one. Remove the "
                        "service first, on the Service tab, and create it again afterwards.")

    def turn(self, on):
        self._may_change()
        switch = os.path.join(self.server.dir, self.spec["switch"])
        here, there = (switch + ".off", switch) if on else (switch, switch + ".off")
        if os.path.exists(here):
            if os.path.exists(there):
                raise Error(f"Both {here} and {there} exist. Remove the one you don't need first.")
            os.rename(here, there)

    def install(self, release, report):
        """The server has to be stopped. Returns the backup's folder, or None."""
        self._may_change()
        if not os.path.isdir(self.server.dir):
            raise Error(f"There's no folder {self.server.dir}. Install the server first.")
        before = self.state()
        data = download(release, report, self.name)
        off = before["installed"] and not before["on"]
        if off:
            self.turn(True)
        try:
            backup = self._install(release, data, report)
        finally:
            if off:
                self.turn(False)
        report(f"{self.name} {release.version} is installed." + (" It's still turned off." if off else ""))
        return backup

    def _install(self, release, data, report):
        fresh = new_folder(self.server)
        try:
            report("Unpacking…")
            unpack(data, fresh)
            root = min((os.path.dirname(f) for f in tree(fresh) if os.path.basename(f).lower() == self.spec["root"].lower()),
                       key=len, default=None)
            check = os.path.relpath(os.path.join(self.server.dir, self.spec["check"]), self.base)
            source = os.path.join(fresh, root or "")
            if root is None or not os.path.isfile(os.path.join(source, check)):
                raise Error(f"The {self.name} release is laid out in a way this app doesn't know, so it wasn't installed.")
            lacking = self.spec.get("program") and other.missing_dotnet(os.path.join(source, self.spec["root"]))
            if lacking:
                raise Error(lacking)
            new = [f for f in tree(source) if not any(fnmatch.fnmatch(f, p) for p in self.spec.get("skip", []))]
            came = self._read_mark().get("files", {})
            whole = self.spec.get("whole") and os.path.isdir(self.base)  # the folder holds nothing but the tool
            replace = os.listdir(self.base) if whole else self.spec.get("replace", [])

            def keep(f):
                return any(fnmatch.fnmatch(f, p) for p in self.spec.get("keep", []))

            def work():
                report("Putting the new version in place…")
                for place in replace:
                    delete(os.path.join(self.base, place))
                for f, was in came.items():
                    path = os.path.join(self.base, f)
                    if f not in new and not keep(f) and os.path.isfile(path) and sha(path) == was:
                        os.remove(path)  # came with the version before, and isn't needed any more
                for f in new:
                    path = os.path.join(self.base, f)
                    if not (keep(f) and os.path.exists(path)):
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        shutil.copyfile(os.path.join(source, f), path)
                done = {"version": release.version, "check": sha(os.path.join(self.base, check)),
                        "files": {f: sha(os.path.join(source, f)) for f in new}}
                atomic_write(self._mark(), json.dumps(done).encode())
            report("Backing up what's there now…")
            names = sorted({f.split(os.sep)[0] for f in [*new, *replace, *came]})
            os.makedirs(self.base, exist_ok=True)
            return safely(self.base, names, backup_folder(self.server, "mods"), work)
        finally:
            shutil.rmtree(fresh, ignore_errors=True)


def tool(server):
    """The mod tool of this server's game, or None if it needs none."""
    kind = server.d.get("mods", {}).get("tool")
    return {"ue4ss": Ue4ss, "package": Package}[kind](server) if kind else None
