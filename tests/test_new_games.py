"""Enshrouded, ARK: Survival Ascended, Sons of the Forest, Project Zomboid, Conan Exiles, Abiotic Factor and Factorio.
Temporary folders only; no real server is touched."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from manager import backups, configs, deploy, remote, servers, services  # noqa: E402

NEW = ["enshrouded", "ark_survival_ascended", "sons_of_the_forest", "project_zomboid", "conan_exiles", "abiotic_factor",
       "factorio"]


def definition(game_id):
    with open(os.path.join(BASE, "definitions", game_id + ".json"), encoding="utf-8") as f:
        return json.load(f)


class Case(unittest.TestCase):
    name = None

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.game = definition(self.name)

    def put(self, path, text):
        path = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(text.encode("utf-8"))

    def get(self, path):
        with open(os.path.join(self.dir, path), "rb") as f:
            return f.read().decode("utf-8")

    def set_up(self, name="My Test"):
        """Sets the server up as the app does after installing it, and returns it."""
        entry = deploy.set_up(self.game, {"id": self.name, "game": self.name, "name": name, "install_dir": self.dir})
        return self.server(entry)

    def server(self, entry=None):
        entry = entry or {"id": self.name, "game": self.name, "name": "X", "install_dir": self.dir,
                          "start_script": self.game.get("start_script", "")}
        s = servers.make_server(self.game, entry)
        for c in s.configs:
            c.backup_root = os.path.join(self.dir, "backups")
        return s

    @staticmethod
    def load(server, config):
        c = server.config(config)
        return c.load(c.files()[0])[0]

    @staticmethod
    def save(server, config, **changes):
        c = server.config(config)
        paths = {f["id"]: f["path"] for f in c.fields}
        return c.save(c.files()[0], [(paths[k], v) for k, v in changes.items()])


class AllLoad(unittest.TestCase):
    def test_new_games_load(self):
        games, errors = servers.load_games()
        self.assertEqual(errors, [])
        self.assertTrue(set(NEW) <= set(games))
        for g in NEW:
            servers.make_server(games[g], {"id": g, "install_dir": "X:\\nowhere"})


class Enshrouded(Case):
    name = "enshrouded"
    FILE = {"name": "Old", "saveDirectory": "./savegame", "logDirectory": "./logs", "ip": "0.0.0.0", "queryPort": 15637,
            "slotCount": 16, "gameSettingsPreset": "Default", "gameSettings": {"playerHealthFactor": 1},
            "userGroups": [{"name": "Admin", "password": "a1", "canKickBan": True},
                           {"name": "Friend", "password": "f1", "canKickBan": False}]}

    def test_group_passwords_in_a_list(self):
        self.put("enshrouded_server.json", json.dumps(self.FILE, indent=4))
        s = self.server()
        values = self.load(s, "server")
        self.assertEqual((values["admin_password"], values["friend_password"], values["guest_password"]), ("a1", "f1", None))
        self.save(s, "server", admin_password="new", playerHealthFactor=2, name="Mine")
        data = json.loads(self.get("enshrouded_server.json"))
        self.assertEqual(data["userGroups"], [{"name": "Admin", "password": "new", "canKickBan": True},
                                              {"name": "Friend", "password": "f1", "canKickBan": False}])
        self.assertEqual((data["name"], data["gameSettings"]["playerHealthFactor"]), ("Mine", 2))
        with self.assertRaisesRegex(configs.ConfigError, "no entry"):
            self.save(s, "server", guest_password="g")
        self.assertEqual(json.loads(self.get("enshrouded_server.json")), data)
        self.assertEqual(s.config("server")._extra_fields(data), [])

    def test_ready(self):
        s = self.server()
        self.put("logs\\enshrouded_server.log", "[Session] 'HostOnline' (up)!\n")
        s.log.poll()
        self.assertTrue(s.log.ready)


class Ark(Case):
    name = "ark_survival_ascended"

    def test_new_server(self):
        s = self.set_up()
        self.assertIn("ArkAscendedServer.exe TheIsland_WP?listen -port=7777", self.get("StartServer.bat"))
        settings = self.load(s, "settings")
        self.assertEqual((settings["SessionName"], settings["RCONEnabled"], settings["RCONPort"]), ("My Test", True, 27020))
        self.assertEqual(len(settings["ServerAdminPassword"]), 10)
        self.assertIn("[ServerSettings]", self.get("ShooterGame\\Saved\\Config\\WindowsServer\\GameUserSettings.ini"))
        self.assertEqual(self.load(s, "options")["port"], 7777)
        self.save(s, "options", port=7787, NoBattlEye=True, mods="928988,929420")
        line = self.get("StartServer.bat").splitlines()[-1]
        self.assertTrue(line.endswith("TheIsland_WP?listen -port=7787 -WinLiveMaxPlayers=10 -servergamelog -NoBattlEye "
                                      '-mods="928988,929420"'), line)
        self.assertEqual(remote._rcon_settings(s), (27020, settings["ServerAdminPassword"]))

    def test_rcon_needs_a_password(self):
        s = self.set_up()
        c = s.config("settings")
        values = self.load(s, "settings")
        self.assertEqual(c.problems(values), [])
        self.assertTrue(c.problems(dict(values, ServerAdminPassword="")))
        self.assertEqual(c.problems(dict(values, RCONEnabled=False)), [])

    def test_players(self):
        s = self.server()
        self.put("ShooterGame\\Saved\\Logs\\ShooterGame.log",
                 "[2026.12.19-10.00.00:000][  0]2026.12.19_10.00.00: Ann [UniqueNetId:0002abc Platform:None] joined this ARK!\n"
                 "[2026.12.19-10.00.01:000][  0]2026.12.19_10.00.01: Bo joined this ARK!\n"
                 "[2026.12.19-10.05.00:000][  0]2026.12.19_10.05.00: Ann [UniqueNetId:0002abc Platform:None] left this ARK!\n")
        s.log.poll()
        self.assertEqual((s.log.players, s.log.joined), (["Bo"], ["Ann", "Bo"]))

    def test_stop_saves_and_exits_over_rcon(self):
        s = self.set_up()
        proc = mock.Mock()
        sent = []
        with mock.patch.object(s, "process", return_value=proc), \
                mock.patch.object(services, "list_services", return_value=[]), \
                mock.patch.object(servers.alerts, "stopping"), mock.patch.object(servers.time, "sleep"), \
                mock.patch.object(remote, "run", side_effect=lambda server, text: sent.append(text) or ""), \
                mock.patch.object(servers.subprocess, "run") as ctrl_c:
            s.stop()
        self.assertEqual(sent, ["SaveWorld", "DoExit"])
        proc.wait.assert_called_once()
        ctrl_c.assert_not_called()

    def test_service_is_only_asked_to_save(self):
        s = self.set_up()
        service = {"name": "ARK", "status": "running", "application": s.exe, "directory": s.dir}
        sent, ops = [], []
        with mock.patch.object(s, "process", side_effect=[mock.Mock(), None]), \
                mock.patch.object(services, "list_services", return_value=[service]), \
                mock.patch.object(services, "running_dependents", return_value=[]), \
                mock.patch.object(services, "change", side_effect=ops.extend), \
                mock.patch.object(servers.alerts, "stopping"), mock.patch.object(servers.time, "sleep"), \
                mock.patch.object(remote, "run", side_effect=lambda server, text: sent.append(text) or ""):
            s.stop()
        self.assertEqual(sent, ["SaveWorld"])
        self.assertEqual([o["op"] for o in ops], ["stop"])

    def test_without_rcon_it_stops_the_usual_way(self):
        s = self.set_up()
        self.save(s, "settings", RCONEnabled=False)
        proc = mock.Mock(pid=5)
        with mock.patch.object(s, "process", return_value=proc), \
                mock.patch.object(services, "list_services", return_value=[]), \
                mock.patch.object(servers.alerts, "stopping"), \
                mock.patch.object(servers.subprocess, "run", return_value=mock.Mock(returncode=0)) as ctrl_c:
            s.stop()
        self.assertIn("--ctrl-c", ctrl_c.call_args[0][0])

    def test_backup_asks_to_save(self):
        s = self.set_up()
        with mock.patch.object(remote, "try_run", return_value=True) as run, \
                mock.patch.object(backups.time, "sleep"):
            self.assertTrue(backups.ask_to_save(s))
        run.assert_called_once_with(s, "SaveWorld")


class SonsOfTheForest(Case):
    name = "sons_of_the_forest"

    def test_new_server_keeps_its_data_in_its_folder(self):
        s = self.set_up()
        self.assertIn('SonsOfTheForestDS.exe -userdatapath "%~dp0userdata"', self.get("StartServer.bat"))
        values = self.load(s, "server")
        self.assertEqual((values["ServerName"], values["GamePort"], values["LogFilesEnabled"]), ("My Test", 8766, True))
        self.assertEqual(s.config("server").files(), [os.path.join(self.dir, "userdata\\dedicatedserver.cfg")])
        self.assertEqual(backups.usual_folders(s), [os.path.join(self.dir, "userdata\\Saves")])
        self.save(s, "server", MaxPlayers=4, **{"Gameplay.TreeRegrowth": False})
        data = json.loads(self.get("userdata\\dedicatedserver.cfg"))
        self.assertEqual((data["MaxPlayers"], data["GameSettings"]), (4, {"Gameplay.TreeRegrowth": False}))

    def test_newest_log(self):
        s = self.set_up()
        self.put("userdata\\logs\\sotf_log_2026-12-01.txt", "old\n")
        old = os.path.join(self.dir, "userdata\\logs\\sotf_log_2026-12-01.txt")
        os.utime(old, (os.path.getmtime(old) - 60,) * 2)  # Windows can give two files written together the same time
        s = self.server({"id": self.name, "name": "X", "install_dir": self.dir, "start_script": "StartServer.bat"})
        self.put("userdata\\logs\\sotf_log_2026-12-02.txt", "#DSL Dedicated server loaded.\n")
        s.log.poll()
        self.assertTrue(s.log.ready)


class ProjectZomboid(Case):
    name = "project_zomboid"

    def test_settings_come_from_the_server_name(self):
        self.put("StartServer64.bat", "@echo off\r\n.\\jre64\\bin\\java.exe -cp x zombie.network.GameServer %1 %2\r\n")
        self.put("jre64\\bin\\java.exe", "")
        home = os.path.join(self.dir, "home")
        with mock.patch.object(servers.os.path, "expanduser", return_value=home):
            entry = deploy.set_up(self.game, {"id": "pz", "game": self.name, "name": "Our Town!", "install_dir": self.dir})
            self.assertIn("call StartServer64.bat -servername OurTown", self.get(entry["start_script"]))
            s = self.server(entry)
        ini = home + "\\Zomboid\\Server\\OurTown.ini"
        self.assertEqual(s.config("settings").files(), [])  # until the first start
        os.makedirs(os.path.dirname(ini), exist_ok=True)
        with open(ini, "w") as f:
            f.write("# comment\nPVP=true\nPublicName=My PZ Server\nMaxPlayers=32\nDefaultPort=16261\n")
        values = self.load(s, "settings")
        self.assertEqual((values["PVP"], values["MaxPlayers"]), (True, 32))
        self.save(s, "settings", PVP=False, Public=True)
        with open(ini) as f:
            self.assertEqual(f.read(), "# comment\nPVP=false\nPublicName=My PZ Server\nMaxPlayers=32\nDefaultPort=16261\n"
                                       "Public=true\n")
        self.assertEqual(backups.usual_folders(s)[0], home + "\\Zomboid\\Saves\\Multiplayer\\OurTown")
        self.assertEqual(deploy.game_in(self.dir, {"pz": self.game}), self.game)
        os.remove(os.path.join(self.dir, "StartServer64.bat"))
        self.assertIsNone(deploy.game_in(self.dir, {"pz": self.game}))

    def test_players(self):
        home = os.path.join(self.dir, "home")
        with mock.patch.object(servers.os.path, "expanduser", return_value=home):
            s = self.server()
        self.assertEqual(s.log.path, home + "\\Zomboid\\server-console.txt")
        self.put(s.log.path, '... *** SERVER STARTED ****\n'
                 'ConnectionManager: [fully-connected] "" connection: guid=1 ip=1.2.3.4 steam-id=7 access= username="Ann"\n'
                 'ConnectionManager: [fully-connected] "" connection: guid=2 ip=1.2.3.5 steam-id=8 access= username="Bo"\n'
                 'ConnectionManager: [disconnect] "receive-disconnect" connection: guid=1 ip=1.2.3.4 username="Ann"\n')
        s.log.poll()
        self.assertEqual((s.log.ready, s.log.players), (True, ["Bo"]))

    def test_stop_types_quit(self):
        s = self.server()
        proc = mock.Mock(pid=9)
        with mock.patch.object(s, "process", side_effect=[proc, None]), \
                mock.patch.object(services, "list_services", return_value=[]), \
                mock.patch.object(services, "run_typing", return_value=True) as typing, \
                mock.patch.object(servers.alerts, "stopping"), mock.patch.object(servers.time, "sleep"):
            s.stop()
        typing.assert_called_once_with(9, "quit")


class ConanExiles(Case):
    name = "conan_exiles"

    def test_new_server(self):
        s = self.set_up()
        engine = self.get("ConanSandbox\\Saved\\Config\\WindowsServer\\Engine.ini")
        self.assertEqual(engine.splitlines(), ["[OnlineSubsystem]", "ServerName=My Test"])
        game = self.load(s, "game")
        self.assertEqual((game["RconEnabled"], game["RconPort"]), (True, 25575))
        self.assertEqual(game["RconPassword"], self.load(s, "settings")["AdminPassword"])
        self.save(s, "engine", Port=7790)
        self.assertEqual(self.load(s, "engine")["Port"], 7790)
        self.assertEqual(s.command_line, "-log")
        self.assertEqual(remote._rcon_settings(s)[0], 25575)

    def test_region_choice(self):
        s = self.set_up()
        self.assertEqual(self.load(s, "settings")["ServerRegion"], None)
        self.save(s, "settings", ServerRegion=0)
        self.assertEqual(self.load(s, "settings")["ServerRegion"], 0)


class AbioticFactor(Case):
    name = "abiotic_factor"

    def test_new_server(self):
        s = self.set_up()
        options = self.load(s, "options")
        self.assertEqual((options["SteamServerName"], options["PORT"], options["WorldSaveName"]), ("My Test", 7777, "Cascade"))
        self.assertTrue(options["AdminPassword"])
        self.save(s, "options", SteamServerName="Lab 2", ServerPassword="pw", WorldSaveName="Second")
        line = self.get("StartServer.bat").splitlines()[-1]
        self.assertIn('-SteamServerName="Lab 2"', line)
        self.assertIn("-ServerPassword=pw", line)
        s = self.server({"id": self.name, "name": "X", "install_dir": self.dir, "start_script": "StartServer.bat"})
        sandbox = s.config("sandbox")
        self.assertEqual(sandbox.files(), [os.path.join(
            self.dir, "AbioticFactor\\Saved\\SaveGames\\Server\\Worlds\\Second\\SandboxSettings.ini")])
        self.assertEqual(self.load(s, "sandbox")["EnemySpawnRate"], None)
        self.save(s, "sandbox", EnemySpawnRate=2.5, LootRespawnEnabled=True)
        self.assertEqual(self.get("AbioticFactor\\Saved\\SaveGames\\Server\\Worlds\\Second\\SandboxSettings.ini").splitlines(),
                         ["[SandboxSettings]", "LootRespawnEnabled=True", "EnemySpawnRate=2.5"])


class Factorio(Case):
    name = "factorio"
    EXAMPLE = {"name": "Name of the game", "_comment_max_players": "Maximum number of players", "max_players": 0,
               "visibility": {"public": True, "lan": True}, "allow_commands": "admins-only", "tags": ["game"]}

    def test_cannot_be_installed(self):
        with self.assertRaisesRegex(servers.ServerError, "owners"):
            deploy.install(self.game, {"id": "f", "install_dir": self.dir}, None, print)

    def test_script_settings_and_rcon(self):
        self.put("data\\server-settings.example.json", json.dumps(self.EXAMPLE, indent=2))
        entry = deploy.set_up(self.game, {"id": "f", "game": self.name, "name": "Gears", "install_dir": self.dir},
                              values=False)
        s = self.server(entry)
        script = self.get("StartServer.bat")
        self.assertIn('--create "%~dp0saves\\Gears.zip"', script)
        options = self.load(s, "options")
        self.assertEqual((options["port"], options["rcon-port"]), (34197, 27015))
        self.assertEqual(remote._rcon_settings(s), (27015, options["rcon-password"]))
        self.save(s, "options", port=34200, **{"rcon-password": "abc"})
        self.assertIn("--port 34200 --rcon-port 27015 --rcon-password abc", self.get("StartServer.bat"))
        self.save(s, "options", **{"rcon-port": 0})
        self.assertNotIn("--rcon-port", self.get("StartServer.bat"))
        with self.assertRaisesRegex(remote.RemoteError, "RCON"):
            self.save(s, "options", **{"rcon-password": ""})
            remote._rcon_settings(s)
        settings = self.load(s, "settings")
        self.assertEqual((settings["public"], settings["allow_commands"]), (True, "admins-only"))
        c = s.config("settings")
        self.assertEqual([e["label"] for e in c._extra_fields(json.loads(self.get("server-settings.json")))], [])

    def test_players_without_a_ready_line(self):
        s = self.server()
        self.put("factorio-server.log", "2026-12-19 10:00:00 [JOIN] Ann joined the game\n"
                                         "2026-12-19 10:00:05 [JOIN] Bo joined the game\n"
                                         "2026-12-19 10:01:00 [LEAVE] Ann left the game\n")
        proc = mock.Mock(**{"create_time.return_value": 0, "memory_info.return_value": mock.Mock(rss=1),
                            "cpu_percent.return_value": 0})
        with mock.patch.object(s, "process", return_value=proc):
            snap = s.snapshot([])
        self.assertEqual((snap["state"], snap["players"]), ("Running", ["Bo"]))


if __name__ == "__main__":
    unittest.main()
