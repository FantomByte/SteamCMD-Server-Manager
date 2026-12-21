"""The web portal: passwords, sessions, and the web server itself on 127.0.0.1. Nothing leaves this PC."""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from manager import backups, portal, servers, services, settings  # noqa: E402


class FakeServer:
    in_steam = False

    def __init__(self, server_id, commands=None):
        self.id, self.name, self.dir = server_id, server_id.capitalize(), tempfile.gettempdir()
        self.d = {"name": "Valheim", "steam_app_id": 1, "commands": commands} if commands else {"name": "Valheim", "steam_app_id": 1}
        self.player_api = self.telnet = self.log = None
        self.done = []

    def start(self):
        self.done.append("start")

    def stop(self):
        self.done.append("stop")

    def installed_build(self):
        return {"build": "5", "branch": "public"}

    def process(self):
        return None


def snap(running, service=None):
    return {"running": running, "state": "Running" if running else "Stopped", "service": service, "players": [],
            "joined": [], "installed": True, "build": {"build": "5"}, "started": time.time() - 90, "cpu": 3.0,
            "memory": 2 ** 30}


class Passwords(unittest.TestCase):
    def test_hash(self):
        stored = portal.hash_password("correct horse")
        self.assertTrue(portal.check_password(stored, "correct horse"))
        self.assertFalse(portal.check_password(stored, "correct horsE"))
        self.assertFalse(portal.check_password(None, "x"))
        self.assertFalse(portal.check_password(stored, None))
        self.assertNotIn("correct", json.dumps(stored))

    def test_sessions(self):
        now = [1000.0]
        s = portal.Sessions(lambda: now[0])
        token = s.begin("1.2.3.4")
        self.assertTrue(s.valid(token))
        self.assertFalse(s.valid("guess"))
        now[0] += portal.IDLE + 1
        self.assertFalse(s.valid(token))
        token = s.begin("1.2.3.4")
        s.end(token)
        self.assertFalse(s.valid(token))

    def test_wrong_passwords_wait(self):
        now = [1000.0]
        s = portal.Sessions(lambda: now[0])
        for _ in range(portal.TRIES):
            self.assertEqual(s.claim("a"), 0)
        self.assertGreater(s.claim("a"), 0)
        self.assertEqual(s.claim("b"), 0)
        now[0] += portal.TRIES_TIME + 1
        self.assertEqual(s.claim("a"), 0)
        s.begin("a")  # the right password takes its try back
        for i in range(portal.ALL_TRIES):
            self.assertEqual(s.claim(f"address {i}"), 0)
        self.assertGreater(s.claim("someone new"), 0)

    def test_guesses_at_the_same_moment(self):
        s, found = portal.Sessions(), []
        threads = [threading.Thread(target=lambda: found.append(s.claim("a"))) for _ in range(40)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(found.count(0), portal.TRIES)

    def test_shows_which_game_it_is(self):
        games = servers.load_games()[0]
        s = servers.make_server(games["valheim"], {"id": "v", "name": "Friday", "install_dir": tempfile.gettempdir()})
        shown = portal.State().describe(s, snap(False))
        self.assertEqual((shown["name"], shown["game"]), ("Friday", games["valheim"]["name"]))

    def test_origin(self):
        self.assertTrue(portal.same_origin({"Host": "pc:8770"}))
        self.assertTrue(portal.same_origin({"Host": "pc:8770", "Origin": "http://pc:8770"}))
        self.assertTrue(portal.same_origin({"Host": "127.0.0.1:8770", "X-Forwarded-Host": "games.example.com",
                                            "Origin": "https://games.example.com"}))
        self.assertFalse(portal.same_origin({"Host": "pc:8770", "Origin": "https://evil.example"}))
        self.assertFalse(portal.same_origin({"Host": "pc:8770", "Origin": "null"}))


class Web(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.state = portal.State()
        p = mock.patch("psutil.virtual_memory", lambda: mock.Mock(available=64 * 2 ** 30))  # not this PC's
        p.start()
        self.addCleanup(p.stop)
        self.valheim, self.pal = FakeServer("valheim"), FakeServer("pals", {"via": "rcon", "examples": ["Info"]})
        self.state.servers = [self.valheim, self.pal]
        self.state.snaps = {"valheim": snap(False, {"status": "stopped", "name": "valheim"}), "pals": snap(True)}
        self.state.at = time.time()
        self.state._reload = lambda: None
        p = {"on": True, "port": 0, "network": False, "from": "", "password": portal.hash_password("a long password")}
        self.web = portal.make_web_server(self.state, portal.Sessions(), p)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)
        self.port, self.cookie = self.web.server_address[1], None

    def ask(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"X-Portal": "1", "Content-Type": "application/json", **(headers or {})}
        if self.cookie:
            h["Cookie"] = self.cookie
        conn.request(method, path, json.dumps(body).encode() if body is not None else None, h)
        r = conn.getresponse()
        data, found = r.read(), dict(r.getheaders())
        conn.close()
        if "Set-Cookie" in found:
            self.cookie = found["Set-Cookie"].split(";")[0]
        try:
            return r.status, json.loads(data), found
        except ValueError:
            return r.status, data, found

    def sign_in(self):
        with mock.patch.object(portal.time, "sleep"):
            return self.ask("POST", "/api/login", {"password": "a long password"})

    def test_page_and_assets(self):
        status, data, headers = self.ask("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"portal.js", data)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(self.ask("GET", "/portal.js")[0], 200)
        self.assertEqual(self.ask("GET", "/../settings.json")[0], 404)

    def test_needs_signing_in(self):
        self.assertEqual(self.ask("GET", "/api/servers")[0], 401)
        self.assertEqual(self.ask("POST", "/api/servers/pals/command", {"text": "Info"})[0], 401)
        self.assertEqual(self.ask("GET", "/api/ping")[1], {"ok": True, "signed_in": False})
        with mock.patch.object(portal.time, "sleep"):
            status, data, _ = self.ask("POST", "/api/login", {"password": "wrong"})
        self.assertEqual((status, self.cookie), (401, None))

    def test_signed_in(self):
        status, _, headers = self.sign_in()
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        status, data, _ = self.ask("GET", "/api/servers")
        self.assertEqual(status, 200)
        found = {s["id"]: s for s in data["servers"]}
        self.assertTrue(found["valheim"]["can_control"])
        self.assertFalse(found["pals"]["can_control"])
        self.assertTrue(found["pals"]["can_command"])
        self.assertEqual(found["pals"]["memory"], 1.0)
        self.ask("POST", "/api/logout", {})
        self.assertEqual(self.ask("GET", "/api/servers")[0], 401)

    def test_other_sites_cant_act(self):
        self.sign_in()
        status, _, _ = self.ask("POST", "/api/servers/valheim/start", {}, {"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.ask("POST", "/api/servers/valheim/start", {}, {"X-Portal": "0"})
        self.assertEqual(status, 403)
        self.assertEqual(self.valheim.done, [])

    def test_actions(self):
        self.sign_in()
        status, data, _ = self.ask("POST", "/api/servers/valheim/start", {})
        self.assertEqual(status, 200, data)
        for _ in range(100):
            if not (self.state.jobs.show("valheim") or {}).get("running", True):
                break
            time.sleep(0.02)
        self.assertEqual(self.valheim.done, ["start"])
        status, data, _ = self.ask("GET", "/api/servers/valheim/job")
        self.assertEqual(data["job"]["lines"][-1], "Done.")
        status, data, _ = self.ask("POST", "/api/servers/pals/stop", {})
        self.assertEqual(status, 409)
        self.assertIn("service", data["error"])
        with mock.patch.object(portal.remote, "run", return_value="2 players") as ran:
            status, data, _ = self.ask("POST", "/api/servers/pals/command", {"text": "Info"})
        self.assertEqual(data["message"], "2 players")
        ran.assert_called_once_with(self.pal, "Info")
        self.assertEqual(self.ask("POST", "/api/servers/nobody/start", {})[0], 409)
        self.assertEqual(self.ask("POST", "/api/servers/pals/update", {})[1]["error"], "Check for updates first.")

    def test_backup_job(self):
        self.sign_in()
        with mock.patch.object(backups, "missing", return_value=""), \
                mock.patch.object(backups, "make", return_value=os.path.join("x", "2026 by hand.zip")):
            self.ask("POST", "/api/servers/pals/backup", {})
            for _ in range(100):
                if not self.state.jobs.show("pals")["running"]:
                    break
                time.sleep(0.02)
        job = self.state.jobs.show("pals", lines=True)
        self.assertIsNone(job["error"])
        self.assertEqual(job["lines"], ["Backed up to 2026 by hand.zip."])


class Saving(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        p = mock.patch.object(settings, "PATH", os.path.join(self.dir, "settings.json"))
        p.start()
        self.addCleanup(p.stop)

    def test_save(self):
        with mock.patch.object(services, "change") as changed, mock.patch.object(portal.auto_update, "_my_sid", return_value="S-1"):
            with self.assertRaisesRegex(portal.PortalError, "password"):
                portal.save({"on": True})
            with self.assertRaisesRegex(portal.PortalError, "at least"):
                portal.save({"on": True}, "short")
            with self.assertRaisesRegex(portal.PortalError, "addresses"):
                portal.save({"on": True, "from": "nonsense"}, "a long password")
            changed.assert_not_called()
            portal.save({"on": True, "from": "192.168.1.7/24, 10.8.0.1"}, "a long password")
            ops = changed.call_args[0][0]
        self.assertEqual([o["op"] for o in ops], ["firewall", "schedule"])
        self.assertEqual(ops[0]["from"], "192.168.1.0/24,10.8.0.1/32")
        self.assertIn("HighestAvailable", ops[1]["xml"])
        self.assertIn("--web-portal", ops[1]["xml"])
        saved = portal.plan()
        self.assertTrue(portal.check_password(saved["password"], "a long password"))
        with mock.patch.object(services, "change", side_effect=services.ServiceError("No")):
            with self.assertRaises(services.ServiceError):
                portal.save({"on": False})
        self.assertTrue(portal.plan()["on"])  # put back


if __name__ == "__main__":
    unittest.main()
