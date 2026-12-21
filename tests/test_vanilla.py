"""Updating vanilla Minecraft servers to newer releases from Mojang."""
import hashlib
import io
import json
import os
import zipfile
from unittest import mock

from PyQt5 import QtWidgets as W

from manager import alerts, auto_update, java, minecraft_new, paper, settings, vanilla
from tests.test_minecraft import Case
from tests.test_paper import Response, jar as paper_jar

APP = W.QApplication.instance() or W.QApplication([])
RELEASES = [("26.4.1", "https://piston-meta.mojang.com/26.4.1.json"), ("26.4", "https://piston-meta.mojang.com/26.4.json"),
            ("1.21.9", "https://piston-meta.mojang.com/1.21.9.json")]


def server_jar(version, bundled=True, filler=b""):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("version.json", json.dumps({"id": version}))
        if bundled:
            z.writestr("META-INF/versions.list", f"ab\t{version}\t{version}/server-{version}.jar\n")
            z.writestr("META-INF/main-class", "net.minecraft.server.Main")
        else:
            z.writestr("net/minecraft/server/Main.class", b"")
        z.writestr("filler", filler)
    return out.getvalue()


class Vanilla(Case):
    def setUp(self):
        super().setUp()
        self.put("minecraft_server.1.21.9.jar", server_jar("1.21.9"))
        self.put("start.bat", "java -Xmx2048M -Xms2048M -jar minecraft_server.1.21.9.jar nogui\n")
        self.s = self.server()
        self.s.backup_first = mock.Mock()
        self.s.while_stopped = lambda work, report: work()
        self.new = server_jar("26.4.1", filler=b"new")
        for where, name, value in ((paper, "java_version", lambda s: 25),
                                   (minecraft_new, "vanilla_download", self.details)):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)

    def details(self, url, data=None):
        data = data or self.new
        return {"url": "https://piston-data.mojang.com/v1/objects/x/server.jar", "sha1": hashlib.sha1(data).hexdigest(),
                "size": len(data), "java": 25}

    def serve(self, data):
        return mock.patch.object(minecraft_new.urllib.request, "urlopen", lambda r, timeout: Response(data, r.full_url))

    def test_finds_mojangs_jar_only(self):
        self.assertEqual(vanilla.installed(self.s), {"jar": os.path.join(self.top, "minecraft_server.1.21.9.jar"),
                                                     "version": "1.21.9", "build": None})
        self.put("old.jar", server_jar("1.16.5", bundled=False))
        self.put("start.bat", "java -jar old.jar nogui\n")
        self.assertEqual(vanilla.installed(self.s)["version"], "1.16.5")
        self.put("paper-26.2-112.jar", paper_jar("26.2"))
        self.put("start.bat", "java -jar paper-26.2-112.jar nogui\n")
        self.assertIsNone(vanilla.installed(self.s))
        self.assertTrue(paper.is_paper(self.s))
        self.put("start.bat", "java @user_jvm_args.txt\n")
        self.assertFalse(vanilla.is_vanilla(self.s))

    def test_newer(self):
        have = vanilla.installed(self.s)
        self.assertEqual([v for v, _ in vanilla.newer(have, RELEASES)], ["26.4.1", "26.4"])
        self.assertEqual(vanilla.newer({"version": "26.4.1"}, RELEASES), [])
        self.assertEqual([v for v, _ in vanilla.newer({"version": "26w14a"}, RELEASES)], ["26.4.1"])  # a snapshot

    def test_update_and_go_back(self):
        with self.serve(self.new):
            vanilla.update(self.s, "26.4.1", RELEASES[0][1], lambda _: None)
        self.s.backup_first.assert_called_once()
        self.assertEqual(self.get("start.bat"), "java -Xmx2048M -Xms2048M -jar minecraft_server.26.4.1.jar nogui\n")
        self.assertEqual(vanilla.installed(self.s)["version"], "26.4.1")
        self.assertEqual(vanilla.previous(self.s), ("minecraft_server.1.21.9.jar", "1.21.9", None))
        vanilla.go_back(self.s, lambda _: None)
        self.assertIn("-jar minecraft_server.1.21.9.jar", self.get("start.bat"))
        self.assertTrue(self.there("minecraft_server.26.4.1.jar"))  # kept: it's the one before now
        with self.serve(b"never asked"):
            vanilla.update(self.s, "26.4.1", RELEASES[0][1], lambda _: None)  # already there and checked: not downloaded
        self.assertEqual(vanilla.installed(self.s)["version"], "26.4.1")

    def test_update_changes_a_java_that_is_too_old(self):
        with mock.patch.object(paper, "java_version", return_value=8), mock.patch.object(java, "pick", return_value=r"C:\Java 25\java.exe"), \
                self.serve(self.new):
            vanilla.update(self.s, "26.4.1", RELEASES[0][1], lambda _: None)
        self.assertEqual(self.get("start.bat"), '"C:\\Java 25\\java.exe" -Xmx2048M -Xms2048M -jar minecraft_server.26.4.1.jar nogui\n')

    def test_nothing_changes_when_it_fails(self):
        with self.serve(b"tampered"), self.assertRaisesRegex(vanilla.ServerError, "checksum"):
            vanilla.update(self.s, "26.4.1", RELEASES[0][1], lambda _: None)
        with mock.patch.object(paper, "java_version", return_value=21), mock.patch.object(java, "pick", return_value=None), \
                self.assertRaisesRegex(vanilla.VanillaError, "needs Java 25 or newer, but the start script runs Java 21"):
            vanilla.update(self.s, "26.4.1", RELEASES[0][1], lambda _: None)
        self.s.backup_first.side_effect = vanilla.ServerError("disk full")
        with self.serve(self.new), self.assertRaisesRegex(vanilla.ServerError, "disk full"):
            vanilla.update(self.s, "26.4.1", RELEASES[0][1], lambda _: None)
        self.assertIn("-jar minecraft_server.1.21.9.jar", self.get("start.bat"))
        with self.assertRaisesRegex(vanilla.VanillaError, "already on"):
            vanilla.update(self.s, "1.21.9", RELEASES[2][1], lambda _: None)

    def test_scheduled_updates_go_to_the_newest_release(self):
        for where, name, value in ((auto_update, "HISTORY", os.path.join(self.dir, "history.txt")),
                                   (auto_update, "_allowed", lambda s: None), (alerts, "send", mock.Mock())):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        settings.put("schedule", {"on": True, "wait": False, "servers": ["minecraft"]})
        self.assertTrue(auto_update.can_schedule(self.s))
        with mock.patch.object(auto_update, "load_servers", return_value=([self.s], [])), \
                mock.patch.object(vanilla, "releases", return_value=RELEASES), self.serve(self.new):
            self.assertEqual(auto_update.run_scheduled(), 0)
            self.assertEqual(auto_update.run_scheduled(), 0)  # nothing new the second time
        self.assertEqual([line[18:] for line in auto_update.history()],
                         ["Mine: Minecraft updated from 1.21.9 to 26.4.1.", "Checked for updates. Nothing new."])

    def test_tab_and_game_updates_row(self):
        from manager import updates_page, vanilla_tab
        win = mock.Mock(job=None, download=None, servers=[self.s])
        tab = vanilla_tab.VanillaTab(win, self.s, mock.Mock(snap=None))
        self.assertIn("Minecraft 1.21.9", tab.have.text())
        self.assertFalse(tab.update_b.isEnabled())
        tab.seen, tab.found = True, RELEASES
        tab.refresh()
        self.assertEqual([tab.versions.itemData(i)[0] for i in range(tab.versions.count())], ["26.4.1", "26.4"])
        self.assertTrue(tab.update_b.isEnabled())
        page = updates_page.UpdatesPage(win)
        page.servers = lambda: [self.s]
        page.latest["minecraft"] = "26.4.1"
        page.refresh()
        self.assertEqual([page.table.item(0, c).text() for c in range(4)], ["Mine", "1.21.9", "26.4.1", "New Minecraft release"])
