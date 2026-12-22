"""Updating a modded Minecraft server to a new version of its modpack, from the zip of server files its makers publish.

The new version is unpacked, gets the extra mods someone chose and its mod loader in a folder of its own, all while the server
still runs. Then the server stops, its world is backed up, and the folders are swapped. What was there before goes to
"Previous versions" in the server's folder, with a list of every move, so a failed update is undone and a finished one can be.

The world, server.properties, the player lists, the memory settings and the accepted EULA always stay."""
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import urllib.request
import zipfile

from . import cancel, deploy, settings
from .servers import ServerError

NO_WINDOW = 0x08000000
STAGING, OLD, MARK = ".new-version", "Previous versions", "moves.json"
KEEP_OLD = 2
# Folders that belong to the pack. They're replaced whole, so nothing of the old version stays behind. Others are merged.
PACK = {"config", "defaultconfigs", "mods", "kubejs", "kubegroovy", "groovy", "scripts", "libraries"}
MINE = {"server.properties", "eula.txt", "user_jvm_args.txt", "ops.json", "whitelist.json", "banned-ips.json",
        "banned-players.json", "usercache.json", "usernamecache.json"}
MAVEN = "https://maven.neoforged.net/releases/net/neoforged/neoforge/{v}/neoforge-{v}-installer.jar"
OWN_IDS = {"minecraft", "neoforge", "forge", "fml", "java", "javafml", "lowcodefml", "mcp"}


class PackError(ServerError):
    pass


# ---- what's installed ----
def installed(folder):
    """(pack name, version) as the pack itself says, or ("", "")."""
    for name in ("bcc-common.json", "bcc-common.toml", "bcc.json"):
        try:
            with open(os.path.join(folder, "config", name), encoding="utf-8-sig", errors="replace") as f:
                return _bcc(f.read())
        except OSError:
            continue
    return "", ""


def _bcc(text):
    """Better Compatibility Checker's settings, which most big packs use to tell players their version is wrong."""
    def value(key):
        m = re.search(rf'"?{key}"?\s*[=:]\s*(?:\{{\s*"value"\s*:\s*)?"([^"]*)"', text)
        return m.group(1).strip() if m else ""
    version = value("modpackVersion")
    return (value("modpackName"), version) if version and version != "CHANGE_ME" else ("", "")


def options(server):
    """{"slug": the pack on CurseForge, "extra": [mods to put back after an update]}."""
    saved = server.d.get("modpack") or {}
    name = installed(server.dir)[0]
    guess = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return {"slug": saved.get("slug") or guess, "extra": list(saved.get("extra") or [])}


def save_options(server, **changes):
    entry = next((e for e in settings.servers() if e.get("id") == server.id), None)
    if not entry:
        raise PackError("This server isn't in the app's list any more.")
    new = {**(entry.get("modpack") or {}), **changes}
    settings.put_server({**entry, "modpack": new})
    server.d["modpack"] = new


# ---- mods ----
def mod_info(jar, depth=0):
    """(the IDs of the mods in a jar, {those plus the ones of mods packed inside it}, {the IDs it needs}). Raises PackError."""
    ids, inner, needs = set(), set(), set()
    try:
        with zipfile.ZipFile(jar) as z:
            names = set(z.namelist())
            for name in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"):
                if name in names:
                    a, b = _toml(z.read(name).decode("utf-8", "replace"))
                    ids, needs = ids | a, needs | b
                    break
            if "fabric.mod.json" in names and not ids:
                try:
                    about = json.loads(z.read("fabric.mod.json").decode("utf-8", "replace"), strict=False)
                    ids |= {about["id"], *about.get("provides", [])}
                    needs |= {k for k in about.get("depends", {}) if k not in ("fabricloader", "fabric", "fabric-api")}
                except (ValueError, KeyError, TypeError, AttributeError):
                    pass
            if depth < 3:
                for name in names:
                    if re.match(r"META-INF/(jarjar|jars)/.*\.jar$", name):
                        inner |= mod_info(io.BytesIO(z.read(name)), depth + 1)[1]
    except (OSError, zipfile.BadZipFile, KeyError, RuntimeError) as e:
        if depth:
            return set(), set(), set()
        raise PackError(f"{os.path.basename(str(jar))} can't be read as a mod: {e}")
    return ids, ids | inner, {n for n in needs if n not in OWN_IDS}


def _toml(text):
    """Read by hand, because many mods' files aren't quite valid TOML."""
    text = re.sub(r"'''.*?'''|\"\"\".*?\"\"\"", '""', text, flags=re.S)
    ids, needs = set(), set()
    for block in re.split(r"(?m)^\s*(?=\[\[)", text):
        head = re.match(r"\[\[\s*([^\]]+?)\s*\]\]", block)
        found = re.search(r"(?m)^\s*modId\s*=\s*[\"']([^\"']+)", block)
        if not head or not found:
            continue
        if head.group(1) == "mods":
            ids.add(found.group(1))
        elif head.group(1).startswith("dependencies"):
            kind = re.search(r"(?mi)^\s*type\s*=\s*[\"'](\w+)", block)
            must = kind.group(1).lower() == "required" if kind else bool(re.search(r"(?mi)^\s*mandatory\s*=\s*true", block))
            if must and not re.search(r"(?mi)^\s*side\s*=\s*[\"']CLIENT", block):
                needs.add(found.group(1))
    return ids, needs


def dropped(server, new):
    """The files of the mods that the server has now, but the new version in this folder doesn't."""
    def mods(folder):
        found = {}
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            if name.lower().endswith(".jar"):
                try:
                    own, every, _ = mod_info(os.path.join(folder, name))
                    found[name] = own, every
                except PackError:
                    pass
        return found
    there = {i for _, every in mods(os.path.join(new, "mods")).values() for i in every}
    return [name for name, (own, _) in mods(os.path.join(server.dir, "mods")).items() if own and not own & there]


def extra_file(server, path):
    """Where an extra mod is now: where it was chosen, or else still in the mods folder."""
    inside = os.path.join(server.dir, "mods", os.path.basename(path))
    return next((p for p in (path, inside) if os.path.isfile(p)), None)


def _add_extras(server, folder, report):
    """Copies the extra mods into the new version, and checks that they can load there."""
    wanted = options(server)["extra"]
    if not wanted:
        return
    report("Checking your extra mods…")
    mods, there, every = os.path.join(folder, "mods"), {}, set()
    for name in os.listdir(mods):
        if name.lower().endswith(".jar"):
            try:
                own, inside, _ = mod_info(os.path.join(mods, name))
                there.update({mod: name for mod in own})
                every |= inside
            except PackError:
                pass
    added = []
    for path in wanted:
        source, name = extra_file(server, path), os.path.basename(path)
        if not source:
            raise PackError(f"Your extra mod {name} isn't at {path} any more. Choose it again, or take it off the list.")
        ids, inside, needs = mod_info(source)
        double = sorted({there[i] for i in ids if i in there})
        if double:
            report(f"{name} was left out, because the new version comes with it: {', '.join(double)}")
            continue
        shutil.copyfile(source, os.path.join(mods, name))
        there.update({i: name for i in ids})
        every |= inside
        added.append((name, needs))
    for name, needs in added:
        gone = sorted(needs - every)
        if gone:
            raise PackError(f"Your extra mod {name} needs {', '.join(gone)}, which the new version doesn't have. The server "
                            "wouldn't start with it, so nothing was changed. Add what it needs too, or take it off the list.")
        report(f"Added {name}")


# ---- the new version ----
def look_in(path):
    """{"root", "top": [...], "name", "version"} of a zip of server files. Raises PackError."""
    try:
        with zipfile.ZipFile(path) as z:
            names = [i.filename.replace("\\", "/") for i in z.infolist() if not i.is_dir()]
            for n in names:
                if n.startswith("/") or ":" in n or ".." in n.split("/"):
                    raise PackError("The zip has files that would go outside the server's folder, so it wasn't used.")
            jars = [n for n in names if re.fullmatch(r"(?:[^/]+/)?mods/[^/]+\.jar", n)]
            if not jars:
                if any(n.split("/")[-1] == "manifest.json" for n in names):
                    raise PackError("This is the pack for players, not its server files. On the pack's page, download the "
                                    "file whose name has Server in it.")
                raise PackError("There's no mods folder in this zip. Choose the pack's server files.")
            root = jars[0][:jars[0].index("mods/")]
            inside = [n[len(root):] for n in names if n.startswith(root)]
            about = next((n for n in inside if re.fullmatch(r"config/bcc(-common)?\.(json|toml)", n)), None)
            name, version = _bcc(z.read(root + about).decode("utf-8", "replace")) if about else ("", "")
            return {"root": root, "top": sorted({n.split("/")[0] for n in inside}), "name": name, "version": version,
                    "size": sum(i.file_size for i in z.infolist())}
    except (OSError, zipfile.BadZipFile, KeyError) as e:
        raise PackError(f"The zip can't be read: {e}. Download it again.")


def _unpack(path, root, folder, report):
    with zipfile.ZipFile(path) as z:
        items = [i for i in z.infolist() if not i.is_dir() and i.filename.replace("\\", "/").startswith(root)]
        total, done, shown = max(1, sum(i.file_size for i in items)), 0, -1
        for i in items:
            cancel.check()
            target = os.path.normpath(os.path.join(folder, i.filename.replace("\\", "/")[len(root):]))
            if not target.startswith(os.path.normpath(folder) + os.sep):
                raise PackError("The zip has files that would go outside the server's folder, so it wasn't used.")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(i) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 2 ** 20)
            done += i.file_size
            if done * 10 // total != shown:
                shown = done * 10 // total
                report(f"\rUnpacking: {shown * 10}%")


def loader_version(folder):
    """The NeoForge version a pack's files ask for, or ""."""
    for name in sorted(os.listdir(folder)):
        if name.lower().endswith((".bat", ".sh", ".txt")) and os.path.getsize(os.path.join(folder, name)) < 2 ** 18:
            with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
                m = re.search(r"NEOFORGE_VERSION\s*=\s*[\"']?(\d[\w.+-]*)", f.read())
            if m:
                return m.group(1)
    found = [re.fullmatch(r"neoforge-(\d[\w.+-]*)-installer\.jar", n) for n in os.listdir(folder)]
    return next((m.group(1) for m in found if m), "")


def _get(url, limit):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60) as r:
        data = cancel.read(r, limit + 1)
    if len(data) > limit:
        raise PackError("NeoForge's site sent something unexpected. Nothing was changed.")
    return data


def _install_loader(server, folder, report):
    """Puts the mod loader in the new version, which its start script would otherwise do on the first start."""
    if os.path.isdir(os.path.join(folder, "libraries")):
        return
    version = loader_version(folder)
    if not version:
        raise PackError("The app can't tell which NeoForge version this pack needs, so it can't update it. Packs for Forge and "
                        "Fabric aren't covered yet.")
    name = f"neoforge-{version}-installer.jar"
    jar = os.path.join(folder, name)
    if not os.path.isfile(jar):
        report(f"Downloading NeoForge {version} from maven.neoforged.net…")
        url = MAVEN.format(v=version)
        try:
            data, wanted = _get(url, 200 * 2 ** 20), _get(url + ".sha256", 1000).decode("ascii", "replace").split()
        except OSError as e:
            raise PackError(f"Couldn't download NeoForge: {getattr(e, 'reason', e)}. Nothing was changed.")
        if not wanted or hashlib.sha256(data).hexdigest() != wanted[0].lower():
            raise PackError("The NeoForge download was damaged. Nothing was changed. Try again.")
        with open(jar, "wb") as f:
            f.write(data)
    from . import java as javas, loaders
    java = javas.program(javas.needed_for(loaders.neoforge_minecraft(version)))
    if not java:
        raise PackError("Java isn't installed, or Windows can't find it. Install it under Settings, Java.")
    report(f"Installing NeoForge {version}. This takes a minute or two…")
    try:
        r = cancel.run([java, "-jar", jar, "--installServer", folder], cwd=folder, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, errors="replace", timeout=1800, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PackError(f"NeoForge's installer didn't finish: {e}. Nothing was changed.")
    if r.returncode or not os.path.isfile(os.path.join(folder, "libraries", "net", "neoforged", "neoforge", version, "win_args.txt")):
        lines = [x for x in (r.stdout + r.stderr).splitlines() if x.strip()]
        raise PackError("NeoForge's installer failed, so nothing was changed. It said: " + " ".join(lines[-3:])[-400:])


def prepare(server, path, report):
    """Makes the new version ready in a folder of its own. The server can keep running. Returns (folder, version)."""
    about, folder = look_in(path), os.path.join(server.dir, STAGING)
    now = installed(server.dir)[0]
    if now and about["name"] and now.lower() != about["name"].lower():
        raise PackError(f"This is {about['name']}, but the server runs {now}. Nothing was changed.")
    free = deploy.free_space(server.dir)
    need = about["size"] * 1.2 / 2 ** 30 + 1
    if free is not None and free < need:
        raise PackError(f"The update needs about {need:.0f} GB, and that drive has {free:.1f} GB free.")
    discard(server)  # what an interrupted update left behind
    os.makedirs(folder)
    try:
        _unpack(path, about["root"], folder, report)
        _add_extras(server, folder, report)
        gone = dropped(server, folder)
        if gone:
            report(f"Not in the new version: {', '.join(gone)}. Anything from these in the world disappears. To get it back, go "
                   "back to the previous version and restore the backup.")
        _install_loader(server, folder, report)
    except BaseException:
        discard(server)
        raise
    return folder, about["version"]


def discard(server):
    shutil.rmtree(os.path.join(server.dir, STAGING), ignore_errors=True)


# ---- swapping ----
def _move(source, target, moves):
    os.makedirs(os.path.dirname(target), exist_ok=True)
    os.replace(source, target)
    moves.append([source, target])


def _undo(moves):
    """Takes moves back, the last one first. Raises OSError at the first that can't be."""
    while moves:
        source, target = moves[-1]
        os.makedirs(os.path.dirname(source), exist_ok=True)
        os.replace(target, source)
        moves.pop()


def _worlds(server):
    level = server._setting({"config": "settings", "field": "level-name"}) or "world"
    return {level.lower(), level.lower() + "_nether", level.lower() + "_the_end", "world"}


def swap(server, new, version, report=lambda _: None):
    """Puts the new version in place. If anything goes wrong, everything is moved back. Returns the old one's folder."""
    top, (_, had) = server.dir, installed(server.dir)
    old = os.path.join(top, OLD, f"{datetime.datetime.now():%Y-%m-%d %H-%M-%S} {re.sub(r'[^\w.+-]', '_', had) or 'unknown'}")
    worlds, moves = _worlds(server), []
    fresh = {n.lower(): n for n in os.listdir(new)}
    script = (server.d.get("start_script") or "").lower()
    try:
        for name in os.listdir(top):  # a pack folder that the new version no longer has, or an older installer
            gone = name.lower() in PACK or re.fullmatch(r"neoforge-.*-installer\.jar", name)
            if gone and name.lower() not in worlds:
                _move(os.path.join(top, name), os.path.join(old, name), moves)
        for low, name in fresh.items():
            source, target = os.path.join(new, name), os.path.join(top, name)
            if low in worlds and os.path.isdir(source) or low in MINE and os.path.exists(target):
                continue
            if os.path.isdir(source) and os.path.isdir(target):
                for folder, _, files in os.walk(source):
                    for f in files:
                        a = os.path.join(folder, f)
                        rel = os.path.relpath(a, new)
                        b = os.path.join(top, rel)
                        if os.path.exists(b):
                            _move(b, os.path.join(old, rel), moves)
                        _move(a, b, moves)
                continue
            if os.path.exists(target):
                _move(target, os.path.join(old, name), moves)
            _move(source, target, moves)
        if script and not os.path.isfile(server.script):
            raise PackError(f"The new version has no {server.d['start_script']}.")
        _point_at_loader(server, new, old, moves)
        os.makedirs(old, exist_ok=True)
        with open(os.path.join(old, MARK), "w", encoding="utf-8") as f:
            json.dump({"from": had, "to": version, "moves": [[os.path.relpath(a, top), os.path.relpath(b, top)]
                                                             for a, b in moves]}, f)
    except Exception as e:
        try:
            _undo(moves)
        except OSError as x:
            raise PackError(f"The update failed ({e}), and not everything could be put back: {x}. The rest of the old version is "
                            f"in {old}. Close anything that has the server's folder open, and move it back by hand.")
        shutil.rmtree(old, ignore_errors=True)
        raise PackError(f"The update failed, and everything was put back as it was. {e}")
    _prune(server)
    return old


def _point_at_loader(server, new, old, moves):
    """A start script of someone's own names the old NeoForge version, so change that. Its old text is kept."""
    path, version = server.script, loader_version(server.dir)
    if not path or not version or not os.path.normcase(path).startswith(os.path.normcase(server.dir) + os.sep):
        return
    with open(path, "rb") as f:
        raw = f.read()
    fixed = re.sub(rb"(neoforged[\\/]neoforge[\\/])\d[\w.+-]*(?=[\\/])", lambda m: m.group(1) + version.encode(), raw)
    if fixed != raw:
        rel = os.path.relpath(path, server.dir)
        made = os.path.join(new, rel + ".changed")
        with open(made, "wb") as f:
            f.write(fixed)
        _move(path, os.path.join(old, rel), moves)
        _move(made, path, moves)


def previous(server):
    """The old versions that are kept, newest first: [(folder, version it was, version it became)]."""
    top, out = os.path.join(server.dir, OLD), []
    for name in sorted(os.listdir(top), reverse=True) if os.path.isdir(top) else []:
        try:
            with open(os.path.join(top, name, MARK), encoding="utf-8") as f:
                about = json.load(f)
            out.append((os.path.join(top, name), about["from"], about["to"]))
        except (OSError, ValueError, KeyError):
            continue
    return out


def _prune(server):
    for folder, _, _ in previous(server)[KEEP_OLD:]:
        shutil.rmtree(folder, ignore_errors=True)


def go_back(server, folder):
    """Undoes an update's moves. Only the newest one can be, because each one builds on the last."""
    with open(os.path.join(folder, MARK), encoding="utf-8") as f:
        pairs = [[os.path.join(server.dir, a), os.path.join(server.dir, b)] for a, b in json.load(f)["moves"]]
    discard(server)
    done = []
    try:
        for source, target in reversed(pairs):
            if not os.path.exists(target):
                continue  # the server has deleted it itself since
            if os.path.exists(source):  # the server has made it again since
                _move(source, os.path.join(server.dir, STAGING, "since", os.path.relpath(source, server.dir)), done)
            _move(target, source, done)
    except OSError as e:
        _undo(done)
        raise PackError(f"It couldn't go back, so the server is still on the new version. {e}")
    shutil.rmtree(folder, ignore_errors=True)
    discard(server)


# ---- the whole update ----
def update(server, path, report):
    """Updates to the version in the zip. The server only stops once the new version is ready to go."""
    server.check_room()
    new, version = prepare(server, path, report)
    try:
        def work():
            server.backup_first(report)
            report("Switching to the new version…")
            old = swap(server, new, version, report)
            report(f"Updated to {version or 'the new version'}. The old one is kept in {old}")
        server.while_stopped(work, report)
    finally:
        discard(server)


def undo(server, folder, report):
    def work():
        report("Putting the previous version back…")
        go_back(server, folder)
        report("The previous version is back.")
    server.while_stopped(work, report)
