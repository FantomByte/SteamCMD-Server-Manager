"""Updating vanilla Minecraft servers: Mojang's own server jar, to a newer release.

The same way as Paper (paper.py): the new jar is downloaded and checked against Mojang's checksum while the server runs,
then it's stopped, its world backed up, and the start script pointed at the new jar. The old jar stays, so the update can
be undone, though a world opened in a newer version needs its backup to go back.

Unlike Paper, scheduled updates go to the newest release: players' launchers move to it by themselves, and a vanilla
server has no plugins that could stop working."""
import hashlib
import json
import os
import re
import zipfile

from . import minecraft_new, paper
from .servers import ServerError

_seen = {}  # (path, size, time): Minecraft version, or None if it isn't Mojang's server jar


class VanillaError(ServerError):
    pass


def _look_in(path):
    """The Minecraft version in Mojang's server jar, or None if it isn't one. Remembered until the file changes."""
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
                listed = z.read("META-INF/versions.list").decode("utf-8", "replace") if "META-INF/versions.list" in names else ""
                main = z.read("META-INF/main-class").decode("utf-8", "replace").strip() if "META-INF/main-class" in names else ""
                bundled = re.search(r"\tserver-[^\t/]+\.jar$|/server-[^\t/]+\.jar$", listed.strip(), re.M) and \
                    main == "net.minecraft.server.Main"
                old = not listed and "net/minecraft/server/Main.class" in names  # before 1.18 there was no bundler
                if "version.json" in names and (bundled or old):
                    found = json.loads(z.read("version.json")).get("id") or ""
        except (OSError, zipfile.BadZipFile, KeyError, ValueError):
            pass
        _seen[key] = found
    return _seen[key]


def installed(server):
    """{"jar": path, "version": Minecraft version, "build": None}, or None if it isn't a vanilla server."""
    if server.d.get("engine") != "minecraft":
        return None
    for name in re.findall(r'-jar\s+"?([^"\r\n]+?\.jar)\b', paper._script_text(server), re.I):
        path = os.path.normpath(os.path.join(server.dir, name))
        if os.path.isfile(path) and _look_in(path) is not None:
            return {"jar": path, "version": _look_in(path), "build": None}
    return None


def is_vanilla(server):
    return installed(server) is not None


def releases():
    """[(version, address of its details)], newest first."""
    return minecraft_new.vanilla_versions()


def newer(have, found):
    """The releases newer than the installed one, newest first. If the installed one isn't a release (a snapshot, say),
    only the newest release is offered."""
    versions = [v for v, _ in found]
    if have["version"] in versions:
        return found[:versions.index(have["version"])]
    return found[:1]


def update(server, version, url, report):
    """Updates to a release. Downloads and checks it while the server runs, then stops it, backs up the world, points the
    start script at the new jar, and starts it again if it was running."""
    have = installed(server)
    if not have:
        raise VanillaError("The start script doesn't run Mojang's server jar in a way the app can find.")
    if version == have["version"]:
        raise VanillaError(f"It's already on {version}.")
    d = minecraft_new.vanilla_download(url)
    java = paper.java_version(server)
    if java and java < d["java"]:
        raise VanillaError(f"Minecraft {version} needs Java {d['java']} or newer, but the start script runs Java {java}. "
                           f"Install a newer Java, such as Eclipse Temurin from {minecraft_new.JAVA}, first.")
    name = f"minecraft_server.{version}.jar"
    new = os.path.join(server.dir, name)
    if not (os.path.isfile(new) and _sha1(new) == d["sha1"]):
        minecraft_new._download(d["url"], new, d["sha1"], "sha1", d["size"], report, f"Minecraft {version}")

    def work():
        server.backup_first(report)
        if os.path.normcase(new) != os.path.normcase(have["jar"]):
            paper._point_script_at(server, have["jar"], new)
        marks = paper._marks(server)
        downloaded = list(dict.fromkeys((marks.get("downloaded") or []) + [name]))
        marks = {"jar": name, "build": None, "version": version, "previous": os.path.basename(have["jar"]),
                 "previous_build": None, "previous_version": have["version"], "downloaded": downloaded}
        paper._tidy(server, marks)
        paper._save_marks(server, marks)
        report(f"Updated to Minecraft {version}. {os.path.basename(have['jar'])} is kept, so you can go back.")
    server.while_stopped(work, report)


def _sha1(path):
    digest = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def previous(server):
    return paper.previous(server, installed)


def go_back(server, report):
    paper.go_back(server, report, installed)
