"""Cancelling updates and backups, room for backups, and the account a service runs as. Temporary folders and stand-ins only."""
import datetime
import errno
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PyQt5 import QtWidgets as W  # noqa: E402

from manager import (accounts, alerts, auto_update, backups, builds, cancel, disks, restarts, room, services, settings, status,  # noqa: E402
                     steamcmd, trial, ui)
from manager.account_fields import AccountDialog, AccountFields  # noqa: E402
from manager.servers import load_games, make_server  # noqa: E402
from tests.test_backups import Case as Base, FakeServer  # noqa: E402

GB, quiet = 2 ** 30, lambda _: None


class Case(Base):
    def setUp(self):
        super().setUp()
        for target, name, value in ((cancel, "WORKING", os.path.join(self.dir, "working")), (cancel, "LOOK", 0.05),
                                    (disks, "SAID", os.path.join(self.dir, "low.json"))):
            self.patch(target, name, value)

    def patch(self, target, name, value):
        p = mock.patch.object(target, name, value)
        p.start()
        self.addCleanup(p.stop)
        return value

    def fake(self, **more):
        self.put(os.path.join("saves", "world.db"), "x" * 5000)
        return FakeServer(os.path.join(self.dir, "server"), [{"path": os.path.join(self.dir, "saves")}], **more)

    def cancelled(self, work, token=None):
        with cancel.using(token or cancel.Token()), self.assertRaises(cancel.Cancelled) as e:
            work()
        return e.exception


class Tokens(Case):
    def test_only_where_its_safe(self):
        cancel.check()  # nothing to cancel
        t = cancel.Token()
        with cancel.using(t):
            cancel.check()
            t.event.set()
            with cancel.shielded():
                cancel.check()
            with cancel.unless(lambda: True):
                cancel.check()
            self.assertRaises(cancel.Cancelled, cancel.check)
        cancel.check()
        self.assertIsNone(cancel.current())

    def test_a_program_is_ended_with_what_it_started(self):
        t = cancel.Token()
        code = "import subprocess,sys,time; p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']); print(p.pid,flush=True); time.sleep(60)"
        started, said = time.time(), []

        def report(line):
            said.append(int(line))
            t.ask()
        with mock.patch.object(steamcmd, "check_free"):
            self.cancelled(lambda: steamcmd.run(sys.executable, ["-c", code], report), t)
        self.assertLess(time.time() - started, 30)
        end = time.time() + 5
        while cancel.psutil.pid_exists(said[0]) and time.time() < end:
            time.sleep(0.1)
        self.assertFalse(cancel.psutil.pid_exists(said[0]))

    def test_run(self):
        t = cancel.Token()
        with cancel.using(t):
            r = cancel.run([sys.executable, "-c", "print('hi')"], capture_output=True, text=True, timeout=30)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "hi"))
            self.assertRaises(subprocess.TimeoutExpired, cancel.run, [sys.executable, "-c", "import time;time.sleep(60)"], timeout=0.5)
        threading.Timer(0.5, t.ask).start()
        self.cancelled(lambda: cancel.run([sys.executable, "-c", "import time;time.sleep(60)"], timeout=50), t)

    def test_seen_from_outside(self):
        with cancel.shared("Backing up A"):
            (note, title, asked), = cancel.others()
            self.assertEqual((title, asked), ("Backing up A", False))
            cancel.say("Backing up B")
            with cancel.shared("inside"):
                self.assertEqual([o[1] for o in cancel.others()], ["Backing up B"])
            cancel.ask_other(note)
            self.assertTrue(cancel.others()[0][2])
            self.assertRaises(cancel.Cancelled, cancel.sleep, 20)
        self.assertEqual(os.listdir(cancel.WORKING), [])

    def test_leftovers_go(self):
        self.put("working/1-a.json", json.dumps({"pid": os.getpid(), "born": 5, "title": "old"}))
        self.put("working/1-b.json", json.dumps({"pid": 999999999, "born": 5, "title": "old"}))
        self.assertEqual((cancel.others(), os.listdir(cancel.WORKING)), ([], []))


class Backups(Case):
    def test_leaves_nothing(self):
        s = self.fake()
        first = backups.make(s, "by hand")
        for stage in ("Backing up", "Checking"):
            t = cancel.Token()
            e = self.cancelled(lambda: backups.make(s, "again", lambda line: line.startswith(stage) and t.event.set()), t)
            self.assertIn("older backups are kept", str(e))
            self.assertEqual(os.listdir(backups.folder_of(s)), [os.path.basename(first)])

    def test_in_the_middle_of_a_file(self):
        s, t, real = self.fake(), cancel.Token(), cancel.check
        self.patch(backups, "PIECE", 1000)
        seen = []

        def check():
            seen.append(1)
            if len(seen) == 5:
                t.event.set()
            real()
        with mock.patch.object(cancel, "check", check):
            self.cancelled(lambda: backups.make(s, "by hand"), t)
        self.assertEqual((len(seen), os.listdir(backups.folder_of(s))), (5, []))

    def test_saving_is_turned_on_again(self):
        s, t, sent = self.fake(running=True), cancel.Token(), []
        s.d["backup_commands"] = ["save-off", "save-on"]
        with mock.patch("manager.remote.try_run", side_effect=lambda _, c: sent.append(c) or True):
            self.cancelled(lambda: backups.make(s, "x", lambda line: t.event.set()), t)
        self.assertEqual(sent, ["save-off", "save-on"])

    def test_the_copy(self):
        os.makedirs(os.path.join(self.dir, "nas"))
        backups.save_plan({**backups.plan(), "copy_to": os.path.join(self.dir, "nas")})
        s, t = self.fake(), cancel.Token()
        e = self.cancelled(lambda: backups.make(s, "x", lambda line: line.startswith("Backed up") and t.event.set()), t)
        self.assertIn("was made, but copying", str(e))
        self.assertEqual((len(backups.backups(s)), os.listdir(os.path.join(self.dir, "nas", "valheim"))), (1, []))

    def test_a_restore_is_finished_once_it_changes_things(self):
        s = self.fake()
        path = backups.make(s, "by hand")
        world = self.put("saves/world.db", "new")
        t = cancel.Token()
        self.cancelled(lambda: backups.restore(s, path, lambda line: line.startswith("Backing up the current") and t.event.set()), t)
        self.assertEqual(open(world).read(), "new")

    def test_every_few_hours(self):
        s, done = self.fake(), threading.Event()
        self.patch(status, "_left_alone", {})
        settings.put("world_backups", {"every_hours": 6})
        with mock.patch.object(backups, "make", side_effect=cancel.Cancelled("The backup was cancelled.")), \
                mock.patch.object(alerts, "send") as send:
            status._back_up([s], done)
            restarts.restart(s, {"backup": True})
        self.assertAlmostEqual(status._left_alone["valheim"], time.time() + 6 * 3600, delta=60)
        send.assert_not_called()
        self.assertIn("restarted all the same", auto_update.history()[-1])


class Updates(Case):
    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.dir, "server")
        self.put("server/PalServer.exe", "old")
        self.put("server/Pal/Saved/SaveGames/w.sav", "world")
        self.record("4")
        self.server = make_server(load_games()[0]["palworld"], {"id": "palworld", "name": "Pals", "install_dir": self.home})
        self.put(os.path.relpath(self.server.exe, self.dir), "old")
        self.up, self.starts, self.token = True, [], cancel.Token()
        for name, value in (("process", lambda: self.up), ("stop", lambda: setattr(self, "up", False)),
                            ("start", lambda: (self.starts.append(1), setattr(self, "up", True)))):
            self.patch(self.server, name, value)
        self.patch(backups, "ask_to_save", lambda s: False)
        for target, name in ((steamcmd, "check_free"), (builds, "note")):
            self.patch(target, name, lambda *a: None)

    def record(self, flags, build="1"):
        app = load_games()[0]["palworld"]["steam_app_id"]
        self.put(f"server/steamapps/appmanifest_{app}.acf", f'"AppState"\n{{\n"StateFlags"\t"{flags}"\n"buildid"\t"{build}"\n}}\n')

    def go(self, run, **more):
        with mock.patch.object(steamcmd, "run", side_effect=run):
            return self.cancelled(lambda: self.server.update_and_restart("x", False, quiet, **more), self.token)

    def test_during_the_download(self):
        def run(*_):
            self.put("server/steamapps/downloading/x", "part")
            self.token.event.set()
            cancel.check()
        e = self.go(run)
        self.assertIn("still has the version it had", str(e))
        self.assertEqual((len(self.starts), e.stays_off, len(backups.backups(self.server))), (1, False, 1))

    def test_during_the_backup(self):
        real = backups._make

        def make(*a):
            self.token.event.set()
            return real(*a)
        with mock.patch.object(backups, "_make", make), mock.patch.object(self.server, "update") as update:
            self.go(lambda *_: None)
        update.assert_not_called()
        self.assertEqual((len(self.starts), backups.backups(self.server)), (1, []))

    def test_too_late(self):
        said = []

        def run(exe, args, report, progress):
            self.put("server/PalServer.exe", "newer")
            self.token.event.set()
            cancel.check()  # doesn't stop here
            self.record("4", "2")
            report(f"Success! App '{self.server.d['steam_app_id']}' fully installed.")
        with mock.patch.object(steamcmd, "run", side_effect=run), cancel.using(self.token):
            self.server.update_and_restart("x", False, said.append, expected="2")
        self.assertEqual(len(self.starts), 1)

    def test_a_mix_isnt_started(self):
        def run(*_):
            self.put("server/PalServer.exe", "newer")
            self.record("1026")
            raise cancel.Cancelled  # it was ended just as it began
        e = self.go(run)
        self.assertTrue(e.stays_off)
        self.assertIn("left stopped", str(e))
        self.assertEqual((self.starts, self.up), ([], False))

    def test_the_rest_isnt_updated(self):
        done = []

        def update(s, *_):
            done.append(s.name)
            self.token.event.set()
            raise cancel.Cancelled("The update was cancelled.")
        other = mock.Mock(id="b")
        with mock.patch.object(auto_update, "update", update):
            self.cancelled(lambda: auto_update.update_all([self.server, other], {"palworld": "2", "b": "2"}, quiet), self.token)
        self.assertEqual(done, ["Pals"])
        self.assertIn("Pals: The update was cancelled.", auto_update.history()[-1])

    def test_a_scheduled_one(self):
        settings.put("schedule", {"on": True, "servers": ["palworld"], "wait": False, "test": False})

        def update(*_):
            cancel.ask_other(cancel.others()[0][0])
            self.assertIn("Scheduled update of Pals", cancel.others()[0][1])
            cancel.sleep(20)
        with mock.patch.object(auto_update, "load_servers", return_value=([self.server], [])), \
                mock.patch.object(auto_update, "latest", return_value={"palworld": "2"}), mock.patch.object(auto_update, "mods_due", return_value=None), \
                mock.patch.object(auto_update, "_allowed"), mock.patch.object(auto_update, "update", update), mock.patch.object(alerts, "send") as send:
            self.assertEqual(auto_update.run_scheduled(), 0)
        self.assertIn("was cancelled. It's tried again next time", auto_update.history()[-1])
        send.assert_not_called()

    def test_going_back_is_finished(self):
        def go_back(*_):
            cancel.check()
        self.token.event.set()
        with cancel.using(self.token), mock.patch.object(trial, "go_back", go_back):
            self.assertTrue(trial.test(self.server, None, lambda: None, "it didn't start")[1])

    def test_no_room_is_said_before_stopping(self):
        with mock.patch.object(room, "free_at", return_value=GB // 4), mock.patch.object(steamcmd, "run") as run, \
                mock.patch.object(self.server, "stop") as stop, self.assertRaisesRegex(Exception, "Not updated.*enough room"):
            self.server.update_and_restart("x", False, quiet)
        run.assert_not_called()
        stop.assert_not_called()


class Rooms(Case):
    def setUp(self):
        super().setUp()
        self.server, self.free, self.sent = self.fake(), 100 * GB, []
        self.patch(room, "free_at", lambda folder: self.free)
        self.patch(alerts, "send", lambda event, title, text: self.sent.append((event, title)) or True)
        self.total = 4 * GB
        self.patch(room, "measure", lambda s: (self.total, GB))

    def test_enough(self):
        r, = room.look(self.server)
        self.assertEqual((r.full, r.low, r.need), (False, False, 4 * GB))
        backups.make(self.server, "x")
        self.assertEqual(self.sent, [])

    def test_full(self):
        for self.free in (3 * GB, 5 * GB):  # the second has room for the backup, but not for the file being copied
            with self.assertRaisesRegex(room.NoRoom, "enough room"):
                backups.make(self.server, "x")
        self.assertEqual((len(self.sent), self.sent[0][0], backups.backups(self.server)), (1, "disk", []))
        self.free = 100 * GB
        backups.make(self.server, "x")
        self.free = GB
        self.assertRaises(room.NoRoom, backups.make, self.server, "x")
        self.assertEqual(len(self.sent), 2)  # it had room in between

    def test_low(self):
        self.free, said = 22 * GB, []
        backups.make(self.server, "x", said.append)
        self.assertIn("18.0 GB free", said[0])
        self.assertEqual([e for e, _ in self.sent], ["disk"])
        backups.make(self.server, "x")
        self.assertEqual(len(self.sent), 1)
        self.free, self.total = 10 * GB, 5 * 2 ** 20  # low already, which this hardly changes
        self.assertFalse(room.look(self.server)[0].low)

    def test_old_ones_count_as_deleted(self):
        settings.put("world_backups", {"keep": 1, "daily": 0, "weekly": 0})
        old = [{"path": "a", "made": datetime.datetime(2026, 1, 1), "size": 3 * GB}]
        with mock.patch.object(backups, "backups", return_value=old):
            self.assertEqual(room.look(self.server)[0].after, 99 * GB)

    def test_goes_by_the_last_one(self):
        path = backups.make(self.server, "x")
        found = backups.backups(self.server)
        self.assertLess(os.path.getsize(path), 5000)
        self.assertLess(room.expected(GB, found), GB)
        self.assertEqual(room.expected(GB, []), GB)

    def test_the_copy(self):
        nas = os.path.join(self.dir, "nas")
        os.makedirs(nas)
        backups.save_plan({**backups.plan(), "copy_to": nas})
        self.assertEqual(room.look(self.server)[0].need, 8 * GB)  # both on one drive
        self.patch(room, "free_at", lambda folder: 0 if "nas" in folder else 100 * GB)
        with self.assertRaisesRegex(backups.BackupError, "was made, but.*enough room") as e:
            backups.make(self.server, "x")
        self.assertTrue(e.exception.told)
        self.assertEqual((len(backups.backups(self.server)), len(self.sent)), (1, 1))

    def test_filling_up_halfway(self):
        for error in (OSError(errno.ENOSPC, "full"), OSError(0, "full", None, 112)):
            with mock.patch.object(backups, "_pour", side_effect=error), self.assertRaisesRegex(room.NoRoom, "filled up"):
                backups.make(self.server, "x")
        self.assertEqual(os.listdir(backups.folder_of(self.server)), [])

    def test_one_alert(self):
        self.free = GB
        status._back_up([self.server], threading.Event())
        status._back_up([self.server], threading.Event())
        self.assertEqual([e for e, _ in self.sent], ["disk", "failed"])
        self.assertIn("not backed up", auto_update.history()[-1])

    def test_low_drives(self):
        with mock.patch.object(disks, "drives", return_value={"C:": [], "D:": []}):
            self.assertEqual(disks.low([], {"C:": 5 * GB, "D:": 500 * GB}.get), [("C:", 5 * GB)])


class Accounts(Case):
    def test_names(self):
        with mock.patch.dict(os.environ, {"COMPUTERNAME": "PC"}):
            self.assertEqual([accounts.full(n) for n in ("sam", ".\\sam", "HOME\\sam", "sam@home.lan")],
                             ["PC\\sam", "PC\\sam", "HOME\\sam", "sam@home.lan"])
        self.assertEqual([accounts.label(n) for n in ("", "LocalSystem", ".\\sam")], ["Local System", "Local System", ".\\sam"])
        self.assertRaisesRegex(accounts.AccountError, "doesn't know", accounts.sid_of, "nobody-here-at-all")
        self.assertRaisesRegex(accounts.AccountError, "isn't a person", accounts.sid_of, "BUILTIN\\Users")

    def test_the_password_is_handed_over_safely(self):
        ops, seen = [], []

        def change(given):
            ops.extend(given)
            seen.append(accounts.unseal(given[0]["secret"]))
            with open(given[0]["secret"]["file"], "rb") as f:
                self.assertNotIn("Sécret 1".encode("utf-16-le"), f.read())
        with mock.patch.object(accounts, "check") as check, mock.patch.object(services, "change", change):
            services.change_as({"op": "set_account", "name": "x", "account": "sam"}, "Sécret 1")
        check.assert_called_once_with("sam", "Sécret 1")
        self.assertEqual(seen, ["Sécret 1"])
        self.assertNotIn("cret 1", json.dumps(ops, ensure_ascii=False))
        self.assertFalse(os.path.exists(ops[0]["secret"]["file"]))

    def test_a_wrong_password_changes_nothing(self):
        with mock.patch.object(accounts, "check", side_effect=accounts.AccountError("isn't right")), \
                mock.patch.object(services, "change") as change, self.assertRaisesRegex(services.ServiceError, "isn't right"):
            services.change_as({"op": "set_account", "name": "x", "account": "sam"}, "no")
        change.assert_not_called()

    def install(self, account, **apply):
        op = {"op": "install", "nssm": "nssm", "name": "game", "application": "a.exe", "directory": "d", "start": "auto", "account": account,
              "secret": {}}
        with mock.patch.object(services, "status_of", return_value="missing"), mock.patch.object(services, "_run") as run, \
                mock.patch.object(accounts, "apply", **apply) as applied:
            try:
                services.perform([op])
            except services.ServiceError:
                pass
        return applied.call_args and applied.call_args[0], [c[0][0][1] for c in run.call_args_list][-1]

    def test_installing(self):
        self.assertEqual(self.install("sam"), (("game", "sam", {}), "config"))
        self.assertEqual(self.install("LocalSystem"), (None, "config"))
        self.assertEqual(self.install("sam", side_effect=accounts.AccountError("no"))[1], "remove")  # not half a service

    def test_a_changed_password(self):
        with mock.patch.object(services, "status_of", return_value="stopped"), \
                mock.patch.object(services, "_run", side_effect=services.ServiceError("System error 1069 has occurred.")), \
                self.assertRaisesRegex(services.ServiceError, "password has changed"):
            services._start("x")

    def test_fields(self):
        self.app = W.QApplication.instance() or W.QApplication([])
        box, home = W.QWidget(), os.path.expanduser("~")
        form = W.QFormLayout(box)
        with mock.patch.object(backups, "usual_folders", return_value=[os.path.join(home, "AppData", "Valheim")]):
            self.assertEqual(accounts.world_places(mock.Mock(dir=home)), [])  # in the server's own folder
            f = AccountFields(form, mock.Mock(dir="D:\\x"))
            self.assertIn("systemprofile\\AppData\\Valheim", f.note.text())
            self.assertEqual((f.account(), f.password(), f.problem()), ("LocalSystem", "", ""))
            f.kind.setCurrentIndex(1)
            self.assertIn(home, f.note.text())
            self.assertIn("password", f.problem())
            f.secret.setText("x")
            self.assertEqual((f.account(), f.password(), f.problem()), (accounts.me(), "x", ""))
            d = AccountDialog(None, {"display": "Game", "account": ".\\sam"}, mock.Mock(dir="D:\\x"))
            self.assertEqual(d.fields.account(), ".\\sam")
            self.assertTrue([x for x in d.findChildren(W.QLabel) if "copy them over" in x.text()])


class Window(Case):
    def setUp(self):
        super().setUp()
        self.app = W.QApplication.instance() or W.QApplication([])
        self.win = ui.Window()
        self.win.poller.stop()
        self.win.last = {"services": [], "servers": {}}
        self.patch(self.win, "check_space", lambda: None)
        self.addCleanup(self.win.deleteLater)

    def until(self, test):
        end = time.time() + 20
        while not test() and time.time() < end:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(test())

    def button(self):
        return next((b for b in self.win.working.findChildren(W.QPushButton) if not b.isHidden()), None)

    def test_cancel_button(self):
        said, ended = [], []

        def work(report):
            while True:
                cancel.check()
                time.sleep(0.01)
        self.win.run_job("Backing up A", work, said.append, done=lambda: ended.append("done"), failed=lambda: ended.append("failed"), can_cancel=True)
        self.assertEqual(self.button().text(), "Cancel")
        self.button().click()
        self.assertEqual((self.button().text(), self.button().isEnabled()), ("Cancelling…", False))
        self.until(lambda: not self.win.job)
        self.assertEqual((said, ended), (["Cancelled."], ["failed"]))
        self.assertTrue(self.win.working.isHidden())

    def test_no_button_for_the_rest(self):
        go = threading.Event()
        self.win.run_job("Stopping A", lambda _: go.wait(10))
        self.assertIsNone(self.button())
        go.set()
        self.until(lambda: not self.win.job)

    def test_background_work(self):
        with cancel.shared("Scheduled update"):
            self.win.redraw()
            self.button().click()
            self.assertTrue(cancel.others()[0][2])
        self.win.redraw()
        self.assertIsNone(self.button())

    def test_low_space(self):
        self.win.show_space([("D:", 5 * GB)])
        self.assertIn("D: 5.0 GB free", self.win.low_space.text())
        self.win.show_space([])
        self.assertTrue(self.win.low_space.isHidden())


if __name__ == "__main__":
    unittest.main()
