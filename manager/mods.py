"""The mods on a server: lists them, and adds and updates ones from Thunderstore and ficsit.app.

A mod is only updated if it's certain where it came from: Satisfactory mods say so themselves, and Thunderstore ones are
recognised by their folder. Loose files that somebody put there can't be matched, so those are only listed."""
import json
import os
import re
import shutil
import xml.etree.ElementTree as ET
from collections import namedtuple

from . import modtools, settings, ue4ss
from .configs import atomic_write
from .modtools import MARK, Error

LOADERS = re.compile(r"-BepInExPack", re.I)
Mod = namedtuple("Mod", "name version key path")  # key: what its site calls it, or None if that isn't known


def source(server):
    """Where mods can be added from: "thunderstore", "ficsit" or None."""
    return server.d.get("mods", {}).get("add")


def folder(server):
    """Where the game's mods are, or None if its mods aren't files on this server."""
    spec = server.d["mods"]
    if spec.get("tool") == "ue4ss":
        return os.path.join(ue4ss.home(server) or os.path.join(ue4ss.place(server), ue4ss.NAME), "Mods")
    if "list" not in spec:
        return None
    path, switch = os.path.join(server.dir, spec["list"]), spec.get("switch", "\0")
    if not os.path.isdir(path) and spec["list"].startswith(switch):
        return os.path.join(server.dir, switch + ".off" + spec["list"][len(switch):])
    return path


def _json(path):
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _read(server, place, name):
    """One entry of the mods folder as a Mod, or None if it isn't one."""
    path, kind = os.path.join(place, name), server.d["mods"].get("format")
    if os.path.isfile(path):
        stem, ext = os.path.splitext(name)
        return Mod(stem, "", None, path) if ext.lower() in (".dll", ".pak") else None
    if kind == "7dtd":
        try:
            root = ET.parse(os.path.join(path, "ModInfo.xml")).getroot()
        except (OSError, ET.ParseError):
            return None
        said = {e.tag: e.get("value") or "" for e in root.iter()}
        return Mod(said.get("DisplayName") or said.get("Name") or name, said.get("Version", ""), None, path)
    if kind == "ficsit":
        info = _json(os.path.join(path, name + ".uplugin"))
        version = info.get("SemVersion") or info.get("VersionName") or ""
        return Mod(info.get("FriendlyName") or name, version, name, path) if info else None
    if kind == "core_keeper":
        info = _json(os.path.join(path, "ModManifest.json"))
        return Mod(info.get("name") or name, "", None, path) if info else None
    if kind == "thunderstore":
        mark, info = _json(os.path.join(path, MARK)), _json(os.path.join(path, "manifest.json"))
        key = mark.get("id") or (name if info and re.fullmatch(r"\w+-\w+", name) else None)
        return Mod(info.get("name") or name, info.get("version_number") or mark.get("version") or "", key, path)
    return Mod(name, "", None, path)


def installed(server):
    place = folder(server)
    if not place or not os.path.isdir(place):
        return []
    own = {n.lower() for n in server.d["mods"].get("own", [])}
    found = [_read(server, place, n) for n in os.listdir(place) if n.lower() not in own and not n.startswith(".")]
    return sorted((m for m in found if m), key=lambda m: m.name.lower())


# ---- what's newest ----
def parse(server, text):
    """The mod that someone means with a link or a name."""
    text = text.strip().split("?")[0].split("#")[0].rstrip("/")
    if source(server) == "thunderstore":
        m = re.fullmatch(r"(?:https://(?:[\w-]+\.)?thunderstore\.io/(?:c/[\w-]+/p|package)/)?(\w+)[/-](\w+)"
                         r"(?:/(?:[\d.]+|versions|changelog|wiki|source|dependants))*", text)
        if m:
            return f"{m.group(1)}-{m.group(2)}"
        raise Error("Copy the address of the mod's page on thunderstore.io, or enter it as Owner/ModName.")
    m = re.fullmatch(r"(?:https://(?:www\.)?ficsit\.app/mod/)?(\w+)(?:/.*)?", text)
    if not m:
        raise Error("Copy the address of the mod's page on ficsit.app, or enter its mod reference.")
    data = modtools.ask_json(modtools.FICSIT + "/v2/query", {
        "query": "query($i: String!) { getModByIdOrReference(modIdOrReference: $i) { mod_reference } }",
        "variables": {"i": m.group(1)}}, "ficsit.app")
    found = (data.get("data") or {}).get("getModByIdOrReference")
    if not found:
        raise Error("ficsit.app doesn't have that mod.")
    return found["mod_reference"]


def release(server, key):
    """(release, [mods it needs])"""
    if source(server) == "ficsit":
        sml = modtools.tool(server).state()
        found, needs = modtools.ficsit_release(server, key, sml["version"] or sml["about"])
        return found, [k for k in needs if k != "SML"]
    found, needs = modtools.thunderstore_release(*key.split("-", 1))
    return found, ["-".join(n.split("-")[:2]) for n in needs if not LOADERS.search(n)]


def _newer(a, b):
    return modtools.numbers(a) > modtools.numbers(b)


def newer(server):
    """({key: release} for mods with a newer version, {key: why it couldn't be checked})"""
    found, failed = {}, {}
    for m in installed(server) if source(server) else ():
        if m.key:
            try:
                r = release(server, m.key)[0]
                if _newer(r.version, m.version):
                    found[m.key] = r
            except Error as e:
                failed[m.key] = str(e)
    return found, failed


# ---- changing them ----
def add(server, key, report):
    """Installs or updates a mod, along with the ones it needs. The server has to be stopped."""
    if server.process():
        raise Error("Stop the server before changing its mods.")
    tool = modtools.tool(server)
    if not tool.state()["installed"]:
        raise Error(f"Install {tool.name} first. Mods don't load without it.")
    have = {m.key.lower(): m for m in installed(server) if m.key}
    todo, seen, plan = [key], set(), []
    while todo:
        k = todo.pop(0)
        if k.lower() not in seen:
            seen.add(k.lower())
            found, needs = release(server, k)
            todo += needs
            mine = have.get(k.lower())
            if k == key or not mine or _newer(found.version, mine.version):
                plan.append((mine.key if mine else k, found))
    ready = [(k, r, modtools.download(r, report, k)) for k, r in plan]  # everything, before anything changes
    for k, r, data in reversed(ready):  # what it needs goes first
        (_put_ficsit if source(server) == "ficsit" else _put_thunderstore)(server, k, r, data)
        report(f"{k} {r.version} is installed.")


def _put_ficsit(server, key, release, data):
    base, fresh = folder(server), modtools.new_folder(server)
    try:
        modtools.unpack(data, fresh)
        if not os.path.isfile(os.path.join(fresh, key + ".uplugin")):
            raise Error(f"{key} is packed in a way this app doesn't know, so it wasn't installed.")

        def work():
            modtools.delete(os.path.join(base, key))
            os.rename(fresh, os.path.join(base, key))
        modtools.safely(base, [key], modtools.backup_folder(server, "mods"), work)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)


def _place(relative, key):
    """Where a file of a Thunderstore package goes, relative to the BepInEx folder."""
    parts = relative.split(os.sep)
    if parts[0].lower() == "bepinex" and len(parts) > 1:
        parts = parts[1:]
    if len(parts) > 1 and parts[0].lower() == "config":
        return os.path.join("config", *parts[1:])
    if len(parts) > 1 and parts[0].lower() in ("patchers", "core", "monomod"):
        return os.path.join(parts[0].lower(), key, *parts[1:])
    if len(parts) > 1 and parts[0].lower() == "plugins":
        parts = parts[1:]
        if len(parts) > 1 and parts[0].lower() == key.lower():
            parts = parts[1:]
    return os.path.join("plugins", key, *parts)


def _put_thunderstore(server, key, release, data):
    base, fresh = os.path.dirname(folder(server)), modtools.new_folder(server)
    home, plugins = os.path.join("plugins", key), os.path.join(base, "plugins")
    try:
        modtools.unpack(data, fresh)
        files = {f: _place(f, key) for f in modtools.tree(fresh)}
        old = [f for f in _json(os.path.join(base, home, MARK)).get("files", []) if not f.startswith("config" + os.sep)]
        mine = {os.path.basename(f).lower() for f in files if f.lower().endswith(".dll")}
        loose = os.listdir(plugins) if os.path.isdir(plugins) else []
        # The same mod as a loose file would load twice.
        twice = [os.path.join("plugins", n) for n in loose if n.lower() in mine and os.path.isfile(os.path.join(plugins, n))]

        def work():
            for f in [*old, *twice]:
                modtools.delete(os.path.join(base, f))
            for f, to in files.items():
                path = os.path.join(base, to)
                if not (to.startswith("config" + os.sep) and os.path.exists(path)):
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    shutil.copyfile(os.path.join(fresh, f), path)
            mark = {"id": key, "version": release.version, "files": sorted(files.values())}
            atomic_write(os.path.join(base, home, MARK), json.dumps(mark).encode())
        outside = {f for f in [*files.values(), *old] if not f.startswith(home + os.sep)}
        os.makedirs(os.path.join(base, home), exist_ok=True)
        modtools.safely(base, sorted({home, *twice, *outside}), modtools.backup_folder(server, "mods"), work)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)


def remove(server, mod):
    """Moves a mod to the server's backups. Its settings stay. Returns where it went."""
    if server.process():
        raise Error("Stop the server before changing its mods.")
    to, base = modtools.backup_folder(server, "mods"), os.path.dirname(folder(server))
    paths = [mod.path]
    if source(server) == "thunderstore":
        paths += [os.path.join(base, f) for f in _json(os.path.join(mod.path, MARK)).get("files", [])
                  if not f.startswith(("plugins" + os.sep, "config" + os.sep))]
    for path in paths:
        if os.path.exists(path):
            place = os.path.join(to, os.path.relpath(path, base))
            os.makedirs(os.path.dirname(place), exist_ok=True)
            shutil.move(path, place)
    return to


# ---- along with the game ----
def _chosen():
    chosen = settings.get("mods_auto")
    return list((settings.get("ue4ss_auto") if chosen is None else chosen) or [])  # what it was called before 1.4


def automatic(server):
    return server.id in _chosen()


def set_automatic(server, on):
    settings.put("mods_auto", [i for i in _chosen() if i != server.id] + ([server.id] if on else []))


def due(server):
    """{"tool": release or None, "mods": {key: release}} if this server's mods should be kept up to date and aren't."""
    if not server.d.get("mods") or not automatic(server):
        return None
    tool, out = modtools.tool(server), {"tool": None, "mods": {}}
    if tool:
        state = tool.state()
        if not state["installed"]:
            return None
        newest = tool.latest()
        if newest.version not in (state["version"], state["about"]):
            out["tool"] = newest
    out["mods"] = newer(server)[0]
    return out if out["tool"] or out["mods"] else None


def update(server, plan, report, done):
    """Does what due() found, and adds each thing that worked to done. The server has to be stopped. The worlds are
    backed up first, as a new version of a mod can change them."""
    if plan["tool"] or plan["mods"]:
        server.backup_first(report)
    if plan["tool"]:
        tool = modtools.tool(server)
        tool.install(plan["tool"], report)
        done.append(f"{tool.name} {plan['tool'].version}")
    failed = []
    for key, r in plan["mods"].items():
        try:
            add(server, key, report)
            done.append(f"{key} {r.version}")
        except Error as e:
            failed.append(f"{key}: {e}")
    if failed:
        raise Error(" ".join(failed))
