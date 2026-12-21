"""Creating new Minecraft servers: vanilla, Paper and CurseForge modpacks."""
import hashlib
import io
import os
import shutil
import tempfile
import unittest
import zipfile
from unittest import mock

from PyQt5 import QtWidgets as W

from manager import art, backups, curseforge, java, minecraft, minecraft_new as mn, modpack, paper, servers, settings, ui

APP = W.QApplication.instance() or W.QApplication([])
JAR = b"PK fake server jar"
SHA1 = hashlib.sha1(JAR).hexdigest()


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def pack_zip(path, script="startserver.bat", loader="set NEOFORGE_VERSION=21.1.200\n"):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Server-Files-4.2/mods/a.jar", b"x")
        z.writestr("Server-Files-4.2/config/bcc-common.toml", 'modpackName = "All the Mods 10"\nmodpackVersion = "4.2"\n')
        z.writestr("Server-Files-4.2/server.properties", "motd=A Minecraft Server\nmax-players=8\nserver-port=25565\n")
        z.writestr("Server-Files-4.2/eula.txt", "eula=false\n")
        z.writestr("Server-Files-4.2/user_jvm_args.txt", "# memory\n-Xmx4G\n")
        if script:
            z.writestr(f"Server-Files-4.2/{script}", f"@echo off\n{loader}java @user_jvm_args.txt\n")
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for where, name, value in ((settings, "PATH", os.path.join(self.dir, "settings.json")),
                                   (backups, "ROOT", os.path.join(self.dir, "wb")),
                                   (curseforge, "KEY_FILE", os.path.join(self.dir, "key")),
                                   (mn, "java_major", lambda java=None: 25)):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.folder = os.path.join(self.dir, "Minecraft", "Friends")
        self.said = []
        self.entry = {"id": "minecraft_9", "name": "Friends: SMP", "install_dir": self.folder}

    def read(self, name):
        with open(os.path.join(self.folder, name), encoding="utf-8", newline="") as f:
            return f.read()

    def properties(self):
        return dict(line.split("=", 1) for line in self.read("server.properties").splitlines() if "=" in line and line[0] != "#")

    def vanilla(self, data=JAR, java=21, **kw):
        with mock.patch.object(mn, "vanilla_versions", return_value=[("26.4.1", "https://piston-meta.mojang.com/26.4.1.json")]), \
                mock.patch.object(mn, "vanilla_download", return_value={"url": "https://piston-data.mojang.com/server.jar",
                                                                        "sha1": SHA1, "size": len(JAR), "java": java}), \
                mock.patch.object(mn.urllib.request, "urlopen", lambda r, timeout: Response(data)):
            return mn.create("vanilla", self.entry, "26.4.1", 6, [], self.said.append, kw.get("agreed", True))


class Create(Base):
    def test_vanilla(self):
        entry = self.vanilla()
        self.assertEqual(entry, {**self.entry, "game": "minecraft", "use_script": True, "start_script": "StartServer.bat"})
        self.assertEqual(self.read("StartServer.bat"), '@echo off\r\ncd /d "%~dp0"\r\n'
                                                       'java -Xms6G -Xmx6G -jar minecraft_server.26.4.1.jar nogui\r\n')
        with open(os.path.join(self.folder, "minecraft_server.26.4.1.jar"), "rb") as f:
            self.assertEqual(f.read(), JAR)
        self.assertIn("eula=true", self.read("eula.txt"))
        p = self.properties()
        self.assertEqual((p["server-port"], p["rcon.port"], p["enable-rcon"], p["motd"]), ("25565", "25575", "true", "Friends\\: SMP"))
        self.assertEqual(len(p["rcon.password"]), 16)
        settings.put("servers", [entry])
        s = servers.make_server(servers.load_games()[0]["minecraft"], entry)
        self.assertIsInstance(s, minecraft.MinecraftServer)
        self.assertEqual(minecraft.memory_file(self.folder, "StartServer.bat"), "StartServer.bat")
        self.assertIn("is ready, on port 25565", self.said[-1])

    def test_needs_the_eula_and_an_empty_folder(self):
        with self.assertRaisesRegex(mn.CreateError, "EULA"):
            self.vanilla(agreed=False)
        self.assertFalse(os.path.exists(self.folder))
        os.makedirs(self.folder)
        with open(os.path.join(self.folder, "mine.txt"), "w") as f:
            f.write("keep")
        with self.assertRaisesRegex(mn.CreateError, "already has files"):
            self.vanilla()
        self.assertEqual(os.listdir(self.folder), ["mine.txt"])

    def test_a_failure_leaves_nothing(self):
        with self.assertRaisesRegex(mn.CreateError, "checksum"):
            self.vanilla(data=b"tampered")
        self.assertFalse(os.path.exists(self.folder))
        with self.assertRaisesRegex(mn.CreateError, "needs Java 27 or newer, and servers on this PC run on Java 25"):
            self.vanilla(java=27)
        self.assertFalse(os.path.exists(self.folder))
        with mock.patch.object(java, "pick", return_value=r"C:\J\java.exe"), mock.patch.object(mn, "java_major", return_value=8):
            self.assertEqual((mn.check_java(8), mn.check_java(25)), ("java", r'"C:\J\java.exe"'))
        with mock.patch.object(java, "pick", return_value=None), mock.patch.object(mn, "java_major", return_value=None), self.assertRaisesRegex(mn.CreateError, "isn't installed"):
            self.vanilla()

    def test_ports_clear_of_other_servers(self):
        with mock.patch.object(mn.clone, "_used", return_value={25565, 25575, 25576}):
            self.assertEqual(mn.free_ports([]), (25566, 25577))

    def test_paper(self):
        build = paper.Build("26.3", 277, "STABLE", "paper-26.3-277.jar", "https://fill-data.papermc.io/v1/objects/x/paper-26.3-277.jar",
                            hashlib.sha256(JAR).hexdigest(), len(JAR))
        with mock.patch.object(paper, "latest", return_value=build), \
                mock.patch.object(paper, "about", return_value={"supported": True, "end": "", "java": 25}), \
                mock.patch.object(mn.urllib.request, "urlopen", lambda r, timeout: Response(JAR)):
            entry = mn.create("paper", self.entry, "26.3", 4, [], self.said.append, True)
        self.assertEqual(entry["start_script"], "StartServer.bat")
        self.assertIn("-jar paper-26.3-277.jar nogui", self.read("StartServer.bat"))
        with mock.patch.object(paper, "latest", return_value=None), self.assertRaisesRegex(mn.CreateError, "only test builds"):
            mn.create("paper", {**self.entry, "install_dir": self.folder + "2"}, "26.4", 4, [], self.said.append, True)

    def test_modpack_from_its_zip(self):
        path = pack_zip(os.path.join(self.dir, "ServerFiles-4.2.zip"))
        with mock.patch.object(modpack, "_install_loader") as loader:
            entry = mn.create("curseforge", self.entry, path, 10, [], self.said.append, True)
        loader.assert_called_once()
        self.assertEqual(entry["start_script"], "startserver.bat")
        self.assertNotIn("modpack", entry)  # no address, so it's updated from a zip
        self.assertEqual(self.read("user_jvm_args.txt"), "# memory\n-Xms10G\n-Xmx10G\n")
        p = self.properties()
        self.assertEqual((p["max-players"], p["motd"], p["server-port"]), ("8", "Friends\\: SMP", "25565"))
        self.assertIn("eula=true", self.read("eula.txt"))
        self.assertEqual(modpack.installed(self.folder), ("All the Mods 10", "4.2"))

    def test_modpack_from_curseforge(self):
        source = pack_zip(os.path.join(self.dir, "ServerFiles-4.2.zip"), script="run.bat", loader="")
        pack = curseforge.Pack(7, "4.2", "ServerFiles-4.2.zip", 10, "https://edge.forgecdn.net/x.zip", "ab" * 20, "")

        def download(p, folder, report):
            return shutil.copy(source, folder)
        with self.assertRaisesRegex(mn.CreateError, "API key"):
            mn.create("curseforge", self.entry, "https://www.curseforge.com/minecraft/modpacks/all-the-mods-10", 8, [],
                      self.said.append, True)
        curseforge.save_key("$2a$10$abc")
        with mock.patch.object(curseforge, "latest", return_value=pack) as latest, \
                mock.patch.object(curseforge, "download", download):
            entry = mn.create("curseforge", self.entry, "https://www.curseforge.com/minecraft/modpacks/all-the-mods-10", 8,
                              [], self.said.append, True)
        latest.assert_called_once_with("all-the-mods-10")
        self.assertEqual((entry["start_script"], entry["modpack"]), ("run.bat", {"slug": "all-the-mods-10"}))
        self.assertIn("installs its mod loader the first time", " ".join(self.said))  # not NeoForge
        self.assertFalse([n for n in os.listdir(self.folder) if n.startswith("pack-")])  # the download is gone

    def test_players_pack_is_refused(self):
        path = os.path.join(self.dir, "client.zip")
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("manifest.json", "{}")
        with self.assertRaisesRegex(mn.CreateError, "not its server files"):
            mn.create("curseforge", self.entry, path, 8, [], self.said.append, True)
        self.assertFalse(os.path.exists(self.folder))


class Page(Base):
    def setUp(self):
        super().setUp()
        for where, name, value in ((art, "FOLDER", os.path.join(self.dir, "art")), (ui.Poller, "start", lambda s: None)):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.win = ui.Window()
        self.addCleanup(self.win.deleteLater)
        self.page = self.win.add_page
        self.page.place.setText(os.path.join(self.dir, "Minecraft"))

    def test_form(self):
        p = self.page
        with mock.patch.object(mn, "vanilla_versions", return_value=[("26.4.1", "u1"), ("26.3", "u2")]):
            p.game.setCurrentIndex(p.game.findData("minecraft"))
            while self.win.job:
                APP.processEvents()
            APP.processEvents()
        self.assertTrue(p.version_row.isVisibleTo(p) and not p.pack_row.isVisibleTo(p))
        self.assertEqual(p.mc_version.currentText(), "26.4.1")
        self.assertFalse(p.install_b.isEnabled())  # not agreed yet
        p.eula.setChecked(True)
        self.assertTrue(p.install_b.isEnabled())
        self.assertEqual(p.install_b.text(), "Create")
        p.kind.setCurrentIndex(p.kind.findData("curseforge"))
        self.assertTrue(p.pack_row.isVisibleTo(p) and not p.version_row.isVisibleTo(p))
        self.assertEqual(p.memory.value(), 8)
        self.assertFalse(p.install_b.isEnabled())  # no pack yet
        p.pack.setText("https://www.curseforge.com/minecraft/modpacks/all-the-mods-10")
        self.assertTrue(p.install_b.isEnabled())
        with mock.patch.object(self.win, "run_job") as run:
            p.install()
        self.assertEqual(run.call_args.kwargs["background"], True)
        p.game.setCurrentIndex(p.game.findData("valheim"))
        self.assertFalse(p.kind.isVisibleTo(p))
        self.assertEqual(p.install_b.text(), "Install")


if __name__ == "__main__":
    unittest.main()
