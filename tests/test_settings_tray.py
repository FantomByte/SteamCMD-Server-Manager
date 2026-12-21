"""The Settings page, starting with Windows, and the icon in the notification area. Nothing here touches the real
registry or Task Scheduler."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from PyQt5 import QtGui, QtWidgets as W

from manager import art, backups, curseforge, services, settings, startup, ui

APP = W.QApplication.instance() or W.QApplication([])


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.run_value, self.task = [None], [False]
        for where, name, value in ((settings, "PATH", os.path.join(self.dir, "settings.json")),
                                   (backups, "ROOT", os.path.join(self.dir, "wb")), (art, "FOLDER", os.path.join(self.dir, "art")),
                                   (curseforge, "KEY_FILE", os.path.join(self.dir, "key")), (ui.Poller, "start", lambda s: None),
                                   (startup, "_run_value", lambda: self.run_value[0]),
                                   (startup, "_has_task", lambda: self.task[0]),
                                   (startup, "_set_run", lambda on: self.run_value.__setitem__(0, startup.command_line() if on else None)),
                                   (services, "change", mock.Mock(side_effect=self.change))):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)

    def change(self, ops):
        for op in ops:
            self.task[0] = op["op"] == "schedule"
        self.ops = ops


class Startup(Base):
    def test_modes(self):
        self.assertEqual(startup.mode(), "off")
        startup.set_mode("normal")
        self.assertEqual(startup.mode(), "normal")
        self.assertTrue(self.run_value[0].endswith("--tray"))
        self.assertTrue(startup.is_current())
        services.change.assert_not_called()  # needs no permission
        startup.set_mode("admin")
        self.assertEqual((startup.mode(), self.run_value[0]), ("admin", None))
        xml = self.ops[0]["xml"]
        for part in ("<LogonTrigger>", "<RunLevel>HighestAvailable</RunLevel>", "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>",
                     "--tray", "InteractiveToken"):
            self.assertIn(part, xml)
        startup.set_mode("off")
        self.assertEqual(self.ops, [{"op": "unschedule", "name": startup.task_name()}])
        self.assertEqual(startup.mode(), "off")

    def test_starting_hidden_turns_the_icon_back_on(self):
        settings.put("tray", False)
        startup.set_mode("normal")
        self.assertTrue(startup.tray_on())

    def test_another_copy_is_noticed(self):
        self.run_value[0] = '"D:\\Old\\SteamCMD-Server-Manager.exe" --tray'
        self.assertFalse(startup.is_current())

    def test_defaults(self):
        self.assertTrue(startup.tray_on() and startup.close_to_tray())
        settings.put("close_to_tray", False)
        self.assertFalse(startup.close_to_tray())


class Window(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(W.QSystemTrayIcon, "isSystemTrayAvailable", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.win = ui.Window()
        self.addCleanup(self.win.deleteLater)

    def test_pages_moved_into_settings(self):
        w = self.win
        self.assertEqual([w.nav.item(i).text() for i in range(w.nav.count())],
                         ["All services", "Game updates", "Backups and restarts", "Add a server", "Settings"])
        s = w.settings_page
        self.assertEqual([s.list.item(i).text() for i in range(s.list.count())],
                         ["General", "SteamCMD", "Java", "Alerts", "Cloud backups", "Uptime Kuma", "Web portal", "Discord"])
        w.show_page(w.steamcmd_page)
        self.assertIs(w.stack.currentWidget(), s)
        self.assertIs(s.stack.currentWidget().widget(), w.steamcmd_page)
        self.assertEqual(w.nav.currentRow(), 4)

    def test_general_settings(self):
        g = self.win.settings_page.general
        g.fill()
        self.assertTrue(g.modes.button(0).isChecked())
        self.assertFalse(g.remove_b.isVisibleTo(g))
        with mock.patch.object(W.QInputDialog, "getText", return_value=("  abc$2a  ", True)):
            g.enter_key()
        self.assertEqual(curseforge.key(), "abc$2a")
        self.assertTrue(g.remove_b.isVisibleTo(g))
        with mock.patch.object(self.win, "run_job", side_effect=lambda t, work, done=None, **k: (work(None), done())):
            g.choose_mode(g.modes.button(1))
        self.assertEqual(startup.mode(), "normal")
        g.close_to.setChecked(False)
        self.assertFalse(startup.close_to_tray())

    def test_tray_close_and_quit(self):
        w = self.win
        self.assertIsNotNone(w.tray_icon)
        w.show()
        with mock.patch.object(w.tray_icon, "showMessage") as told:
            w.close()
        self.assertFalse(w.isVisible())  # only hidden
        told.assert_called_once()
        self.assertTrue(w.poller is not None)
        texts = [a.text() for a in w.tray_menu.actions() if a.text()]
        self.assertEqual((texts[0], texts[-1]), ("Open SteamCMD Server Manager", "Quit"))
        w.bring_back()
        self.assertTrue(w.isVisible())
        with mock.patch.object(W.QApplication.instance(), "quit") as quit_:
            w.quit_app()
        quit_.assert_called_once()
        self.assertFalse(w.isVisible())

    def test_icon_off(self):
        settings.put("tray", False)
        self.win.apply_tray()
        self.assertIsNone(self.win.tray_icon)
        self.win.show()
        with mock.patch.object(W.QApplication.instance(), "quit") as quit_:
            self.win.close()
        quit_.assert_called_once()  # closing quits when there's no icon


if __name__ == "__main__":
    unittest.main()
