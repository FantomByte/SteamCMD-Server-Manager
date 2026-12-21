"""Minecraft mod loaders: which versions there are, creating a server and updating it. Nothing is downloaded or run."""
import hashlib
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from manager import auto_update, loaders, minecraft_new, settings  # noqa: E402
from manager.servers import load_games, make_server  # noqa: E402

LISTS = {loaders.NEOFORGE_LIST: b'{"versions": ["20.2.3-beta", "21.0.9", "21.1.9", "21.1.10", "21.1.11-beta", "26.1.2.30", "26.4.0.3-beta",'
                                b'"0.25w14craftmine.3-beta", "26.1.0.0-alpha.1+snapshot-1"]}',
         loaders.FORGE + "/maven-metadata.xml": b"<version>1.21.4-54.0.25</version><version>1.21.4-54.1.2</version>"
                                                b"<version>1.12.2-14.23.5.2860</version><version>26.4-67.0.8</version>",
         loaders.FORGE_BEST: b'{"promos": {"1.21.4-recommended": "54.0.25", "26.4-latest": "67.0.8"}}',
         loaders.FABRIC_META + "/game": b'[{"version": "26w1a", "stable": false}, {"version": "1.21.4", "stable": true}]',
         loaders.FABRIC_META + "/loader": b'[{"version": "0.20.1", "stable": true}, {"version": "0.16.9", "stable": false}]',
         loaders.FABRIC_META + "/installer": b'[{"version": "2.0.0", "stable": false}, {"version": "1.1.2", "stable": true}]'}
JAR = b"installer"


def fabric_jar(path, version):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/MANIFEST.MF", "Main-Class: net.fabricmc.loader.launch.server.FabricServerLauncher\r\nClass-Path: "
                   f"libraries/net/fabricmc/fabric-lo\r\n ader/{version}/fabric-loader-{version}.jar libraries/x.jar\r\n")


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.home, self.asked, self.checksum, self.fails = os.path.join(self.dir, "server"), [], hashlib.sha256(JAR).hexdigest(), False
        for target, name, value in ((settings, "PATH", os.path.join(self.dir, "settings.json")), (loaders, "_get", self.get),
                                    (loaders.subprocess, "run", self.install), (loaders.shutil, "which", lambda n: "java"),
                                    (minecraft_new, "java_major", lambda java=None: 25),
                                    (minecraft_new, "vanilla_versions", lambda: [("1.21.4", "u"), ("1.21.1", "u")]),
                                    (minecraft_new, "vanilla_download", lambda u: {"java": 21})):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def get(self, url, limit=0):
        self.asked.append(url)
        return self.checksum.encode() if url.endswith(".sha256") else JAR if url.endswith(".jar") else LISTS[url]

    def install(self, args, cwd, **_):
        """What the installers do."""
        with open(args[2], "rb") as f:
            self.assertEqual(f.read(), JAR)
        folder = args[args.index("-dir") + 1] if "-dir" in args else args[args.index("--installServer") + 1]
        if self.fails:
            return mock.Mock(returncode=1, stdout="It broke", stderr="")
        if "-dir" in args:
            fabric_jar(os.path.join(folder, "fabric-server-launch.jar"), args[args.index("-loader") + 1])
            with zipfile.ZipFile(os.path.join(folder, "server.jar"), "w") as z:
                z.writestr("version.json", '{"id": "%s"}' % args[args.index("-mcversion") + 1])
        else:
            url = self.asked[-1]
            loader = "neoforge" if "neoforged" in url else "forge"
            full = url.split("/")[-2]
            mc = "1.21.1" if loader == "neoforge" else full.split("-")[0]
            self.write(folder, f"libraries/{loaders.PLACES[loader]}/{full}/win_args.txt", f"--fml.mcVersion {mc}\n" + (f"-Dx=1 -jar forge-{full}-shim.jar\n" if loader == "forge" else ""))
            if loader == "forge":
                self.write(folder, f"forge-{full}-shim.jar", full)
            self.write(folder, "libraries/shared.jar", "new")
            self.write(folder, "run.bat", "pause")
            self.write(folder, "user_jvm_args.txt", "# Xmx\n-Xmx1G\n")
        return mock.Mock(returncode=0, stdout="", stderr="")

    @staticmethod
    def write(folder, name, text):
        path = os.path.join(folder, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", newline="") as f:
            f.write(text)

    def read(self, name):
        with open(os.path.join(self.home, name)) as f:
            return f.read()

    def create(self, kind, version):
        entry = minecraft_new.create(kind, {"id": "minecraft", "name": "Modded", "install_dir": self.home}, version, 6, [],
                                     lambda _: None, True)
        settings.put("servers", [entry])
        s = make_server(load_games()[0]["minecraft"], entry)
        s.process, s.backup_first = lambda: None, mock.Mock()
        return s


class Versions(Case):
    def test_neoforge(self):
        for v, mc in (("21.1.5", "1.21.1"), ("21.0.5", "1.21"), ("20.4.1-beta", "1.20.4"), ("26.1.2.130", "26.1.2"),
                      ("26.4.0.14-beta", "26.4"), ("47.1.3", None), ("21.1", None), ("26.1.5", None)):
            self.assertEqual(loaders.neoforge_minecraft(v), mc, v)
        self.assertEqual(loaders.versions("neoforge"), (["26.4", "26.1.2", "1.21.1", "1.21", "1.20.2"], "26.1.2"))
        self.assertEqual(loaders.builds("neoforge", "1.21.1"), ["21.1.10", "21.1.9"])
        self.assertEqual(loaders.builds("neoforge", "26.4"), ["26.4.0.3-beta"])

    def test_forge(self):
        self.assertEqual(loaders.versions("forge"), (["26.4", "1.21.4"], "1.21.4"))
        self.assertEqual((loaders.best("forge", "1.21.4"), loaders.best("forge", "26.4")), ("54.0.25", "67.0.8"))

    def test_fabric(self):
        self.assertEqual(loaders.versions("fabric"), (["1.21.4"], "1.21.4"))


class Making(Case):
    def test_neoforge(self):
        s = self.create("neoforge", "1.21.1")
        self.assertEqual(loaders.installed(s), {"loader": "neoforge", "minecraft": "1.21.1", "version": "21.1.10"})
        self.assertIn("@user_jvm_args.txt @libraries/net/neoforged/neoforge/21.1.10/win_args.txt nogui", self.read("StartServer.bat"))
        self.assertIn("-Xmx6G", self.read("user_jvm_args.txt"))
        self.assertIn("eula=true", self.read("eula.txt"))
        self.assertFalse(os.path.exists(os.path.join(self.home, "run.bat")))
        self.assertFalse([n for n in os.listdir(self.home) if n.startswith("installer")])
        self.assertTrue(auto_update.can_schedule(s) and not auto_update.is_pack(s) and not auto_update.has_pack(s))

    def test_forge_and_fabric(self):
        self.assertEqual(loaders.installed(self.create("forge", "1.21.4"))["version"], "54.0.25")
        shutil.rmtree(self.home)
        s = self.create("fabric", "1.21.4")
        self.assertEqual(loaders.installed(s), {"loader": "fabric", "minecraft": "1.21.4", "version": "0.20.1"})
        self.assertIn(loaders.FABRIC + "/1.1.2/fabric-installer-1.1.2.jar", self.asked)

    def test_nothing_is_left_when_it_fails(self):
        self.fails = True
        with self.assertRaisesRegex(loaders.LoaderError, "It broke"):
            self.create("neoforge", "1.21.1")
        self.fails, self.checksum = False, "0" * 64
        with self.assertRaisesRegex(loaders.LoaderError, "checksum"):
            self.create("neoforge", "1.21.1")
        self.assertFalse(os.path.exists(self.home))


class Updating(Case):
    def test_neoforge_and_back(self):
        with mock.patch.object(loaders, "best", return_value="21.1.9"):
            s = self.create("neoforge", "1.21.1")
        self.write(self.home, "libraries/shared.jar", "old")
        self.assertEqual(loaders.newer(loaders.installed(s)), ["21.1.10"])
        self.assertIsNone(loaders.previous(s))
        loaders.update(s, "21.1.10", lambda _: None)
        s.backup_first.assert_called_once()
        self.assertEqual((loaders.installed(s)["version"], loaders.previous(s)), ("21.1.10", "21.1.9"))
        self.assertEqual(self.read("libraries/shared.jar"), "old")
        self.assertFalse(os.path.exists(os.path.join(self.home, loaders.STAGE)))
        loaders.go_back(s, lambda _: None)
        self.assertEqual((loaders.installed(s)["version"], loaders.previous(s)), ("21.1.9", None))

    def test_forge_with_its_jar(self):
        s = self.create("forge", "1.21.4")
        loaders.update(s, "54.1.2", lambda _: None)
        self.assertEqual((loaders.installed(s)["version"], loaders.previous(s)), ("54.1.2", "54.0.25"))
        self.assertEqual(self.read("forge-1.21.4-54.1.2-shim.jar"), "1.21.4-54.1.2")  # it can't start without this
        loaders.go_back(s, lambda _: None)
        self.assertEqual(loaders.installed(s)["version"], "54.0.25")
        loaders.update(s, "54.1.2", lambda _: None)
        os.remove(os.path.join(self.home, "forge-1.21.4-54.0.25-shim.jar"))
        self.assertIsNone(loaders.previous(s))

    def test_not_ready_by_the_last_runs_answer(self):
        import time
        from manager import minecraft
        s, proc = self.create("fabric", "1.21.4"), mock.Mock()
        proc.memory_info.return_value.rss, proc.cpu_percent.return_value = 1, 0
        s.process, proc.create_time.return_value = lambda: proc, time.time() - 60
        with mock.patch.object(minecraft, "ping", return_value=(0, [], "1.21.4")):
            self.assertEqual(s.snapshot([])["state"], "Running")
        proc.create_time.return_value = time.time()  # started again within seconds
        with mock.patch.object(minecraft, "ping", side_effect=OSError):
            self.assertEqual(s.snapshot([])["state"], "Starting")

    def test_fabric_and_back(self):
        with mock.patch.object(loaders, "best", return_value="0.16.9"):
            s = self.create("fabric", "1.21.4")
        loaders.update(s, "0.20.1", lambda _: None)
        self.assertEqual((loaders.installed(s)["version"], loaders.previous(s)), ("0.20.1", "0.16.9"))
        self.assertIn("-jar fabric-server-launch-0.20.1.jar nogui", self.read("StartServer.bat"))
        loaders.go_back(s, lambda _: None)
        self.assertEqual(loaders.installed(s)["version"], "0.16.9")

    def test_a_failure_changes_nothing(self):
        with mock.patch.object(loaders, "best", return_value="21.1.9"):
            s = self.create("neoforge", "1.21.1")
        before, self.fails = self.read("StartServer.bat"), True
        s.while_stopped = mock.Mock()
        with self.assertRaises(loaders.LoaderError):
            loaders.update(s, "21.1.10", lambda _: None)
        s.while_stopped.assert_not_called()
        self.assertEqual(self.read("StartServer.bat"), before)
        with self.assertRaisesRegex(loaders.LoaderError, "isn't newer"):
            loaders.update(s, "21.1.9", lambda _: None)

    def test_a_pack_is_left_alone(self):
        s = self.create("neoforge", "1.21.1")
        s.d["modpack"] = {"slug": "atm"}
        self.assertIsNone(loaders.installed(s))

    def test_the_add_page(self):
        from PyQt5 import QtTest, QtWidgets as W
        from manager.add_page import AddPage
        self.app = W.QApplication.instance() or W.QApplication([])
        win, jobs = mock.Mock(job=None, download=None, games=load_games()[0], servers=[]), []
        win.run_job = lambda title, work, done=None, **_: (jobs.append(title), work(None), done())
        settings.put("servers", [])
        page = AddPage(win)
        page.game.setCurrentIndex(page.game.findData("minecraft"))
        win.job = object()  # something else is being done
        page.kind.setCurrentIndex(page.kind.findData("neoforge"))
        self.assertEqual(page.mc_version.count(), 0)
        win.job = None
        QtTest.QTest.qWait(500)
        self.assertEqual(page.mc_version.currentText(), "26.1.2")
        jobs.clear()
        with mock.patch.object(loaders, "versions", side_effect=loaders.LoaderError("Couldn't reach it")):
            page.kind.setCurrentIndex(page.kind.findData("forge"))
            QtTest.QTest.qWait(400)
        self.assertEqual((page.mc_note.text(), len(jobs)), ("Couldn't reach it", 1))  # not asked over and over

    def test_tab(self):
        from PyQt5 import QtWidgets as W
        from manager.loader_tab import LoaderTab
        self.app = W.QApplication.instance() or W.QApplication([])
        with mock.patch.object(loaders, "best", return_value="21.1.9"):
            s = self.create("neoforge", "1.21.1")
        win = mock.Mock(job=None, download=None)
        win.run_job = lambda title, work, report=None, done=None, **_: (work(lambda _: None), done())
        tab = LoaderTab(win, s, mock.Mock(snap=None), loaders.installed(s))
        self.assertFalse(tab.update_b.isEnabled() or tab.back_b.isEnabled())
        tab.check()
        self.assertEqual(tab.versions.currentData(), "21.1.10")
        tab.update()
        self.assertEqual((tab.state.text(), tab.back), ("Up to date", "21.1.9"))
        tab.go_back()
        self.assertEqual(tab.have["version"], "21.1.9")


if __name__ == "__main__":
    unittest.main()
