"""Several worlds for one server, laid out as the real games do it. No server is started."""
import gzip
import os
import shutil
import struct
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PyQt5 import QtTest, QtWidgets as W  # noqa: E402
from manager import backups, paper, settings, worlds, worlds_tab  # noqa: E402
from manager.servers import load_games, make_server  # noqa: E402

app = W.QApplication.instance() or W.QApplication([])
quiet = lambda _: None  # noqa: E731
GAMES = load_games()[0]


def level(version):
    """A level.dat with the parts that matter, and some that have to be skipped."""
    def text(s):
        return struct.pack(">H", len(s)) + s.encode()
    inside = b"\x08" + text("Name") + text(version) + b"\x03" + text("Id") + struct.pack(">i", 5) + b"\x00"
    data = (b"\x0b" + text("numbers") + struct.pack(">iii", 2, 1, 2) + b"\x09" + text("list") + b"\x08" + struct.pack(">i", 2) + text("a") +
            text("b") + b"\x0a" + text("Version") + inside + b"\x00")
    return gzip.compress(b"\x0a" + text("") + b"\x0a" + text("Data") + data + b"\x00")


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for target, name, value in ((settings, "PATH", "settings.json"), (backups, "ROOT", "backups")):
            p = mock.patch.object(target, name, os.path.join(self.dir, value))
            p.start()
            self.addCleanup(p.stop)
        self.home = os.path.join(self.dir, "server")
        self.running, self.log = False, []

    def put(self, path, data="x", top=None):
        full = os.path.join(top or self.home, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return full

    def read(self, path):
        with open(os.path.join(self.home, path), encoding="utf-8") as f:
            return f.read()

    def make(self, game, **more):
        entry = {"id": game, "game": game, "install_dir": self.home, **more}
        settings.put_server(entry)
        s = make_server(GAMES[game], entry)
        s.backups = os.path.join(self.dir, "kept")
        s.process = lambda: mock.Mock(pid=1) if self.running else None

        def stop():
            self.running = False
            self.log.append("stop")

        def start():
            self.running = True
            self.log.append("start")
        s.stop, s.start = stop, start
        return s

    def names(self, s):
        return [f["name"] for f in worlds.found(s)]


class Minecraft(Case):
    def setUp(self):
        super().setUp()
        self.put("server.properties", "motd=x\nlevel-name=world\nlevel-seed=5\n")
        self.put("world/level.dat", level("1.21.4"))
        self.put("world/region/r.0.0.mca", "home")
        self.put("world_nether/level.dat", level("1.21.4"))
        self.put("mods/readme.txt")
        self.s = self.make("minecraft")
        self.mine = "1.21.4"
        for target, name, value in ((worlds, "_server_version", lambda _: self.mine),
                                    (type(self.s), "exe", self.put("java.exe"))):  # not this PC's Java
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_version(self):
        self.assertEqual(worlds.version(os.path.join(self.home, "world")), "1.21.4")
        for damaged in (b"", b"no", gzip.compress(b"\x0a\x00"), gzip.compress(level("1.2")[:20])):
            self.put("bad/level.dat", damaged)
            self.assertEqual(worlds.version(os.path.join(self.home, "bad")), "")

    def test_found(self):
        self.put("Old one/level.dat", level("1.20.1"))
        found = worlds.found(self.s)
        self.assertEqual([(f["name"], f["played"], f["version"]) for f in found], [("world", True, "1.21.4"), ("Old one", False, "1.20.1")])

    def test_switch(self):
        self.put("Old one/level.dat", level("1.20.1"))
        self.running = True
        worlds.switch(self.s, "Old one", quiet)
        self.assertEqual(self.log, ["stop", "start"])
        self.assertIn("level-name=Old one\n", self.read("server.properties"))
        self.assertTrue(os.path.isfile(os.path.join(self.home, "world", "level.dat")))
        made, = backups.backups(self.s)
        self.assertEqual(made["reason"], "before changing world")
        self.assertEqual([os.path.basename(f) for f in backups.contents(made["path"])["folders"]], ["world", "world_nether"])
        self.running = False
        worlds.switch(self.s, "world", quiet)
        self.assertEqual(worlds.current(self.s), "world")

    def test_nothing_changes_without_a_backup(self):
        self.put("Old one/level.dat", level("1.20.1"))
        with mock.patch.object(backups, "make", side_effect=backups.BackupError("disk full")), self.assertRaisesRegex(Exception, "disk full"):
            worlds.switch(self.s, "Old one", quiet)
        self.assertEqual(worlds.current(self.s), "world")

    def test_newer_world(self):
        self.put("New one/level.dat", level("26.1.2"))
        with self.assertRaisesRegex(worlds.WorldError, "older version"):
            worlds.switch(self.s, "New one", quiet)
        self.mine = "26.2"
        worlds.switch(self.s, "New one", quiet)

    def test_fresh(self):
        worlds.fresh(self.s, "Season 2", quiet, "abc")
        text = self.read("server.properties")
        self.assertIn("level-name=Season 2\n", text)
        self.assertIn("level-seed=abc\n", text)
        self.assertEqual(self.names(self.s), ["Season 2", "world"])
        for bad in ("mods", "WORLD", "a/b", "..", "con", "", "x.", "world_nether", "é"):
            with self.assertRaises(worlds.WorldError, msg=bad):
                worlds.fresh(self.s, bad, quiet)
        with self.assertRaises(worlds.WorldError):
            worlds.fresh(self.s, "Other", quiet, "a\nmotd=b")

    def test_bring_in(self):
        there = os.path.join(self.dir, "saves", "My World")
        self.put("level.dat", level("1.21.1"), there)
        self.put("session.lock", "x", there)
        self.put("DIM-1/region/r.mca", "nether", there)
        self.running = True
        self.assertEqual(worlds.bring_in(self.s, there, "", quiet), "My World")
        self.assertEqual(self.log, [])  # it doesn't have to stop
        self.assertEqual(sorted(os.listdir(os.path.join(self.home, "My World"))), ["DIM-1", "level.dat"])
        self.assertEqual(self.names(self.s), ["world", "My World"])
        with self.assertRaisesRegex(worlds.WorldError, "already"):
            worlds.bring_in(self.s, there, "", quiet)
        with self.assertRaisesRegex(worlds.WorldError, "own worlds"):
            worlds.bring_in(self.s, self.dir, "Again", quiet)
        self.put("level.dat", level("26.1"), there)
        with self.assertRaisesRegex(worlds.WorldError, "Update the server first"):
            worlds.bring_in(self.s, there, "Again", quiet)
        self.assertFalse([n for n in os.listdir(self.home) if n.startswith(".importing")])

    def test_from_paper(self):
        there = os.path.join(self.dir, "paper")
        self.put("base/level.dat", level("1.21.1"), there)
        self.put("base_nether/DIM-1/region/r.mca", "nether", there)
        worlds.bring_in(self.s, os.path.join(there, "base"), "A", quiet)
        self.assertEqual(self.read("A/DIM-1/region/r.mca"), "nether")
        with mock.patch.object(paper, "is_paper", lambda _: True):
            worlds.bring_in(self.s, os.path.join(there, "base"), "B", quiet)
        self.assertEqual(self.read("B_nether/DIM-1/region/r.mca"), "nether")
        self.assertNotIn("B_nether", self.names(self.s))

    def zip(self, files):
        path = os.path.join(self.dir, "Friday.zip")
        with zipfile.ZipFile(path, "w") as z:
            for name, data in files.items():
                z.writestr(name, data)
        return path

    def test_zip(self):
        self.assertEqual(worlds.bring_in(self.s, self.zip({"a/b/level.dat": level("1.21")}), "Mine", quiet), "Mine")
        self.assertEqual(worlds.bring_in(self.s, self.zip({"level.dat": level("1.21")}), "", quiet), "Friday")
        with self.assertRaisesRegex(worlds.WorldError, "more than one"):
            worlds.bring_in(self.s, self.zip({"a/level.dat": b"", "b/level.dat": b""}), "X", quiet)
        with self.assertRaisesRegex(worlds.WorldError, "no world"):
            worlds.bring_in(self.s, self.zip({"a.txt": b""}), "X", quiet)
        with self.assertRaisesRegex(worlds.WorldError, "outside"):
            worlds.bring_in(self.s, self.zip({"../../evil/level.dat": b""}), "X", quiet)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "evil")))

    def test_backup_folders_follow(self):
        self.put("config/a.txt")
        chosen = [os.path.join(self.home, "world"), os.path.join(self.home, "config")]
        s = self.make("minecraft", backup_folders=chosen)
        worlds.fresh(s, "Season 2", quiet)
        self.assertEqual(settings.servers()[0]["backup_folders"], [chosen[1], os.path.join(self.home, "Season 2")])
        self.put("Season 2/level.dat", level("1.21.4"))
        s = self.make("minecraft", backup_folders=[os.path.join(self.dir, "elsewhere")])
        with self.assertRaisesRegex(worlds.WorldError, "Backups tab"):
            worlds.switch(s, "world", quiet)

    def test_restoring_another_worlds_backup_keeps_what_was_there(self):
        self.put("Old one/level.dat", level("1.20.1"))
        worlds.switch(self.s, "Old one", quiet)
        path = backups.backups(self.s)[0]["path"]
        self.put("world/region/r.0.0.mca", "played on")
        backups.restore(self.s, path, quiet)
        self.assertEqual(self.read("world/region/r.0.0.mca"), "home")
        kept, = [n for n in os.listdir(self.home) if n.startswith("world before")]
        self.assertEqual(self.read(kept + "/region/r.0.0.mca"), "played on")

    def test_tab(self):
        self.put("Old one/level.dat", level("1.20.1"))
        win = mock.Mock(job=None, download=None)
        win.run_job = lambda title, work, report=None, done=None, **_: (work(quiet), done and done())
        tab = worlds_tab.WorldsTab(win, self.s, mock.Mock(snap=None))

        def wait():
            while tab.looking:
                QtTest.QTest.qWait(10)
        tab.look()
        wait()
        self.assertEqual([tab.table.item(r, 0).text() for r in range(2)], ["world", "Old one"])
        tab.table.selectRow(0)
        self.assertFalse(tab.switch_b.isEnabled())
        tab.table.selectRow(1)
        self.assertTrue(tab.switch_b.isEnabled())
        tab.switch()
        wait()
        self.assertEqual(tab.table.item(0, 0).text(), "Old one")


class Others(Case):
    def test_valheim(self):
        saves = os.path.join(self.dir, "Valheim")
        self.put("StartServer.bat", f'valheim_server -name "X" -port 2456 -world "Home" -password "secret" -savedir "{saves}"\r\n')
        for path in ("Home/_main.1.fwl2", "Home_backup_auto-20261124-200905/_main.1.fwl2"):
            self.put("worlds_local/" + path, top=saves)
        for end in (".fwl", ".db", ".db.old"):
            self.put("worlds_local/Older" + end, top=saves)
        s = self.make("valheim", start_script="StartServer.bat")
        self.assertEqual(self.names(s), ["Home", "Older"])
        there = os.path.join(self.dir, "mine")
        self.put("Trip.fwl", top=there)
        with self.assertRaisesRegex(worlds.WorldError, "Trip.db is missing"):
            worlds.bring_in(s, os.path.join(there, "Trip.fwl"), "Other", quiet)
        self.put("Trip.db", top=there)
        self.assertEqual(worlds.bring_in(s, os.path.join(there, "Trip.db"), "Other", quiet), "Trip")
        worlds.switch(s, "Trip", quiet)
        self.assertIn('-world "Trip"', self.read("StartServer.bat"))
        self.assertIn('-password "secret"', self.read("StartServer.bat"))
        self.assertEqual(len(backups.backups(s)), 1)

    def test_v_rising(self):
        self.put("StartServer.bat", 'VRisingServer.exe -persistentDataPath ".\\save-data" -serverName "X" -saveName "FantomV"\r\n')
        for v in ("v3", "v4", "v10"):
            self.put(f"save-data/Saves/{v}/FantomV/AutoSave_1.save.gz")
        self.put("save-data/Saves/v10/Second/AutoSave_1.save.gz")
        self.put("save-data/Saves/v4/Gone/AutoSave_1.save.gz")
        s = self.make("v_rising", start_script="StartServer.bat")
        self.assertEqual(self.names(s), ["FantomV", "Second"])
        worlds.switch(s, "Second", quiet)
        self.assertEqual(worlds.current(s), "Second")

    def test_terraria(self):
        there = os.path.join(self.home, "Worlds")
        self.put("Worlds/Cave.wld")
        self.put("Worlds/Cave.wld.bak")
        self.put("serverconfig.txt", f"world={there}\\Cave.wld\r\nworldname=Cave\r\nautocreate=2\r\n")
        s = self.make("terraria")
        self.assertEqual(self.names(s), ["Cave"])
        worlds.fresh(s, "Deep", quiet)
        self.assertIn(f"world={there}\\Deep.wld", self.read("serverconfig.txt"))
        self.assertIn("worldname=Deep", self.read("serverconfig.txt"))
        self.assertEqual(self.names(s), ["Deep", "Cave"])
        worlds.bring_in(s, self.put("Sky.wld", top=self.dir), "Sky", quiet)
        self.assertEqual(self.names(s), ["Deep", "Cave", "Sky"])

    def test_palworld(self):
        one, two = "A" * 32, "B" * 32
        ini = "Pal/Saved/Config/WindowsServer/GameUserSettings.ini"
        self.put(f"Pal/Saved/SaveGames/0/{one}/Level.sav")
        s = self.make("palworld")
        with self.assertRaisesRegex(worlds.WorldError, "Start it once"):
            worlds.found(s)
        self.put(ini, f"[x]\r\nDedicatedServerName={one}\r\nOther=1\r\n")
        self.assertEqual(self.names(s), [one])
        there = os.path.join(self.dir, two)
        self.put("Level.sav", top=there)
        self.assertEqual(worlds.bring_in(s, there, "Co-op", quiet), two)
        self.assertEqual(worlds.found(s)[1]["label"], "Co-op")
        worlds.switch(s, two, quiet)
        self.assertEqual(open(os.path.join(self.home, ini), "rb").read(), f"[x]\r\nDedicatedServerName={two}\r\nOther=1\r\n".encode())
        worlds.fresh(s, "Season 2", quiet)
        self.assertRegex(worlds.current(s), r"^[0-9A-F]{32}$")
        self.assertEqual(worlds.found(s)[0]["label"], "Season 2")
        with self.assertRaises(worlds.WorldError):
            worlds.fresh(s, "season 2", quiet)

    def test_ark(self):
        self.put("StartServer.bat", "ShooterGame\\Binaries\\Win64\\ArkAscendedServer.exe Extinction_WP?listen -port=7777\r\n")
        here = "ShooterGame/Saved/SavedArks/Extinction_WP/"
        self.put(here + "Extinction_WP.ark", "one")
        s = self.make("ark_survival_ascended", start_script="StartServer.bat")
        self.assertEqual(self.names(s), ["First world"])
        worlds.fresh(s, "Season 2", quiet)
        self.assertFalse(os.path.exists(os.path.join(self.home, here)))
        self.assertEqual(self.names(s), ["Season 2", "First world"])
        self.put(here + "Extinction_WP.ark", "two")
        worlds.switch(s, "First world", quiet)
        self.assertEqual(self.read(here + "Extinction_WP.ark"), "one")
        self.assertEqual(self.names(s), ["First world", "Season 2"])
        with mock.patch.object(worlds, "_label", side_effect=OSError("no")), self.assertRaises(OSError):
            worlds.switch(s, "Season 2", quiet)
        self.assertEqual(self.read(here + "Extinction_WP.ark"), "one")  # put back
        self.assertEqual(self.names(s), ["First world", "Season 2"])

    def test_two_servers_and_one_world(self):
        saves = os.path.join(self.dir, "Valheim")
        for w in ("Home", "Trip"):
            self.put(f"worlds_local/{w}/_main.1.fwl2", top=saves)
        self.put("StartServer.bat", f'valheim_server -world "Home" -savedir "{saves}"\r\n')
        s, other = self.make("valheim", start_script="StartServer.bat"), os.path.join(self.dir, "second")
        self.put("StartServer.bat", f'valheim_server -world "Trip" -savedir "{saves}"\r\n', other)
        settings.put_server({"id": "valheim_2", "name": "Second", "game": "valheim", "install_dir": other, "start_script": "StartServer.bat"})
        with self.assertRaisesRegex(worlds.WorldError, "Second plays that world"):
            worlds.switch(s, "Trip", quiet)


if __name__ == "__main__":
    unittest.main()
