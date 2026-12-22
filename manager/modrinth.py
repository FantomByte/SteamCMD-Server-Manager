"""Plugins for Paper, and mods for Fabric, NeoForge and Forge, from modrinth.com.

Modrinth recognises a file by its checksum, so what's installed doesn't have to be written down anywhere: also ones that
were put there by hand can be updated. Only versions made for the server's Minecraft version and loader are offered, and every
download is checked against Modrinth's checksum.

The mods of a modpack belong together and are updated with the pack. On such a server only mods you added yourself are
changed, and the app keeps those when the pack is updated (see modpack.py)."""
import collections
import glob
import hashlib
import json
import os
import re
import shutil
import urllib.parse
import zipfile

from . import cancel, modpack, modtools, paper, updates
from .modtools import Error

API = "https://api.modrinth.com/v2"
FILES = "https://cdn.modrinth.com/"
LOADERS = {"paper": ["paper", "spigot", "bukkit"], "fabric": ["fabric"], "neoforge": ["neoforge"], "forge": ["forge"]}
NAMES = {"paper": "Paper", "fabric": "Fabric", "neoforge": "NeoForge", "forge": "Forge"}
Kind = collections.namedtuple("Kind", "loader minecraft folder pack")
Item = collections.namedtuple("Item", "name version path project version_id date stable")  # project is None if it isn't known
_hashes, _known = {}, {}  # (path, size, time): sha512, and sha512: what Modrinth said about it


# ---- the server ----
def _scripts(server):
    text = ""
    for name in dict.fromkeys([os.path.basename(server.script or ""), "run.bat", "start.bat"]):
        try:
            with open(os.path.join(server.dir, name), encoding="utf-8", errors="replace") as f:
                text += "\n".join(x for x in f.read().splitlines() if not re.match(r"\s*(rem\b|::)", x, re.I)) + "\n"
        except OSError:
            pass
    return text


def _forge(server, text):
    """(loader, Minecraft version) of a NeoForge or Forge server, by the version its script runs or else the newest there."""
    for loader, place in (("neoforge", "net/neoforged/neoforge"), ("forge", "net/minecraftforge/forge")):
        found = sorted(glob.glob(os.path.join(glob.escape(server.dir), "libraries", *place.split("/"), "*", "win_args.txt")),
                       key=os.path.getmtime, reverse=True)
        named = [p for p in found if f"{place}/{os.path.basename(os.path.dirname(p))}/" in text.replace("\\", "/")]
        for path in (named or found)[:1]:
            with open(path, encoding="utf-8", errors="replace") as f:
                m = re.search(r"--fml\.mcVersion\s+(\S+)", f.read())
            if m:
                return loader, m.group(1)
            m = re.match(r"(\d[\d.]*)-", os.path.basename(os.path.dirname(path)))
            if loader == "forge" and m:
                return loader, m.group(1)
    return None


def _fabric(server, text):
    """The Minecraft version of a Fabric server, or None if it isn't one."""
    named = re.findall(r'-jar\s+"?([^"\r\n]+?\.jar)\b', text, re.I)
    for name in named:
        path = os.path.join(server.dir, name)
        try:
            with zipfile.ZipFile(path) as z:
                about = z.read("install.properties").decode("utf-8", "replace") if "install.properties" in z.namelist() else ""
                main = z.read("META-INF/MANIFEST.MF").decode("utf-8", "replace") if "META-INF/MANIFEST.MF" in z.namelist() else ""
        except (OSError, zipfile.BadZipFile, KeyError):
            continue
        m = re.search(r"^game-version\s*=\s*(\S+)", about, re.M)
        if m:
            return m.group(1)
        if "net.fabricmc" in main:  # made by the older installer, next to Mojang's own jar
            try:
                with zipfile.ZipFile(os.path.join(server.dir, "server.jar")) as z:
                    return json.loads(z.read("version.json")).get("id")
            except (OSError, zipfile.BadZipFile, KeyError, ValueError):
                return None
    return None


def kind(server):
    """What plugins or mods this server takes, as a Kind, or None if it takes none."""
    if server.d.get("engine") != "minecraft":
        return None
    have = paper.installed(server)
    if have:
        return Kind("paper", have["version"], os.path.join(server.dir, "plugins"), False)
    text = _scripts(server)
    found = _forge(server, text)
    if not found:
        version = _fabric(server, text)
        found = version and ("fabric", version)
    if not found:
        return None
    pack = bool(modpack.installed(server.dir)[0] or (server.d.get("modpack") or {}).get("slug"))
    return Kind(found[0], found[1], os.path.join(server.dir, "mods"), pack)


# ---- asking Modrinth ----
def _ask(path, data=None):
    return modtools.ask_json(API + path, data, "Modrinth")


def _in_url(value):
    return urllib.parse.quote(json.dumps(value))


def search(k, text):
    """What fits this server, best match first."""
    loaders = LOADERS[k.loader]
    facets = [[f"categories:{name}" for name in loaders], [f"versions:{k.minecraft}"]]
    if k.loader != "paper":
        facets += [["project_type:mod"], ["server_side:required", "server_side:optional"]]
    return _ask(f"/search?limit=30&query={urllib.parse.quote(text)}&facets={_in_url(facets)}").get("hits") or []


def _sha512(path):
    st = os.stat(path)
    key = path, st.st_size, st.st_mtime_ns
    if key not in _hashes:
        with open(path, "rb") as f:
            _hashes[key] = hashlib.file_digest(f, "sha512").hexdigest()
    return _hashes[key]


def _jars(server, k):
    """The files this app may change: all of them, or on a modpack's server only the ones someone added."""
    try:
        names = [n for n in os.listdir(k.folder) if n.lower().endswith(".jar") and os.path.isfile(os.path.join(k.folder, n))]
    except OSError:
        return []
    if k.pack:
        mine = {os.path.basename(p).lower() for p in modpack.options(server)["extra"]}
        names = [n for n in names if n.lower() in mine]
    return [os.path.join(k.folder, n) for n in sorted(names, key=str.lower)]


def installed(server, k, ask=True):
    """The plugins or mods, as Items. Without ask, only what's known already, which is quick."""
    paths = {}
    for path in _jars(server, k):
        try:
            st = os.stat(path)
            paths[path] = _sha512(path) if ask else _hashes.get((path, st.st_size, st.st_mtime_ns))
        except OSError:
            pass
    if ask:
        new = [h for h in paths.values() if h not in _known]
        if new:
            found = _ask("/version_files", {"hashes": new, "algorithm": "sha512"})
            ids = sorted({v["project_id"] for v in found.values()})
            titles = {p["id"]: p["title"] for p in _ask(f"/projects?ids={_in_url(ids)}")} if ids else {}
            for h in new:
                v = found.get(h)
                _known[h] = v and {**v, "title": titles.get(v["project_id"]) or v["name"]}
    out = []
    for path, h in paths.items():
        v = _known.get(h)
        out.append(Item(v["title"], v["version_number"], path, v["project_id"], v["id"], v["date_published"],
                        v["version_type"] == "release") if v else
                   Item(os.path.splitext(os.path.basename(path))[0], "", path, None, None, "", True))
    return sorted(out, key=lambda i: i.name.lower())


def newest(k, project):
    """The newest version of a project for this server: a finished one if there is any. Raises Error."""
    found = _ask(f"/project/{urllib.parse.quote(project)}/version?loaders={_in_url(LOADERS[k.loader])}"
                 f"&game_versions={_in_url([k.minecraft])}")
    found = sorted((v for v in found if v.get("files")), key=lambda v: v["date_published"], reverse=True)
    if k.loader == "paper":  # one made for Paper itself goes before one for Spigot of the same release
        found.sort(key=lambda v: (v["date_published"][:10], "paper" in v["loaders"]), reverse=True)
    for wanted in ("release", "beta", "alpha"):
        for v in found:
            if v["version_type"] == wanted:
                return v
    raise Error(f"It has no version for {NAMES[k.loader]} {k.minecraft}.")


def newer(server, k, items=None):
    """{path of the installed file: the newer version}"""
    items = [i for i in (items if items is not None else installed(server, k)) if i.project]
    if not items:
        return {}
    found = _ask("/version_files/update", {"hashes": [_sha512(i.path) for i in items], "algorithm": "sha512",
                                           "loaders": LOADERS[k.loader], "game_versions": [k.minecraft]})
    out = {}
    for i in items:
        v = found.get(_sha512(i.path))
        if v and v["version_type"] != "release" and i.stable:
            v = newest(k, i.project)  # don't go from a finished version to an unfinished one
            if v["version_type"] != "release":
                continue
        if v and v["id"] != i.version_id and v["date_published"] > i.date:
            out[i.path] = v
    return out


# ---- changing them ----
def _file(version):
    f = next((f for f in version["files"] if f.get("primary")), version["files"][0])
    name = f["filename"]
    if not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]{1,180}\.jar', name, re.I) or not f["url"].startswith(FILES) or \
            not re.fullmatch("[0-9a-f]{128}", f["hashes"].get("sha512") or ""):
        raise Error(f"Modrinth's file {name[:80]} isn't one this app can install.")
    return f


def _download(version, report):
    f = _file(version)
    report(f"Downloading {f['filename']}…")
    try:
        with updates._open(f["url"]) as r:
            data = cancel.read(r, modtools.LIMIT + 1)
    except OSError as e:
        raise Error(f"The download didn't finish: {getattr(e, 'reason', None) or e}")
    if hashlib.sha512(data).hexdigest() != f["hashes"]["sha512"]:
        raise Error(f"{f['filename']} doesn't match Modrinth's checksum, so nothing was changed. Try again later.")
    return f["filename"], data


def _with_needs(k, versions, have):
    """These versions and the ones they need that aren't there yet. have: {project: Item}"""
    out, todo = {}, list(versions)
    while todo:
        v = todo.pop(0)
        if v["project_id"] in out:
            continue
        out[v["project_id"]] = v
        for d in v.get("dependencies") or []:
            project = d.get("project_id")
            if not project and d.get("version_id"):
                project = _ask(f"/version/{urllib.parse.quote(d['version_id'])}")["project_id"]
            if d.get("dependency_type") == "incompatible" and project in have:
                if not d.get("version_id") or d["version_id"] == have[project].version_id:
                    raise Error(f"{v['name']} doesn't work together with {have[project].name}, so nothing was changed.")
            if d.get("dependency_type") == "required" and project and project not in have and project not in out:
                try:
                    todo.append(newest(k, project))
                except Error as e:
                    raise Error(f"{v['name']} needs another one that can't be added ({project}). {e}")
    return list(out.values())


def put(server, k, versions, report):
    """Installs these versions and what they need, in place of older ones. The server has to be stopped."""
    if server.process():
        raise Error("Stop the server before changing its plugins or mods.")
    every = installed(server, k._replace(pack=False)) if k.pack else installed(server, k)
    have = {i.project: i for i in every if i.project}
    mine = {os.path.normcase(p) for p in _jars(server, k)}
    for v in versions:
        if v["project_id"] in have and os.path.normcase(have[v["project_id"]].path) not in mine:
            raise Error(f"{have[v['project_id']].name} is part of the modpack already. It's updated along with the pack.")
    ready = [(v, *_download(v, report)) for v in _with_needs(k, versions, have)]  # everything, before anything changes
    old = [os.path.basename(have[v["project_id"]].path) for v, _, _ in ready if v["project_id"] in have]
    for _, name, _ in ready:
        if os.path.exists(os.path.join(k.folder, name)) and name.lower() not in [o.lower() for o in old]:
            raise Error(f"There's already another file called {name}, so nothing was changed. Remove that one first.")

    def work():
        os.makedirs(k.folder, exist_ok=True)
        for name in old:
            modtools.delete(os.path.join(k.folder, name))
        for _, name, data in ready:
            with open(os.path.join(k.folder, name), "wb") as f:
                f.write(data)
    modtools.safely(k.folder, sorted({*old, *(name for _, name, _ in ready)}), modtools.backup_folder(server, "mods"), work)
    if k.pack:
        gone = {o.lower() for o in old}
        keep = [p for p in modpack.options(server)["extra"] if os.path.basename(p).lower() not in gone]
        modpack.save_options(server, extra=keep + [os.path.join(k.folder, name) for _, name, _ in ready])
    for v, _, _ in ready:
        report(f"{v['name']} is installed.")
    return [v["name"] for v, _, _ in ready]


def add(server, k, project, report):
    return put(server, k, [newest(k, project)], report)


def remove(server, k, item):
    """Moves it to the server's backups. Its settings and data stay."""
    if server.process():
        raise Error("Stop the server before changing its plugins or mods.")
    to = modtools.backup_folder(server, "mods")
    os.makedirs(to, exist_ok=True)
    shutil.move(item.path, os.path.join(to, os.path.basename(item.path)))
    if k.pack:
        name = os.path.basename(item.path).lower()
        modpack.save_options(server, extra=[p for p in modpack.options(server)["extra"] if os.path.basename(p).lower() != name])
    return to


def update(server, k, found, report):
    """Installs what newer() found. The worlds are backed up first. The server has to be stopped."""
    server.backup_first(report)
    return put(server, k, list(found.values()), report)
