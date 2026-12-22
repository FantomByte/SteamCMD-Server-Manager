"""Minecraft servers with a mod loader: creating one with NeoForge, Forge or Fabric, and updating the loader.

Each loader has an installer that makes the server's files. It's downloaded from the loader's own site, checked against the
checksum there, and run in a folder of its own, so a running server isn't touched until everything is ready. An update stays
on the same Minecraft version, because mods are made for one. The old loader's files stay, so it can go back.

The loader of a modpack belongs to the pack and is updated with it (modpack.py)."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile

from . import cancel, minecraft_new, modrinth, paper
from .configs import atomic_write
from .servers import ServerError

NAMES = {"neoforge": "NeoForge", "fabric": "Fabric", "forge": "Forge"}
NEOFORGE = "https://maven.neoforged.net/releases/net/neoforged/neoforge"
NEOFORGE_LIST = "https://maven.neoforged.net/api/maven/versions/releases/net/neoforged/neoforge"
FORGE = "https://maven.minecraftforge.net/net/minecraftforge/forge"
FORGE_BEST = "https://files.minecraftforge.net/net/minecraftforge/forge/promotions_slim.json"
FABRIC, FABRIC_META = "https://maven.fabricmc.net/net/fabricmc/fabric-installer", "https://meta.fabricmc.net/v2/versions"
PLACES = {"neoforge": "net/neoforged/neoforge", "forge": "net/minecraftforge/forge"}
VERSION = re.compile(r"[\w.+-]{1,60}")
STAGE, MARK = ".loader-new", ".server-manager-loader.json"
LAUNCH = "fabric-server-launch.jar"
LIMIT = 200 * 2 ** 20


class LoaderError(ServerError):
    pass


# ---- what there is ----
def _get(url, limit=16 * 2 ** 20):
    site = url.split("/")[2]
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": minecraft_new.AGENT}), timeout=60) as r:
            data = cancel.read(r, limit + 1)
    except urllib.error.HTTPError as e:
        raise LoaderError(f"{site} answered with error {e.code}. Try again later.")
    except OSError as e:
        raise LoaderError(f"Couldn't reach {site}: {getattr(e, 'reason', None) or e}")
    if len(data) > limit:
        raise LoaderError(f"{site} sent something unexpected.")
    return data


def _json(url):
    try:
        return json.loads(_get(url))
    except ValueError:
        raise LoaderError(f"{url.split('/')[2]} sent something unexpected. Try again later.")


def numbers(version):
    """For sorting. A beta comes before the finished version with the same numbers."""
    return [int(n) for n in re.findall(r"\d+", version.split("-beta")[0])], "beta" not in version


def neoforge_minecraft(version):
    """The Minecraft version a NeoForge version is for, or None: 21.1.5 is for 1.21.1, and 26.1.2.30 for 26.1.2."""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?(?:-beta)?", version)
    if not m or int(m.group(1)) < 20 or (int(m.group(1)) >= 26) != bool(m.group(4)):
        return None
    a, b, c, d = m.groups()
    parts = [a, b] + ([c] if c != "0" else []) if d else ["1", a] + ([b] if b != "0" else [])
    return ".".join(parts)


def _neoforge():
    out = {}
    for v in _json(NEOFORGE_LIST).get("versions") or []:
        mc = neoforge_minecraft(v)
        if mc:
            out.setdefault(mc, []).append(v)
    return out


def _forge():
    out = {}
    for mc, v in re.findall(r"<version>(\d[\d.]*)-(\d[\d.]*)</version>", _get(FORGE + "/maven-metadata.xml").decode("utf-8", "replace")):
        if int(v.split(".")[0]) >= 37:  # older ones start in another way
            out.setdefault(mc, []).append(v)
    return out


def versions(loader):
    """(the Minecraft versions it's made for, newest first; the newest with a finished version)."""
    if loader == "fabric":
        found = [g["version"] for g in _json(FABRIC_META + "/game") if g.get("stable")]
        return found, found[0] if found else ""
    all_ = _neoforge() if loader == "neoforge" else _forge()
    found = sorted(all_, key=numbers, reverse=True)
    done = [mc for mc in found if any("beta" not in v for v in all_[mc])]
    if loader == "forge":  # it marks the ones that have proven themselves
        good = _json(FORGE_BEST).get("promos") or {}
        done = [mc for mc in found if f"{mc}-recommended" in good] or done
    return found, (done or found or [""])[0]


def builds(loader, minecraft):
    """Its versions for a Minecraft version, newest first. Test versions are only listed if there's nothing else."""
    if loader == "fabric":
        return [v["version"] for v in _json(FABRIC_META + "/loader") if "beta" not in v["version"] and "+build" not in v["version"]]
    found = sorted((_neoforge() if loader == "neoforge" else _forge()).get(minecraft, []), key=numbers, reverse=True)
    return [v for v in found if "beta" not in v] or found


def best(loader, minecraft):
    """The version for a new server."""
    if loader == "forge":
        good = (_json(FORGE_BEST).get("promos") or {}).get(f"{minecraft}-recommended")
        if good:
            return good
    found = builds(loader, minecraft)
    if not found:
        raise LoaderError(f"{NAMES[loader]} has no version for Minecraft {minecraft}.")
    return found[0]


# ---- running an installer ----
def _installer(loader, minecraft, version):
    if loader == "neoforge":
        return f"{NEOFORGE}/{version}/neoforge-{version}-installer.jar"
    if loader == "forge":
        return f"{FORGE}/{minecraft}-{version}/forge-{minecraft}-{version}-installer.jar"
    found = _json(FABRIC_META + "/installer")
    tool = next((v["version"] for v in found if v.get("stable")), "")
    if not VERSION.fullmatch(tool):
        raise LoaderError("Fabric's site doesn't say which installer to use. Try again later.")
    return f"{FABRIC}/{tool}/fabric-installer-{tool}.jar"


def _arguments(loader, minecraft, version):
    """win_args.txt of this version, relative to the server's folder."""
    full = version if loader == "neoforge" else f"{minecraft}-{version}"
    return f"libraries/{PLACES[loader]}/{full}/win_args.txt"


def _needs(loader, minecraft, version, folder):
    """The files this version starts from, relative to the server's folder. Newer Forge versions also run a jar there."""
    args = _arguments(loader, minecraft, version)
    try:
        with open(os.path.join(folder, args), encoding="utf-8", errors="replace") as f:
            jar = re.search(r"(?<!\S)-jar\s+([\w.+-]+\.jar)(?!\S)", f.read())
    except OSError:
        jar = None
    return [args] + ([jar.group(1)] if jar else [])


def install(loader, minecraft, version, folder, report):
    """Makes the loader's files in a folder. It gets Minecraft itself from Mojang."""
    from . import java as javas
    if not VERSION.fullmatch(version) or not re.fullmatch(r"[\d.]{1,20}", minecraft):
        raise LoaderError("That isn't a version the app can install.")
    java, url, name = javas.program(javas.needed_for(minecraft)), _installer(loader, minecraft, version), NAMES[loader]
    if not java:
        raise LoaderError("Java isn't installed, or Windows can't find it. Install it under Settings, Java.")
    report(f"Downloading {name} {version} from {url.split('/')[2]}…")
    wanted = _get(url + ".sha256", 1000).decode("ascii", "replace").split()
    data = _get(url, LIMIT)
    if not wanted or hashlib.sha256(data).hexdigest() != wanted[0].lower():
        raise LoaderError(f"The download of {name} didn't match its checksum, so it wasn't used. Try again later.")
    os.makedirs(folder, exist_ok=True)
    work = tempfile.mkdtemp(prefix="installer-", dir=folder)
    try:
        jar = os.path.join(work, "installer.jar")
        with open(jar, "wb") as f:
            f.write(data)
        how = (["server", "-dir", folder, "-mcversion", minecraft, "-loader", version, "-downloadMinecraft"] if loader == "fabric"
               else ["--installServer", folder])
        report(f"Installing {name} {version}. This takes a minute or two…")
        try:
            r = cancel.run([java, "-jar", jar, *how], cwd=work, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               errors="replace", timeout=1800, creationflags=minecraft_new.NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise LoaderError(f"{name}'s installer didn't finish: {e}")
        made = [LAUNCH, "server.jar"] if loader == "fabric" else _needs(loader, minecraft, version, folder)
        if r.returncode or not all(os.path.isfile(os.path.join(folder, p)) for p in made):
            lines = [x for x in (r.stdout + r.stderr).splitlines() if x.strip()]
            raise LoaderError(f"{name}'s installer failed. It said: " + " ".join(lines[-3:])[-400:])
    finally:
        shutil.rmtree(work, ignore_errors=True)


def create(loader, folder, minecraft, memory_gb, report):
    """A new server's files, in an empty folder. Returns the name of its start script."""
    address = dict(minecraft_new.vanilla_versions()).get(minecraft)
    if not address:
        raise LoaderError(f"Mojang has no release called {minecraft}.")
    java = minecraft_new.check_java(minecraft_new.vanilla_download(address)["java"])
    version = best(loader, minecraft)
    install(loader, minecraft, version, folder, report)
    if loader == "fabric":
        run = f"-Xms{memory_gb}G -Xmx{memory_gb}G -jar {LAUNCH}"
    else:
        minecraft_new._memory_args(folder, memory_gb)
        run = f"@user_jvm_args.txt @{_arguments(loader, minecraft, version)}"
        for name in ("run.bat", "run.sh"):  # the app's own script does the same, without waiting for a key at the end
            if os.path.isfile(os.path.join(folder, name)):
                os.remove(os.path.join(folder, name))
    minecraft_new._write(os.path.join(folder, minecraft_new.SCRIPT), f"@echo off\r\ncd /d \"%~dp0\"\r\n{java} {run} nogui\r\n")
    os.makedirs(os.path.join(folder, "mods"), exist_ok=True)
    return minecraft_new.SCRIPT


# ---- a server that's there ----
def _scripts(server):
    return [p for p in dict.fromkeys([server.script or "", os.path.join(server.dir, "run.bat")]) if p and os.path.isfile(p)]


def _named(server, loader):
    """[(script, the loader version it runs)]"""
    out = []
    for path in _scripts(server):
        with open(path, "rb") as f:
            text = f.read().decode("utf-8", "replace").replace("\\", "/")
        out += [(path, v) for v in re.findall(PLACES[loader] + r"/([\w.+-]+)/win_args\.txt", text)]
    return out


def _fabric_jar(server):
    """(jar the start script runs, loader version in it), or None."""
    for name in re.findall(r'-jar\s+"?([^"\r\n]+?\.jar)\b', paper._script_text(server), re.I):
        path = os.path.normpath(os.path.join(server.dir, name))
        try:
            with zipfile.ZipFile(path) as z:
                names = set(z.namelist())
                text = "".join(z.read(n).decode("utf-8", "replace") for n in ("install.properties", "META-INF/MANIFEST.MF") if n in names)
        except (OSError, zipfile.BadZipFile):
            continue
        text = text.replace("\r\n ", "").replace("\n ", "")  # long lines in a manifest are wrapped
        m = re.search(r"^fabric-loader-version\s*=\s*(\S+)", text, re.M) or re.search(r"fabric-loader-(\d[\w.+-]*?)\.jar", text)
        if m:
            return path, m.group(1)
    return None


def installed(server):
    """{"loader", "minecraft", "version"}, or None if it has no loader the app can update."""
    k = modrinth.kind(server)
    if not k or k.loader not in NAMES or k.pack:
        return None
    if k.loader == "fabric":
        found = _fabric_jar(server)
        return found and {"loader": "fabric", "minecraft": k.minecraft, "version": found[1]}
    named = _named(server, k.loader)
    if not named:
        return None
    version = named[0][1]
    return {"loader": k.loader, "minecraft": k.minecraft, "version": version.split("-", 1)[1] if k.loader == "forge" else version}


def newer(have):
    """The newer versions for the same Minecraft version, newest first."""
    return [v for v in builds(have["loader"], have["minecraft"]) if numbers(v) > numbers(have["version"])]


def _marks(server):
    try:
        with open(os.path.join(server.dir, MARK), encoding="utf-8") as f:
            found = json.load(f)
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _point_at(server, have, version):
    """Changes the version the start scripts run. They're changed together or not at all."""
    place, full = PLACES[have["loader"]], lambda v: v if have["loader"] == "neoforge" else f"{have['minecraft']}-{v}"
    find = re.compile(rb"(" + place.replace("/", r"[\\/]").encode() + rb"[\\/])" + re.escape(full(have["version"])).encode() + rb"(?=[\\/])")
    before = {}
    for path in _scripts(server):
        with open(path, "rb") as f:
            raw = f.read()
        new = find.sub(lambda m: m.group(1) + full(version).encode(), raw)
        if new != raw:
            before[path] = raw, new
    if not before:
        raise LoaderError("The start script doesn't name the loader's version in a way the app can change.")
    done = []
    try:
        for path, (_, new) in before.items():
            atomic_write(path, new)
            done.append(path)
    except OSError:
        for path in done:
            atomic_write(path, before[path][0])
        raise


def _bring(stage, folder):
    """Moves new library files over. Ones that are there already are the same, as their version is in their path."""
    for root, _, files in os.walk(os.path.join(stage, "libraries")):
        to = os.path.join(folder, os.path.relpath(root, stage))
        for name in files:
            if not os.path.exists(os.path.join(to, name)):
                os.makedirs(to, exist_ok=True)
                os.replace(os.path.join(root, name), os.path.join(to, name))


def update(server, version, report):
    """Installs a newer version next to the one there is, while the server runs. Then the server is stopped, its worlds are
    backed up, the start script is pointed at the new one, and it starts again if it was running."""
    have = installed(server)
    if not have:
        raise LoaderError("The app can't tell which mod loader this server's start script runs.")
    if numbers(version) <= numbers(have["version"]):
        raise LoaderError("That version isn't newer than the one installed.")
    loader, stage = have["loader"], os.path.join(server.dir, STAGE)
    own = os.path.join(server.dir, "server.jar")
    if loader == "fabric" and os.path.isfile(own):
        with zipfile.ZipFile(own) as z:
            there = json.loads(z.read("version.json")).get("id") if "version.json" in z.namelist() else None
        if there != have["minecraft"]:
            raise LoaderError(f"server.jar in the server's folder isn't Minecraft {have['minecraft']}, so nothing was changed.")
    server.check_room()
    shutil.rmtree(stage, ignore_errors=True)  # what an interrupted update left
    try:
        install(loader, have["minecraft"], version, stage, report)

        def work():
            server.backup_first(report)
            _bring(stage, server.dir)
            marks = {"loader": loader, "version": version, "previous": have["version"]}
            if loader == "fabric":
                old, jar = _fabric_jar(server)[0], os.path.join(server.dir, f"fabric-server-launch-{version}.jar")
                if not os.path.isfile(own):
                    os.replace(os.path.join(stage, "server.jar"), own)
                os.replace(os.path.join(stage, LAUNCH), jar)
                paper._point_script_at(server, old, jar)
                marks["previous_jar"] = os.path.relpath(old, server.dir)
            else:
                for name in _needs(loader, have["minecraft"], version, server.dir)[1:]:
                    os.replace(os.path.join(stage, name), os.path.join(server.dir, name))
                _point_at(server, have, version)
            atomic_write(os.path.join(server.dir, MARK), json.dumps(marks).encode("utf-8"))
            report(f"Updated to {NAMES[loader]} {version}. {have['version']} is kept, so you can go back.")
        server.while_stopped(work, report)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def previous(server, have=None):
    """The version it can go back to, or None."""
    have, marks = have or installed(server), _marks(server)
    old = marks.get("previous")
    if not have or not old or marks.get("loader") != have["loader"] or marks.get("version") != have["version"]:
        return None
    needs = [marks.get("previous_jar") or ""] if have["loader"] == "fabric" else \
        _needs(have["loader"], have["minecraft"], old, server.dir)
    return old if all(p and os.path.isfile(os.path.join(server.dir, p)) for p in needs) else None


def go_back(server, report):
    """Runs the version from before the last update again. The world and mods aren't changed."""
    have = installed(server)
    old = previous(server, have)
    if not old:
        raise LoaderError("There's no earlier version to go back to.")

    def work():
        if have["loader"] == "fabric":
            paper._point_script_at(server, _fabric_jar(server)[0], os.path.join(server.dir, _marks(server)["previous_jar"]))
        else:
            _point_at(server, have, old)
        os.remove(os.path.join(server.dir, MARK))
        report(f"Back on {NAMES[have['loader']]} {old}.")
    server.while_stopped(work, report)
