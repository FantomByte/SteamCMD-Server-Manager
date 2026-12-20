"""Finding, adding and installing servers. Temporary folders only; nothing is downloaded."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from manager import deploy, paths, servers, services, settings, steamcmd  # noqa: E402

GAMES = servers.load_games()[0]


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for target, name, value in ((settings, "PATH", os.path.join(self.dir, "settings.json")),
                                    (servers, "BASE", self.dir),
                                    (services, "list_services", lambda: [])):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def put(self, path, text=""):
        path = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(text.encode("utf-8"))
        return path

    def get(self, path):
        with open(os.path.join(self.dir, path), "rb") as f:
            return f.read().decode("utf-8")

    def entry(self, game, folder="s", **more):
        return {"id": game, "game": game, "name": "Our Server", "install_dir": os.path.join(self.dir, folder), **more}


class Settings(Case):
    def test_list_of_servers(self):
        self.assertEqual(servers.load_servers(GAMES), ([], []))
        self.assertEqual(settings.new_id("valheim"), "valheim")
        settings.put_server(self.entry("valheim"))
        self.assertEqual(settings.new_id("valheim"), "valheim_2")
        settings.put_server({**self.entry("valheim", "t"), "id": "valheim_2", "name": "Second"})
        settings.put_server({**self.entry("valheim"), "name": "Renamed"})
        found, errors = servers.load_servers(GAMES)
        self.assertEqual(([s.name for s in found], errors), (["Renamed", "Second"], []))
        self.assertEqual([s.d["service"]["name"] for s in found], ["Valheim", "Second"])
        self.assertNotEqual(found[0].backups, found[1].backups)
        settings.remove_server("valheim")
        self.assertEqual([s.id for s in servers.load_servers(GAMES)[0]], ["valheim_2"])

    def test_one_bad_entry_does_not_hide_the_rest(self):
        settings.put("servers", [self.entry("no_such_game"), {"id": "x", "game": "valheim"}, self.entry("terraria")])
        found, errors = servers.load_servers(GAMES)
        self.assertEqual(([s.id for s in found], len(errors)), (["terraria"], 2))

    def test_no_definition_belongs_to_one_pc(self):
        for g in GAMES.values():
            self.assertNotIn("install_dir", g)
            s = servers.make_server(g, self.entry(g["id"]))
            self.assertNotIn("{$", json.dumps(s.d))


class Paths(Case):
    def test_where_the_exe_keeps_its_data(self):
        exe, local = os.path.join(self.dir, "app", "x.exe"), os.path.join(self.dir, "local")
        self.assertEqual(paths.data_folder(exe, local), os.path.join(local, paths.NAME))
        self.put("app\\settings.json", "{}")
        self.assertEqual(paths.data_folder(exe, local), os.path.join(self.dir, "app"))

    def test_started_programs_do_not_see_the_apps_libraries(self):
        env = {"PATH": r"C:\a;C:\T\_MEI1\Qt5\bin;C:\b", "QT_PLUGIN_PATH": r"C:\t\_mei1\plugins", "QT_SCALE_FACTOR": "2",
               "OTHER": r"C:\T\_MEI1"}
        with mock.patch.object(paths, "FROZEN", True), mock.patch.object(paths, "APP", r"C:\T\_MEI1"), \
                mock.patch.dict(os.environ, env, clear=True):
            paths.leave_children_alone()
            self.assertEqual(dict(os.environ), {"PATH": r"C:\a;C:\b", "QT_SCALE_FACTOR": "2", "OTHER": r"C:\T\_MEI1"})


class Existing(Case):
    def test_finding(self):
        valheim = os.path.dirname(self.put("Games\\A\\valheim_server.exe"))
        self.put("Games\\A\\old\\valheim_server.exe")  # a copy inside a server isn't another server
        self.put("Games\\B\\C\\TerrariaServer.exe")
        self.put("Games\\Windows\\CoreKeeperServer.exe")
        found = deploy.find_servers(GAMES, roots=[self.dir])
        self.assertEqual([(g["id"], os.path.relpath(f, self.dir)) for g, f in found],
                         [("valheim", "Games\\A"), ("terraria", "Games\\B\\C")])
        self.assertEqual(len(deploy.find_servers(GAMES, known=[valheim.upper()], roots=[self.dir])), 1)

    def test_folder_that_is_a_bit_off(self):
        exe = self.put("Pal\\" + GAMES["palworld"]["executable"])
        for folder in (os.path.join(self.dir, "Pal"), self.dir, os.path.dirname(exe)):
            game, found = deploy.look_around(folder, GAMES)
            self.assertEqual((game["id"], found), ("palworld", os.path.join(self.dir, "Pal")))
        self.assertEqual(deploy.look_around(os.path.join(self.dir, "x"), {})[0], None)

    def test_scripts(self):
        self.put("s\\start_headless_server.bat", "valheim_server -name x")
        self.put("s\\mine.bat", "@echo off\r\nvalheim_server -name x")
        os.utime(os.path.join(self.dir, "s", "mine.bat"), (1, 1))
        self.put("s\\update.bat", "steamcmd +app_update 896660\r\nvalheim_server")
        self.put("s\\other.bat", "echo hi")
        self.assertEqual(deploy.start_scripts(GAMES["valheim"], os.path.join(self.dir, "s")),
                         ["mine.bat", "start_headless_server.bat"])
        self.put("k\\go.bat", "powershell -File go.ps1 %*")
        self.put("k\\go.ps1", "Start-Process CoreKeeperServer.exe")
        self.assertEqual(deploy.start_scripts(GAMES["core_keeper"], os.path.join(self.dir, "k")), ["go.bat"])

    def test_the_service_decides_which_script_is_first(self):
        self.put("s\\a.bat", "valheim_server")
        used = self.put("s\\start_headless_server.bat", "valheim_server")
        with mock.patch.object(services, "list_services", return_value=[{"application": used}]):
            self.assertEqual(deploy.start_scripts(GAMES["valheim"], os.path.join(self.dir, "s"))[0],
                             "start_headless_server.bat")

    def make(self, game, script, **more):
        self.put("s\\go.bat", script)
        return servers.make_server(GAMES[game], self.entry(game, start_script="go.bat", **more))

    def test_paths_come_from_the_script(self):
        s = self.make("v_rising", 'VRisingServer.exe -persistentDataPath "%~dp0my data" -logFile=.\\a.log')
        self.assertTrue(s.config("host").spec["path"].startswith("my data\\Settings"))
        self.assertEqual(s.log.path, os.path.join(s.dir, "a.log"))
        s = self.make("v_rising", "rem -persistentDataPath nope\r\nVRisingServer.exe -serverName x")
        self.assertIn("\\LocalLow\\Stunlock Studios\\", s.config("host").spec["path"])
        s = self.make("7_days_to_die", "rem -configfile : a file\r\n7DaysToDieServer -configfile=serverconfig.xml")
        self.assertEqual(s.config("settings").spec["path"], "serverconfig.xml")
        s = self.make("terraria", "TerrariaServer.exe -config our.txt")
        self.assertEqual(s.arguments, ["-config", "our.txt"])

    def test_a_chosen_script_is_used(self):
        self.assertIsNone(self.make("palworld", "PalServer.exe").script)
        s = self.make("palworld", "PalServer.exe -port=1", use_script=True)
        self.assertEqual(s.script, os.path.join(s.dir, "go.bat"))

    def test_missing_script_is_explained(self):
        s = servers.make_server(GAMES["valheim"], self.entry("valheim"))
        with mock.patch.object(s, "process", return_value=None):
            with self.assertRaisesRegex(servers.ServerError, "needs a start script"):
                s.start()

    def test_worlds_kept_elsewhere(self):
        other = os.path.dirname(self.put("data\\SpaceEngineers-Dedicated.cfg"))
        s = servers.make_server(GAMES["space_engineers"], self.entry("space_engineers", data_dir=other))
        self.assertEqual(s.arguments[-1], other)
        self.assertEqual(s.config("server").files(), [os.path.join(other, "SpaceEngineers-Dedicated.cfg")])
        s = servers.make_server(GAMES["space_engineers"], self.entry("space_engineers"))
        self.assertEqual(s.arguments[-1], os.path.join(s.dir, "Instance"))

    def test_steam_library(self):
        self.put("steamapps\\appmanifest_896660.acf", '"buildid" "77"')
        s = servers.make_server(GAMES["valheim"], self.entry("valheim", "steamapps\\common\\Valheim dedicated server"))
        self.assertTrue(s.in_steam)
        self.assertEqual(s.installed_build()["build"], "77")


class Install(Case):
    def test_where_it_goes(self):
        g, t = GAMES["valheim"], deploy.target_folder
        self.assertEqual(t(os.path.join(self.dir, "new"), g, "X"), os.path.join(self.dir, "new"))
        self.put("full\\a.txt")
        self.assertEqual(t(os.path.join(self.dir, "full"), g, "My: Server?"), os.path.join(self.dir, "full", "My Server"))
        self.put("full\\X\\b.txt")
        with self.assertRaisesRegex(servers.ServerError, "already has files"):
            t(os.path.join(self.dir, "full"), g, "X")
        self.assertEqual(t("Z:\\", g, "X"), "Z:\\X")
        for bad in ("C:\\J\u00f6rg", "C:\\a%b"):
            with self.assertRaisesRegex(servers.ServerError, "accents"):
                t(bad, g, "X")
        for bad in ("", "relative"):
            with self.assertRaisesRegex(servers.ServerError, "Choose a folder"):
                t(bad, g, "X")

    def test_unfinished_download_can_go_on(self):
        self.put("v\\steamapps\\downloading\\896660\\x")
        folder = os.path.join(self.dir, "v")
        self.assertEqual(deploy.target_folder(folder, GAMES["valheim"], "X"), folder)
        self.put("v\\valheim_server.exe")
        self.put("v\\steamapps\\appmanifest_896660.acf", '"StateFlags" "1026"')
        self.assertEqual(deploy.target_folder(folder, GAMES["valheim"], "X"), folder)
        self.put("v\\steamapps\\appmanifest_896660.acf", '"StateFlags" "4"')
        with self.assertRaisesRegex(servers.ServerError, "already has a Valheim server"):
            deploy.target_folder(folder, GAMES["valheim"], "X")

    SHIPPED = {
        "7_days_to_die": {"serverconfig.xml": '<?xml version="1.0"?>\r\n<ServerSettings>\r\n\t<property name="GameName" value="My Game"/>\r\n'
                          '\t<property name="ServerName" value="My Game Host"/>\r\n</ServerSettings>\r\n'},
        "core_keeper": {"Launch.ps1": '$CoreKeeperArguments = @("-batchmode", "-logfile", "CoreKeeperServerLog.txt") + $args\r\n'},
        "palworld": {"DefaultPalWorldSettings.ini": "; sample\r\n[/Script/Pal.PalGameWorldSettings]\r\n"
                     'OptionSettings=(Difficulty=None,ServerName="Default Palworld Server",ServerPassword="")\r\n'},
        "terraria": {"serverconfig.txt": "#world=C:\\x.wld\r\n#autocreate=1\r\n#upnp=1\r\n"},
    }

    def install(self, game, said="Success! App '{}' fully installed."):
        g, folder = GAMES[game], "s\\"

        def run(exe, args, report, progress=None):
            self.calls += 1
            for name, text in {**self.SHIPPED.get(game, {}), g["executable"]: ""}.items():
                self.put(folder + name, text)
            report((said if isinstance(said, str) else said[self.calls - 1]).format(g.get("steam_app_id")))
        self.calls, self.lines = 0, []
        with mock.patch.object(steamcmd, "run", side_effect=run), \
                mock.patch.object(deploy, "_download_terraria", side_effect=lambda f, r: run(None, None, r)):
            entry = deploy.install(g, self.entry(game), None, self.lines.append)
        return entry, servers.make_server(g, entry)

    def test_every_game_ends_up_ready(self):
        for game in [g for g in GAMES if GAMES[g].get("installable", True)]:
            with self.subTest(game):
                shutil.rmtree(os.path.join(self.dir, "s"), True)
                entry, s = self.install(game)
                self.assertEqual(bool(s.script), bool(GAMES[game].get("needs_script")))
                if s.script:
                    text = self.get(s.script)
                    self.assertNotRegex(text, r"\{\w+\}")
                    self.assertEqual(deploy.start_scripts(GAMES[game], s.dir), ["StartServer.bat"])
                for c in s.configs:
                    for path in filter(os.path.isfile, c.files()):
                        self.assertEqual(c.problems(c.load(path)[0]), [])
                self.assertIn("is installed", self.lines[-1])

    def test_names_are_filled_in(self):
        for game, config, field in (("valheim", "options", "name"), ("7_days_to_die", "settings", "ServerName"),
                                    ("core_keeper", "options", "worldname"), ("palworld", "settings", "ServerName"),
                                    ("starrupture", "options", "ServerName"), ("v_rising", "options", "serverName"),
                                    ("space_engineers", "server", "ServerName"), ("terraria", "settings", "worldname")):
            with self.subTest(game):
                shutil.rmtree(os.path.join(self.dir, "s"), True)
                c = self.install(game)[1].config(config)
                values = c.load(c.files()[0])[0]
                self.assertEqual(values[field], "Our Server")
                if game in ("valheim", "core_keeper"):  # its worlds must not mix with another server's
                    self.assertIn(os.path.join(self.dir, "s", "Saves"), values.values())
                if game in ("valheim", "terraria"):
                    self.assertRegex(values["password"], r"^\w{10}$")

    def test_fresh_steamcmd_gets_a_second_try(self):
        self.install("valheim", ["ERROR! Failed to install app '{}' (Missing configuration)", "Success! App '{}' x"])
        self.assertEqual(self.calls, 2)
        with self.assertRaisesRegex(servers.ServerError, "own the game"):
            self.install("valheim", "ERROR! No subscription")
        self.assertEqual(self.calls, 1)

    def test_not_enough_room(self):
        with mock.patch.object(deploy, "free_space", return_value=0.5):
            with self.assertRaisesRegex(servers.ServerError, "needs about 2 GB"):
                self.install("valheim")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "s")))

    def test_new_script_for_an_existing_server(self):
        self.put("s\\StartServer.bat", "mine")
        self.put("s\\serverconfig.xml", "shipped")
        self.put("s\\myserverconfig.xml", "kept")
        entry = deploy.set_up(GAMES["7_days_to_die"], self.entry("7_days_to_die"), values=False)
        self.assertEqual(entry["start_script"], "StartServer2.bat")
        self.assertEqual((self.get("s\\StartServer.bat"), self.get("s\\myserverconfig.xml")), ("mine", "kept"))

    def test_terraria_download(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("1462/Windows/TerrariaServer.exe", "new")
            z.writestr("1462/Windows/sub/a.txt", "a")
            z.writestr("1462/Linux/TerrariaServer", "no")
        folder = os.path.join(self.dir, "t")
        replies = [b'["terraria-server-1449.zip", "terraria-server-1462.zip"]', out.getvalue()]
        with mock.patch.object(steamcmd, "fetch", side_effect=replies) as fetch:
            deploy._download_terraria(folder, lambda _: None)
        self.assertTrue(fetch.call_args[0][0].endswith("terraria-server-1462.zip"))
        self.assertEqual(sorted(os.listdir(folder)), ["TerrariaServer.exe", "sub"])
        bad = io.BytesIO()
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("1462/Windows/../../../evil.txt", "x")
        with mock.patch.object(steamcmd, "fetch", side_effect=[replies[0], bad.getvalue()]):
            with self.assertRaisesRegex(servers.ServerError, "damaged"):
                deploy._download_terraria(folder, lambda _: None)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "evil.txt")))


if __name__ == "__main__":
    unittest.main()
