"""Creating a new Minecraft Java server: vanilla from Mojang, Paper from PaperMC, one with a mod loader (loaders.py), or a
modpack's server files from CurseForge.

Every kind gets the same start: the person has agreed to Minecraft's EULA, server.properties has free ports, the server's
name as its message, and RCON on with a new password (so the app can have it save and stop properly), and a start script
with the memory chosen. Downloads are checked against the checksums their makers publish. Nothing is started."""
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, cancel, clone, curseforge, deploy, modpack, paper
from .servers import ServerError

KINDS = (("vanilla", "Vanilla"), ("paper", "Paper"), ("neoforge", "NeoForge"), ("fabric", "Fabric"), ("forge", "Forge"),
         ("curseforge", "CurseForge modpack"))
MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
MOJANG = ("piston-meta.mojang.com", "piston-data.mojang.com", "launchermeta.mojang.com", "launcher.mojang.com")
AGENT = f"SteamCMD-Server-Manager/{__version__} (+https://github.com/FantomByte/SteamCMD-Server-Manager)"
EULA = "https://aka.ms/MinecraftEULA"
SCRIPT = "StartServer.bat"
MAX_JAR = 512 * 2 ** 20
NO_WINDOW = 0x08000000


class CreateError(ServerError):
    pass


# ---- what can be made ----
def _mojang(url, limit=8 * 2 ** 20):
    if urllib.parse.urlsplit(url).hostname not in MOJANG or not url.startswith("https://"):
        raise CreateError("Mojang pointed somewhere other than its own servers, so it wasn't used.")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=30) as r:
            return json.loads(r.read(limit))
    except urllib.error.HTTPError as e:
        raise CreateError(f"Mojang answered with error {e.code}. Try again later.")
    except OSError as e:
        raise CreateError(f"Couldn't reach Mojang: {getattr(e, 'reason', e)}")
    except ValueError:
        raise CreateError("Mojang sent something unexpected. Try again later.")


def vanilla_versions():
    """Minecraft's releases, newest first: [(version, address of its details)]."""
    found = _mojang(MANIFEST).get("versions") or []
    return [(v["id"], v["url"]) for v in found if v.get("type") == "release" and v.get("id") and v.get("url")]


def vanilla_download(url):
    """{"url", "sha1", "size", "java"} of a release's server jar."""
    about = _mojang(url)
    server = (about.get("downloads") or {}).get("server") or {}
    if not server.get("url") or not re.fullmatch(r"[0-9a-f]{40}", server.get("sha1") or ""):
        raise CreateError("Mojang has no server for this version. Choose a newer one.")
    place = urllib.parse.urlsplit(server["url"])
    if place.scheme != "https" or place.hostname not in MOJANG:
        raise CreateError("Mojang pointed the download somewhere other than its own servers, so it wasn't used.")
    return {"url": server["url"], "sha1": server["sha1"], "size": int(server.get("size") or 0),
            "java": int((about.get("javaVersion") or {}).get("majorVersion") or 8)}


def paper_versions():
    """(Minecraft versions Paper has, newest first; the newest with a stable build, or "")."""
    found = paper.versions()
    stable = next((v for v in found[:6] if paper.latest(v)), "")
    return found, stable


# ---- the PC ----
def java_major(java=None):
    """The main version of Java, or None if there's none Windows can find."""
    java = java or shutil.which("java")
    if not java:
        return None
    try:
        out = subprocess.run([java, "-version"], capture_output=True, timeout=20, stdin=subprocess.DEVNULL,
                             creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'version "(\d+)(?:\.(\d+))?', (out.stderr + out.stdout).decode("utf-8", "replace"))
    if not m:
        return None
    return int(m.group(2)) if m.group(1) == "1" else int(m.group(1))


class JavaNeeded(CreateError):
    """The PC has no Java, or it's too old."""


def check_java(needed):
    """What a new server's start script runs: java, or the full path of another one if the first on the PATH is too old."""
    have = java_major()
    if have is not None and have >= needed:
        return "java"
    from . import java
    found = java.pick(needed)
    if found:
        return paper._written(found)
    if have is None:
        raise JavaNeeded("Java isn't installed, or Windows can't find it. Install it under Settings, Java, then try again.")
    raise JavaNeeded(f"This Minecraft version needs Java {needed} or newer, and servers on this PC run on Java {have}. Install "
                     "a newer one under Settings, Java, then try again.")


def free_ports(servers):
    """(game port, RCON port) clear of every server the app knows."""
    used = clone._used(servers)
    game = next(p for p in range(25565, 26000) if p not in used)
    rcon = next(p for p in range(25575, 26100) if p not in used and p != game)
    return game, rcon


# ---- files ----
def _download(url, path, sha, algo, size, report, label):
    digest, done, shown = hashlib.new(algo), 0, -1
    part = path + ".part"
    report(f"Downloading {label}…")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=60) as r, \
                open(part, "wb") as f:
            while True:
                cancel.check()
                chunk = r.read(2 ** 20)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_JAR:
                    raise CreateError("The download was far bigger than expected, so it was stopped.")
                digest.update(chunk)
                f.write(chunk)
                mb = done // (8 * 2 ** 20) * 8
                if mb != shown:
                    shown = mb
                    report(f"\rDownloading {label}: {mb} MB" + (f" of {size / 2 ** 20:.0f} MB" if size else ""))
        if digest.hexdigest() != sha:
            raise CreateError(f"The download of {label} didn't match its checksum, so it wasn't used. Try again.")
        os.replace(part, path)
    except OSError as e:
        raise CreateError(f"The download didn't finish: {getattr(e, 'reason', None) or e}")
    finally:
        if os.path.exists(part):
            os.remove(part)


def _write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def set_properties(folder, values):
    """Sets values in server.properties, keeping anything else that's there."""
    path, lines, seen = os.path.join(folder, "server.properties"), [], set()
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f.read().splitlines():
                key = line.split("=", 1)[0].strip()
                if not line.lstrip().startswith("#") and "=" in line and key in values:
                    line = f"{key}={values[key]}"
                    seen.add(key)
                lines.append(line)
    else:
        lines.append("#Minecraft server properties")
    lines += [f"{k}={v}" for k, v in values.items() if k not in seen]
    _write(path, "\n".join(lines) + "\n")


def _escape(text):
    """A server.properties value: Minecraft reads it as a Java properties file."""
    return "".join(c if 32 <= ord(c) < 127 and c not in "\\:=#!" else
                   ("\\" + c if c in "\\:=#!" else f"\\u{ord(c):04x}") for c in text)


def _memory_args(folder, gb):
    """Sets the memory in user_jvm_args.txt, which mod loaders' start scripts read."""
    path, lines = os.path.join(folder, "user_jvm_args.txt"), []
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [x for x in f.read().splitlines() if not re.match(r"\s*-Xm[sx]\d", x)]
    _write(path, "\n".join(lines + [f"-Xms{gb}G", f"-Xmx{gb}G"]) + "\n")


def _pack_script(folder):
    """The start script a pack's server files came with."""
    scripts = [n for n in os.listdir(folder) if n.lower().endswith(".bat")]
    for wanted in ("startserver.bat", "start.bat", "serverstart.bat", "start-server.bat", "run.bat"):
        found = next((n for n in scripts if n.lower() == wanted), None)
        if found:
            return found
    return next((n for n in sorted(scripts) if "start" in n.lower()), scripts[0] if scripts else "")


# ---- making it ----
def create(kind, entry, choice, memory_gb, servers, report, agreed):
    """Makes a server in entry["install_dir"]. choice is the Minecraft version, or for a modpack its CurseForge
    address, short name or downloaded zip. Returns the finished entry."""
    if not agreed:
        raise CreateError("A Minecraft server only runs once you agree to Minecraft's EULA.")
    folder = entry["install_dir"]
    if os.path.isdir(folder) and os.listdir(folder):
        raise CreateError(f"{folder} already has files in it. Choose another folder.")
    entry = {**entry, "game": "minecraft", "use_script": True}
    os.makedirs(folder, exist_ok=True)
    try:
        if kind == "vanilla":
            entry["start_script"] = _jar_server(folder, *_vanilla(choice, report), memory_gb)
        elif kind == "paper":
            entry["start_script"] = _jar_server(folder, *_paper(choice, report), memory_gb)
        elif kind in ("neoforge", "fabric", "forge"):
            from . import loaders
            entry.update(start_script=loaders.create(kind, folder, choice, memory_gb, report), loader=kind)
        elif kind == "curseforge":
            entry.update(_pack(folder, choice, memory_gb, report))
        else:
            raise CreateError("Choose what kind of server to make.")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)  # it was empty, so only what this put there goes
        raise
    game, rcon = free_ports(servers)
    set_properties(folder, {"server-port": game, "query.port": game, "motd": _escape(entry["name"]),
                            "enable-rcon": "true", "rcon.port": rcon,
                            "rcon.password": "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(16))})
    _write(os.path.join(folder, "eula.txt"), "# Agreed to in SteamCMD Server Manager. https://aka.ms/MinecraftEULA\neula=true\n")
    report(f"{entry['name']} is ready, on port {game}. Start it from its page. The first start makes the world, which "
           "takes a minute or two.")
    return entry


def _vanilla(version, report):
    url = dict(vanilla_versions()).get(version)
    if not url:
        raise CreateError(f"Mojang has no release called {version}.")
    d = vanilla_download(url)
    java = check_java(d["java"])
    return java, f"minecraft_server.{version}.jar", d["url"], d["sha1"], "sha1", d["size"], f"Minecraft {version}", report


def _paper(version, report):
    build = paper.latest(version)
    if not build:
        raise CreateError(f"PaperMC has only test builds of {version} so far. Choose an earlier version.")
    java = check_java(paper.about(version)["java"])
    paper._check_address(build.url)
    if not re.fullmatch(r"[0-9a-f]{64}", build.sha256) or not re.fullmatch(r"[\w.+-]+\.jar", build.name):
        raise CreateError("PaperMC described this build in a way the app doesn't trust, so it wasn't downloaded.")
    return java, build.name, build.url, build.sha256, "sha256", build.size, f"Paper {version} build {build.build}", report


def _jar_server(folder, java, name, url, sha, algo, size, label, report, memory_gb):
    _download(url, os.path.join(folder, name), sha, algo, size, report, label)
    _write(os.path.join(folder, SCRIPT), f"@echo off\r\ncd /d \"%~dp0\"\r\n{java} -Xms{memory_gb}G -Xmx{memory_gb}G -jar {name} nogui\r\n")
    return SCRIPT


def _pack(folder, choice, memory_gb, report):
    """Unpacks a modpack's server files and installs its mod loader. Returns the entry's extra fields."""
    choice, slug, made = choice.strip().strip('"'), "", None
    if os.path.isfile(choice):
        path = choice
    else:
        slug = curseforge.slug(choice)
        if not slug:
            raise CreateError("Enter the pack's CurseForge address, such as "
                              "https://www.curseforge.com/minecraft/modpacks/all-the-mods-10, or choose its server files.")
        if not curseforge.key():
            raise CreateError("Finding packs on CurseForge needs a CurseForge API key. Add it under Settings, or "
                              "download the pack's server files in your browser and choose the zip.")
        try:
            pack = curseforge.latest(slug)
            report(f"Found {slug} {pack.version}.")
            made = tempfile.mkdtemp(prefix="pack-", dir=folder)
            path = curseforge.download(pack, made, report)
        except curseforge.Error as e:
            raise CreateError(str(e))
    try:
        about = modpack.look_in(path)
        free = deploy.free_space(folder)
        if free is not None and free < about["size"] * 1.2 / 2 ** 30 + 1:
            raise CreateError(f"The pack needs about {about['size'] * 1.2 / 2 ** 30 + 1:.0f} GB, and that drive has "
                              f"{free:.1f} GB free.")
        report(f"Unpacking {about['name'] or os.path.basename(path)}…")
        modpack._unpack(path, about["root"], folder, report)
    except modpack.PackError as e:
        raise CreateError(str(e))
    finally:
        if made:
            shutil.rmtree(made, ignore_errors=True)
    check_java(0)
    try:
        modpack._install_loader(None, folder, report)
    except modpack.PackError as e:
        if not modpack.loader_version(folder):  # Forge or Fabric: its own start script installs it the first time
            report("The pack's start script installs its mod loader the first time it starts.")
        else:
            raise CreateError(str(e))
    _memory_args(folder, memory_gb)
    script = _pack_script(folder)
    if not script:
        raise CreateError("The pack's server files have no start script, so the app can't run it.")
    more = {"start_script": script}
    if slug:
        more["modpack"] = {"slug": slug}
    return more
