"""Plugins and mods from Modrinth, on made-up servers and with made-up answers."""
import io
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from manager import auto_update, modrinth, mods, modpack, settings  # noqa: E402
from manager.modtools import Error  # noqa: E402
from manager.servers import load_games, make_server  # noqa: E402


def version(project, number, data, date="2026-01-01", kind="release", needs=(), name=None, loaders=("neoforge",)):
    name = name or f"{project}-{number}.jar"
    return {"id": f"{project}{number}", "project_id": project, "version_number": number, "version_type": kind,
            "name": f"{project} {number}", "date_published": date, "loaders": list(loaders), "dependencies": list(needs),
            "files": [{"filename": name, "url": modrinth.FILES + name, "primary": True, "size": len(data),
                       "hashes": {"sha512": hashlib.sha512(data).hexdigest()}}], "data": data}


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.home = os.path.join(self.dir, "server")
        for target, name, value in ((settings, "PATH", os.path.join(self.dir, "settings.json")),
                                    (auto_update, "HISTORY", os.path.join(self.dir, "history.txt")),
                                    (modrinth, "_ask", self.ask), (modrinth.updates, "_open", self.open)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        modrinth._known.clear()
        self.versions, self.asked = [], []
        self.write("server.properties", "server-port=1\n")
        self.write("run.bat", "java @user_jvm_args.txt @libraries/net/neoforged/neoforge/21.1.5/win_args.txt %*\n")
        self.write("libraries/net/neoforged/neoforge/21.1.5/win_args.txt", "--fml.mcVersion 1.21.1\n")
        self.server = self.make()

    def make(self):
        entry = {"id": "mc", "game": "minecraft", "install_dir": self.home, "start_script": "run.bat"}
        settings.put("servers", [entry])
        s = make_server(load_games()[0]["minecraft"], entry)
        s.backups = os.path.join(self.dir, "backups")
        s.process, s.backup_first = lambda: None, mock.Mock()
        return s

    def write(self, name, data):
        path = os.path.join(self.home, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return path

    def open(self, url):
        data = next(v["data"] for v in self.versions if v["files"][0]["url"] == url)
        whole = io.BytesIO(data)
        return mock.MagicMock(__enter__=lambda s: whole)

    def ask(self, path, data=None):
        self.asked.append(path)
        public = [{k: x for k, x in v.items() if k != "data"} for v in self.versions]
        by_hash = {v["files"][0]["hashes"]["sha512"]: v for v in public}
        if path == "/version_files":
            return {h: by_hash[h] for h in data["hashes"] if h in by_hash}
        if path == "/version_files/update":
            return {h: max((v for v in public if v["project_id"] == by_hash[h]["project_id"]), key=lambda v: v["date_published"])
                    for h in data["hashes"] if h in by_hash}
        if path.startswith("/projects?"):
            return [{"id": v["project_id"], "title": v["project_id"].capitalize()} for v in public]
        if path.startswith("/project/"):
            return [v for v in public if v["project_id"] == path.split("/")[2]]
        raise AssertionError(path)

    def files(self, folder="mods"):
        return sorted(os.listdir(os.path.join(self.home, folder)))


class Kinds(Case):
    def test_neoforge(self):
        k = modrinth.kind(self.server)
        self.assertEqual((k.loader, k.minecraft, k.pack), ("neoforge", "1.21.1", False))

    def test_the_version_the_script_runs(self):
        self.write("libraries/net/neoforged/neoforge/21.9.1/win_args.txt", "--fml.mcVersion 1.21.9\n")
        self.assertEqual(modrinth.kind(self.server).minecraft, "1.21.1")

    def test_forge(self):
        shutil.rmtree(os.path.join(self.home, "libraries"))
        self.write("run.bat", "java @libraries/net/minecraftforge/forge/1.21.4-54.0.25/win_args.txt %*\n")
        self.write("libraries/net/minecraftforge/forge/1.21.4-54.0.25/win_args.txt", "-cp x\n")
        k = modrinth.kind(self.server)
        self.assertEqual((k.loader, k.minecraft), ("forge", "1.21.4"))

    def test_fabric(self):
        shutil.rmtree(os.path.join(self.home, "libraries"))
        self.assertIsNone(modrinth.kind(self.server))
        self.write("run.bat", "java -Xmx4G -jar fabric.jar nogui\n")
        with zipfile.ZipFile(os.path.join(self.home, "fabric.jar"), "w") as z:
            z.writestr("install.properties", "fabric-loader-version=0.16.9\ngame-version=1.21.4\n")
        k = modrinth.kind(self.server)
        self.assertEqual((k.loader, k.minecraft), ("fabric", "1.21.4"))

    def test_paper(self):
        with mock.patch.object(modrinth.paper, "installed", return_value={"version": "26.2"}):
            k = modrinth.kind(self.server)
        self.assertEqual((k.loader, k.minecraft, os.path.basename(k.folder)), ("paper", "26.2", "plugins"))

    def test_a_modpack(self):
        self.write("config/bcc-common.toml", 'modpackName = "ATM"\nmodpackVersion = "1.0"\n')
        self.assertTrue(modrinth.kind(self.server).pack)


class Changing(Case):
    def setUp(self):
        super().setUp()
        self.k = modrinth.kind(self.server)

    def test_add_with_what_it_needs(self):
        self.versions = [version("lib", "1", b"lib"), version("cool", "2", b"cool", needs=[
            {"project_id": "lib", "dependency_type": "required"}, {"project_id": "extra", "dependency_type": "optional"}])]
        modrinth.add(self.server, self.k, "cool", lambda _: None)
        self.assertEqual(self.files(), ["cool-2.jar", "lib-1.jar"])
        self.assertEqual([(i.name, i.version) for i in modrinth.installed(self.server, self.k)], [("Cool", "2"), ("Lib", "1")])

    def test_update_replaces_the_old_file(self):
        old = self.write("mods/named by hand.jar", b"one")
        self.write("mods/mine.jar", b"unknown")
        self.versions = [version("cool", "1", b"one"), version("cool", "2", b"two", "2026-02-01")]
        found = modrinth.newer(self.server, self.k)
        self.assertEqual({p: v["version_number"] for p, v in found.items()}, {old: "2"})
        modrinth.update(self.server, self.k, found, lambda _: None)
        self.server.backup_first.assert_called_once()
        self.assertEqual(self.files(), ["cool-2.jar", "mine.jar"])
        kept = [f for _, _, files in os.walk(self.server.backups) for f in files]
        self.assertEqual(kept, ["named by hand.jar"])
        self.assertEqual(modrinth.newer(self.server, self.k), {})

    def test_no_unfinished_version_over_a_finished_one(self):
        self.write("mods/cool.jar", b"one")
        self.versions = [version("cool", "1", b"one"), version("cool", "2b", b"two", "2026-02-01", "beta")]
        self.assertEqual(modrinth.newer(self.server, self.k), {})

    def test_never_an_older_one(self):
        self.write("mods/cool.jar", b"two")
        self.versions = [version("cool", "2", b"two", "2026-02-01")]
        with mock.patch.object(modrinth, "_ask", side_effect=lambda p, d=None: {
                h: version("cool", "1", b"one") for h in d["hashes"]} if p.endswith("update") else self.ask(p, d)):
            self.assertEqual(modrinth.newer(self.server, self.k), {})

    def test_damaged_or_odd_downloads_change_nothing(self):
        self.versions = [version("cool", "1", b"one")]
        self.versions[0]["data"] = b"other"
        with self.assertRaises(Error):
            modrinth.add(self.server, self.k, "cool", lambda _: None)
        for name, url in (("..\\x.jar", None), ("x.exe", None), ("x.jar", "https://example.com/x.jar")):
            self.versions = [version("cool", "1", b"one", name=name)]
            if url:
                self.versions[0]["files"][0]["url"] = url
            with self.assertRaises(Error):
                modrinth.add(self.server, self.k, "cool", lambda _: None)
        self.assertFalse(os.path.exists(os.path.join(self.home, "mods")))

    def test_no_version_that_fits(self):
        with self.assertRaisesRegex(Error, "NeoForge 1.21.1"):
            modrinth.add(self.server, self.k, "cool", lambda _: None)

    def test_incompatible(self):
        self.write("mods/bad.jar", b"bad")
        self.versions = [version("bad", "1", b"bad"), version("cool", "1", b"one", needs=[
            {"project_id": "bad", "dependency_type": "incompatible"}])]
        with self.assertRaisesRegex(Error, "work together"):
            modrinth.add(self.server, self.k, "cool", lambda _: None)

    def test_running(self):
        self.server.process = lambda: 1
        with self.assertRaises(Error):
            modrinth.add(self.server, self.k, "cool", lambda _: None)

    def test_remove(self):
        self.write("mods/cool.jar", b"one")
        self.versions = [version("cool", "1", b"one")]
        to = modrinth.remove(self.server, self.k, modrinth.installed(self.server, self.k)[0])
        self.assertEqual((self.files(), os.listdir(to)), ([], ["cool.jar"]))


class Packs(Case):
    def test_only_added_ones_and_the_pack_keeps_them(self):
        self.write("config/bcc-common.toml", 'modpackName = "ATM"\nmodpackVersion = "1.0"\n')
        self.write("mods/pack.jar", b"pack")
        k = modrinth.kind(self.server)
        self.versions = [version("pack", "1", b"pack"), version("pack", "2", b"new", "2026-03-01"), version("cool", "1", b"one")]
        self.assertEqual(modrinth.installed(self.server, k), [])
        with self.assertRaisesRegex(Error, "part of the modpack"):
            modrinth.add(self.server, k, "pack", lambda _: None)
        modrinth.add(self.server, k, "cool", lambda _: None)
        path = os.path.join(self.home, "mods", "cool-1.jar")
        self.assertEqual(modpack.options(self.server)["extra"], [path])
        self.versions.append(version("cool", "2", b"two", "2026-02-01"))
        found = modrinth.newer(self.server, k)
        self.assertEqual(list(found), [path])
        modrinth.update(self.server, k, found, lambda _: None)
        self.assertEqual([os.path.basename(p) for p in modpack.options(self.server)["extra"]], ["cool-2.jar"])
        modrinth.remove(self.server, k, modrinth.installed(self.server, k)[0])
        self.assertEqual((modpack.options(self.server)["extra"], self.files()), ([], ["pack.jar"]))


class Scheduled(Case):
    def test_only_when_wanted(self):
        self.write("mods/cool.jar", b"one")
        self.versions = [version("cool", "1", b"one"), version("cool", "2", b"two", "2026-02-01")]
        settings.put("schedule", {**auto_update.DEFAULT, "on": True, "servers": ["mc"], "wait": False})
        self.assertTrue(auto_update.can_schedule(self.server) and not auto_update.has_pack(self.server))
        self.server.while_stopped = lambda work, report: work()
        for name, value in (("load_servers", lambda _: ([self.server], [])), ("_allowed", lambda s: None)):
            p = mock.patch.object(auto_update, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.assertEqual(auto_update.run_scheduled(), 0)
        self.assertEqual(self.files(), ["cool.jar"])
        mods.set_automatic(self.server, True)
        self.assertEqual(auto_update.run_scheduled(), 0)
        self.assertEqual(self.files(), ["cool-2.jar"])
        self.assertIn("updated cool 2", auto_update.history()[-1])


class Tab(Case):
    def test_tab_and_search(self):
        from PyQt5 import QtWidgets as W
        from manager import modrinth_tab
        self.app = W.QApplication.instance() or W.QApplication([])
        self.write("mods/cool.jar", b"one")
        self.write("mods/mine.jar", b"unknown")
        self.versions = [version("cool", "1", b"one"), version("cool", "2", b"two", "2026-02-01")]
        win = mock.Mock(job=None, download=None)
        win.run_job = lambda title, work, report=None, done=None, **_: (work(report or (lambda _: None)), done and done())
        page = mock.Mock(snap={"running": False})
        tab = modrinth_tab.ModrinthTab(win, self.server, page, modrinth.kind(self.server))
        self.server.while_stopped = lambda work, report: work()
        tab.check()
        self.assertEqual([r[1:] for r in tab.rows], [("1", "2 is available"), ("", "Not on Modrinth, so it can't be updated here")])
        tab.table.selectRow(1)
        self.assertFalse(tab.one_b.isEnabled())
        self.assertTrue(tab.remove_b.isEnabled())
        tab.update_them(tab.newer)
        self.assertEqual(tab.rows[0], ("Cool", "2", ""))
        with mock.patch.object(modrinth, "search", return_value=[]):
            d = modrinth_tab.SearchDialog(None, tab.kind, {"cool"})
            d.turn = 5
            hit = {"title": "New", "project_id": "new", "slug": "new", "downloads": 1200, "client_side": "required"}
            d.show_answer(5, [{**hit, "title": "Cool", "project_id": "cool"}, hit])
            self.assertEqual((d.table.item(0, 3).text(), d.table.item(1, 3).text()), ("Installed", "Players need it too"))
            d.table.selectRow(0)
            self.assertFalse(d.add_b.isEnabled())
            d.table.selectRow(1)
            d.add()
            self.assertEqual(d.chosen, hit)

    def test_offline(self):
        self.write("mods/cool.jar", b"one")
        from PyQt5 import QtWidgets as W
        from manager import modrinth_tab
        self.app = W.QApplication.instance() or W.QApplication([])
        tab = modrinth_tab.ModrinthTab(mock.Mock(job=None, download=None), self.server, mock.Mock(snap=None),
                                       modrinth.kind(self.server))
        with mock.patch.object(modrinth, "_ask", side_effect=Error("Couldn't reach Modrinth")):
            tab.look()
        tab.refresh()
        self.assertEqual(tab.rows, [("cool", "", "")])
        self.assertIn("Couldn't reach", tab.problem.text())


if __name__ == "__main__":
    unittest.main()
