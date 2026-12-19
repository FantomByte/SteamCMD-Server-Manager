"""Space Engineers, StarRupture, Valheim, V Rising and Terraria. Temporary folders only; no real server is touched."""
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from manager import configs, servers, services  # noqa: E402


class Case(unittest.TestCase):
    name = script = None

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        with open(os.path.join(BASE, "definitions", self.name + ".json"), encoding="utf-8") as f:
            d = json.load(f)
        d.update(install_dir=self.dir, start_script=self.script or d.get("start_script"))
        self.server = servers.Server(d)
        for c in self.server.configs:
            c.backup_root = os.path.join(self.dir, "backups")

    def put(self, path, text):
        path = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(text.encode("utf-8"))

    def get(self, path):
        with open(os.path.join(self.dir, path), "rb") as f:
            return f.read().decode("utf-8")

    def save(self, config, **changes):
        c = self.server.config(config)
        paths = {f["id"]: f["path"] for f in c.fields}
        return c.save(c.files()[0], [(paths[k.replace("__", " ")], v) for k, v in changes.items()])

    def load(self, config):
        c = self.server.config(config)
        return c.load(c.files()[0])[0]


class Valheim(Case):
    name = "valheim"
    script = "Valheim_Server_Start(Custom).bat"
    text = ('@echo off\r\nset SteamAppId=892970\r\necho "valheim_server starting"\r\n'
            'valheim_server -nographics -batchmode -name "My Server" -port 2456 -world "W1" -password "secret"\r\npause\r\n')

    def setUp(self):
        super().setUp()
        self.put(self.script, self.text)

    def test_only_the_named_options_change(self):
        self.save("options", port=2460, name="A & B")
        self.assertEqual(self.get(self.script), self.text.replace("2456", "2460").replace("My Server", "A & B"))

    def test_options_come_and_go(self):
        self.save("options", crossplay=True, modifier__raids="none", setkey__nomap=True, preset="hard")
        text = self.get(self.script)
        self.assertIn("valheim_server -preset hard -nographics", text)  # a preset resets modifiers given before it
        self.assertIn('-password "secret" -crossplay -modifier raids none -setkey nomap\r\npause', text)
        values = self.load("options")
        self.assertEqual((values["crossplay"], values["modifier raids"], values["setkey nomap"]), (True, "none", True))
        self.save("options", crossplay=False, modifier__raids="", setkey__nomap=False, preset="")
        self.assertEqual(self.get(self.script), self.text)

    def test_unsafe_values_are_refused(self):
        for bad in ('a"b', "50%", "caf\u00e9", "back\\", "-public"):
            with self.assertRaises(configs.ConfigError):
                self.save("options", name=bad)
        self.assertEqual(self.get(self.script), self.text)

    def test_unclear_scripts_are_refused(self):
        self.put(self.script, self.text * 2)
        with self.assertRaises(configs.ConfigError):
            self.load("options")

    def test_password_inside_the_name(self):
        c = self.server.config("options")
        values = dict(self.load("options"), name="The SECRET place")
        self.assertTrue(any("password" in p for p in c.problems(values)))
        self.assertEqual(c.problems(self.load("options")), [])


class StarRupture(Case):
    name = "starrupture"

    def test_options_over_several_lines(self):
        text = 'cd C:\\x\r\nStarRuptureServerEOS.exe ^\r\n -Log ^\r\n -Port=7777 ^\r\n -ServerName="One"'
        self.put("StartServer.bat", text)
        self.save("options", Port=7780, QueryPort=27016, ServerName="Two 2")
        self.assertEqual(self.get("StartServer.bat"),
                         text.replace("7777", "7780").replace('"One"', '"Two 2" -QueryPort=27016'))

    def test_world_file_is_created_for_the_newest_world(self):
        for n, age in (("Old", 1000), ("New", 2000)):
            path = os.path.join(self.dir, "StarRupture", "Saved", "SaveGames", n)
            os.makedirs(path)
            os.utime(path, (age, age))
        c = self.server.config("world")
        self.assertTrue(c.is_new(c.files()[0]))
        self.assertEqual(self.load("world")["SessionName"], "New")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "DSSettings.txt")))
        self.save("world", SaveGameInterval=600)
        self.assertEqual(json.loads(self.get("DSSettings.txt")), {
            "SessionName": "New", "SaveGameInterval": "600", "StartNewGame": "false", "LoadSavedGame": "true",
            "SaveGameName": "AutoSave0.sav"})
        self.assertFalse(c.is_new(c.files()[0]) or c.notices(c.files()[0]))

    def test_load_and_new_are_opposites(self):
        c = self.server.config("world")
        values = self.load("world")
        self.assertEqual(c.problems(dict(values, SessionName="W")), [])
        self.assertTrue(c.problems(dict(values, SessionName="W", StartNewGame=True)))

    def test_sign_in_tokens_are_hidden(self):
        self.put("StarRupture\\Saved\\Logs\\StarRupture.log",
                 "[2026.01.10-21.59.48:123][  1]LogNet: Login request: ?Name=Ann?IdToken=abc.def-g?x=1\n"
                 "[2026.01.10-21.59.49:123][  1]LogNet: Join succeeded: Ann\n")
        self.server.log.poll()
        lines = list(self.server.log.lines)
        self.assertNotIn("abc.def", "\n".join(lines))
        self.assertEqual(lines[1], "01-10 21:59:49  LogNet: Join succeeded: Ann")
        self.assertEqual(self.server.log.joined, ["Ann"])


class VRising(Case):
    name = "v_rising"

    def setUp(self):
        super().setUp()
        base = "VRisingServer_Data\\StreamingAssets\\Settings\\"
        self.put(base + "ServerGameSettings.json",
                 '{"GameModeType": "PvP", "VampireStatModifiers": {"MaxHealthModifier": 1.0, "Other": 2.0}}')
        self.put(base + "ServerHostSettings.json", '{"Password": "", "Port": 9876}')

    def test_only_changes_go_in_your_own_file(self):
        self.assertEqual(self.load("game")["GameModeType"], "PvP")
        self.save("game", **{"GameModeType": "PvE", "VampireStatModifiers.MaxHealthModifier": 1.5})
        self.assertEqual(json.loads(self.get("save-data\\Settings\\ServerGameSettings.json")),
                         {"GameModeType": "PvE", "VampireStatModifiers": {"MaxHealthModifier": 1.5}})
        self.assertIn('"PvP"', self.get("VRisingServer_Data\\StreamingAssets\\Settings\\ServerGameSettings.json"))
        self.assertEqual(self.load("game")["VampireStatModifiers.MaxHealthModifier"], 1.5)

    def test_failed_first_save_leaves_nothing_behind(self):
        c = self.server.config("host")
        with mock.patch.object(c, "_after_save", side_effect=configs.ConfigError("x"), create=True):
            with self.assertRaises(configs.ConfigError):
                self.save("host", Port=9000)
        self.assertFalse(os.path.exists(c.files()[0]))

    def test_notice_without_a_password(self):
        c = self.server.config("host")
        self.assertTrue(c.notices(c.files()[0]))
        self.save("host", Password="x")
        self.assertFalse(c.notices(c.files()[0]))

    def test_players(self):
        self.put("logs\\VRisingServer.log",
                 "User '{Steam 1}' '1', approvedUserIndex: 0, Character: 'Ann' connected as ID '0,1', Entity '2,3'.\n"
                 "User '{Steam 2}' '2', approvedUserIndex: 1, Character: '' connected as ID '0,1', Entity '2,3'.\n"
                 "User '{Steam 1}' disconnected. approvedUserIndex: 0 Reason: ConnectionClosedByClient \n")
        self.server.log.poll()
        self.assertEqual(self.server.log.players, ["New player"])


class ValheimPlayers(Case):
    name = "valheim"

    def test_join_die_leave_and_empty(self):
        head = "[Info   : Unity Log] 11/11/2026 02:34:59: "
        join = head + "Got character ZDOID from {} : {}:1\n\n"
        gone = head + "Destroying abandoned non persistent zdo 5:3 owner {}\n\n"
        log = self.server.log
        self.put("BepInEx\\LogOutput.log", join.format("Ann", -5) + join.format("Bo", 77) + join.format("Ann", 0))
        log.poll()
        self.assertEqual(log.players, ["Ann", "Bo"])
        with open(log.path, "a") as f:
            f.write(gone.format(-5))
        log.poll()
        self.assertEqual(log.players, ["Bo"])
        with open(log.path, "a") as f:
            f.write(head + " Connections 0 ZDOS:100  sent:0 recv:0\n")
        log.poll()
        self.assertEqual((log.players, log.joined), ([], ["Ann", "Bo"]))


class SpaceEngineers(Case):
    name = "space_engineers"
    file = "Instance\\SpaceEngineers-Dedicated.cfg"

    def test_not_started_before_it_is_set_up(self):
        with mock.patch.object(services, "list_services", return_value=[]), \
                mock.patch.object(servers.subprocess, "Popen") as run:
            with self.assertRaisesRegex(servers.ServerError, "Server tab"):
                self.server.start()
            run.assert_not_called()
        self.assertEqual(self.server.arguments, ["-console", "-path", self.dir + "\\Instance"])

    def test_create_then_change(self):
        c = self.server.config("server")
        self.assertIn("set up yet", c.notices(c.files()[0])[0])
        self.assertIn("no password", c.notices(c.files()[0])[1])
        self.save("server", ServerName="A & B", MaxPlayers=12)
        text = self.get(self.file)
        self.assertIn("<ServerName>A &amp; B</ServerName>", text)
        self.assertIn("<MaxPlayers>12</MaxPlayers>", text)
        self.assertIn(self.dir + "\\Content\\CustomWorlds\\Star System</PremadeCheckpointPath>", text)
        self.save("server", ServerName="C", Administrators="76561190000000001 76561190000000002", EnableDrones=False)
        self.assertEqual(self.load("server")["Administrators"], "76561190000000001, 76561190000000002")
        new = self.get(self.file)
        self.assertIn("    <EnableDrones>false</EnableDrones>\r\n  </SessionSettings>", new)
        self.save("server", Administrators="")
        self.assertIn("<Administrators />", self.get(self.file))

    def test_password(self):
        # A pair made by the game's own code for "test-pass".
        salt = base64.b64decode("pI52JVf618lTMrdNGqzEdQ==")
        with mock.patch.object(configs.os, "urandom", return_value=salt):
            self.save("server", ServerPasswordHash="test-pass")
        text = self.get(self.file)
        self.assertIn("<ServerPasswordHash>Ef4eobb8E67ByZzfz+HgvNz5JBU=</ServerPasswordHash>", text)
        self.assertIn("<ServerPasswordSalt>pI52JVf618lTMrdNGqzEdQ==</ServerPasswordSalt>", text)
        self.assertNotIn("test-pass", text)
        self.assertFalse(self.server.config("server").notices(os.path.join(self.dir, self.file)))
        self.assertEqual(self.load("server")["ServerPasswordHash"], configs.KEPT)
        c = self.server.config("server")
        self.assertTrue(c.problems(dict(self.load("server"), ServerPasswordHash=configs.KEPT + "x")))
        self.save("server", ServerName="Z")
        self.assertIn("Ef4eobb8E67ByZzfz+HgvNz5JBU=", self.get(self.file))
        self.save("server", ServerPasswordHash="")
        self.assertEqual(self.load("server")["ServerPasswordHash"], "")

    def test_worlds_keep_everything_else(self):
        text = ('<?xml version="1.0"?>\r\n<MyObjectBuilder_WorldConfiguration xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\r\n'
                "  <!-- <MaxPlayers>1</MaxPlayers> -->\r\n  <Settings>\r\n    <MaxPlayers>4</MaxPlayers>\r\n"
                "    <EnableDrones>true</EnableDrones>\r\n  </Settings>\r\n  <Mods>\r\n    <ModItem><Name>1</Name></ModItem>\r\n"
                "    <ModItem><Name>2</Name></ModItem>\r\n  </Mods>\r\n  <SessionName>My world</SessionName>\r\n"
                "</MyObjectBuilder_WorldConfiguration>")
        self.put("Instance\\Saves\\My world\\Sandbox_config.sbc", text)
        self.put("Instance\\Saves\\My world\\Sandbox.sbc", "x")
        self.save("world", MaxPlayers=9)
        self.assertEqual(self.get("Instance\\Saves\\My world\\Sandbox_config.sbc"),
                         text.replace("<MaxPlayers>4<", "<MaxPlayers>9<"))
        c = self.server.config("world")
        with self.assertRaises(configs.ConfigError):
            c.save(c.files()[0], [(["Mods", "ModItem"], "x")])



# Like Terraria: ignores Ctrl+C and only listens to what is typed in its console.
FAKE_CONSOLE = """
import signal, sys
signal.signal(signal.SIGINT, signal.SIG_IGN)
open(sys.argv[1] + ".up", "w").close()
for line in sys.stdin:
    with open(sys.argv[1], "a") as f:
        f.write(line)
    if line.strip() == "exit":
        break
"""


class Terraria(Case):
    name = "terraria"
    text = ("#this is an example\r\n#-port <port number>\r\nworld=D:\\W\\One.wld\r\n#Seeds\r\n#seed_drunk=1\r\n\r\n"
            "port=7777\r\npassword=007\r\nsecure=1\r\nupnp=0\r\n#npcstream=60\r\nodd=x\r\n")

    def setUp(self):
        super().setUp()
        self.put("serverconfig.txt", self.text)

    def test_reading(self):
        c = self.server.config("settings")
        values, extra = c.load(c.files()[0])
        self.assertEqual([values[k] for k in ("port", "password", "secure", "upnp", "seed_drunk", "world")],
                         [7777, "007", True, False, None, "D:\\W\\One.wld"])
        self.assertEqual([e["label"] for e in extra], ["odd"])

    def test_saving(self):
        self.save("settings", port=7778, secure=False, seed_drunk=True, motd="Hi = there")
        self.assertEqual(self.get("serverconfig.txt"), self.text.replace("port=7777", "port=7778").replace(
            "secure=1", "secure=0").replace("#seed_drunk=1\r\n", "#seed_drunk=1\r\nseed_drunk=1\r\n") + "motd=Hi = there\r\n")

    def run_fake(self):
        script, typed = os.path.join(self.dir, "fake.py"), os.path.join(self.dir, "typed")
        with open(script, "w") as f:
            f.write(FAKE_CONSOLE)
        hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)
        p = subprocess.Popen([os.path.join(sys.base_prefix, "python.exe"), script, typed], startupinfo=hidden,
                             creationflags=subprocess.CREATE_NEW_CONSOLE)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        end = time.time() + 20
        while not os.path.exists(typed + ".up") and time.time() < end:
            time.sleep(0.05)
        return p, typed

    def test_stop_types_exit(self):
        p, typed = self.run_fake()
        running = lambda: servers.psutil.Process(p.pid) if p.poll() is None else None
        with mock.patch.object(services, "list_services", return_value=[]), \
                mock.patch.object(self.server, "process", side_effect=running):
            self.server.stop()
        with open(typed) as f:
            self.assertEqual(f.read(), "exit\n")

    def test_save_waits_for_the_world_file(self):
        p, typed = self.run_fake()
        op = {"op": "save", "name": "T", "pid": p.pid, "text": "save", "file": typed, "timeout": 10}
        services.perform([op])
        with open(typed) as f:
            self.assertEqual(f.read(), "save\n")

    def test_service_is_left_running_if_it_cannot_save(self):
        op = {"op": "save", "name": "T", "pid": 1, "text": "save", "file": "x", "timeout": 1}
        with mock.patch.object(services, "run_typing", return_value=False), mock.patch.object(services, "_stop") as stop:
            with self.assertRaisesRegex(services.ServiceError, "left running"):
                services.perform([op, {"op": "stop", "name": "T"}])
            stop.assert_not_called()

    def test_service_stop_saves_first(self):
        service = {"name": "Terraria", "status": "running", "application": "x.bat"}
        with mock.patch.object(services, "list_services", return_value=[service]), \
                mock.patch.object(services, "running_dependents", return_value=[]), \
                mock.patch.object(self.server, "find_service", return_value=service), \
                mock.patch.object(self.server, "process", side_effect=[mock.Mock(pid=5), None]), \
                mock.patch.object(services, "change") as change:
            self.server.stop()
        ops = change.call_args[0][0]
        self.assertEqual([o["op"] for o in ops], ["save", "stop"])
        self.assertEqual((ops[0]["file"], ops[0]["text"], ops[0]["pid"]), ("D:\\W\\One.wld", "save", 5))

    def test_counting_players(self):
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
            self.put("serverconfig.txt", f"port={port}\r\n")
            self.assertEqual(self.server._connections(), (True, 0))
            with socket.create_connection(("127.0.0.1", port)):
                self.assertEqual(self.server._connections(), (True, 1))


if __name__ == "__main__":
    unittest.main()
