"""Checking backups, keeping daily and weekly ones, and the alert for a full drive. Temporary folders only; nothing is sent."""
import datetime
import os
import threading
import unittest
from unittest import mock

from PyQt5 import QtWidgets as W

from manager import alerts, backups, disks, settings, status
from manager.alerts_page import AlertsPage
from manager.backups_tab import BackupsTab
from manager.schedule_page import SchedulePage
from tests.test_backups import Case as Base, FakeServer

APP = W.QApplication.instance() or W.QApplication([])


def damage(path):
    """Changes a byte of the first file's data, as a failing drive would."""
    with open(path, "r+b") as f:
        at = f.read().index(b"world.db") + len("world.db") + 4
        f.seek(at)
        byte = f.read(1)
        f.seek(at)
        f.write(bytes([byte[0] ^ 0xFF]))


class Case(Base):
    def setUp(self):
        super().setUp()
        for target, name, value in ((disks, "SAID", os.path.join(self.dir, "low-disks.json")), (disks.paths, "DATA", self.dir)):
            p = mock.patch.object(target, name, value)  # DATA is on another drive on GitHub than here
            p.start()
            self.addCleanup(p.stop)
        self.world = self.put(os.path.join("saves", "world.db"), "a world " * 200)
        self.server = FakeServer(os.path.join(self.dir, "server"), [{"path": os.path.join(self.dir, "saves")}])

    def damaged_zip(self):
        real = backups.zipfile.ZipFile.close

        def close(z):
            writing = z.fp is not None and z.mode == "w"
            real(z)
            if writing:
                damage(z.filename)
        return mock.patch.object(backups.zipfile.ZipFile, "close", close)


class Checks(Case):
    def test_damaged_backups_are_noticed(self):
        path, said = backups.make(self.server, "by hand"), []
        backups.check(path)
        self.assertEqual(backups.check_all(self.server, said.append), 1)
        with open(path, "rb") as f:
            whole = f.read()
        damage(path)
        with self.assertRaisesRegex(backups.BackupError, "damaged"):
            backups.check(path)
        with self.assertRaisesRegex(backups.BackupError, "1 of 1"):
            backups.check_all(self.server, said.append)
        with open(path, "wb") as f:
            f.write(whole[:len(whole) // 2])  # cut off
        with self.assertRaises(backups.BackupError):
            backups.check(path)

    def test_a_missing_file_is_noticed(self):
        path = backups.make(self.server, "by hand")
        with mock.patch.object(backups, "contents", return_value={"files": 2}), \
                self.assertRaisesRegex(backups.BackupError, "1 of its 2"):
            backups.check(path)

    def test_a_bad_new_backup_never_replaces_a_good_one(self):
        settings.put("world_backups", {"keep": 1, "daily": 0, "weekly": 0})
        good = backups.make(self.server, "by hand")
        with self.damaged_zip(), self.assertRaisesRegex(backups.BackupError, "damaged"):
            backups.make(self.server, "before update")
        self.assertEqual(os.listdir(os.path.dirname(good)), [os.path.basename(good)])

    def test_a_bad_copy_is_thrown_away(self):
        other = os.path.join(self.dir, "nas")
        os.makedirs(other)
        backups.save_plan({**backups.plan(), "copy_to": other})
        real = backups.shutil.copy2

        def copy(source, to, **more):
            real(source, to, **more)
            damage(to)
        with mock.patch.object(backups.shutil, "copy2", copy), self.assertRaisesRegex(backups.BackupError, "was made, but"):
            backups.make(self.server, "by hand")
        self.assertEqual(os.listdir(os.path.join(other, "valheim")), [])
        self.assertEqual(len(backups.backups(self.server)), 1)

    def test_a_damaged_backup_isnt_restored(self):
        path = backups.make(self.server, "by hand")
        damage(path)
        self.put(self.world, "now")
        with self.assertRaisesRegex(backups.BackupError, "damaged"):
            backups.restore(self.server, path)
        with open(self.world) as f:
            self.assertEqual(f.read(), "now")

    def test_a_damaged_backup_doesnt_stand_in_for_a_new_one(self):
        path = backups.make(self.server, "before update")
        os.utime(self.world, (0, 0))
        self.assertTrue(backups.unchanged(self.server, "before update"))
        damage(path)
        self.assertFalse(backups.unchanged(self.server, "before update"))

    def test_saving_is_back_on_before_the_check(self):
        from manager import remote
        self.server.d["backup_commands"] = ["save-off", "save-on"]
        self.server.running, did = True, []
        with mock.patch.object(remote, "try_run", side_effect=lambda s, c: did.append(c) or True), \
                mock.patch.object(backups, "check", side_effect=lambda p: did.append("check")):
            backups.make(self.server, "by hand")
            self.assertEqual(did, ["save-off", "save-on", "check"])
            did.clear()
            with mock.patch.object(backups, "_add", side_effect=RuntimeError), self.assertRaises(RuntimeError):
                backups.make(self.server, "by hand")
            self.assertEqual(did, ["save-off", "save-on"])  # also when it fails

    def test_nothing_readable_is_no_backup(self):
        with mock.patch.object(backups.shutil, "copyfile", side_effect=PermissionError("locked")), \
                self.assertRaisesRegex(backups.BackupError, "None of"):
            backups.make(self.server, "by hand")
        self.assertEqual(os.listdir(backups.folder_of(self.server)), [])


class Keeping(Case):
    def fill(self, *times):
        folder = backups.folder_of(self.server)
        for t in times:
            self.put(os.path.join(folder, f"{t:%Y-%m-%d %H-%M-%S} by hand.zip"))
        return folder

    def test_daily_and_weekly(self):
        start = datetime.datetime(2026, 11, 30, 23)  # a Monday
        folder = self.fill(*[start - datetime.timedelta(hours=6 * n) for n in range(4 * 60)])
        settings.put("world_backups", {"keep": 5, "daily": 3, "weekly": 4})
        backups.prune(folder)
        left = [b["made"].strftime("%m-%d %H") for b in backups.listing(folder)]
        self.assertEqual(left, ["11-30 23", "11-30 17", "11-30 11", "11-30 05", "11-29 23",  # the newest
                                "11-28 23",  # with those two days, three days
                                "11-22 23", "11-15 23"])  # Sundays; this week's and last week's are above
        backups.prune(folder)
        self.assertEqual(len(backups.listing(folder)), 8)  # and it stays that way

    def test_only_the_newest_when_turned_off(self):
        at = datetime.datetime(2026, 11, 30, 23)
        folder = self.fill(*[at - datetime.timedelta(days=n) for n in range(9)])
        settings.put("world_backups", {"keep": 2, "daily": 0, "weekly": 0})
        backups.prune(folder)
        self.assertEqual(len(backups.listing(folder)), 2)


class Disks(Case):
    def test_alerts_once_until_theres_room(self):
        sent, left = [], [10 * disks.GB]
        look = lambda ok=True: disks.look([self.server], lambda *a: (sent.append(a), ok)[1], lambda d: left[0])  # noqa: E731
        look(ok=False)  # didn't arrive
        look()
        look()
        self.assertEqual([a[0] for a in sent], ["disk", "disk"])
        self.assertIn("10.0 GB free", sent[-1][2])
        self.assertIn("My Valheim", sent[-1][2])
        left[0] = 21 * disks.GB
        look()
        left[0] = 19 * disks.GB
        look()  # still about the same
        self.assertEqual(len(sent), 2)
        left[0] = 50 * disks.GB
        look()
        left[0] = 19 * disks.GB
        look()
        self.assertEqual(len(sent), 3)

    def test_unreachable_drives_are_skipped(self):
        disks.look([self.server], lambda *a: self.fail("sent"), lambda d: None)

    def test_which_drives(self):
        settings.put("world_backups", {"folder": "E:\\Backups", "copy_to": "\\\\nas\\share\\backups"})
        self.server.dir = "d:\\Games\\Valheim"
        self.server.d["saves"] = []
        disks.paths.DATA = "F:\\App"  # put back by setUp's patch
        found = disks.drives([self.server])
        self.assertEqual(found["F:"], ["this app's files"])
        self.assertEqual(found["D:"], ["My Valheim"])
        self.assertEqual(found["E:"], ["backups"])
        self.assertEqual(found["\\\\nas\\share"], ["copies of backups"])
        self.assertNotIn("\\\\nas\\share", disks.drives([self.server], network=False))
        self.assertGreater(disks.free(os.path.splitdrive(self.dir)[0]), 0)

    def test_older_settings_get_the_new_alert(self):
        settings.put("alerts", {"on": True, "url": "https://x.test", "events": ["crash"]})
        self.assertEqual(alerts.plan()["events"], ["crash", "care", "news", "disk"])
        alerts.save({**alerts.plan(), "events": ["crash"]})  # turned off
        self.assertEqual(alerts.plan()["events"], ["crash"])

    def test_the_background_task_looks(self):
        settings.put("alerts", {"on": True, "url": "https://x.test"})
        looked = threading.Event()

        def wait(_):
            looked.wait(5)
            settings.put("alerts", {"on": False})
        with mock.patch.object(status.disks, "look", side_effect=lambda servers: looked.set()) as look, \
                mock.patch.object(status.services, "list_services", return_value=[]), \
                mock.patch.object(status.time, "sleep", wait):
            self.assertEqual(status.serve(), 0)
        look.assert_called_once()


class FakeWindow(W.QWidget):
    job = None

    def __init__(self, servers):
        super().__init__()
        self.servers = servers

    def run_job(self, title, work, report=print, done=lambda: None, failed=lambda: None):
        work(report)
        done()


class Pages(Case):
    def test_settings(self):
        win = FakeWindow([])
        page = SchedulePage(win)
        self.assertEqual((page.daily.value(), page.weekly.value(), page.backups_b.isEnabled()), (7, 4, False))
        page.daily.setValue(0)
        self.assertTrue(page.backups_b.isEnabled())
        page.save_backups()
        self.assertEqual((backups.plan()["daily"], backups.plan()["weekly"]), (0, 4))

    def test_alerts(self):
        settings.put("alerts", {"on": False, "events": ["crash"]})
        page = AlertsPage(FakeWindow([]))
        self.assertTrue(page.events["disk"].isChecked())
        self.assertFalse(page.save_b.isEnabled())  # nothing's been changed
        page.disk_gb.setValue(50)
        page.save()
        self.assertEqual(alerts.plan()["disk_gb"], 50)
        page.show()
        self.assertIn("GB", page.space.text())

    def test_check_all(self):
        win = FakeWindow([self.server])
        tab = BackupsTab(win, self.server, None)
        self.assertFalse(tab.check_b.isEnabled())
        backups.make(self.server, "by hand")
        tab.refresh()
        self.assertTrue(tab.check_b.isEnabled())
        tab.check()
        self.assertIn("The backup is fine.", tab.out.toPlainText())


if __name__ == "__main__":
    unittest.main()
