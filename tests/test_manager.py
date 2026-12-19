"""Run with:  py -3.12 -m unittest discover tests
Everything happens in temporary folders; no real server or service is touched."""
import copy
import glob
import http.server
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from manager import configs, satisfactory_api, servers, services  # noqa: E402

with open(os.path.join(BASE, "definitions", "windrose.json"), encoding="utf-8") as f:
    WINDROSE = json.load(f)

SERVER = {"Version": 1, "DeploymentId": "x", "ServerDescription_Persistent": {
    "ServerName": "Tëst", "InviteCode": "abc123", "IsPasswordProtected": False, "Password": "",
    "MaxPlayerCount": 4, "WorldIslandId": "AAAA", "P2pProxyAddress": "127.0.0.1", "NewThing": 5}}
WORLD = {"Version": 1, "WorldDescription": {"islandId": "AAAA", "WorldName": "", "CreationTime": 6.3933248234313997e+17,
         "WorldPresetType": "Medium", "WorldSettings": {"FloatParameters": {
             '{"TagName": "WDS.Parameter.MobHealthMultiplier"}': 1}}}}

# Behaves like an Unreal server: no console of its own until it opens one, saves on Ctrl+C.
FAKE_SERVER = """
import ctypes, sys, time
k = ctypes.windll.kernel32
k.AllocConsole()
done = []
H = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)
h = H(lambda code: done.append(code) or 1)
k.SetConsoleCtrlHandler(h, 1)
open(sys.argv[1] + ".up", "w").close()
end = time.time() + 60
while not done and time.time() < end:
    time.sleep(0.05)
time.sleep(0.5)
open(sys.argv[1], "w").write("saved" if done == [0] else "other %s" % done)
"""


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(json.dumps(data, indent="\t", ensure_ascii=False).replace("\n", "\r\n").encode())


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        d = copy.deepcopy(WINDROSE)
        d["install_dir"] = self.dir
        self.server = servers.Server(d)
        self.server.backups = os.path.join(self.dir, "backups")
        for c in self.server.configs:
            c.backup_root = self.server.backups
        self.server_file = os.path.join(self.dir, "R5", "ServerDescription.json")
        write(self.server_file, SERVER)

    def world(self, version, folder="AAAA"):
        p = os.path.join(self.dir, "R5", "Saved", "SaveProfiles", "Default", "RocksDB_v2", version,
                         "Worlds", folder, "WorldDescription.json")
        write(p, WORLD)
        return p


class Configs(Case):
    def test_save_changes_only_what_was_asked(self):
        c = self.server.config("server")
        c.save(self.server_file, [(["ServerDescription_Persistent", "MaxPlayerCount"], 8)])
        data, raw = configs.read_json(self.server_file)
        want = copy.deepcopy(SERVER)
        want["ServerDescription_Persistent"]["MaxPlayerCount"] = 8
        self.assertEqual(data, want)
        self.assertIn(b"\r\n\t", raw)
        backups = glob.glob(os.path.join(self.server.backups, "*", "ServerDescription.json"))
        self.assertEqual(configs.read_json(backups[0])[0], SERVER)

    def test_unknown_settings_are_offered(self):
        _, extra = self.server.config("server").load(self.server_file)
        self.assertEqual([(e["label"], e["type"], e["value"]) for e in extra], [("NewThing", "int", 5)])

    def test_problems(self):
        check = self.server.config("server").problems
        good = {"InviteCode": "abc123", "Password": "x", "IsPasswordProtected": True, "P2pProxyAddress": "1.2.3.4"}
        self.assertEqual(check(good), [])
        for bad in ({"Password": ""}, {"IsPasswordProtected": False}, {"InviteCode": "ab 12"},
                    {"P2pProxyAddress": "999.1.1.1"}):
            self.assertEqual(len(check({**good, **bad})), 1, bad)

    def test_newest_game_version_wins_and_key_case_is_ignored(self):
        self.world("0.9.0")
        newest = self.world("0.10.0")
        c = self.server.config("world")
        self.assertEqual(c.files(), [newest])
        self.assertEqual(c.choices()[0][0], "AAAA")

    def test_failed_updater_rolls_back(self):
        p = self.world("0.10.0")
        with open(p, "rb") as f:
            before = f.read()
        failed = subprocess.CompletedProcess([], 1, "nope", "")
        with mock.patch.object(configs.subprocess, "run", return_value=failed):
            with self.assertRaises(configs.ConfigError):
                self.server.config("world").save(p, [(["WorldDescription", "WorldName"], "New")])
        with open(p, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_script_round_trip(self):
        p = os.path.join(self.dir, "a.bat")
        raw = "@echo off\r\necho caf\u00e9\r\n".encode("mbcs")
        with open(p, "wb") as f:
            f.write(raw)
        configs.write_script(p, *configs.read_script(p), os.path.join(self.dir, "backups"))
        with open(p, "rb") as f:
            self.assertEqual(f.read(), raw)


class Log(Case):
    def test_players_and_new_file(self):
        log = self.server.log
        os.makedirs(os.path.dirname(log.path))
        entry = "     1. Name '{}'. AccountId 'X'. State 'ReadyToPlay'\n"
        with open(log.path, "w") as f:
            f.write("LogInit: Engine is initialized.\nConnected Accounts\n" + entry.format("Ann"))
        log.poll()
        with open(log.path, "a") as f:
            f.write(entry.format("O'Bo") + "Disconnected Accounts\n" + entry.format("Gone"))
        log.poll()
        self.assertEqual((log.players, log.ready), (["Ann", "O'Bo"], True))
        os.rename(log.path, log.path + ".old")
        with open(log.path, "w") as f:
            f.write("starting\n")
        log.poll()
        self.assertEqual((log.players, log.ready, list(log.lines)), ([], False, ["starting"]))


class Control(Case):
    def test_start_then_clean_stop(self):
        home = sys.base_prefix
        for name in ["pythonw.exe"] + [os.path.basename(p) for p in glob.glob(os.path.join(home, "*.dll"))]:
            shutil.copy(os.path.join(home, name), self.dir)
        script, flag = os.path.join(self.dir, "fake.py"), os.path.join(self.dir, "result.txt")
        with open(script, "w") as f:
            f.write(FAKE_SERVER)
        s = self.server
        s.exe, s.log = os.path.join(self.dir, "pythonw.exe"), None
        s.d["arguments"] = [script, flag]
        with mock.patch.dict(os.environ, PYTHONHOME=home), \
                mock.patch.object(servers.services, "is_admin", return_value=False):
            s.start()
        self.addCleanup(lambda: s.process() and s.process().kill())
        end = time.time() + 15
        while not os.path.exists(flag + ".up") and time.time() < end:
            time.sleep(0.1)
        with self.assertRaises(servers.ServerError):
            s.save_config(s.config("server"), self.server_file, [])
        s.stop()
        self.assertIsNone(s.process())
        with open(flag) as f:
            self.assertEqual(f.read(), "saved")


class Ini(unittest.TestCase):
    RAW = (b"; note\r\n[A/B.C]\r\nPaths=x\r\nPaths=y\r\nRate=120000\r\nTimeout=99.0\r\nOn=False\r\n"
           b"\r\n[Other]\r\nRate=5\r\n\r\n")

    def test_only_the_named_lines_change(self):
        got = configs.edit_ini(self.RAW, [(("a/b.c", "Rate"), 7), (("A/B.C", "On"), True)])
        self.assertEqual(got, self.RAW.replace(b"Rate=120000", b"Rate=7").replace(b"On=False", b"On=True")[:-2]
                         + b"\r\n")

    def test_missing_key_and_section_are_added(self):
        got = configs.edit_ini(self.RAW, [(("Other", "New"), 1), (("Fresh", "MaxPlayers"), 8)])
        self.assertIn(b"[Other]\r\nNew=1\r\nRate=5\r\n", got)
        self.assertTrue(got.endswith(b"\r\n\r\n[Fresh]\r\nMaxPlayers=8\r\n"))

    def test_lists_are_read_as_lists_and_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.ini")
            with open(p, "wb") as f:
                f.write(b"\xff\xfe" + self.RAW.decode().encode("utf-16-le"))
            data, raw = configs.read_ini(p)
        self.assertEqual(data["A/B.C"], {"Paths": ["x", "y"], "Rate": 120000, "Timeout": 99.0, "On": False})
        self.assertTrue(configs.edit_ini(raw, [(("Other", "Rate"), 6)]).startswith(b"\xff\xfe"))
        with self.assertRaises(configs.ConfigError):
            configs.edit_ini(self.RAW, [(("A/B.C", "Paths"), "z")])


class Dependents(Case):
    def test_restart_brings_dependents_back(self):
        def service(name, status, app, depends=()):
            return {"name": name, "status": status, "start": "auto", "application": app, "depends_on": list(depends)}
        found = [service("Game", "running", os.path.join(self.dir, "a.bat")),
                 service("Uptime", "running", "x.bat", ["game"]), service("Idle", "stopped", "y.bat", ["Game"])]
        ops = []
        s = self.server
        with mock.patch.object(servers.services, "list_services", return_value=found), \
                mock.patch.object(servers.services, "change", ops.extend), \
                mock.patch.object(s, "process", side_effect=[None, None, True]):
            s.stop()
            s.start()
        self.assertEqual([(o["op"], o["name"]) for o in ops],
                         [("stop", "Game"), ("start", "Game"), ("start", "Uptime")])


class FakeApi(http.server.BaseHTTPRequestHandler):
    """Answers like a Satisfactory server, following the API documentation."""
    TOKEN = "eyJwbCI6IkFQSVRva2VuIn0=." + "AB" * 32

    def do_POST(self):
        s = self.server
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        name, data = request["function"], request["data"]
        s.calls.append((name, data))
        if self.headers["Authorization"] != "Bearer " + self.TOKEN:
            return self.reply(401, {"errorCode": "invalid_token"})
        if name == "QueryServerState":
            return self.reply(200, {"data": {"serverGameState": {
                "activeSessionName": "Factory", "numConnectedPlayers": 2, "playerLimit": 4, "techTier": 6,
                "isGameRunning": True, "totalGameDuration": 36000, "isGamePaused": False, "averageTickRate": 29.9}}})
        if name == "GetServerOptions":
            return self.reply(200, {"data": {"serverOptions": s.options, "pendingServerOptions": s.pending}})
        if name == "ApplyServerOptions":
            if not s.ignore:
                s.pending.update(data["UpdatedServerOptions"])
            return self.reply(204)
        if name == "RenameServer" and data["ServerName"] == "bad":
            return self.reply(200, {"errorCode": "server_not_claimed", "errorMessage": "Not claimed"})
        self.reply(204)

    def reply(self, status, body=None):
        raw = json.dumps(body).encode() if body else b""
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


def fake_api():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(os.path.join(BASE, "tests", "fake_api.pem"))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.calls, server.pending, server.ignore = [], {}, False
    server.options = {"FG.DSAutoPause": "True", "FG.AutosaveInterval": "300.0", "FG.NetworkQuality": "3",
                      "FG.SomethingNew": "abc"}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Api(unittest.TestCase):
    def setUp(self):
        self.fake = fake_api()
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(self.fake.server_close)
        self.addCleanup(self.fake.shutdown)
        self.api = satisfactory_api.SatisfactoryApi(os.path.join(self.dir, "secrets", "t.token"))
        self.api.port = self.fake.server_port

    def poll(self):
        self.api.next_poll = 0
        return self.api.poll(True, self.fake.server_port)

    def test_token_is_checked_then_stored_encrypted(self):
        self.assertEqual(self.poll(), {"status": "no_token"})
        for wrong in ("hello", "eyJwbCI6IkFQSVRva2VuIn0=." + "CD" * 32):
            with self.assertRaises(satisfactory_api.ApiError):
                self.api.connect(wrong)
        self.assertIsNone(self.api.token())
        self.api.connect("New Server API Application Token: " + FakeApi.TOKEN + "\n")
        self.assertEqual(self.api.token(), FakeApi.TOKEN)
        with open(self.api.token_file, "rb") as f:
            self.assertNotIn(FakeApi.TOKEN.encode(), f.read())
        state = self.poll()
        self.assertEqual((state["status"], state["game"]["numConnectedPlayers"]), ("ok", 2))
        with mock.patch.object(FakeApi, "TOKEN", "revoked"):
            self.assertEqual(self.poll()["status"], "bad_token")
        self.api.forget()
        self.assertEqual(self.poll(), {"status": "no_token"})

    def test_apply(self):
        self.api.connect(FakeApi.TOKEN)
        self.fake.calls.clear()
        self.api.apply({"FG.AutosaveInterval": "600.0"}, "New name", "")
        self.assertEqual([c for c in self.fake.calls if c[0] != "GetServerOptions"], [
            ("ApplyServerOptions", {"UpdatedServerOptions": {"FG.AutosaveInterval": "600.0"}}),
            ("RenameServer", {"ServerName": "New name"}), ("SetClientPassword", {"Password": ""})])
        with self.assertRaisesRegex(satisfactory_api.ApiError, "Not claimed"):
            self.api.apply({}, "bad")
        self.fake.ignore = True
        with self.assertRaisesRegex(satisfactory_api.ApiError, "Pause when nobody is online"):
            self.api.apply({"FG.DSAutoPause": "False"})

    def test_nothing_listening(self):
        self.api.connect(FakeApi.TOKEN)
        self.fake.shutdown()
        self.fake.server_close()
        self.assertEqual(self.poll()["status"], "error")
        self.assertEqual(self.api.poll(False, None), {"status": "offline"})

    def test_values_keep_the_servers_style(self):
        like = satisfactory_api.like
        self.assertEqual([like("True", False), like("true", False), like("1", False), like("300.0", 600.0),
                          like("300", 600.0), like("3", 2.0)], ["False", "false", "0", "600.0", "600", "2"])


class Definitions(unittest.TestCase):
    def test_all_load(self):
        loaded, errors = servers.load_servers()
        self.assertEqual(errors, [])
        self.assertTrue({"windrose", "satisfactory"} <= {s.id for s in loaded})


class Services(unittest.TestCase):
    def run_ops(self, ops, statuses, fail_on=None):
        calls = []

        def fake(args):
            calls.append(args)
            if fail_on and fail_on in args:
                raise services.ServiceError("boom")
        with mock.patch.object(services, "_run", fake), \
                mock.patch.object(services, "status_of", side_effect=statuses):
            try:
                services.perform(ops)
            except services.ServiceError as e:
                calls.append(str(e))
        return calls

    OP = {"op": "install", "nssm": "nssm", "name": "T", "application": "a.exe", "directory": "d",
          "arguments": "-log", "start": "auto", "stop_timeout": 60}

    def test_install(self):
        calls = self.run_ops([self.OP], ["missing"])
        self.assertEqual(calls[0], ["nssm", "install", "T", "a.exe"])
        self.assertIn(["nssm", "set", "T", "AppStopMethodConsole", "60000"], calls)
        self.assertEqual(calls[-1], ["sc", "config", "T", "start=", "auto"])

    def test_install_leaves_existing_service_alone(self):
        self.assertEqual(self.run_ops([self.OP], ["stopped"]), ["A service called T already exists."])

    def test_failed_install_is_removed(self):
        calls = self.run_ops([self.OP], ["missing"], fail_on="AppDirectory")
        self.assertEqual(calls[-2:], [["nssm", "remove", "T", "confirm"], "boom"])

    def test_remove_needs_stopped(self):
        calls = self.run_ops([{"op": "remove", "name": "T", "nssm": "nssm"}], ["running"])
        self.assertEqual(calls, ["Stop the service before removing it."])


if __name__ == "__main__":
    unittest.main()
