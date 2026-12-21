"""Choosing where backups are kept, and moving them there."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from PyQt5 import QtWidgets as W

from manager import backups, settings
from tests.test_backups import FakeServer

APP = W.QApplication.instance() or W.QApplication([])


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.usual, self.new = os.path.join(self.dir, "world-backups"), os.path.join(self.dir, "D", "Backups")
        os.makedirs(self.new)
        for where, name, value in ((settings, "PATH", os.path.join(self.dir, "settings.json")), (backups, "ROOT", self.usual)):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.world = os.path.join(self.dir, "world")
        os.makedirs(self.world)
        with open(os.path.join(self.world, "w.db"), "w") as f:
            f.write("world")
        self.server = FakeServer(self.dir, saves=[{"path": "world"}])

    def plan(self, **changes):
        return {**backups.plan(), **changes}

    def put(self, top, name, data="zip"):
        path = os.path.normpath(os.path.join(top, name))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(data)
        return path


class Folder(Base):
    def test_backups_go_in_the_chosen_folder(self):
        self.assertEqual(backups.root(), self.usual)
        backups.save_plan(self.plan(folder=self.new))
        path = backups.make(self.server, "by hand")
        self.assertEqual(os.path.dirname(path), os.path.join(self.new, "valheim"))
        self.assertEqual([b["path"] for b in backups.backups(self.server)], [path])
        backups.save_plan(self.plan(folder=""))
        self.assertEqual(backups.backups(self.server), [])  # left in the other folder, not listed

    def test_choosing_a_folder_is_checked(self):
        for folder, problem in (("relative\\path", "full path"), (os.path.join(self.dir, "nope"), "isn't there")):
            with self.assertRaisesRegex(backups.BackupError, problem):
                backups.save_plan(self.plan(folder=folder))
        with self.assertRaisesRegex(backups.BackupError, "apart"):
            backups.save_plan(self.plan(folder=self.new, copy_to=os.path.dirname(self.new)))
        backups.save_plan(self.plan(folder=self.usual))
        self.assertEqual(backups.plan()["folder"], "")  # the usual place is kept as the usual place

    def test_moving_every_server_folder(self):
        a = self.put(self.usual, "valheim/2026-01-01 10-00-00 by hand.zip")
        self.put(self.usual, "terraria/2026-01-02 10-00-00 before update.zip", "zip two")
        notes = self.put(self.usual, "terraria/notes.txt", "mine")
        self.put(self.usual, "empty/.keep")
        self.assertEqual(backups.size_of(self.usual), (2, 10))
        said = []
        self.assertEqual(backups.move_all(self.usual, self.new, said.append), 2)
        self.assertEqual(len(said), 2)
        self.assertFalse(os.path.exists(a))
        self.assertEqual(backups.size_of(self.usual), (0, 0))
        with open(os.path.join(self.new, "terraria", "2026-01-02 10-00-00 before update.zip")) as f:
            self.assertEqual(f.read(), "zip two")
        self.assertTrue(os.path.isfile(notes))  # not a backup, so it stays
        self.assertFalse(os.path.isdir(os.path.join(self.usual, "valheim")))  # emptied, so removed
        self.assertEqual(backups.move_all(self.new, self.new), 0)

    def test_a_backup_that_cant_be_moved_stays(self):
        self.put(self.usual, "valheim/2026-01-01 10-00-00 by hand.zip")
        clash = self.put(self.usual, "valheim/2026-01-02 10-00-00 by hand.zip", "mine")
        self.put(self.new, "valheim/2026-01-02 10-00-00 by hand.zip", "different")
        with self.assertRaisesRegex(backups.BackupError, "1 of 2 backups couldn't be moved"):
            backups.move_all(self.usual, self.new)
        self.assertTrue(os.path.isfile(clash))
        self.assertTrue(os.path.isfile(os.path.join(self.new, "valheim", "2026-01-01 10-00-00 by hand.zip")))
        same = self.put(self.usual, "valheim/2026-01-03 10-00-00 by hand.zip")
        self.put(self.new, "valheim/2026-01-03 10-00-00 by hand.zip")
        os.remove(clash)
        self.assertEqual(backups.move_all(self.usual, self.new), 1)  # already there: the old copy goes
        self.assertFalse(os.path.exists(same))

    def test_copying_to_another_drive_finishes_before_removing(self):
        source = self.put(self.usual, "valheim/2026-01-01 10-00-00 by hand.zip")
        with mock.patch.object(backups.os, "replace", side_effect=[OSError("other drive"), None]) as replace, \
                mock.patch.object(backups.shutil, "copy2") as copy:
            backups.move_all(self.usual, self.new)
        target = os.path.join(self.new, "valheim", "2026-01-01 10-00-00 by hand.zip")
        copy.assert_called_once_with(source, target + ".moving")
        self.assertEqual(replace.call_args_list[1].args, (target + ".moving", target))
        with mock.patch.object(backups.shutil, "copy2", side_effect=OSError("disk full")):
            source = self.put(self.usual, "valheim/2026-01-02 10-00-00 by hand.zip")
            with mock.patch.object(backups.os, "replace", side_effect=OSError("other drive")):
                with self.assertRaises(backups.BackupError):
                    backups.move_all(self.usual, self.new)
        self.assertTrue(os.path.isfile(source))

    def test_not_into_itself(self):
        with self.assertRaisesRegex(backups.BackupError, "inside"):
            backups.move_all(self.usual, os.path.join(self.usual, "sub"))


class Page(Base):
    def setUp(self):
        super().setUp()
        from manager import schedule_page, status
        win = mock.Mock(job=None, servers=[])
        win.run_job.side_effect = lambda title, work, report=None, done=None, failed=None: (work(lambda _: None), done())
        for where, name, value in ((status, "changing", lambda put, undo: put()),):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.page = schedule_page.SchedulePage(win)

    def test_offers_to_move_and_moves(self):
        old = self.put(self.usual, "valheim/2026-01-01 10-00-00 by hand.zip")
        self.page.folder.setText(self.new)
        self.assertTrue(self.page.backups_b.isEnabled())
        with mock.patch.object(self.page, "ask_to_move", return_value=True) as ask:
            self.page.save_backups()
        ask.assert_called_once_with(self.usual, self.new)
        self.assertEqual(backups.plan()["folder"], self.new)
        self.assertFalse(os.path.exists(old))
        self.assertEqual(len(backups.listing(os.path.join(self.new, "valheim"))), 1)
        self.assertEqual(self.page.folder.text(), self.new)

    def test_leave_or_cancel(self):
        old = self.put(self.usual, "valheim/2026-01-01 10-00-00 by hand.zip")
        self.page.folder.setText(self.new)
        with mock.patch.object(self.page, "ask_to_move", return_value=None):
            self.page.save_backups()
        self.assertEqual(backups.plan()["folder"], "")
        with mock.patch.object(self.page, "ask_to_move", return_value=False):
            self.page.save_backups()
        self.assertEqual(backups.plan()["folder"], self.new)
        self.assertTrue(os.path.isfile(old))

    def test_no_question_without_backups_and_full_drive_blocks_moving(self):
        self.assertFalse(self.page.ask_to_move(self.usual, self.new))
        self.put(self.usual, "valheim/2026-01-01 10-00-00 by hand.zip")
        shown = {}

        def exec_(box):
            shown["text"] = box.text()
            shown["move"] = box.buttons()[0].isEnabled()
            box.buttons()[1].click()
        with mock.patch.object(backups.os.path, "splitdrive", side_effect=lambda p: ("D:" if "Backups" in p else "C:", p[2:])), \
                mock.patch.object(W.QMessageBox, "exec_", exec_), \
                mock.patch("shutil.disk_usage", return_value=mock.Mock(free=100)):
            answer = self.page.ask_to_move(self.usual, self.new)
        self.assertIn("isn't enough", shown["text"])
        self.assertFalse(shown["move"])
        self.assertIn(answer, (False, None))


if __name__ == "__main__":
    unittest.main()
