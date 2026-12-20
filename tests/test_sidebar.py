"""The sidebar: servers in your own order and in folders, and its width."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from PyQt5 import QtCore, QtGui, QtWidgets as W

from manager import art, backups, curseforge, settings, sidebar, ui

APP = W.QApplication.instance() or W.QApplication([])


class Order(unittest.TestCase):
    def test_saved_order_fits_the_servers(self):
        saved = ["b", "gone", {"folder": " Mine ", "open": False, "servers": ["c", "gone", "b"]}, "b", 5,
                 {"folder": "", "servers": ["a"]}, {"nothing": 1}]
        layout = sidebar.arrange(saved, ["a", "b", "c", "d"])
        self.assertEqual(layout, ["b", {"folder": "Mine", "open": False, "servers": ["c"]}, "a", "d"])
        self.assertEqual(sidebar.order(layout), ["b", "c", "a", "d"])
        self.assertEqual(sidebar.arrange(None, ["a"]), ["a"])
        self.assertEqual(sidebar.arrange({"bad": 1}, ["a"]), ["a"])

    def test_width_is_kept_within_limits(self):
        with mock.patch.object(settings, "get", side_effect=[None, 90, 9000, 300, "wide"]):
            self.assertEqual([sidebar.width() for _ in range(5)],
                             [sidebar.WIDTH, sidebar.NARROWEST, sidebar.WIDEST, 300, sidebar.WIDTH])


class Tree(unittest.TestCase):
    def setUp(self):
        self.tree = sidebar.ServerTree()
        self.changes = []
        self.tree.changed.connect(lambda: self.changes.append(1))
        ids = ["a", "b", "c", "d"]
        self.tree.build(sidebar.arrange(["a", {"folder": "F", "open": True, "servers": ["b", "c"]}], ids),
                        {i: i.upper() for i in ids}, {i: QtGui.QIcon() for i in ids})
        self.folder = self.tree.topLevelItem(1)

    def layout(self):
        return self.tree.layout()

    def test_builds_and_reads_back(self):
        self.assertEqual(self.layout(), ["a", {"folder": "F", "open": True, "servers": ["b", "c"]}, "d"])
        self.assertEqual(self.tree.items["c"].text(0), "C")
        self.assertEqual(self.changes, [])

    def test_moving(self):
        t = self.tree
        t.shift(t.items["d"], -1)
        self.assertEqual(self.layout(), ["a", "d", {"folder": "F", "open": True, "servers": ["b", "c"]}])
        t.move_into(t.items["a"], self.folder)
        t.shift(t.items["c"], -1)
        self.assertEqual(self.layout(), ["d", {"folder": "F", "open": True, "servers": ["c", "b", "a"]}])
        t.move_into(t.items["b"], None)
        self.assertEqual(self.layout(), ["d", {"folder": "F", "open": True, "servers": ["c", "a"]}, "b"])
        self.folder.setExpanded(False)
        self.assertFalse(self.layout()[1]["open"])
        self.assertTrue(self.changes)

    def test_chosen_server_stays_chosen_when_moved(self):
        chosen = []
        self.tree.chosen.connect(chosen.append)
        self.tree.choose("b")
        self.tree.move_into(self.tree.items["b"], None)
        self.assertIs(self.tree.currentItem(), self.tree.items["b"])
        self.assertEqual(chosen, ["b"])  # not again for the move

    def test_folders(self):
        t = self.tree
        with mock.patch.object(W.QInputDialog, "getText", return_value=("G", True)):
            t.new_folder(t.items["d"])
        self.assertEqual(self.layout()[2:], [{"folder": "G", "open": True, "servers": ["d"]}])
        with mock.patch.object(W.QInputDialog, "getText", return_value=("F", True)), \
                mock.patch.object(W.QMessageBox, "information") as told:
            t.new_folder(None)  # that name is taken
        told.assert_called_once()
        with mock.patch.object(W.QInputDialog, "getText", return_value=("Games", True)):
            t.rename(self.folder)
        t.remove_folder(t.topLevelItem(2))
        self.assertEqual(self.layout(), ["a", {"folder": "Games", "open": True, "servers": ["b", "c"]}, "d"])
        with mock.patch.object(W.QInputDialog, "getText", return_value=("Empty", True)):
            t.new_folder(None)
        self.assertEqual(self.layout()[-1], {"folder": "Empty", "open": True, "servers": []})

    def test_add_rename_and_take(self):
        t = self.tree
        t.put("e", "E", QtGui.QIcon())
        t.put("b", "Bee", QtGui.QIcon())
        t.take("c")
        self.assertEqual(self.layout(), ["a", {"folder": "F", "open": True, "servers": ["b"]}, "d", "e"])
        self.assertEqual(t.items["b"].text(0), "Bee")

    def test_drops_go_only_where_they_make_sense(self):
        t = self.tree
        on, above = W.QAbstractItemView.OnItem, W.QAbstractItemView.AboveItem
        for moving, target, where, allowed in (("a", self.folder, on, True),  # a server into a folder
                                               ("a", t.items["d"], on, False),  # a server onto a server
                                               ("d", t.items["b"], above, True),  # between servers in a folder
                                               (self.folder, t.items["a"], above, True),  # a folder among servers
                                               (self.folder, t.items["b"], above, False)):  # a folder into a folder
            event = mock.Mock()
            item = t.items[moving] if isinstance(moving, str) else moving
            with mock.patch.object(t, "currentItem", return_value=item), mock.patch.object(t, "itemAt", return_value=target), \
                    mock.patch.object(t, "dropIndicatorPosition", return_value=where), \
                    mock.patch.object(W.QTreeWidget, "dropEvent") as dropped:
                t.dropEvent(event)
            self.assertEqual(dropped.called, allowed, (moving, where))
            self.assertEqual(event.ignore.called, not allowed)


class Window(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for where, name, value in ((settings, "PATH", os.path.join(self.dir, "settings.json")),
                                   (backups, "ROOT", os.path.join(self.dir, "wb")), (art, "FOLDER", os.path.join(self.dir, "art")),
                                   (curseforge, "KEY_FILE", os.path.join(self.dir, "key")), (ui.Poller, "start", lambda s: None)):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        entries = []
        for i in "abc":
            folder = os.path.join(self.dir, i)
            os.makedirs(folder)
            for name, text in (("eula.txt", "eula=true"), ("server.properties", "server-port=25565\n"), ("start.bat", "java\n")):
                with open(os.path.join(folder, name), "w") as f:
                    f.write(text)
            entries.append({"id": i, "game": "minecraft", "name": i.upper(), "install_dir": folder, "start_script": "start.bat",
                            "use_script": True})
        settings.put("servers", entries)
        settings.put("sidebar", ["c", {"folder": "Friends", "open": True, "servers": ["a"]}])
        settings.put("sidebar_width", 260)
        self.win = ui.Window()
        self.addCleanup(self.win.deleteLater)

    def test_order_folders_and_pages(self):
        w = self.win
        self.assertEqual(w.tree.layout(), ["c", {"folder": "Friends", "open": True, "servers": ["a"]}, "b"])
        self.assertIs(w.stack.currentWidget(), w.pages["c"])  # the first in the sidebar
        w.show_page(w.updates_page)
        self.assertIs(w.stack.currentWidget(), w.updates_page)
        self.assertIsNone(w.tree.currentItem())
        self.assertEqual(w.nav_item(w.updates_page).text(), "Game updates")
        w.tree.setCurrentItem(w.tree.items["a"])  # a click
        self.assertIs(w.stack.currentWidget(), w.pages["a"])
        self.assertEqual(w.nav.currentRow(), -1)
        w.nav.setCurrentRow(0)
        self.assertIs(w.stack.currentWidget(), w.services_page)

    def test_changes_are_saved(self):
        w = self.win
        w.tree.move_into(w.tree.items["b"], w.tree.topLevelItem(1))
        self.assertEqual(settings.get("sidebar"), ["c", {"folder": "Friends", "open": True, "servers": ["a", "b"]}])
        w.resize(1120, 780)
        w.show()
        APP.processEvents()
        self.assertEqual(w.sides.sizes()[0], 260)
        w.sides.moveSplitter(320, 1)
        w.width_timer.stop()
        w.save_width()
        self.assertEqual(settings.get("sidebar_width"), 320)

    def test_removing_and_editing_a_server_keeps_the_rest_in_place(self):
        w = self.win
        entry = next(e for e in settings.servers() if e["id"] == "a")
        self.assertTrue(w.put_server({**entry, "name": "Renamed"}))
        self.assertEqual(w.tree.items["a"].text(0), "Renamed")
        self.assertEqual(sidebar.order(w.tree.layout()), ["c", "a", "b"])
        with mock.patch.object(w, "ask", return_value=True):
            w.drop_server(next(s for s in w.servers if s.id == "a"))
        self.assertEqual(settings.get("sidebar"), ["c", {"folder": "Friends", "open": True, "servers": []}, "b"])
        self.assertIs(w.stack.currentWidget(), w.pages["b"])


if __name__ == "__main__":
    unittest.main()
