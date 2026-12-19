"""The status page for Uptime Kuma, and servers of games the app has no definition for."""
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from manager import deploy, other, paths, servers, services, settings, status, steamcmd  # noqa: E402

TREE = {"common": {"name": "Rusty Dedicated Server", "type": "Tool", "parent": "7", "icon": "ab"},
        "config": {"launch": {"0": {"executable": "run.sh", "config": {"oslist": "linux"}},
                              "1": {"executable": "bin/Srv.exe", "arguments": '-name "A B"', "config": {"oslist": "windows"}}}},
        "depots": {"branches": {"beta": {"buildid": "2"}, "public": {"buildid": "1"}, "dev": {"buildid": "3", "pwdrequired": "1"}},
                   "11": {"config": {"oslist": "windows"}, "manifests": {"public": {"size": str(3 * 2 ** 30)}}},
                   "12": {"config": {"oslist": "linux"}, "manifests": {"public": {"size": str(9 * 2 ** 30)}}}}}


def exe(subsystem):
    data = bytearray(4096)
    data[60:64] = (128).to_bytes(4, "little")
    data[128:132] = b"PE\0\0"
    data[128 + 92:128 + 94] = subsystem.to_bytes(2, "little")
    return bytes(data)


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for target, name, value in ((settings, "PATH", os.path.join(self.dir, "settings.json")), (servers, "BASE", self.dir),
                                    (services, "list_services", lambda: [])):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def put(self, path, data=b""):
        path = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def look_up(self, tree=TREE):
        with mock.patch.object(steamcmd, "app_info", return_value={5: tree} if tree else {}):
            return other.lookup("steamcmd.exe", 5)


class Other(Case):
    def test_what_steam_says(self):
        info = self.look_up()
        self.assertEqual((info["name"], info["size_gb"], info["program"], info["arguments"], info["art"]),
                         ("Rusty Dedicated Server", 3, "bin\\Srv.exe", '-name "A B"', 7))
        self.assertEqual(info["branches"], [["public", "Stable"], ["beta", "beta"]])
        for tree in (None, {**TREE, "depots": {"12": TREE["depots"]["12"]}}):
            self.assertRaises(other.OtherError, self.look_up, tree)

    def test_finds_the_real_program(self):
        for name in ("Pal.exe", "UnityCrashHandler64.exe", "steamapps/x/Server.exe", "Pal/Binaries/Win64/PalServer-Win64-Shipping.exe",
                     "Pal/Binaries/Win64/PalServer-Win64-Shipping-Cmd.exe", "Engine/Extras/Redist/UEPrereqSetup_x64.exe"):
            self.put("s/" + name, exe(3))
        found = other.programs(os.path.join(self.dir, "s"), "Pal.exe")
        self.assertEqual([os.path.basename(p) for p in found],
                         ["PalServer-Win64-Shipping-Cmd.exe", "PalServer-Win64-Shipping.exe", "Pal.exe"])
        self.put("t/tool.exe"), self.put("t/a/Srv.exe"), self.put("t/MyServer.exe")
        self.assertEqual(other.programs(os.path.join(self.dir, "t"), "a\\Srv.exe")[0], "a\\Srv.exe")
        self.assertEqual(other.programs(os.path.join(self.dir, "t"))[0], "MyServer.exe")

    def test_install_start_and_load(self):
        info, folder = self.look_up(), os.path.join(self.dir, "srv")
        game = other.definition(info)
        entry = {"id": "steam_5", "game": "steam_5", "name": "Rusty", "install_dir": folder}
        self.put("other.txt")
        self.assertEqual(deploy.target_folder(self.dir, game, "Rusty"), os.path.join(self.dir, "Rusty"))

        def fake(run, args, report, progress=None):
            self.assertIn("5", args)
            self.put("srv/bin/Srv.exe", exe(2))
            report("Success! App '5' fully installed.")
        with mock.patch.object(steamcmd, "run", fake), mock.patch.object(steamcmd, "find", return_value="x"):
            entry = deploy.install(game, entry, None, lambda _: None)
        self.assertEqual((entry["custom"]["program"], entry["custom"]["stop_method"]), ("bin\\Srv.exe", "window"))
        settings.put_server(entry)
        (server,), errors = servers.load_servers({})
        self.assertEqual((errors, server.name, server.stop_method, server.d["steam_app_id"]), ([], "Rusty", "window", 5))
        calls = []
        with mock.patch.object(servers.subprocess, "Popen", lambda *a, **k: calls.append(a[0])), \
                mock.patch.object(services, "is_admin", return_value=False), \
                mock.patch.object(server, "process", side_effect=[None, True]):
            server.start()
        self.assertEqual(calls, [f'"{folder}\\bin\\Srv.exe" -name "A B"'])  # quotes exactly as typed
        snap = server.snapshot([])
        self.assertTrue(snap["installed"] and snap["players_unknown"])

    def test_paid_games_are_explained(self):
        server = servers.make_server(other.definition({**self.look_up(), "program": "a.exe"}),
                                     {"id": "x", "name": "x", "install_dir": self.dir})
        with mock.patch.object(steamcmd, "run", lambda e, a, r, p=None: r("ERROR! Failed to install app '5' (No subscription)")):
            with self.assertRaisesRegex(servers.ServerError, "own the game"):
                server.update("x", False, lambda _: None)

    def test_apps_in_a_folder(self):
        self.put("s/steamapps/appmanifest_5.acf"), self.put("s/steamapps/appmanifest_228980.acf")
        self.assertEqual(other.apps_in(os.path.join(self.dir, "s")), [5])
        self.put("lib/steamapps/common/Rusty/a.exe"), self.put("lib/steamapps/appmanifest_6.acf", b'"installdir" "rusty"')
        self.put("lib/steamapps/appmanifest_7.acf", b'"installdir" "else"')
        self.assertEqual(other.apps_in(os.path.join(self.dir, "lib", "steamapps", "common", "Rusty")), [6])

    def test_console_programs(self):
        self.assertTrue(other.is_console(self.put("c.exe", exe(3))))
        self.assertFalse(other.is_console(self.put("w.exe", exe(2))) or other.is_console(self.put("x.exe", b"MZ")))


class Status(Case):
    def serve(self):
        self.put("srv/a.exe")
        settings.put_server({"id": "steam_5", "game": "steam_5", "name": "Our <Server>", "install_dir": os.path.join(self.dir, "srv"),
                             "custom": {"app_id": 5, "name": "Rusty", "program": "a.exe"}})
        self.watcher = status.Watcher()
        self.web = status.make_web_server(self.watcher, 0, False)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.web.shutdown(), self.web.server_close()))
        self.assertEqual(self.web.server_address[0], "127.0.0.1")

    def get(self, path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.web.server_address[1]}{path}", timeout=5) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def test_up_down_and_stale(self):
        self.serve()
        self.assertEqual(self.get("/status/steam_5")[0], 503)  # not looked yet
        self.watcher.look()
        code, body = self.get("/status/steam_5")
        self.assertEqual((code, json.loads(body)["state"]), (503, "stopped"))
        up = {"running": True, "state": "Running", "started": 0, "players": ["Ann"], "build": None, "online": 3}
        with mock.patch.object(servers.Server, "snapshot", return_value=up):
            self.watcher.look()
        code, body = self.get("/status/steam_5/")
        self.assertEqual((code, json.loads(body)["players"]), (200, 3))
        self.assertNotIn("Ann", body)
        self.assertEqual(self.get("/status/nope")[0], 404)
        self.assertEqual(self.get("/settings.json")[0], 404)
        self.assertIn("Our &lt;Server&gt;", self.get("/")[1])
        self.assertEqual(json.loads(self.get("/status")[1])["up"], 1)
        self.watcher.at -= status.STALE + 1
        self.assertEqual(self.get("/status/steam_5")[0], 503)

    def test_notices_new_servers_and_survives_a_broken_one(self):
        self.serve()
        self.watcher.look()
        settings.put_server({"id": "b", "game": "b", "name": "B", "install_dir": self.dir,
                             "custom": {"app_id": 6, "name": "B", "program": "b.exe"}})
        with mock.patch.object(servers.Server, "snapshot", side_effect=RuntimeError):
            self.watcher.look()
        self.assertEqual(sorted(self.watcher.found), ["b", "steam_5"])

    def test_works_when_windows_hides_the_services(self):
        self.serve()
        with mock.patch.object(services, "list_services", side_effect=PermissionError):
            self.watcher.look()
        self.assertEqual(self.watcher.found["steam_5"]["state"], "stopped")

    def test_saving(self):
        done = []
        with mock.patch.object(services, "change", done.extend), mock.patch.object(status.auto_update, "_my_sid", lambda: "S-1"):
            status.save({"on": True, "port": 9000, "network": False, "from": ""})
            self.assertEqual([o["op"] for o in done], ["schedule"])
            done.clear()
            status.save({"on": True, "port": 9001, "network": True, "from": "10.0.0.5"})
            self.assertEqual([(o["op"], o["port"], o["from"]) for o in done], [("firewall", 9001, "10.0.0.5/32")])
            done.clear()
            with self.assertRaises(services.ServiceError):
                status.save({"on": True, "port": 9001, "network": True, "from": "any"})
            status.save({"on": False, "port": 9001, "network": True, "from": "10.0.0.5"})
            self.assertEqual([(o["op"], o.get("port")) for o in done], [("firewall", None), ("unschedule", None)])
        with mock.patch.object(services, "change", side_effect=services.Cancelled("no")), \
                mock.patch.object(status.auto_update, "_my_sid", lambda: "S-1"), self.assertRaises(services.Cancelled):
            status.save({"on": True, "port": 9001, "network": False, "from": ""})
        self.assertFalse(status.plan()["on"])

    def test_replacing_a_running_copy(self):
        app, copy = self.put("app.exe", b"new"), self.put("copy.exe", b"older")
        with mock.patch.object(paths, "FROZEN", True), mock.patch.object(status, "COPY", copy), \
                mock.patch.object(sys, "executable", app):
            status.refresh_copy(force=True)
            with open(copy, "rb") as f:
                self.assertEqual(f.read(), b"new")
            self.assertEqual(status._identity(copy), status._identity(app))


if __name__ == "__main__":
    unittest.main()
