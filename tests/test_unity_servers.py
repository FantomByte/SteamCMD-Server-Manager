"""7 Days to Die and Core Keeper. Temporary folders only; no real server or service is touched."""
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from manager import configs, servers, services  # noqa: E402


class FakeTelnet(socketserver.StreamRequestHandler):
    """Answers like 7 Days to Die's telnet console."""

    def handle(self):
        s = self.server
        if s.password:
            self.wfile.write(b"Please enter password:\r\n")
            if self.rfile.readline().strip().decode() != s.password:
                self.wfile.write(b"Password incorrect, please enter password:\r\n")
                return
            self.wfile.write(b"Logon successful.\r\n\r\n")
        self.wfile.write(b"*** Connected with 7DTD server.\r\n")
        command = self.rfile.readline().strip().decode()
        s.commands.append(command)
        self.wfile.write({"shutdown": b"Shutting server down...\r\n", "saveworld": b"World saved\r\n"}[command])


def load_definition(name, folder):
    with open(os.path.join(BASE, "definitions", name + ".json"), encoding="utf-8") as f:
        d = json.load(f)
    d["install_dir"] = folder
    if name == "core_keeper":
        d["start_script"] = "LaunchActual.bat"
    s = servers.Server(d)
    for c in s.configs:
        c.backup_root = os.path.join(folder, "backups")
    return s


class SevenDays(unittest.TestCase):
    FILE = "\r\n".join([
        '<?xml version="1.0"?>', "<ServerSettings>",
        '\t<property name="ServerName"\t\tvalue="A &amp; B"/>\t<!-- The "name" <b> -->',
        '\t<property name="ServerPort" value="26900"/>', '\t<property name="TelnetEnabled" value="true" />',
        '\t<property name="TelnetPort" value="1"/>', '\t<property name="TelnetPassword" value="007"/>',
        '\t<property name="GameDifficulty" value="0"/>', '\t<!-- <property name="UserDataFolder" value="x"/> -->',
        '\t<property name="Extra" value="5"/>', "</ServerSettings>", ""]).encode()

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.server = load_definition("7_days_to_die", self.dir)
        self.config = self.server.configs[0]
        self.path = os.path.join(self.dir, "myserverconfig.xml")
        self.put(self.FILE)
        with open(os.path.join(self.dir, "serverconfig.xml"), "w") as f:
            f.write('<ServerSettings><property name="SandboxCode" value="AAAJ"/></ServerSettings>')

    def put(self, raw):
        with open(self.path, "wb") as f:
            f.write(raw)

    def get(self):
        with open(self.path, "rb") as f:
            return f.read()

    def save(self, **changes):
        self.config.save(self.path, [([k], v) for k, v in changes.items()])

    def test_reading(self):
        v, extra = self.config.load(self.path)
        self.assertEqual((v["ServerName"], v["ServerPort"], v["TelnetEnabled"], v["TelnetPassword"], v["SandboxCode"]),
                         ("A & B", 26900, True, "007", "AAAJ"))
        self.assertEqual([(e["label"], e["value"]) for e in extra], [("Extra", 5)])

    def test_only_named_values_change(self):
        self.save(ServerName='C < "D" & é', TelnetEnabled=False, SandboxCode="BBB")
        want = (self.FILE.replace(b"A &amp; B", "C &lt; &quot;D&quot; &amp; é".encode()).replace(b'"true"', b'"false"')
                .replace(b"</S", b'\t<property name="SandboxCode" value="BBB"/>\r\n</S'))
        self.assertEqual(self.get(), want)

    def test_bad_input_leaves_the_file_alone(self):
        with self.assertRaises(configs.ConfigError):
            self.save(ServerName="a\nb")
        self.assertEqual(self.get(), self.FILE)
        for broken in (self.FILE.replace(b"</ServerSettings>", b""), self.FILE.replace(b"TelnetPort", b"ServerPort")):
            self.put(broken)
            with self.assertRaises(configs.ConfigError):
                self.save(ServerPort=5)
            self.assertEqual(self.get(), broken)

    def test_notice_until_there_is_a_sandbox_code(self):
        self.assertEqual(len(self.config.notices(self.path)), 1)
        self.save(SandboxCode="BBB")
        self.assertEqual(self.config.notices(self.path), [])

    def test_newest_log_and_players(self):
        folder = os.path.join(self.dir, "7DaysToDieServer_Data")
        os.makedirs(folder)
        old = ["GMSG: Player 'Old' joined the game"]
        new = ["StartGame done", "GMSG: Player 'Al's' joined the game", "GMSG: Player 'Bo' joined the game",
               "GMSG: Player 'Al's' left the game", "GMSG: Player 'Al's' joined the game",
               "GMSG: Player 'Bo' left the game"]
        for when, name, lines in ((1000, "__a", old), (2000, "", new)):
            p = os.path.join(folder, f"output_log_dedi{name}.txt")
            with open(p, "w") as f:
                f.writelines(f"2026-01-17T10:50:58 42.4 INF {line}\n" for line in lines)
            os.utime(p, (when, when))
        log = self.server.log
        log.poll()
        self.assertEqual((log.players, log.ready, log.lines[0]), (["Al's"], True, "01-17 10:50:58  StartGame done"))
        self.assertEqual(log.key_total, 6)

    def test_telnet(self):
        telnet = self.server.telnet
        self.assertFalse(telnet.send("shutdown"))
        fake = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeTelnet)
        fake.daemon_threads, fake.password, fake.commands = True, "007", []
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        self.addCleanup(fake.server_close)
        self.addCleanup(fake.shutdown)
        self.save(TelnetPort=fake.server_address[1])
        self.assertTrue(telnet.send("shutdown"))
        self.save(TelnetPassword="wrong")
        self.assertFalse(telnet.send("saveworld"))
        fake.password = ""
        self.assertTrue(telnet.send("saveworld"))
        self.assertEqual(fake.commands, ["shutdown", "saveworld"])

    def test_stop_closes_the_game_before_the_service(self):
        steps = []
        game = mock.Mock(wait=lambda t: steps.append("closed"))
        for app, want in ((os.path.join(self.dir, "a.bat"), ["shutdown", "closed", "service"]),
                          (self.server.exe, ["saveworld", "service"])):
            steps.clear()
            service = {"name": "G", "status": "running", "application": app, "depends_on": []}
            with mock.patch.object(servers.services, "list_services", return_value=[service]), \
                    mock.patch.object(servers.services, "change", lambda ops: steps.append("service")), \
                    mock.patch.object(self.server.telnet, "send", lambda c: steps.append(c) or True), \
                    mock.patch.object(self.server, "process", side_effect=[game, None]):
                self.server.stop()
            self.assertEqual(steps, want)


class CoreKeeper(unittest.TestCase):
    LINE = ('$CoreKeeperArguments = @("-batchmode", "-logfile", "Log.txt", "-worldname \'My Core\'", "-port 21200") '
            "+ $args \r\n")
    FILE = "\r\n# note\r\n" + LINE + 'Write-Host "x"\r\n'

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.server = load_definition("core_keeper", self.dir)
        self.config = self.server.configs[0]
        self.path = os.path.join(self.dir, "LaunchActual.ps1")
        self.put(self.FILE)

    def put(self, text):
        with open(self.path, "wb") as f:
            f.write(text.encode())

    def get(self):
        with open(self.path, "rb") as f:
            return f.read().decode()

    def save(self, **changes):
        self.config.save(self.path, [([k], v) for k, v in changes.items()])
        return self.get()

    def test_reading_shows_what_the_server_gets(self):
        v, extra = self.config.load(self.path)
        self.assertEqual((v["worldname"], v["port"], v["maxplayers"], extra), ("'My", 21200, None, []))
        self.assertEqual(len(self.config.notices(self.path)), 1)

    def test_saving(self):
        got = self.save(worldname="Bob's Core", season="-1", port=0, ip="")
        self.assertEqual(got, self.FILE.replace("\"-worldname 'My Core'\", \"-port 21200\"",
                                                "'-worldname \"Bob''s Core\"', '-season -1'"))
        v, _ = self.config.load(self.path)
        self.assertEqual((v["worldname"], v["season"], v["port"]), ("Bob's Core", "-1", None))
        self.assertEqual(self.config.notices(self.path), [])
        self.assertIn("\"-batchmode\", '-logfile b.txt', '-world", self.save(logfile="b.txt"))

    def test_powershell_passes_the_saved_name_on_whole(self):
        self.save(worldname="Bob's $Core `1", maxplayers=8)
        with open(os.path.join(self.dir, "probe.py"), "w") as f:
            f.write("import json, sys\njson.dump(sys.argv[1:], open('out.json', 'w'))\n")
        with open(self.path, "a") as f:
            f.write("Start-Process -Wait -WindowStyle Hidden -FilePath $env:T_PY "
                    "-ArgumentList (@('probe.py') + $CoreKeeperArguments)\n")
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", self.path], cwd=self.dir,
                       env={**os.environ, "T_PY": sys.executable}, check=True, capture_output=True, timeout=60)
        with open(os.path.join(self.dir, "out.json")) as f:
            got = json.load(f)
        self.assertEqual(got[got.index("-worldname") + 1], "Bob's $Core `1")
        self.assertEqual(got[got.index("-maxplayers") + 1], "8")

    def test_refuses_what_it_cannot_change_safely(self):
        for bad in ('a"b', "caf\u00e9", "D:\\a b\\", "-x"):
            with self.assertRaises(configs.ConfigError, msg=bad):
                self.save(worldname=bad)
            self.assertEqual(self.get(), self.FILE)
        for text in (self.FILE.replace('"-port 21200"', "$port"), self.FILE.replace("21200", "1 -ip 1.1.1.1"),
                     self.FILE + self.LINE, "nothing"):
            self.put(text)
            with self.assertRaises(configs.ConfigError, msg=text):
                self.save(port=5)
            self.assertEqual(self.get(), text)

    def test_log_of_both_versions(self):
        for start, version, code in (("Version: 0.7.3.3-0f8a\nStarted session with Game ID AbC1\n", "0.7.3.3-0f8a", "AbC1"),
                                     ("Game version: 1.3.1.3-35bc\nStarted session with info: 3dRq\n", "1.3.1.3-35bc", "3dRq")):
            server = load_definition("core_keeper", self.dir)
            with open(os.path.join(self.dir, "CoreKeeperServerLog.txt"), "w") as f:
                f.write(start)
            server.log.poll()
            self.assertTrue(server.log.ready)
            self.assertEqual(server.log.facts, {"Version at last start": version, "Game ID": code})

    def test_log_with_a_port(self):
        with open(os.path.join(self.dir, "CoreKeeperServerLog.txt"), "w") as f:
            f.write("CommandLineArgs.args[10]: -password\nCommandLineArgs.args[11]: my; pass\n"
                    "203.0.113.7;21200;AbC1dEf;my; pass\n"
                    "Started session with info: 203.0.113.7;21200;AbC1dEf;my; pass\n")
        log = self.server.log
        log.poll()
        self.assertTrue(log.ready)
        self.assertEqual(log.facts, {"Game ID": "AbC1dEf", "Address to join": "203.0.113.7:21200"})
        self.assertNotIn("my; pass", "\n".join([*log.lines, *log.key_lines]))

    def test_new_options(self):
        self.put(self.FILE.replace("-port 21200", "-worldmode hard")
                 .replace(") + $args", ", '-season LunarNewYear', '-guestmode true', '-worldseed \"Nice World\"') + $args"))
        v, extra = self.config.load(self.path)
        self.assertEqual((v["worldmode"], v["season"], v["guestmode"], v["worldseed"], extra),
                         ("1", "7", True, "Nice World", []))
        got = self.save(guestmode=False, worldseed="", worldmode="4", activatecontent="GuaranteedOases,BiomeStatues")
        self.assertIn("'-worldmode 4'", got)
        self.assertIn("'-season LunarNewYear'", got)
        self.assertIn("-activatecontent GuaranteedOases,BiomeStatues", got)
        self.assertNotIn("worldseed", got)

    def test_missing_start_script(self):
        self.assertIn("LaunchActual.bat isn't in", self.server.missing_script())
        with mock.patch.object(self.server, "process", return_value=None), \
                mock.patch.object(servers.subprocess, "Popen") as started, self.assertRaises(servers.ServerError):
            self.server.start()
        started.assert_not_called()
        open(os.path.join(self.dir, "LaunchActual.bat"), "w").close()
        self.assertEqual(self.server.missing_script(), "")


class NeedsEnabling(unittest.TestCase):
    def test_disabled_dependency_is_enabled_too(self):
        game = {"name": "Game", "display": "Game", "start": "demand", "depends_on": ["up"]}
        found = [game, {"name": "Up", "start": "disabled", "depends_on": []},
                 {"name": "Other", "start": "disabled", "depends_on": []}]
        self.assertEqual(services.needs_enabling(game, found), ["Up"])
        self.assertIn("Up", services.enable_question(game, ["Up"]))


class Closing(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.server = load_definition("core_keeper", self.dir)

    def test_closing_the_window_lets_the_program_finish(self):
        flag = os.path.join(self.dir, "done")
        code = ("import sys, tkinter as t; r = t.Tk(); r.protocol('WM_DELETE_WINDOW', "
                "lambda: (open(sys.argv[1], 'w').close(), r.destroy())); r.update(); "
                "open(sys.argv[1] + '.up', 'w').close(); r.after(30000, r.destroy); r.mainloop()")
        p = subprocess.Popen([os.path.join(sys.base_prefix, "pythonw.exe"), "-c", code, flag])
        self.addCleanup(p.kill)
        end = time.time() + 20
        while not os.path.exists(flag + ".up") and time.time() < end:
            time.sleep(0.1)
        with mock.patch.object(servers.services, "list_services", return_value=[]), \
                mock.patch.object(self.server, "process", return_value=servers.psutil.Process(p.pid)):
            self.server.stop()
        self.assertTrue(os.path.exists(flag))

    def test_start_goes_through_the_script(self):
        open(os.path.join(self.dir, "LaunchActual.bat"), "w").close()
        started = mock.Mock()
        with mock.patch.object(servers.services, "list_services", return_value=[]), \
                mock.patch.object(servers.services, "is_admin", return_value=False), \
                mock.patch.object(servers.subprocess, "Popen", started), \
                mock.patch.object(self.server, "process", side_effect=[None, True]):
            self.server.start()
        self.assertEqual(started.call_args[0][0], ["cmd.exe", "/c", os.path.join(self.dir, "LaunchActual.bat")])


if __name__ == "__main__":
    unittest.main()
