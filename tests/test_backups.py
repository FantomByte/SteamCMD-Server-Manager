"""World backups, restarts on a schedule, and alerts. Temporary folders only; nothing is sent anywhere."""
import datetime
import json
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from manager import alerts, auto_update, backups, rcon, restarts, settings, status  # noqa: E402


class FakeServer:
    def __init__(self, folder, saves=None, values=None, running=False):
        self.id, self.name, self.dir = "valheim", "My Valheim", folder
        self.d = {"saves": saves or [], "steam_app_id": 1}
        self.values, self.running = values or {}, running
        self.player_api = self.telnet = self.console = None
        self.stops = 0

    def _setting(self, spec):
        return self.values.get(spec["field"])

    def process(self):
        return self.running

    def installed_build(self):
        return {"build": "42", "branch": "public", "updated": 0}

    def while_stopped(self, work, report):
        was = self.running
        self.running = False
        try:
            work()
        finally:
            self.running = was
            self.stops += was


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for target, name, value in ((settings, "PATH", os.path.join(self.dir, "settings.json")),
                                    (backups, "ROOT", os.path.join(self.dir, "world-backups")),
                                    (alerts, "STOPPING", os.path.join(self.dir, "stopping")),
                                    (auto_update, "HISTORY", os.path.join(self.dir, "history.txt"))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def put(self, path, text="x"):
        path = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path


class Backups(Case):
    def server(self, **more):
        self.put(os.path.join("saves", "worlds_local", "world.db"), "one")
        return FakeServer(os.path.join(self.dir, "server"), [{"path": os.path.join(self.dir, "saves")}], **more)

    def test_which_folders(self):
        s = FakeServer(os.path.join(self.dir, "server"), [{"setting": {"field": "savedir"}, "path": "usual"},
                                                          {"setting": {"field": "world"}, "parent": True, "path": "w"}],
                       {"world": os.path.join(self.dir, "Worlds", "a.wld")})
        self.assertEqual(backups.folders(s), [os.path.join(self.dir, "server", "usual"), os.path.join(self.dir, "Worlds")])
        s.values["savedir"] = "mine"
        self.assertEqual(backups.folders(s)[0], os.path.join(self.dir, "server", "mine"))
        s.d["backup_folders"] = [os.path.join(self.dir, "chosen")]
        self.assertEqual(backups.folders(s), [os.path.join(self.dir, "chosen")])
        self.assertIn("isn't there", backups.missing(s))
        self.assertIn("doesn't know", backups.missing(FakeServer(self.dir)))

    def test_make_keep_and_list(self):
        s = self.server()
        settings.put("world_backups", {"keep": 2})
        with mock.patch.object(backups, "datetime") as dt:
            dt.datetime.now.side_effect = [datetime.datetime(2026, 1, 1, 10, m) for m in range(3)]
            dt.datetime.strptime = datetime.datetime.strptime
            paths = [backups.make(s, "by hand") for _ in range(3)]
        found = backups.backups(s)
        self.assertEqual([b["path"] for b in found], paths[:0:-1])
        about = backups.contents(paths[-1])
        self.assertEqual((about["server"], about["build"], about["files"]), ("valheim", "42", 1))

    def test_second_copy(self):
        s = self.server()
        other = os.path.join(self.dir, "nas")
        os.makedirs(other)
        backups.save_plan({**backups.plan(), "copy_to": other})
        path = backups.make(s, "by hand")
        self.assertTrue(os.path.isfile(os.path.join(other, "valheim", os.path.basename(path))))
        with self.assertRaises(backups.BackupError):
            backups.save_plan({**backups.plan(), "copy_to": os.path.join(self.dir, "gone")})

    def test_restore_can_be_undone(self):
        s = self.server()
        path = backups.make(s, "by hand")
        world = os.path.join(self.dir, "saves", "worlds_local", "world.db")
        self.put(world, "two")
        self.put(os.path.join("saves", "new.txt"))
        backups.restore(s, path)
        with open(world) as f:
            self.assertEqual(f.read(), "one")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "saves", "new.txt")))
        before = [b for b in backups.backups(s) if b["reason"] == "before restore"]
        self.assertEqual(len(before), 1)
        self.assertEqual(sorted(os.listdir(self.dir)), ["saves", "world-backups"])

    def test_restore_keeps_the_backup_it_restores(self):
        s = self.server()
        settings.put("world_backups", {"keep": 1})
        path = backups.make(s, "by hand")
        backups.restore(s, path)
        self.assertTrue(os.path.isfile(path))

    def test_restore_refuses(self):
        s = self.server()
        path = backups.make(s, "by hand")
        s.running = True
        with self.assertRaises(backups.BackupError):
            backups.restore(s, path)
        s.running, s.id = False, "other"
        with self.assertRaisesRegex(backups.BackupError, "My Valheim"):
            backups.restore(s, path)
        s.id = "valheim"
        bad = os.path.join(self.dir, "bad.zip")
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr(backups.MANIFEST, json.dumps({"server": "valheim", "folders": [os.path.join(self.dir, "saves")]}))
            z.writestr("0/../../escaped.txt", "x")
        with self.assertRaisesRegex(backups.BackupError, "outside"):
            backups.restore(s, bad)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "escaped.txt")))

    def test_no_second_copy_of_an_unchanged_world(self):
        s = self.server()
        self.assertFalse(backups.unchanged(s, "before update"))
        backups.make(s, "before update")
        world = os.path.join(self.dir, "saves", "worlds_local", "world.db")
        os.utime(world, (0, 0))
        self.assertTrue(backups.unchanged(s, "before update"))
        os.utime(world)
        self.assertFalse(backups.unchanged(s, "before update"))

    def test_due(self):
        s = self.server()
        self.assertFalse(backups.due(s))
        settings.put("world_backups", {"every_hours": 6})
        self.assertTrue(backups.due(s))
        backups.make(s, "every few hours")
        self.assertFalse(backups.due(s))
        self.assertTrue(backups.due(s, datetime.datetime.now() + datetime.timedelta(hours=7)))


class Alerts(Case):
    def test_formats(self):
        r = alerts.request("discord", "https://discord.test/api/webhooks/1/x", "T", "M", True)
        self.assertEqual(json.loads(r.data)["content"], "**T**\nM")
        r = alerts.request("gotify", "https://g.test/?token=abc", "T", "M", True)
        self.assertEqual((r.full_url, json.loads(r.data)["priority"]), ("https://g.test/message?token=abc", 8))
        r = alerts.request("gotify", "https://g.test/message?token=abc", "T", "M", False)
        self.assertEqual(r.full_url, "https://g.test/message?token=abc")
        r = alerts.request("ntfy", "https://ntfy.test/topic", "T", "M", False)
        self.assertEqual((r.data, r.get_header("Title")), (b"M", "T"))
        self.assertTrue(json.loads(alerts.request("json", "https://x.test", "T", "M", True).data)["urgent"])

    def test_only_wanted_ones_go_out(self):
        sent = []
        with mock.patch.object(alerts, "post", side_effect=lambda *a: sent.append(a)):
            self.assertFalse(alerts.send("crash", "T", "M"))
            alerts.save({**alerts.DEFAULT, "on": True, "url": "https://x.test", "events": ["crash"]})
            self.assertTrue(alerts.send("crash", "T", "M"))
            self.assertFalse(alerts.send("update", "T", "M"))
        self.assertEqual(len(sent), 1)
        with self.assertRaises(alerts.AlertError):
            alerts.save({**alerts.DEFAULT, "on": True, "url": "discord"})

    def test_crash_soon_after_a_restart(self):
        sent, now = [], [1000.0]
        watch = alerts.CrashWatch(lambda *a: sent.append(a[0]), lambda: now[0])
        s, down = FakeServer(self.dir), {"running": False, "service": None}
        watch.see(s, {"running": True, "started": 500.0})
        with mock.patch("time.time", return_value=now[0]):
            alerts.stopping(s.id)
        now[0] += 5
        watch.see(s, down)  # stopped from the app
        watch.see(s, {"running": True, "started": 1003.0})
        self.assertEqual(sent, [])
        now[0] += 60
        watch.see(s, down)
        self.assertEqual(sent, ["crash"])

    def test_crashes(self):
        sent, now = [], [1000.0]
        watch = alerts.CrashWatch(lambda *a: sent.append(a[0]), lambda: now[0])
        s = FakeServer(self.dir)
        up, down = {"running": True}, {"running": False, "service": None}
        watch.see(s, down)  # what it was like when the task started isn't news
        watch.see(s, up)
        self.assertEqual(sent, [])
        with mock.patch("time.time", return_value=now[0]):
            alerts.stopping(s.id)
        watch.see(s, down)  # stopped from the app
        watch.see(s, up)
        self.assertEqual(sent, [])
        now[0] += alerts.INTENDED + 1
        watch.see(s, {"running": False, "service": {"status": "stopped"}})  # its service was stopped
        watch.see(s, up)
        self.assertEqual(sent, [])
        for _ in range(3):
            now[0] += 60
            watch.see(s, down)
            watch.see(s, up)
        self.assertEqual(sent, ["crash", "back", "crash", "back", "loop"])
        now[0] += 60
        watch.see(s, down)
        watch.see(s, up)
        self.assertEqual(sent[-1], "loop")
        now[0] += alerts.LOOP_TIME + 1
        watch.settle(s)
        self.assertEqual(sent[-1], "back")


class Restarts(Case):
    def test_times(self):
        self.assertEqual(restarts.parse_times("16:30, 4:00;04:00"), ["04:00", "16:30"])
        for bad in ("", "25:00", "noon"):
            with self.assertRaises(ValueError):
                restarts.parse_times(bad)

    def test_which_restart(self):
        plan = {**restarts.DEFAULT, "times": ["00:05", "12:00"], "warn": [15]}
        at = restarts.next_restart(plan, datetime.datetime(2026, 1, 1, 23, 50))
        self.assertEqual(at, datetime.datetime(2026, 1, 2, 0, 5))
        self.assertIsNone(restarts.next_restart(plan, datetime.datetime(2026, 1, 1, 9, 0)))

    def test_warning_before_midnight_is_the_day_before(self):
        xml = restarts.task_xml({**restarts.DEFAULT, "day": 0, "times": ["00:05", "12:00"], "warn": [15]}, "S-1")
        self.assertIn("T23:50:00</StartBoundary><Enabled>true</Enabled><ScheduleByWeek><DaysOfWeek><Sunday />", xml)
        self.assertIn("T11:45:00</StartBoundary><Enabled>true</Enabled><ScheduleByWeek><DaysOfWeek><Monday />", xml)

    def test_run(self):
        settings.put("restarts", {**restarts.DEFAULT, "on": True, "times": ["05:00"], "warn": [15, 5],
                                  "servers": ["valheim", "idle"], "backup": True})
        self.put(os.path.join("saves", "w.db"))
        running = FakeServer(self.dir, [{"path": os.path.join(self.dir, "saves")}], running=True)
        running.d["announce"] = {"via": "test"}
        idle = FakeServer(self.dir, running=False)
        idle.id = "idle"
        clock, said = [datetime.datetime(2026, 1, 1, 4, 45)], []
        with mock.patch.object(restarts, "load_servers", return_value=([running, idle], [])), \
                mock.patch.object(restarts, "load_games", return_value=({}, [])), \
                mock.patch.object(restarts, "announce", side_effect=lambda s, m: said.append(m)), \
                mock.patch.object(auto_update, "_allowed"):
            code = restarts.run_scheduled(lambda secs: clock.__setitem__(0, clock[0] + datetime.timedelta(seconds=secs)),
                                          lambda: clock[0])
        self.assertEqual(code, 0)
        self.assertEqual(said, ["The server restarts in 15 minute(s).", "The server restarts in 5 minute(s)."])
        self.assertEqual(clock[0], datetime.datetime(2026, 1, 1, 5, 0))
        self.assertEqual((running.stops, idle.stops), (1, 0))
        self.assertEqual([b["reason"] for b in backups.backups(running)], ["scheduled restart"])
        self.assertIn("restarted on schedule", auto_update.history()[-1])


class Rcon(unittest.TestCase):
    def test_command(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        got = []

        def serve():
            conn, _ = listener.accept()
            with conn:
                for _ in range(2):
                    size = struct.unpack("<i", conn.recv(4))[0]
                    request_id, kind = struct.unpack("<ii", conn.recv(8))
                    body = conn.recv(size - 8)[:-2].decode()
                    got.append((kind, body))
                    if kind == rcon.AUTH:
                        conn.sendall(rcon._packet(request_id if body == "pw" else -1, rcon.AUTH_RESPONSE, ""))
                    else:
                        conn.sendall(rcon._packet(request_id, 0, "done"))
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        self.assertEqual(rcon.command(listener.getsockname()[1], "pw", "announce hi"), "done")
        t.join(5)
        listener.close()
        self.assertEqual(got, [(rcon.AUTH, "pw"), (rcon.EXEC, "announce hi")])


class Background(Case):
    def test_runs_for_any_reason(self):
        self.assertFalse(status.wanted())
        settings.put("alerts", {"on": True})
        self.assertTrue(status.wanted())
        settings.put("alerts", {"on": False})
        settings.put("world_backups", {"every_hours": 4})
        self.assertTrue(status.wanted())

    def test_turning_on_schedules_the_task_once(self):
        done = []
        with mock.patch.object(status.services, "change", side_effect=done.append), \
                mock.patch.object(status.auto_update, "_my_sid", return_value="S-1"):
            status.changing(lambda: settings.put("alerts", {"on": True}), lambda: None)
            status.changing(lambda: settings.put("world_backups", {"every_hours": 4}), lambda: None)
            status.changing(lambda: settings.put("alerts", {"on": False}), lambda: None)
            status.changing(lambda: settings.put("world_backups", {"every_hours": 0}), lambda: None)
        self.assertEqual([[op["op"] for op in ops] for ops in done], [["schedule"], ["unschedule"]])

    def test_undone_when_windows_says_no(self):
        with mock.patch.object(status.services, "change", side_effect=status.services.ServiceError("no")), \
                mock.patch.object(status.auto_update, "_my_sid", return_value="S-1"):
            with self.assertRaises(status.services.ServiceError):
                status.changing(lambda: settings.put("alerts", {"on": True}), lambda: settings.put("alerts", {"on": False}))
        self.assertFalse(alerts.plan()["on"])


class Incomplete(Case):
    """Files the game had partly locked when the backup was made."""

    def setUp(self):
        super().setUp()
        self.worlds = os.path.join(self.dir, "server", "worlds")
        os.makedirs(self.worlds)
        for name, text in (("a.sav", "old a"), ("b.db", "old b, whole")):
            self.write(name, text)
        self.server = FakeServer(os.path.join(self.dir, "server"), [{"path": "worlds"}])

    def write(self, name, text):
        with open(os.path.join(self.worlds, name), "w") as f:
            f.write(text)

    def read(self, name):
        with open(os.path.join(self.worlds, name)) as f:
            return f.read()

    def make(self):
        real = backups.shutil.copyfile

        def copy(source, target, **more):
            if source.endswith("b.db"):
                with open(target, "w") as f:
                    f.write("old b")  # it got this far
                raise PermissionError("locked")
            return real(source, target, **more)
        with mock.patch.object(backups.shutil, "copyfile", copy):
            return backups.make(self.server, "by hand")

    def test_no_cut_off_files(self):
        path = self.make()
        with zipfile.ZipFile(path) as z:
            self.assertEqual(sorted(z.namelist()), ["0/a.sav", backups.MANIFEST])
        self.assertEqual([os.path.basename(p) for p in backups.left_out(path)], ["b.db"])
        self.assertEqual([n for n in os.listdir(os.path.dirname(path)) if not n.endswith(".zip")], [])
        self.assertFalse(backups.unchanged(self.server, "by hand"))

    def test_read_only_files(self):
        full = os.path.join(self.worlds, "a.sav")
        os.chmod(full, 0o444)
        path = backups.make(self.server, "by hand")
        os.chmod(full, 0o666)
        self.assertEqual((backups.left_out(path), backups.contents(path)["files"]), ([], 2))

    def test_restore_keeps_what_the_backup_lacks(self):
        path, said = self.make(), []
        with zipfile.ZipFile(path, "a") as z:
            z.writestr("0/b.db", "old b")  # as 1.7.1 and earlier did
        self.write("a.sav", "new a")
        self.write("b.db", "new b, whole")
        backups.restore(self.server, path, said.append)
        self.assertEqual((self.read("a.sav"), self.read("b.db")), ("old a", "new b, whole"))
        self.assertTrue(any("b.db isn't in this backup" in line for line in said))


if __name__ == "__main__":
    unittest.main()
