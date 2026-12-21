"""Admins, bans and who may join, for games that keep more than plain IDs: Minecraft, 7 Days to Die and Factorio."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PyQt5 import QtTest, QtWidgets as W  # noqa: E402
from manager import playerlists, remote, server_tabs  # noqa: E402
from manager.servers import load_games, make_server  # noqa: E402

app = W.QApplication.instance() or W.QApplication([])
ALEX, SAM = "11111111-2222-3333-4444-555555555555", "99999999-2222-3333-4444-555555555555"
XML = """<?xml version="1.0" encoding="UTF-8"?>\r
<adminTools>\r
  <users>\r
    <!-- <user platform="Steam" userid="76561190000000000" name="Example" permission_level="0" /> -->\r
    <user platform="Steam" userid="76561198000000001" name="Alex &amp; co" permission_level="0" />\r
    <user platform="EOS" userid="0002aaaabbbbccccddddeeeeffff0000" name="Sam" permission_level="90" />\r
  </users>\r
  <whitelist>\r
    <!-- <user platform="" userid="" name="" /> -->\r
  </whitelist>\r
  <commands>\r
    <permission cmd="help" permission_level="1000" />\r
  </commands>\r
</adminTools>\r
"""


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for name, value in (("CONFIRM", .3), ):
            p = mock.patch.object(playerlists, name, value)
            p.start()
            self.addCleanup(p.stop)

    def make(self, game, running=False):
        s = make_server(load_games()[0][game], {"id": game, "install_dir": self.dir})
        s.backups, self.running = os.path.join(self.dir, "kept"), running
        s.process = lambda: mock.Mock(pid=5) if self.running else None
        return s

    def spec(self, s, name):
        return next((spec, path) for spec, path in playerlists.lists(s) if spec["id"] == name)


class Minecraft(Case):
    def setUp(self):
        super().setUp()
        with open(os.path.join(self.dir, "server.properties"), "w") as f:
            f.write("motd=x\nwhite-list=false\nonline-mode=true\nop-permission-level=3\n")
        self.known = {"alex": ("Alex", ALEX), "sam": ("Sam", SAM)}
        p = mock.patch.object(playerlists.urllib.request, "urlopen", self.answer)
        p.start()
        self.addCleanup(p.stop)

    def answer(self, request, timeout=0):
        name = request.full_url.rsplit("/", 1)[1].lower()
        if name not in self.known:
            raise urllib.error.HTTPError(request.full_url, 404, "no", {}, None)
        real, number = self.known[name]
        return io.BytesIO(json.dumps({"name": real, "id": number.replace("-", "")}).encode())

    def file(self, name):
        with open(os.path.join(self.dir, name), encoding="utf-8") as f:
            return json.load(f)

    def test_stopped(self):
        s = self.make("minecraft")
        spec, path = self.spec(s, "whitelist")
        self.assertEqual(playerlists.save(s, spec, path, ["alex", "sam", "ALEX", ""]), ["Alex", "Sam"])
        self.assertEqual(self.file("whitelist.json"), [{"uuid": ALEX, "name": "Alex"}, {"uuid": SAM, "name": "Sam"}])
        self.assertEqual(playerlists.save(s, spec, path, ["Sam"]), ["Sam"])
        self.assertEqual(len(os.listdir(s.backups)), 1)
        with self.assertRaisesRegex(playerlists.ListError, "no Minecraft account called Nobody"):
            playerlists.save(s, spec, path, ["Sam", "Nobody"])
        with self.assertRaisesRegex(playerlists.ListError, "isn't a Minecraft name"):
            playerlists.save(s, spec, path, ["Sam", "a b; stop"])
        self.assertEqual(playerlists.read(path, spec), ["Sam"])

    def test_admins_and_bans(self):
        s = self.make("minecraft")
        with open(os.path.join(self.dir, "ops.json"), "w") as f:
            json.dump([{"uuid": SAM, "name": "Sam", "level": 1, "bypassesPlayerLimit": True}], f)
        spec, path = self.spec(s, "admins")
        playerlists.save(s, spec, path, ["Sam", "Alex"])
        self.assertEqual(self.file("ops.json"), [{"uuid": SAM, "name": "Sam", "level": 1, "bypassesPlayerLimit": True},
                                                 {"uuid": ALEX, "name": "Alex", "level": 3, "bypassesPlayerLimit": False}])
        spec, path = self.spec(s, "banned")
        playerlists.save(s, spec, path, ["Sam"])
        self.assertRegex(self.file("banned-players.json")[0]["created"], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{4}$")

    def test_without_accounts(self):
        with open(os.path.join(self.dir, "server.properties"), "w") as f:
            f.write("online-mode=false\n")
        s = self.make("minecraft")
        spec, path = self.spec(s, "whitelist")
        playerlists.save(s, spec, path, ["Notch"])
        self.assertEqual(self.file("whitelist.json")[0]["uuid"], "b50ad385-829d-3141-a216-7e7d7539ba7f")

    def test_running(self):
        s, said = self.make("minecraft", True), []
        spec, path = self.spec(s, "whitelist")
        with open(path, "w") as f:
            json.dump([{"uuid": SAM, "name": "Sam"}], f)

        def run(_, text):
            said.append(text)
            if text == "whitelist add alex":
                with open(path, "w") as f:
                    json.dump([{"uuid": ALEX, "name": "Alex"}], f)
            return "That player does not exist" if "Nobody" in text else ""
        with mock.patch.object(remote, "run", run):
            self.assertEqual(playerlists.save(s, spec, path, ["alex"]), ["Alex"])
            self.assertEqual(said, ["whitelist add alex", "whitelist remove Sam"])
            with self.assertRaisesRegex(playerlists.ListError, "does not exist"):
                playerlists.save(s, spec, path, ["Alex", "Nobody"])
        with self.assertRaisesRegex(playerlists.ListError, "stop the server first"):  # its RCON is off
            playerlists.save(s, spec, path, [])

    def test_no_commands_through_a_name(self):
        s = self.make("minecraft", True)
        spec, path = self.spec(s, "whitelist")
        with mock.patch.object(remote, "run") as run, self.assertRaises(playerlists.ListError):
            playerlists.save(s, spec, path, ["Alex\u2028stop now"])
        run.assert_not_called()

    def test_switch(self):
        s = self.make("minecraft")
        spec, _ = self.spec(s, "whitelist")
        self.assertFalse(playerlists.is_on(s, spec))
        playerlists.turn(s, spec, True)
        self.assertTrue(playerlists.is_on(s, spec))
        with open(os.path.join(self.dir, "server.properties")) as f:
            self.assertIn("motd=x\nwhite-list=true\n", f.read())
        self.running = True
        with mock.patch.object(remote, "run") as run:
            playerlists.turn(s, spec, False)
        run.assert_called_once_with(s, "whitelist off")
        self.assertFalse(playerlists.is_on(s, spec))

    def test_damaged(self):
        s = self.make("minecraft")
        spec, path = self.spec(s, "admins")
        with open(path, "w") as f:
            f.write("[{")
        with self.assertRaises(playerlists.ListError):
            playerlists.save(s, spec, path, ["Alex"])
        with open(path) as f:
            self.assertEqual(f.read(), "[{")

    def test_tab(self):
        s = self.make("minecraft")
        win = mock.Mock(job=None, download=None)
        tab = server_tabs.PlayersTab(win, s, mock.Mock(snap=None))
        spec, path, edit, save = tab.lists[0]
        self.assertFalse(save.isEnabled())
        edit.setPlainText("alex")
        self.assertTrue(save.isEnabled() and tab.unsaved())
        save.click()
        self.assertFalse(save.isEnabled())
        for _ in range(100):
            if not tab.saving:
                break
            QtTest.QTest.qWait(20)
        self.assertEqual(edit.toPlainText(), "Alex")
        self.assertFalse(tab.unsaved())
        win.ask.assert_not_called()


class SevenDays(Case):
    def setUp(self):
        super().setUp()
        self.s = self.make("7_days_to_die")
        self.path = os.path.join(self.dir, "serveradmin.xml")
        p = mock.patch.object(playerlists.backups, "usual_folders", lambda _: [self.dir])
        p.start()
        self.addCleanup(p.stop)
        with open(self.path, "w", encoding="utf-8", newline="") as f:
            f.write(XML)

    def text(self):
        with open(self.path, encoding="utf-8", newline="") as f:
            return f.read()

    def test_admins(self):
        spec, path = self.spec(self.s, "admins")
        have = playerlists.read(path, spec)
        self.assertEqual(have, ["76561198000000001  # Alex & co, level 0", "0002aaaabbbbccccddddeeeeffff0000  # Sam, level 90"])
        playerlists.save(self.s, spec, path, have + ["76561198000000002"])
        self.assertEqual(self.text(), XML.replace('level="90" />\r\n', 'level="90" />\r\n    <user platform="Steam" userid="76561198000000002" '
                                                  'permission_level="0" />\r\n'))
        playerlists.save(self.s, spec, path, have)
        self.assertEqual(self.text(), XML)
        playerlists.save(self.s, spec, path, have[1:])
        self.assertNotIn("Alex", self.text())
        self.assertIn('name="Example"', self.text())  # what's in a comment stays

    def test_whitelist(self):
        spec, path = self.spec(self.s, "whitelist")
        self.assertEqual(playerlists.read(path, spec), [])
        playerlists.save(self.s, spec, path, ["0002AAAABBBBCCCCDDDDEEEEFFFF0001"])
        self.assertIn('    <user platform="EOS" userid="0002AAAABBBBCCCCDDDDEEEEFFFF0001" />\r\n  </whitelist>', self.text())
        self.assertEqual(len(playerlists.read(*reversed(self.spec(self.s, "admins")))), 2)
        with self.assertRaises(playerlists.ListError):
            playerlists.save(self.s, spec, path, ["Bob"])

    def test_empty_part_and_no_file(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("<adminTools>\n  <whitelist />\n</adminTools>\n")
        spec, path = self.spec(self.s, "whitelist")
        playerlists.save(self.s, spec, path, ["76561198000000002"])
        self.assertEqual(playerlists.read(path, spec), ["76561198000000002"])
        os.remove(path)
        with self.assertRaisesRegex(playerlists.ListError, "Start the server once"):
            playerlists.save(self.s, spec, path, ["76561198000000002"])


class Others(Case):
    def test_factorio(self):
        s = self.make("factorio")
        spec, path = self.spec(s, "admins")
        playerlists.save(s, spec, path, ["Alex", "sam_1"])
        with open(path) as f:
            self.assertEqual(json.load(f), ["Alex", "sam_1"])
        self.assertEqual(playerlists.save(s, spec, path, ["sam_1"]), ["sam_1"])

    def test_ark(self):
        s = self.make("ark_survival_ascended")
        spec, path = self.spec(s, "admins")
        playerlists.save(s, spec, path, ["0002aaaabbbbccccddddeeeeffff0000"])
        self.assertEqual(playerlists.read(path, spec), ["0002aaaabbbbccccddddeeeeffff0000"])


if __name__ == "__main__":
    unittest.main()
