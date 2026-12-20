"""Copies of servers, in temporary folders."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from manager import backups, clone, deploy, reach, servers  # noqa: E402



def _here(x, key=""):
    """A definition with its paths written for this PC: tests also run on Linux, where \\ isn't a folder separator.
    The log's patterns stay as they are."""
    if os.sep == "\\" or key in ("log", "pattern", "rules"):
        return x
    if isinstance(x, dict):
        return {k: _here(v, k) for k, v in x.items()}
    if isinstance(x, list):
        return [_here(v, key) for v in x]
    return x.replace("\\", "/") if isinstance(x, str) else x


GAMES = {k: _here(v) for k, v in servers.load_games()[0].items()}
SHIPPED = {"7_days_to_die": {"serverconfig.xml": '<?xml version="1.0"?>\n<ServerSettings>\n'
                                                 '\t<property name="ServerName" value="Host"/>\n</ServerSettings>\n'},
           "core_keeper": {"Launch.ps1": '$CoreKeeperArguments = @("-batchmode") + $args\n'}}


class Case(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.dir, self.to = os.path.join(self.root, "first"), os.path.join(self.root, "copy")
        os.makedirs(self.dir)
        for patch in (mock.patch.object(clone.settings, "new_id", side_effect=lambda g: g + "_2"),
                      mock.patch.object(servers.Server, "process", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)

    def put(self, path, text):
        path = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def get(self, path):
        with open(os.path.join(self.root, path), encoding="utf-8") as f:
            return f.read()

    def server(self, game, entry):
        s = servers.make_server(GAMES[game], entry)
        for c in s.configs:
            c.backup_root = os.path.join(self.root, "backups")
        return s

    def new(self, game, **values):
        """A server set up as the app installs it."""
        for name, text in {**SHIPPED.get(game, {}), GAMES[game]["executable"]: ""}.items():
            self.put(os.path.join("first", name), text)
        entry = deploy.set_up(GAMES[game], {"id": game, "game": game, "name": "First", "install_dir": self.dir})
        s = self.server(game, entry)
        for config, changes in values.items():
            c = s.config(config)
            paths = {f["id"]: f["path"] for f in c.fields}
            c.save(c.files()[0], [(paths[k], v) for k, v in changes.items()])
        return entry, self.server(game, entry)

    def copy(self, game, entry, s, move_by=10, world=True, name="Test copy"):
        with mock.patch.object(servers, "BASE", self.root):  # the copy's settings backups
            new, notes = clone.make_copy(GAMES[game], s, entry, name, self.to, move_by, world)
        return new, self.server(game, new), notes

    @staticmethod
    def values(s, config):
        c = s.config(config)
        return c.load(c.files()[0])[0]


class Valheim(Case):
    def test_copy_with_world_on_new_ports(self):
        entry, s = self.new("valheim")
        self.assertEqual(self.values(s, "options")["savedir"], os.path.join(self.dir, "Saves"))
        saves = self.values(s, "options")["savedir"]
        self.assertTrue(saves.startswith(self.dir))
        self.put(os.path.join(saves, "worlds_local", "Dedicated.db"), "world")
        self.put("first/valheim_server.log", "old log\n")
        before = self.get("first/StartServer.bat")
        new, c, notes = self.copy("valheim", entry, s)
        self.assertEqual((new["id"], new["name"], new["install_dir"]), ("valheim_2", "Test copy", self.to))
        options = self.values(c, "options")
        self.assertEqual((options["port"], options["name"]), (2466, "Test copy"))
        self.assertEqual(options["savedir"], saves.replace(self.dir, self.to))
        self.assertEqual(self.get(os.path.join(options["savedir"], "worlds_local", "Dedicated.db")), "world")
        self.assertEqual(self.get("first/StartServer.bat"), before)
        self.assertFalse(os.path.exists(os.path.join(self.to, "valheim_server.log")))
        self.assertEqual(backups.usual_folders(c), [options["savedir"]])
        self.assertIn("two ports after", notes[-1])

    def test_template_leaves_the_world_behind(self):
        entry, s = self.new("valheim")
        saves = self.values(s, "options")["savedir"]
        self.put(os.path.join(saves, "worlds_local", "Dedicated.db"), "world")
        new, c, _ = self.copy("valheim", entry, s, world=False)
        self.assertFalse(os.path.exists(os.path.join(self.to, os.path.relpath(saves, self.dir), "worlds_local")))
        self.assertEqual(self.values(c, "options")["savedir"], saves.replace(self.dir, self.to))

    def test_saves_outside_the_folder_come_along(self):
        elsewhere = os.path.join(self.root, "elsewhere")
        entry, s = self.new("valheim", options={"savedir": elsewhere})
        self.put("elsewhere/worlds_local/Dedicated.db", "world")
        new, c, _ = self.copy("valheim", entry, s)
        self.assertEqual(self.values(c, "options")["savedir"], os.path.join(self.to, "Saves"))
        self.assertEqual(self.get("copy/Saves/worlds_local/Dedicated.db"), "world")
        self.assertEqual(self.values(s, "options")["savedir"], elsewhere)

    def test_ports_must_not_overlap(self):
        entry, s = self.new("valheim")
        with self.assertRaisesRegex(clone.CloneError, "at least 3, because the game also uses the 2 ports"):
            self.copy("valheim", entry, s, move_by=2)
        self.assertFalse(os.path.exists(self.to))
        with self.assertRaisesRegex(clone.CloneError, "past 65535"):
            self.copy("valheim", entry, s, move_by=65000)

    def test_offset_clears_other_servers(self):
        entry, s = self.new("valheim")
        other = mock.Mock(d={}, **{"_setting.return_value": None})
        with mock.patch.object(reach, "ports", side_effect=lambda x: [(2456, 2458, "UDP")] if x is s else [(2466, 2466, "UDP")]):
            self.assertEqual(clone.offset(s, [other]), 20)
        self.assertEqual(clone.ports(s), [("Port", 2456)])

    def test_folder_must_be_new_and_elsewhere(self):
        entry, s = self.new("valheim")
        self.put("copy/x.txt", "")
        with self.assertRaisesRegex(clone.CloneError, "already has files"):
            self.copy("valheim", entry, s)
        self.assertTrue(os.path.isfile(os.path.join(self.to, "x.txt")))
        with self.assertRaisesRegex(clone.CloneError, "outside"):
            clone.make_copy(GAMES["valheim"], s, entry, "x", os.path.join(self.dir, "sub"), 10)

    def test_failure_leaves_nothing_behind(self):
        entry, s = self.new("valheim")
        with mock.patch.object(clone, "_rewrite", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.copy("valheim", entry, s)
        self.assertFalse(os.path.exists(self.to))
        self.assertTrue(os.path.isfile(os.path.join(self.dir, "StartServer.bat")))

    def test_running_server_is_asked_to_save(self):
        entry, s = self.new("valheim")
        with mock.patch.object(s, "process", return_value=mock.Mock()), \
                mock.patch.object(clone.backups, "ask_to_save") as ask:
            self.copy("valheim", entry, s)
        ask.assert_called_once_with(s)


class SonsOfTheForest(Case):
    def test_data_outside_moves_into_the_copy(self):
        entry, s = self.new("sons_of_the_forest")
        outside = os.path.join(self.root, "LocalLow")
        self.assertEqual(self.values(s, "server")["ServerName"], "First")
        shutil.move(os.path.join(self.dir, "userdata"), outside)
        self.put("first/StartServer.bat", f'@echo off\r\nSonsOfTheForestDS.exe -userdatapath "{outside}"\r\n')
        s = self.server("sons_of_the_forest", entry)
        self.put("LocalLow/Saves/1/world.json", "{}")
        self.assertEqual(s.config("server").files(), [os.path.join(outside, "dedicatedserver.cfg")])
        new, c, _ = self.copy("sons_of_the_forest", entry, s)
        self.assertIn('-userdatapath "%~dp0userdata"', self.get("copy/StartServer.bat"))
        values = self.values(c, "server")
        self.assertEqual((values["GamePort"], values["QueryPort"], values["BlobSyncPort"], values["ServerName"]),
                         (8776, 27026, 9710, "Test copy"))
        self.assertEqual(self.get("copy/userdata/Saves/1/world.json"), "{}")
        self.assertEqual(self.values(s, "server")["GamePort"], 8766)

    def test_option_is_added_when_the_script_has_none(self):
        text = "@echo off\r\nSonsOfTheForestDS.exe -verbose\r\npause\r\n"
        self.assertEqual(clone._set_option(text, "-userdatapath", "%~dp0userdata", "SonsOfTheForestDS"),
                         '@echo off\r\nSonsOfTheForestDS.exe -verbose -userdatapath "%~dp0userdata"\r\npause\r\n')
        self.assertEqual(clone._set_option('x.exe -port=2 -n "a b"', "-n", "c", "x"), 'x.exe -port=2 -n c')


class ProjectZomboid(Case):
    def test_copy_gets_its_own_server_name(self):
        home = os.path.join(self.root, "home")
        self.put("first/StartServer64.bat", "java %1 %2\r\n")
        self.put("first/jre64/bin/java.exe", "")
        with mock.patch.object(servers.os.path, "expanduser", return_value=home):
            entry = deploy.set_up(GAMES["project_zomboid"], {"id": "project_zomboid", "game": "project_zomboid",
                                                             "name": "Town", "install_dir": self.dir})
            s = self.server("project_zomboid", entry)
            z = os.path.join(home, "Zomboid")
            self.put(os.path.join(z, "Server", "Town.ini"), "PublicName=Town\nDefaultPort=16261\nUDPPort=16262\n")
            self.put(os.path.join(z, "Server", "Town_SandboxVars.lua"), "SandboxVars = {}")
            self.put(os.path.join(z, "Saves", "Multiplayer", "Town", "map_1.bin"), "world")
            self.put(os.path.join(z, "db", "Town.db"), "players")
            new, c, _ = self.copy("project_zomboid", entry, s, name="Town")
            self.assertIn("-servername Town2", self.get("copy/StartServer.bat"))
            self.assertEqual(self.get(os.path.join(z, "Server", "Town2.ini")),
                             "PublicName=Town\nDefaultPort=16271\nUDPPort=16272\nRCONPort=27025\n")
            self.assertEqual(self.get(os.path.join(z, "Server", "Town2_SandboxVars.lua")), "SandboxVars = {}")
            self.assertEqual(self.get(os.path.join(z, "Saves", "Multiplayer", "Town2", "map_1.bin")), "world")
            self.assertEqual(self.get(os.path.join(z, "db", "Town2.db")), "players")
            self.assertEqual(self.get(os.path.join(z, "Server", "Town.ini")), "PublicName=Town\nDefaultPort=16261\nUDPPort=16262\n")
            self.assertEqual(backups.usual_folders(c)[0], os.path.join(z, "Saves", "Multiplayer", "Town2"))

    def test_needs_a_named_server(self):
        self.put("first/StartServer64.bat", "java %1 %2\r\n")
        self.put("first/jre64/bin/java.exe", "")
        entry = {"id": "pz", "game": "project_zomboid", "name": "Town", "install_dir": self.dir, "start_script": "StartServer64.bat"}
        with self.assertRaisesRegex(clone.CloneError, "-servername"):
            self.copy("project_zomboid", entry, self.server("project_zomboid", entry))


class Others(Case):
    def test_palworld_port_is_a_start_option(self):
        self.put("first/PalServer.exe", "")
        entry = {"id": "palworld", "game": "palworld", "name": "Pals", "install_dir": self.dir}
        s = self.server("palworld", entry)
        self.assertEqual(reach.ports(s), [(8211, 8211, "UDP")])
        new, c, _ = self.copy("palworld", entry, s)
        self.assertEqual(new["arguments"], ["-port=8221"])
        self.assertEqual((c.command_line, reach.ports(c)), ("-port=8221", [(8221, 8221, "UDP")]))

    def test_palworld_started_by_a_script(self):
        self.put("first/PalServer.exe", "")
        self.put("first/Start.bat", f'@echo off\nrem PalServer.exe\n"{self.dir}{os.sep}PalServer.exe" --RCONPort=8213 -players=8\n')
        entry = {"id": "palworld", "game": "palworld", "name": "Pals", "install_dir": self.dir, "start_script": "Start.bat",
                 "use_script": True}
        s = self.server("palworld", entry)
        new, c, _ = self.copy("palworld", entry, s)
        self.assertNotIn("arguments", new)
        self.assertIn('PalServer.exe" -port=8221 --RCONPort=8223 -players=8\n', self.get("copy/Start.bat"))
        self.assertEqual(reach.ports(c), [(8221, 8221, "UDP")])
        self.assertIn("--RCONPort=8213", self.get("first/Start.bat"))

    def test_script_that_already_sets_the_port(self):
        self.assertEqual(clone._set_port("PalServer.exe -port=9000 -x", "-port", 9010, ["PalServer"]), "PalServer.exe -port=9010 -x")
        with self.assertRaisesRegex(clone.CloneError, "-port"):
            clone._set_port("echo hello", "-port", 9010, ["PalServer"])

    def test_refusals(self):
        self.put("first/FactoryServer.exe", "")
        s = self.server("satisfactory", {"id": "satisfactory", "name": "S", "install_dir": self.dir})
        with self.assertRaisesRegex(clone.CloneError, "same folder"):
            self.copy("satisfactory", {"id": "satisfactory", "install_dir": self.dir}, s)
        entry, s = self.new("space_engineers")
        with self.assertRaisesRegex(clone.CloneError, "takes the world"):
            self.copy("space_engineers", entry, s, world=False)
        steam = os.path.join(self.root, "steamapps", "common", "Valheim")
        os.makedirs(steam)
        self.assertIn("Steam library", clone.refusal(self.server("valheim", {"id": "v", "install_dir": steam})))

    def test_windrose_gets_a_new_invite_code(self):
        self.put("first/R5/Binaries/Win64/WindroseServer-Win64-Shipping.exe", "")
        self.put("first/R5/ServerDescription.json", json.dumps({"Version": 1, "ServerDescription_Persistent": {
            "PersistentServerId": "ABC", "InviteCode": "oldcode", "ServerName": "W", "DirectConnectionServerPort": 7777,
            "CanLaunchMultipleServerInstances": False}}, indent=2))
        entry = {"id": "windrose", "game": "windrose", "name": "W", "install_dir": self.dir}
        new, c, _ = self.copy("windrose", entry, self.server("windrose", entry))
        values = self.values(c, "server")
        self.assertRegex(values["InviteCode"], r"^[A-Z0-9]{8}$")
        self.assertEqual((values["PersistentServerId"], values["CanLaunchMultipleServerInstances"],
                          values["DirectConnectionServerPort"], values["ServerName"]), ("", True, 7787, "Test copy"))

    def test_core_keeper_forgets_its_game_id(self):
        entry, s = self.new("core_keeper")
        self.put("first/GameID.txt", "ABCDEF")
        new, c, notes = self.copy("core_keeper", entry, s)
        self.assertFalse(os.path.exists(os.path.join(self.to, "GameID.txt")))
        self.assertIn("new code", notes[-1])

    def test_7_days_user_data_folder(self):
        outside = os.path.join(self.root, "AppData", "7DaysToDie")
        entry, s = self.new("7_days_to_die", settings={"UserDataFolder": outside})
        self.put("AppData/7DaysToDie/Saves/Navezgane/My Game/main.ttw", "world")
        self.assertEqual(backups.usual_folders(s), [os.path.join(outside, "Saves")])
        new, c, _ = self.copy("7_days_to_die", entry, s)
        values = self.values(c, "settings")
        self.assertEqual((values["UserDataFolder"], values["ServerPort"], values["TelnetPort"], values["ServerName"]),
                         (os.path.join(self.to, "UserData"), 26910, 8091, "Test copy"))
        self.assertEqual(self.get("copy/UserData/Saves/Navezgane/My Game/main.ttw"), "world")

    def test_paths_into_the_folder_follow_it(self):
        path = os.path.join(self.root, "f.json")
        old = "C:\\Servers\\Valheim"
        self.put("f.json", json.dumps({"a": old + "\\Saves", "b": old + "2\\x", "c": "c:/servers/valheim/x"}))
        clone._rewrite(path, old, "D:\\Copy")
        self.assertEqual(json.loads(self.get("f.json")), {"a": "D:\\Copy\\Saves", "b": old + "2\\x", "c": "D:/Copy/x"})


if __name__ == "__main__":
    unittest.main()
