"""Minecraft servers, and updating their modpacks."""
import hashlib
import io
import json
import os
import shutil
import socket
import struct
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

import psutil

from manager import backups, configs, curseforge, deploy, minecraft, modpack, rcon, servers, services, settings

GAME = servers.load_games()[0]["minecraft"]
V = "26.1.2.126"


def jar(mod, needs=(), inside=(), bad=False):
    """A mod's file. inside: jars packed in it."""
    text = f'modLoader="javafml"\n[[mods]]\n    modId="{mod}"\n    description=\'\'\'[[mods]] modId="fake"\'\'\'\n'
    for n in needs:
        text += f'[[dependencies.{mod}]]\n    modId="{n}"\n    type="REQUIRED"\n    side="BOTH"\n'
    text += f'[[dependencies.{mod}]]\n    modId="nice_to_have"\n    type="OPTIONAL"\n'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("META-INF/neoforge.mods.toml", text)
        for i, data in enumerate(inside):
            z.writestr(f"META-INF/jarjar/{i}.jar", data)
    return out.getvalue()


def about(version, name="Test Pack"):
    return json.dumps({"modpackName": {"value": name}, "modpackVersion": {"value": version, "comments": ["The version"]}})


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for where, name, value in ((settings, "PATH", os.path.join(self.dir, "settings.json")),
                                   (backups, "ROOT", os.path.join(self.dir, "wb")),
                                   (servers, "BASE", self.dir), (curseforge, "KEY_FILE", os.path.join(self.dir, "s", "key"))):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.top = os.path.join(self.dir, "srv")
        self.put("eula.txt", "eula=true")
        self.put("server.properties", "#Minecraft\nserver-port=25999\nmotd=Friends\\: come in \\u00A7a\nlevel-name=My World\nrcon.port=25998\n")
        self.put("start.bat", f"set NEOFORGE_VERSION={V}\njava @user_jvm_args.txt\n")
        self.put("user_jvm_args.txt", "# -Xmx3G is an example\n-Xms4G\n-Xmx8G\n")

    def put(self, name, data, top=None):
        path = os.path.join(top or self.top, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return path

    def get(self, name):
        with open(os.path.join(self.top, name), encoding="utf-8", newline="") as f:
            return f.read()

    def there(self, name):
        return os.path.exists(os.path.join(self.top, name))

    def server(self, **more):
        entry = {"id": "minecraft", "game": "minecraft", "name": "Mine", "install_dir": self.top, "start_script": "start.bat",
                 "use_script": True, **more}
        settings.put("servers", [entry])
        return servers.make_server(GAME, entry)


class Settings(Case):
    def test_text_is_readable_and_survives(self):
        s = self.server()
        c = s.config("settings")
        path = c.files()[0]
        self.assertEqual(c.load(path)[0]["motd"], "Friends: come in §a")
        c.save(path, [(["", "motd"], "C:\\ is café 🐝"), (["", "enable-rcon"], True)])
        self.assertIn("motd=C:\\\\ is caf\\u00E9 \\uD83D\\uDC1D\n", self.get("server.properties"))
        self.assertIn("enable-rcon=true", self.get("server.properties"))
        self.assertEqual(c.load(path)[0]["motd"].encode("utf-16", "surrogatepass").decode("utf-16"), "C:\\ is café 🐝")

    def test_memory(self):
        c = self.server().config("memory")
        self.assertEqual(c.load(c.files()[0])[0], {"Xmx": "8G", "Xms": "4G"})
        c.save(c.files()[0], [(["Xmx"], "12G")])
        self.assertEqual(self.get("user_jvm_args.txt"), "# -Xmx3G is an example\n-Xms4G\n-Xmx12G\n")
        self.assertTrue(c.problems({"Xmx": "lots", "Xms": "4G"}))

    def test_memory_in_the_start_script(self):
        os.remove(os.path.join(self.top, "user_jvm_args.txt"))
        self.put("start.bat", "java -Xmx2048M -jar paper.jar nogui\r\npause\r\n")
        c = self.server().config("memory")
        self.assertEqual(os.path.basename(c.files()[0]), "start.bat")
        c.save(c.files()[0], [(["Xmx"], "4G"), (["Xms"], "1G")])
        self.assertEqual(self.get("start.bat"), "java -Xmx4G -Xms1G -jar paper.jar nogui\r\npause\r\n")
        self.put("start.bat", "java -jar paper.jar\n")
        self.assertEqual([c.id for c in self.server().configs], ["settings"])

    def test_rcon_settings(self):
        path = os.path.join(self.top, "server.properties")
        self.assertIsNone(rcon.from_properties(path))
        self.put("server.properties", "enable-rcon=true\nrcon.port=25998\nrcon.password=a\\:b\\\\c\n")
        self.assertEqual(rcon.from_properties(path), (25998, "a:b\\c"))

    def test_finding_them(self):
        self.put("eula.txt", "", os.path.join(self.dir, "ATM11 Backup", "11-25-26"))
        self.put("server.properties", "", os.path.join(self.dir, "ATM11 Backup", "11-25-26"))
        self.assertEqual([f for _, f in deploy.find_servers({"minecraft": GAME}, roots=[self.dir])], [self.top])


class FakeProcess:
    def __init__(self, pid, folder=None, parents=()):
        self.pid, self.folder, self.above, self.info = pid, folder, parents, {"name": "java.exe"}

    def cwd(self):
        if not self.folder:
            raise psutil.AccessDenied()
        return self.folder

    def parents(self):
        return self.above

    def name(self):
        return self.info["name"]

    def cpu_percent(self):
        return 0

    def is_running(self):
        return True


class Running(Case):
    def find(self, processes, service=None, service_pid=0, listening=()):
        s = self.server()
        conns = [mock.Mock(pid=p, status=psutil.CONN_LISTEN, laddr=mock.Mock(port=25999)) for p in listening]
        with mock.patch.object(psutil, "process_iter", return_value=processes), \
                mock.patch.object(services, "list_services", return_value=[service] if service else []), \
                mock.patch.object(psutil, "win_service_get", return_value=mock.Mock(pid=lambda: service_pid)), \
                mock.patch.object(psutil, "net_connections", return_value=conns):
            p = s.process()
        return p and p.pid

    def test_told_apart_by_folder(self):
        self.assertEqual(self.find([FakeProcess(1, self.dir), FakeProcess(2, self.top)]), 2)
        self.assertIsNone(self.find([FakeProcess(1, self.dir)]))

    def test_behind_a_service(self):
        nssm = FakeProcess(50)
        nssm.info = {"name": "nssm.exe"}
        mine = {"name": "Minecraft", "application": os.path.join(self.top, "start.bat"), "status": "running"}
        hidden = [FakeProcess(1), FakeProcess(2, parents=[FakeProcess(9), nssm])]
        self.assertEqual(self.find(hidden, mine, 50), 2)
        # Another server's service on the same port isn't this server.
        self.assertIsNone(self.find(hidden[1:], listening=[2]))
        self.assertEqual(self.find(hidden, listening=[1]), 1)

    def test_starts_its_script_not_java(self):
        s = self.server()
        with mock.patch.object(services, "list_services", return_value=[]), mock.patch.object(services, "is_admin", return_value=False), \
                mock.patch.object(s, "process", side_effect=[None, object()]), mock.patch("subprocess.Popen") as popen:
            s.start()
        self.assertEqual(popen.call_args.args[0], ["cmd.exe", "/c", os.path.join(self.top, "start.bat")])

    def test_asks_who_is_on(self):
        answer = json.dumps({"version": {"name": "26.1.2"}, "players": {"online": 3, "sample": [{"name": "Ann"}, {"name": "§cAd"}]}}).encode()
        with socket.create_server(("127.0.0.1", 0)) as listener:
            def serve():
                c = listener.accept()[0]
                with c:
                    c.recv(100)
                    body = b"\0" + minecraft._number(len(answer)) + answer
                    c.sendall(minecraft._number(len(body)) + body)
            threading.Thread(target=serve, daemon=True).start()
            self.assertEqual(minecraft.ping(listener.getsockname()[1]), (3, ["Ann"], "26.1.2"))

    def test_a_service_saves_before_it_stops(self):
        s, done = self.server(), []
        service = {"name": "Minecraft", "application": s.script, "status": "running", "depends_on": []}
        with mock.patch.object(services, "list_services", return_value=[service]), mock.patch.object(minecraft.alerts, "stopping"), \
                mock.patch.object(s, "process", side_effect=[FakeProcess(7), None]), \
                mock.patch.object(services, "change", side_effect=done.extend):
            s.stop()
        self.assertEqual([(o["op"], o.get("pid")) for o in done], [("close", 7), ("stop", None)])
        self.assertNotIn("password", json.dumps(done))

    def test_left_running_if_it_cant_be_asked(self):
        op = {"op": "close", "name": "Minecraft", "pid": os.getpid(), "text": "stop", "properties": "", "timeout": 1}
        with mock.patch.object(services, "run_typing", return_value=False), mock.patch.object(services, "_stop") as stop:
            with self.assertRaisesRegex(services.ServiceError, "left running"):
                services.perform([op, {"op": "stop", "name": "Minecraft"}])
        stop.assert_not_called()

    def test_backup_pauses_saving(self):
        self.put("My World/level.dat", "x")
        self.put("My World/session.lock", "x")
        self.put("My World_nether/r.mca", "x")
        s, said = self.server(), []
        with mock.patch.object(s, "process", return_value=object()), mock.patch.object(backups, "SAVE_WAIT", 0), \
                mock.patch("manager.remote.try_run", side_effect=lambda _, text: said.append(text) or True):
            path = backups.make(s, "by hand")
        self.assertEqual(said, ["save-off", "save-all flush", "save-on"])
        with zipfile.ZipFile(path) as z:
            self.assertEqual(sorted(z.namelist()), ["0/level.dat", "1/r.mca", "backup.json"])


class Update(Case):
    def setUp(self):
        super().setUp()
        self.put("config/bcc-common.json", about("1.0"))
        self.put("config/mine.toml", "changed")
        self.put("mods/old.jar", jar("old"))
        self.put("kubejs/a.js", "1")
        self.put("libraries/old.txt", "1")
        self.put("local/shared.txt", "old")
        self.put("local/own.txt", "own")
        self.put("My World/level.dat", "world")
        self.put("neoforge-26.1.2.109-installer.jar", "1")
        self.extra = self.put("bees.jar", jar("bees", ["glodium"]), self.dir)
        self.before = self.tree()

    def tree(self):
        out = {}
        for folder, _, files in os.walk(self.top):
            for f in files:
                path = os.path.join(folder, f)
                with open(path, "rb") as h:
                    out[os.path.relpath(path, self.top).replace("\\", "/")] = h.read()
        return out

    def pack(self, root="", leave=(), **more):
        files = {"config/bcc-common.json": about("2.0"), "config/new.toml": "n", "mods/new.jar": jar("new"),
                 "mods/lib.jar": jar("lib", inside=[jar("glodium")]), "libraries/new.txt": "2", "local/shared.txt": "new",
                 "server.properties": "motd=theirs", "eula.txt": "eula=false", "user_jvm_args.txt": "-Xmx1G",
                 "start.bat": f"set NEOFORGE_VERSION={V}\nrem new\n", "world/level.dat": "theirs", **more}
        path = os.path.join(self.dir, "ServerFiles-2.0.zip")
        with zipfile.ZipFile(path, "w") as z:
            for name, data in files.items():
                if name not in leave:
                    z.writestr(root + name, data)
        return path

    def run_update(self, s, path):
        said = []
        with mock.patch.object(s, "process", return_value=None):
            modpack.update(s, path, said.append)
        return said

    def test_update_and_back(self):
        s = self.server(modpack={"extra": [self.extra]})
        self.assertEqual(modpack.options(s)["slug"], "test-pack")
        said = self.run_update(s, self.pack(root="ServerFiles-2.0/"))
        self.assertTrue(any(line.startswith("Not in the new version: old.jar.") for line in said), said)
        self.assertEqual(modpack.installed(self.top), ("Test Pack", "2.0"))
        self.assertEqual(sorted(os.listdir(os.path.join(self.top, "mods"))), ["bees.jar", "lib.jar", "new.jar"])
        for name in ("kubejs", "config/mine.toml", "libraries/old.txt", ".new-version", "world", "neoforge-26.1.2.109-installer.jar"):
            self.assertFalse(self.there(name), name)
        for name, text in (("local/shared.txt", "new"), ("local/own.txt", "own"), ("My World/level.dat", "world"), ("eula.txt", "eula=true")):
            self.assertEqual(self.get(name), text)
        self.assertIn("level-name=My World", self.get("server.properties"))
        self.assertIn("-Xmx8G", self.get("user_jvm_args.txt"))
        self.assertIn("rem new", self.get("start.bat"))
        self.assertEqual([b["reason"] for b in backups.backups(s)], ["before update"])

        old, was, became = modpack.previous(s)[0]
        self.assertEqual((was, became), ("1.0", "2.0"))
        self.put("kubejs/made-since.js", "1")  # the server made a folder again that has to go back
        modpack.go_back(s, old)
        self.assertEqual({k: v for k, v in self.tree().items()}, self.before)

    def test_a_failed_swap_changes_nothing(self):
        s, real, count = self.server(), os.replace, [0]
        path = self.pack()
        for at in (1, 4, 8, 11):
            new, version = modpack.prepare(s, path, lambda _: None)
            count[0] = 0

            def replace(a, b):
                count[0] += 1
                if count[0] == at:
                    raise PermissionError("in use")
                return real(a, b)
            with mock.patch.object(modpack.os, "replace", replace), self.assertRaisesRegex(modpack.PackError, "put back as it was"):
                modpack.swap(s, new, version)
            modpack.discard(s)
            self.assertEqual(self.tree(), self.before, at)

    def test_no_start_script_in_the_new_version(self):
        self.run_update(self.server(), self.pack(leave=["start.bat"]))
        self.assertIn("java @user", self.get("start.bat"))  # someone's own script stays

    def test_own_script_follows_the_loader(self):
        self.put("start.bat", "java @libraries/net/neoforged/neoforge/26.1.2.109/win_args.txt nogui\r\n")
        s = self.server()
        self.run_update(s, self.pack(leave=["start.bat"], **{f"neoforge-{V}-installer.jar": "1"}))
        self.assertEqual(self.get("start.bat"), f"java @libraries/net/neoforged/neoforge/{V}/win_args.txt nogui\r\n")
        modpack.go_back(s, modpack.previous(s)[0][0])
        self.assertIn("26.1.2.109", self.get("start.bat"))

    def refused(self, path, why, **options):
        s = self.server(modpack=options)
        with mock.patch.object(s, "stop") as stop, self.assertRaisesRegex(modpack.PackError, why):
            self.run_update(s, path)
        stop.assert_not_called()
        self.assertEqual(self.tree(), self.before)

    def test_refused_before_stopping(self):
        needy = self.put("needy.jar", jar("needy", ["absent_lib"]), self.dir)
        self.refused(self.pack(), "needs absent_lib", extra=[needy])
        self.refused(self.pack(), "isn't at", extra=[os.path.join(self.dir, "gone.jar")])
        self.refused(self.pack(**{"config/bcc-common.json": about("2.0", "Other Pack")}), "Other Pack")
        self.refused(self.pack(**{"../evil.txt": "x"}), "outside")
        self.refused(self.pack(leave=["libraries/new.txt", "start.bat"]), "which NeoForge")
        client = os.path.join(self.dir, "client.zip")
        with zipfile.ZipFile(client, "w") as z:
            z.writestr("manifest.json", "{}")
        self.refused(client, "for players")

    def test_extra_the_pack_now_has(self):
        s = self.server(modpack={"extra": [self.extra]})
        said = self.run_update(s, self.pack(**{"mods/bees-9.jar": jar("bees", ["glodium"])}))
        self.assertFalse(self.there("mods/bees.jar"))
        self.assertTrue(any("comes with it: bees-9.jar" in line for line in said))

    def test_extra_with_a_library_the_pack_has_too(self):
        both = self.put("both.jar", jar("both", inside=[jar("glodium")]), self.dir)
        self.run_update(self.server(modpack={"extra": [both]}), self.pack())
        self.assertTrue(self.there("mods/both.jar"))

    def test_loader_is_installed_first(self):
        s, ran = self.server(), []

        def run(args, **_):
            ran.append(args)
            self.put("win_args.txt", "x", os.path.join(args[-1], "libraries", "net", "neoforged", "neoforge", V))
            return mock.Mock(returncode=0, stdout="", stderr="")
        data = b"installer"
        good = lambda url, _: hashlib.sha256(data).hexdigest().encode() if url.endswith(".sha256") else data
        path = self.pack(leave=["libraries/new.txt"])
        with mock.patch.object(modpack, "_get", lambda url, _: b"0" * 64 if url.endswith(".sha256") else data):
            with self.assertRaisesRegex(modpack.PackError, "damaged"):
                modpack.prepare(s, path, lambda _: None)
        with mock.patch.object(modpack, "_get", good), mock.patch.object(modpack.subprocess, "run", run), \
                mock.patch.object(modpack.shutil, "which", return_value="java.exe"), \
                mock.patch("manager.minecraft_new.java_major", return_value=25):
            self.run_update(s, path)
        self.assertEqual(ran[0][:2] + ran[0][3:4], ["java.exe", "-jar", "--installServer"])
        self.assertTrue(self.there(f"libraries/net/neoforged/neoforge/{V}/win_args.txt"))

    def test_keeps_two_old_versions(self):
        s = self.server()
        for n in ("10-00-00", "11-00-00", "12-00-00"):
            self.put(f"Previous versions/2026-01-01 {n} x/moves.json", json.dumps({"from": n, "to": "y", "moves": []}))
        modpack._prune(s)
        self.assertEqual([p[1] for p in modpack.previous(s)], ["12-00-00", "11-00-00"])


class CurseForge(Case):
    def test_addresses_and_versions(self):
        self.assertEqual(curseforge.slug("https://www.curseforge.com/minecraft/modpacks/all-the-mods-11/files/10158395"), "all-the-mods-11")
        for name, version in (("ServerFiles-0.17.0-beta.zip", "0.17.0-beta"), ("Server-Files-5.4.zip", "5.4"), ("server.zip", "")):
            self.assertEqual(curseforge.version_in(name), version)

    def test_key_is_kept_apart(self):
        curseforge.save_key(" $2a$10$abc \n")
        self.assertEqual(curseforge.key(), "$2a$10$abc")
        curseforge.save_key("")
        self.assertEqual(curseforge.key(), "")

    def test_latest(self):
        def ask(path, **_):
            if path == "mods/search":
                return [{"id": 5, "slug": "all-the-mods-11-sky"}, {"id": 9, "slug": "all-the-mods-11"}]
            if path == "mods/9/files":
                return [{"id": 1, "releaseType": 1, "fileDate": "2026-12-09", "serverPackFileId": 2},
                        {"id": 3, "releaseType": 1, "fileDate": "2026-11-01", "serverPackFileId": 4},
                        {"id": 6, "releaseType": 3, "fileDate": "2026-12-12", "serverPackFileId": 7},
                        {"id": 8, "releaseType": 1, "fileDate": "2026-12-13"}]
            self.assertEqual(path, "mods/9/files/2")
            return {"id": 2, "fileName": "ServerFiles-0.17.0-beta.zip", "fileLength": 9, "downloadUrl": None,
                    "hashes": [{"algo": 2, "value": "m"}, {"algo": 1, "value": "ABC"}]}
        with mock.patch.object(curseforge, "_ask", ask):
            pack = curseforge.latest("all-the-mods-11")
        self.assertEqual((pack.file_id, pack.version, pack.sha1, pack.url), (2, "0.17.0-beta", "abc", ""))
        with self.assertRaisesRegex(curseforge.Error, "browser"):
            curseforge.download(pack, self.dir)

    def test_download_is_checked(self):
        data = b"z" * 3000
        opener = mock.Mock(open=lambda *_, **__: io.BytesIO(data))
        pack = curseforge.Pack(2, "1", "a/../S 1.zip", 3000, "https://edge.forgecdn.net/files/1/S 1.zip", hashlib.sha1(data).hexdigest(), "")
        folder = os.path.join(self.dir, "d")
        with mock.patch.object(curseforge.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(curseforge.download(pack, folder), os.path.join(folder, "S 1.zip"))
            os.remove(os.path.join(folder, "S 1.zip"))
            with self.assertRaisesRegex(curseforge.Error, "damaged"):
                curseforge.download(pack._replace(sha1="0" * 40), folder)
        self.assertEqual(os.listdir(folder), [])
        for url in ("http://edge.forgecdn.net/a", "https://forgecdn.net.evil.com/a", "https://evilforgecdn.net/a"):
            with self.assertRaisesRegex(curseforge.Error, "another site"):
                curseforge.download(pack._replace(url=url), folder)


if __name__ == "__main__":
    unittest.main()
