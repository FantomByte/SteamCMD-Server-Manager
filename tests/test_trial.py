"""The test start after a scheduled update, and going back. No server is started and nothing is downloaded."""
import datetime
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from manager import alerts, answers, auto_update, backups, builds, care_task, services, settings, trial, vanilla  # noqa: E402
from manager.servers import ServerError  # noqa: E402


class Fake:
    """A server whose world is a file, and which works or not depending on its version."""
    in_steam, stop_timeout = False, 1

    def __init__(self, folder, bad=(), how="silent"):
        self.id, self.name, self.dir, self.d = "s", "My Server", folder, {"backup_folders": [os.path.join(folder, "world")]}
        self.version, self.bad, self.how, self.pid = "1", bad, how, 10
        self.log = self.api = self.player_api = self.telnet = self.console = None
        self.running, self.starts, self.ready = True, 0, True
        self.world("old")

    def world(self, text=None):
        path = os.path.join(self.dir, "world", "w.db")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if text is None:
            with open(path) as f:
                return f.read()
        with open(path, "w") as f:
            f.write(text)

    def process(self):
        if not self.running:
            return None
        if self.version in self.bad and self.how == "stops":
            return None
        if self.version in self.bad and self.how == "loops":
            self.pid += 1
        return SimpleNamespace(pid=self.pid, create_time=lambda: self.pid)

    def start(self):
        self.running, self.starts = True, self.starts + 1
        if self.version == "2":
            self.world("changed by 2")

    def stop(self):
        self.running = False

    def while_stopped(self, work, report):
        was = self.running
        self.stop()
        try:
            work()
        finally:
            if was:
                self.start()

    def find_service(self, _):
        return None

    def installed_build(self):
        return {"build": self.version, "branch": "public"}

    def snapshot(self, _):
        return {"state": "Running" if self.ready else "Starting", "running": self.running}

    def online(self):
        return 0


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.now, self.sent, self.can_ask = [0.0], [], True
        for target, name, value in ((settings, "PATH", os.path.join(self.dir, "settings.json")), (backups, "ROOT", os.path.join(self.dir, "b")),
                                    (auto_update, "HISTORY", os.path.join(self.dir, "history.txt")), (services, "list_services", lambda: []),
                                    (services, "is_admin", lambda: True), (alerts, "send", lambda *a: self.sent.append(a) or True),
                                    (answers, "ask", self.ask), (trial, "clock", self.clock), (trial, "sleep", self.sleep),
                                    (care_task, "end_hanging", lambda s: s.stop())):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def ask(self, s):
        return None if not self.can_ask else bool(s.process()) and s.version not in s.bad

    def sleep(self, seconds):
        self.now[0] += seconds

    def clock(self):
        return self.now[0]

    def watch(self, s, was):
        return trial.watch(s, was)


class Watch(Case):
    def test_what_worked_before(self):
        s = Fake(self.dir)
        self.assertEqual(trial.before(s), {"answers": True, "ready": False, "at": mock.ANY})
        self.can_ask, s.log = False, SimpleNamespace(ready_re=1)
        self.assertEqual(trial.before(s), {"answers": False, "ready": True, "at": mock.ANY})
        s.running = False
        self.assertIsNone(trial.before(s))

    def test_answers(self):
        s = Fake(self.dir, bad=["2"])
        self.assertEqual(self.watch(s, {"answers": True, "ready": True}), (True, ""))
        s.version = "2"
        fine, why = self.watch(s, {"answers": True, "ready": True})
        self.assertIs(fine, False)
        self.assertIn("15 minutes", why)

    def test_slow_start(self):
        s, asked = Fake(self.dir), []
        with mock.patch.object(answers, "ask", lambda _: asked.append(1) or len(asked) > 100):
            self.assertEqual(self.watch(s, {"answers": True, "ready": False}), (True, ""))

    def test_stops(self):
        for how, words in (("stops", "stopped by itself"), ("loops", "keeps stopping")):
            s = Fake(self.dir, bad=["1"], how=how)
            self.assertEqual(self.watch(s, {"answers": True, "ready": True})[0], False)
            self.assertIn(words, self.watch(s, {"answers": False, "ready": False})[1])

    def test_one_that_cant_be_asked(self):
        self.can_ask, s = False, Fake(self.dir)
        self.assertEqual(self.watch(s, {"answers": False, "ready": False}), (True, ""))
        self.assertGreaterEqual(self.now[0], trial.UP)
        s.log, s.ready = SimpleNamespace(ready_re=1), False
        self.assertIs(self.watch(s, {"answers": False, "ready": True})[0], None)  # its log may just say it another way now


class GoingBack(Case):
    WAS = {"answers": True, "ready": False}

    def updated(self, **more):
        s = Fake(self.dir, **more)
        backups.make(s, "before update")
        s.version = "2"
        s.start()
        return s

    def back(self, s):
        s.version = "1"

    def test_works(self):
        s, undo = self.updated(), mock.Mock()
        self.assertEqual(trial.test(s, self.WAS, undo), (True, False, ""))
        undo.assert_not_called()
        self.assertEqual(trial.test(s, None, undo), (True, False, ""))  # it wasn't running

    def test_old_version_and_world(self):
        s = self.updated(bad=["2"])
        stays, back, text = trial.test(s, self.WAS, lambda: self.back(s))
        self.assertEqual((stays, back, s.version, s.world(), s.running), (False, True, "1", "old", True))
        self.assertIn("works again", text)
        self.assertEqual([b["reason"] for b in backups.backups(s)], ["before restore", "before update"])

    def test_the_first_backup_since_the_update_began(self):
        s, now = Fake(self.dir), datetime.datetime(2026, 12, 21, 5, 0, 0, 500)
        made = [{"reason": "before update", "made": now + datetime.timedelta(minutes=m), "path": str(m)} for m in (4, 1, -999)]
        with mock.patch.object(backups, "backups", lambda _: made):
            self.assertEqual(trial.world_from(s, now)["path"], "1")
            self.assertEqual(trial.world_from(s, now + datetime.timedelta(minutes=9))["path"], "4")
            self.assertEqual(trial.world_from(s)["path"], "4")

    def test_no_old_version(self):
        s = self.updated(bad=["2"])
        undo = mock.Mock(side_effect=ServerError("not kept"))
        stays, back, text = trial.test(s, self.WAS, undo)
        self.assertEqual((stays, back, s.version, s.world(), s.running), (True, False, "2", "changed by 2", True))
        self.assertIn("couldn't go back", text)

    def test_old_version_never_runs_on_the_new_world(self):
        s = self.updated(bad=["2"])
        starts = s.starts
        with mock.patch.object(backups, "restore", side_effect=backups.BackupError("damaged")):
            text = trial.test(s, self.WAS, lambda: self.back(s))[2]
        self.assertFalse(s.running)
        self.assertEqual(s.starts, starts)
        self.assertIn("left stopped", text)

    def test_still_broken(self):
        s = self.updated(bad=["1", "2"])
        self.assertIn("something else may be wrong", trial.test(s, self.WAS, lambda: self.back(s))[2])

    def test_jars(self):
        folder = os.path.join(self.dir, "plugins")
        os.makedirs(folder)

        def put(name, text):
            with open(os.path.join(folder, name), "w") as f:
                f.write(text)
        put("a-1.jar", "1")
        put("b.jar", "b")
        put("settings.yml", "x")
        jars = trial.Jars(folder)
        os.remove(os.path.join(folder, "a-1.jar"))
        put("a-2.jar", "2")
        put("b.jar", "changed")
        jars.put_back()
        self.assertEqual(sorted(os.listdir(folder)), ["a-1.jar", "b.jar", "settings.yml"])
        with open(os.path.join(folder, "b.jar")) as f:
            self.assertEqual(f.read(), "b")
        jars.forget()
        self.assertFalse(os.path.exists(jars.copy))


class Schedule(Case):
    def setUp(self):
        super().setUp()
        settings.put("schedule", {"on": True, "wait": False, "servers": ["s"]})
        settings.put("servers", [{"id": "s", "game": "valheim", "install_dir": self.dir}])

    def night(self, s, **more):
        patches = [mock.patch.object(auto_update, "load_servers", lambda _: ([s], [])),
                   mock.patch.object(trial, "before", lambda x: {"answers": True, "ready": False} if x.running else None)]
        patches += [mock.patch.object(t, n, v) for (t, n), v in more.pop("patch", {}).items()]
        for p in patches:
            p.start()
        try:
            return auto_update.run_scheduled()
        finally:
            for p in reversed(patches):
                p.stop()

    def steam(self, s, update):
        return {(auto_update, "can_check"): lambda _: True, (auto_update, "latest"): lambda _: {"s": "2"}, (auto_update, "update"): update,
                (auto_update, "mods_due"): lambda _: None, (builds, "previous"): lambda _: {"build": "1", "depots": {}},
                (builds, "roll_back"): lambda x, old, _: (setattr(x, "version", old["build"]), builds.hold(x, True)),
                (auto_update, "has_pack"): lambda _: False}

    def do(self, s):
        def work():
            backups.make(s, "before update")
            s.version = "2"
        s.while_stopped(work, None)

    def test_steam_game(self):
        s = Fake(self.dir, bad=["2"])
        self.assertEqual(self.night(s, patch=self.steam(s, lambda *_: self.do(s))), 1)
        self.assertEqual((s.version, s.world(), s.running), ("1", "old", True))
        self.assertEqual([x[0] for x in self.sent], ["failed"])
        self.assertEqual(self.sent[0][1], "My Server: update undone")
        self.assertTrue(auto_update.is_held(s))

    def test_good_update(self):
        s = Fake(self.dir)
        self.assertEqual(self.night(s, patch=self.steam(s, lambda *_: self.do(s))), 0)
        self.assertEqual([x[0] for x in self.sent], ["update"])
        self.assertEqual(s.version, "2")

    def test_doesnt_even_start(self):
        s = Fake(self.dir, bad=["2"], how="stops")

        def update(*_):
            self.do(s)
            raise ServerError("It closed right away.")
        self.night(s, patch=self.steam(s, update))
        self.assertEqual(s.version, "1")
        self.assertIn("closed right away", self.sent[0][2])

    def test_failed_update_isnt_undone(self):
        s, back = Fake(self.dir), mock.Mock()

        def update(*_):
            raise ServerError("no connection")
        self.night(s, patch={**self.steam(s, update), (builds, "roll_back"): back})
        back.assert_not_called()
        self.assertEqual(self.sent[0][1], "My Server: update failed")

    def test_turned_off(self):
        settings.put("schedule", {**settings.get("schedule"), "test": False})
        s = Fake(self.dir, bad=["2"])
        self.night(s, patch=self.steam(s, lambda *_: self.do(s)))
        self.assertEqual((s.version, self.sent[0][0]), ("2", "update"))

    def test_skips_a_minecraft_that_didnt_work(self):
        s, tries = Fake(self.dir, bad=["2"]), []
        s.version = "1"
        newest = ["2"]
        patch = {(auto_update, "can_check"): lambda _: False, (auto_update, "has_pack"): lambda _: False,
                 (vanilla, "is_vanilla"): lambda _: True, (vanilla, "installed"): lambda x: {"version": x.version},
                 (vanilla, "releases"): lambda: [(newest[0], "u")], (vanilla, "newer"): lambda have, found: found[0][0] != have["version"],
                 (vanilla, "update"): lambda x, *_: (tries.append(newest[0]), self.do(x)), (vanilla, "go_back"): lambda x, _: self.back(x),
                 (auto_update.paper, "is_paper"): lambda _: False}
        self.assertEqual(self.night(s, patch=patch), 1)
        self.assertEqual((s.version, trial.skipped(s)), ("1", "2"))
        self.assertEqual(self.night(s, patch=patch), 0)
        self.assertEqual(tries, ["2"])
        self.assertIn("didn't work last time", " ".join(auto_update.history()))
        newest[0] = "3"
        self.night(s, patch=patch)
        self.assertEqual(tries, ["2", "3"])

    def back(self, s):
        s.version = "1"


if __name__ == "__main__":
    unittest.main()
