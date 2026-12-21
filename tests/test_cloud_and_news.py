"""Encrypted backups to the cloud, and alerts for updates to install yourself. No storage or website is used."""
import datetime
import io
import json
import os
import sys
import time
import unittest
import zipfile
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PyQt5 import QtWidgets as W  # noqa: E402
from manager import alerts, backups, cloud, java, loaders, minecraft_new, news, settings, status, transfer  # noqa: E402
from tests import test_backups, test_history_care as base  # noqa: E402

app = W.QApplication.instance() or W.QApplication([])
KEYS = {"account": "id-1", "key": "very-secret", "bucket": "my-backups"}


class Case(base.Case):
    def setUp(self):
        super().setUp()
        self.store = os.path.join(self.dir, "store")
        os.makedirs(self.store)
        fake = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_rclone.py"), self.store]
        self.sent = []
        for target, name, value in ((cloud, "SECRETS", os.path.join(self.dir, "secrets")), (cloud, "TOOL", sys.executable),
                                    (cloud, "STATE", os.path.join(self.dir, "cloud.json")), (cloud, "_program", lambda: fake),
                                    (backups, "ROOT", os.path.join(self.dir, "backups")), (news, "TOLD", os.path.join(self.dir, "told.json")),
                                    (alerts, "send", lambda *a: self.sent.append(a) or True)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        saves = os.path.join(self.dir, "saves")
        os.makedirs(saves)
        with open(os.path.join(saves, "world.db"), "w") as f:
            f.write("a world")
        self.s = test_backups.FakeServer(os.path.join(self.dir, "server"), [{"path": saves}])
        self.key = cloud.new_key()

    def join(self, **more):
        cloud.connect({"kind": "b2", "place": "", **more}, KEYS, self.key, lambda _: None)

    def backup(self, day, hour=5):
        with mock.patch.object(backups, "datetime") as dt:
            dt.datetime.now.return_value = datetime.datetime(2026, 1, day, hour)
            dt.datetime.strptime = datetime.datetime.strptime
            return backups.make(self.s, "every few hours")

    def calls(self):
        with open(os.path.join(self.store, "calls.txt"), encoding="utf-8") as f:
            return f.read()


class Cloud(Case):
    def test_connect(self):
        self.join()
        p = cloud.plan()
        self.assertEqual((p["on"], p["place"], p["bucket"]), (True, "Game server backups", "my-backups"))
        self.assertEqual(cloud.key(), self.key)
        self.assertTrue(status.wanted())
        self.assertEqual(self.ops[0]["op"], "schedule")
        self.assertNotIn("very-secret", self.calls())  # other programs can see a program's arguments
        self.assertNotIn(self.key, self.calls())
        self.assertNotIn("very-secret", json.dumps(settings.load()))
        self.assertNotIn("cloud", transfer.pack()["settings"])

    def test_explains(self):
        for said, words in ((["ERROR : a", "NOTICE: Failed: StatusCode: 403, RequestID: 1, api error SignatureDoesNotMatch: The"], "keys"),
                            (["CRITICAL: failed to authorize account: (401 bad_auth_token)"], "keys"),
                            (["CRITICAL: failed to authorize account: failed to authenticate: dial tcp: lookup x: no such host"], "reached"),
                            (["NOTICE: api error NoSuchBucket: The specified bucket does not exist"], "no bucket"),
                            (["Failed to copyto: failed to authenticate decrypted block - bad password?"], "damaged"),
                            (["NOTICE: Failed to copyto: RequestID: 1, HostID: 2, storage is full", ""], "copyto: storage is full")):
            self.assertIn(words, cloud._explain(said))
        self.assertEqual(cloud._explain([]), "")

    def test_a_stopped_upload_isnt_a_failure(self):
        self.join()
        self.backup(5)
        with mock.patch.object(cloud, "send", side_effect=cloud.Stopped("x")):
            self.assertEqual(cloud.look([self.s]), [])
        self.assertEqual(cloud.state(), {})
        self.assertIsNotNone(cloud.due(self.s))

    def test_wrong_things_change_nothing(self):
        for kind, values, key in (("b2", {**KEYS, "key": ""}, self.key), ("b2", {**KEYS, "key": "a\nb = c"}, self.key),
                                  ("b2", KEYS, "ABC"), ("s3", {"endpoint": "x y", "access_key_id": "a", "secret_access_key": "b",
                                                                "bucket": "abc"}, self.key)):
            with self.assertRaises(cloud.CloudError):
                cloud.connect({"kind": kind}, values, key, lambda _: None)
        for place in ("../x", "a:b"):
            with self.assertRaises(cloud.CloudError):
                self.join(place=place)
        open(os.path.join(self.store, "offline"), "w").close()
        with self.assertRaisesRegex(cloud.CloudError, "be reached"):
            self.join()
        self.assertFalse(cloud.plan()["on"])
        self.assertEqual(os.listdir(cloud.SECRETS), [])

    def test_another_key(self):
        self.join()
        with self.assertRaisesRegex(cloud.CloudError, "can't open"):
            cloud.connect({"kind": "b2", "place": ""}, KEYS, cloud.new_key(), lambda _: None)
        self.assertEqual(cloud.key(), self.key)
        self.key = self.key.lower().replace("-", " ")  # typed another way
        self.join()

    def test_sign_in(self):
        cloud.connect({"kind": "onedrive", "place": "Mine"}, {}, self.key, lambda _: None)
        self.assertIn('"config", "create", "store", "onedrive"', self.calls())
        self.assertTrue(cloud.plan()["on"])

    def test_send_and_get_back(self):
        self.join()
        self.backup(1)
        path = self.backup(2)
        self.assertEqual(cloud.look([self.s]), [])
        self.assertEqual([b["path"] for b in cloud.listing(self.s)], [os.path.basename(path)])
        os.remove(path)
        self.assertEqual(cloud.download(self.s, os.path.basename(path), lambda _: None), path)
        self.assertGreater(backups.check(path) or 1, 0)
        with self.assertRaises(cloud.CloudError):
            cloud.download(self.s, "..\\x.zip", lambda _: None)
        to = os.path.join(self.dir, "back.json")
        cloud.download_settings(to, lambda _: None)
        self.assertEqual(json.load(open(to, encoding="utf-8"))["kind"], transfer.KIND)

    def test_damaged_download(self):
        self.join()
        path = self.backup(1)
        cloud.look([self.s])
        os.remove(path)
        for folder, _, names in os.walk(self.store):
            for n in names:
                if n.endswith(".zip"):
                    open(os.path.join(folder, n), "w").write("not a zip")
        with self.assertRaises(Exception):
            cloud.download(self.s, os.path.basename(path), lambda _: None)
        self.assertEqual(os.listdir(os.path.dirname(path)), [])

    def test_when(self):
        self.join()
        self.assertIsNone(cloud.due(self.s))
        self.backup(1)
        self.assertIsNotNone(cloud.due(self.s))
        cloud.look([self.s])
        self.backup(1, 11)
        self.assertIsNone(cloud.due(self.s))
        cloud.save_rules({"hours": 0})
        self.assertIsNotNone(cloud.due(self.s))
        cloud.save_rules({"hours": 24})
        self.backup(2, 5)
        self.assertIsNotNone(cloud.due(self.s))

    def test_keeps_by_its_own_rules(self):
        self.join(hours=0, keep=2, daily=0, weekly=0)
        for day in (1, 2, 3):
            self.backup(day)
            cloud.look([self.s])
        self.assertEqual([b["made"].day for b in cloud.listing(self.s)], [3, 2])
        self.assertEqual(len(backups.backups(self.s)), 3)
        open(os.path.join(self.store, "keep"), "w").close()  # a key that may not delete
        self.backup(4)
        self.assertEqual(cloud.look([self.s]), [])
        self.assertIn("couldn't be deleted", cloud.state()["valheim"]["error"])
        self.assertIsNone(cloud.due(self.s))

    def test_failures(self):
        self.join()
        self.backup(1)
        off = os.path.join(self.store, "offline")
        open(off, "w").close()
        self.assertEqual(len(cloud.look([self.s])), 1)
        self.assertIsNone(cloud.due(self.s))  # not again right away
        later = time.time() + cloud.RETRY + 60
        for _ in range(4):
            cloud.look([self.s], now=later)
        self.assertEqual(len(self.sent), 1)  # one alert, after the third
        self.assertIn("still on this PC", self.sent[0][2])
        os.remove(off)
        self.assertEqual(cloud.look([self.s], now=later), [])
        self.assertEqual(cloud.state()["valheim"]["error"], "")

    def test_turn_off_keeps_the_key(self):
        self.join()
        cloud.turn_off()
        self.assertFalse(cloud.plan()["on"])
        self.assertEqual(os.listdir(cloud.SECRETS), ["cloud-recovery-key.txt"])
        self.assertEqual(cloud.key(), self.key)

    def test_takes_too_long(self):
        with mock.patch.object(cloud, "_program", lambda: [sys.executable, "-c", "import time; time.sleep(30)"]), \
                self.assertRaisesRegex(cloud.CloudError, "too long"):
            cloud._run(["x"], timeout=.5)

    def test_get_rclone(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("rclone-v1.80.0-windows-amd64/rclone.exe", b"program")
        import hashlib
        sha = hashlib.sha256(out.getvalue()).hexdigest()
        asset = {"name": "rclone-v1.80.0-windows-amd64.zip", "size": 5, "digest": "sha256:" + sha,
                 "browser_download_url": "https://github.com/rclone/rclone/releases/download/v1.80.0/rclone-v1.80.0-windows-amd64.zip"}
        tool = os.path.join(self.dir, "rclone", "rclone.exe")

        def serve(asset):
            def open_(request, timeout=0):
                return io.BytesIO(json.dumps({"assets": [asset]}).encode() if request.full_url == cloud.RELEASE else out.getvalue())
            return mock.patch.object(cloud.urllib.request, "urlopen", open_)
        with mock.patch.object(cloud, "TOOL", tool):
            for bad in ({**asset, "digest": "sha256:" + "0" * 64}, {**asset, "digest": None},
                        {**asset, "browser_download_url": "https://example.com/x.zip"}):
                with serve(bad), self.assertRaises((cloud.CloudError, minecraft_new.CreateError)):
                    cloud.install_tool(lambda _: None)
                self.assertFalse(os.path.exists(tool))
            with serve(asset):
                cloud.install_tool(lambda _: None)
            self.assertEqual(open(tool, "rb").read(), b"program")


class Page(Case):
    def test_page(self):
        from manager.cloud_page import CloudDialog, CloudPage
        win = mock.Mock(job=None, download=None, servers=[self.s])
        win.run_job = lambda title, work, report=None, done=None, **_: (work(lambda _: None), done and done())
        page = CloudPage(win)
        self.assertFalse(page.connect_b.isEnabled())
        for key, value in KEYS.items():
            page.fields["b2", key].setText(value)
        self.assertFalse(page.connect_b.isEnabled())
        page.kept.setChecked(True)
        self.assertTrue(page.connect_b.isEnabled())
        page.recovery.setText(self.key)
        self.assertFalse(page.kept.isChecked())  # another key has to be kept too
        page.kept.setChecked(True)
        page.connect_storage()
        self.assertTrue(cloud.plan()["on"])
        self.assertEqual(page.fields["b2", "key"].text(), "")
        self.assertIn("On.", page.state.text())
        self.backup(1)
        page.send_now()
        page.show_sent()
        self.assertEqual(page.table.item(0, 2).text(), "Sent")
        page.keep.setValue(9)
        self.assertTrue(page.save_b.isEnabled())
        page.save()
        self.assertEqual(cloud.plan()["keep"], 9)
        dialog = CloudDialog(None, self.s, cloud.listing(self.s))
        self.assertIsNone(dialog.chosen())
        dialog.list.setCurrentRow(0)
        self.assertTrue(dialog.chosen().endswith(".zip"))


class News(Case):
    def setUp(self):
        super().setUp()
        self.jdk = mock.Mock(major=21, kind="jdk", version=(21, 0, 11, 10), folder="C:\\Java21")
        self.mc = base.Fake("minecraft", "Machine Works")
        self.mc.d = {"engine": "minecraft"}
        self.new, self.builds = mock.Mock(version=(21, 0, 13, 1), label="21.0.13"), ["21.1.260", "21.1.250"]
        for target, name, value in ((java, "installed", lambda: [self.jdk]), (java, "latest", lambda *_: self.new),
                                    (java, "label", lambda v: "21.0.11"), (loaders, "builds", lambda *_: self.builds),
                                    (loaders, "installed", lambda _: {"loader": "neoforge", "minecraft": "1.21.1", "version": "21.1.250"})):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def look(self):
        return news.look([self.mc], alerts.send)

    def test_once_for_each_version(self):
        self.assertTrue(self.look())
        self.assertTrue(self.look())
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][0], "news")
        self.assertIn("Java 21 has an update: 21.0.13", self.sent[0][2])
        self.assertIn("Machine Works: NeoForge 21.1.260 is out", self.sent[0][2])
        self.builds = ["21.1.261"] + self.builds
        self.look()
        self.assertIn("21.1.261", self.sent[1][2])
        self.assertNotIn("Java", self.sent[1][2])

    def test_nothing_new_or_not_known(self):
        self.new.version, self.builds = self.jdk.version, ["21.1.250"]
        self.assertTrue(self.look())
        self.builds = None
        self.assertFalse(self.look())  # so it's tried again sooner
        self.assertEqual(self.sent, [])

    def test_not_sent_is_tried_again(self):
        news.look([self.mc], lambda *_: False)
        self.look()
        self.assertEqual(len(self.sent), 1)


class Chores(unittest.TestCase):
    def test_times(self):
        now, done = [0], []
        c = status.Chores(lambda: now[0])
        c.run("a", 100, lambda: done.append(1)).join()
        self.assertIsNone(c.run("a", 100, lambda: done.append(1)))
        now[0] = 100
        c.run("a", 100, lambda: False, 10).join()
        now[0] = 110
        c.run("a", 100, lambda: done.append(1), 10).join()
        self.assertEqual(len(done), 2)


if __name__ == "__main__":
    unittest.main()
