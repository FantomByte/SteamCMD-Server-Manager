"""Updating Paper Minecraft servers from PaperMC."""
import hashlib
import io
import json
import os
import zipfile
from unittest import mock

from PyQt5 import QtWidgets as W

from manager import alerts, auto_update, java, paper, settings
from tests.test_minecraft import Case

APP = W.QApplication.instance() or W.QApplication([])
URL = "https://fill-data.papermc.io/v1/objects/{}/paper-{}-{}.jar"


REAL_JAVA_VERSION = paper.java_version


def jar(version, filler=b""):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("version.json", json.dumps({"id": version}))
        z.writestr("META-INF/versions.list", f"ab\t{version}\t{version}/paper-{version}.jar\n")
        z.writestr("filler", filler)
    return out.getvalue()


def build(version, number, data, channel="STABLE"):
    sha = hashlib.sha256(data).hexdigest()
    return paper.Build(version, number, channel, f"paper-{version}-{number}.jar", URL.format(sha, version, number), sha, len(data))


class Response(io.BytesIO):
    def __init__(self, data, url):
        super().__init__(data)
        self.url = url

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class Paper(Case):
    def setUp(self):
        super().setUp()
        self.put("paper-26.2-112.jar", jar("26.2"))
        self.put("start.bat", "java -Xmx2048M -Xms2048M -jar paper-26.2-112.jar nogui\r\npause\r\n")
        self.s = self.server()
        self.s.backup_first = mock.Mock()
        self.s.while_stopped = lambda work, report: work()
        self.new = jar("26.2", b"new")
        self.b = build("26.2", 135, self.new)
        for where, name, value in ((paper, "about", lambda v: {"supported": True, "end": "", "java": 25}),
                                   (paper, "java_version", lambda s: 25)):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)

    def serve(self, data, url=None):
        return mock.patch.object(paper.urllib.request, "urlopen", lambda r, timeout: Response(data, url or r.full_url))

    def test_finds_the_jar_the_script_runs(self):
        self.assertEqual(paper.installed(self.s), {"jar": os.path.join(self.top, "paper-26.2-112.jar"), "version": "26.2",
                                                   "build": 112})
        self.put("start.bat", "java -jar server.jar nogui\n")
        self.put("server.jar", b"not a zip")
        self.assertIsNone(paper.installed(self.s))  # vanilla
        self.put("start.bat", "java @user_jvm_args.txt\n")
        self.assertFalse(paper.is_paper(self.s))  # a mod loader

    def test_newer(self):
        have = paper.installed(self.s)
        self.assertTrue(paper.is_newer(have, self.b))
        self.assertFalse(paper.is_newer(have, self.b._replace(build=112)))
        self.assertFalse(paper.is_newer(have, None))
        self.assertTrue(paper.is_newer(have, build("26.3", 1, b"")))

    def test_api_answers(self):
        answers = {"": {"versions": {"26.4": ["26.4.1", "26.4-rc-1"], "26.2": ["26.2"], "1.21": ["1.21.11", "1.21.9"]}},
                   "versions/26.4.1/builds": [{"id": 81, "channel": "ALPHA", "downloads": {"server:default": {
                       "name": "paper-26.4.1-81.jar", "url": URL.format("a" * 64, "26.4.1", 81), "checksums": {"sha256": "a" * 64}}}}],
                   "versions/26.2/builds": [{"id": 135, "channel": "STABLE", "downloads": {"server:default": {
                       "name": "paper-26.2-135.jar", "url": URL.format("b" * 64, "26.2", 135), "checksums": {"sha256": "b" * 64},
                       "size": 5}}}]}
        with mock.patch.object(paper, "_ask", side_effect=lambda path: answers[path]):
            self.assertEqual(paper.versions(), ["26.4.1", "26.2", "1.21.11", "1.21.9"])
            self.assertIsNone(paper.latest("26.4.1"))  # only test builds
            self.assertEqual(paper.latest("26.2").build, 135)
            self.assertEqual(paper.newer_versions("1.21.11"), [paper.latest("26.2")])

    def test_api_addresses(self):
        asked = []
        with mock.patch.object(paper.urllib.request, "urlopen",
                               lambda r, timeout: asked.append(r.full_url) or Response(b'{"versions": {}}', r.full_url)):
            paper.versions()
            paper._ask("versions/26.2/builds")
        self.assertEqual(asked, ["https://fill.papermc.io/v3/projects/paper",
                                 "https://fill.papermc.io/v3/projects/paper/versions/26.2/builds"])

    def test_update_downloads_checks_and_points_the_script(self):
        with self.serve(self.new):
            paper.update(self.s, self.b, lambda _: None)
        self.s.backup_first.assert_called_once()
        self.assertEqual(self.get("start.bat"), "java -Xmx2048M -Xms2048M -jar paper-26.2-135.jar nogui\r\npause\r\n")
        self.assertEqual(paper.installed(self.s)["build"], 135)
        self.assertTrue(self.there("paper-26.2-112.jar"))  # kept to go back to
        self.assertEqual(paper.previous(self.s), ("paper-26.2-112.jar", "26.2", 112))
        paper.go_back(self.s, lambda _: None)
        self.assertIn("-jar paper-26.2-112.jar", self.get("start.bat"))
        self.assertEqual(paper.installed(self.s)["build"], 112)
        self.assertIsNone(paper.previous(self.s))

    def test_old_downloads_are_tidied_but_not_your_own_jar(self):
        third = jar("26.2", b"third")
        with self.serve(self.new):
            paper.update(self.s, self.b, lambda _: None)
        with self.serve(third):
            paper.update(self.s, build("26.2", 136, third), lambda _: None)
        self.assertTrue(self.there("paper-26.2-135.jar"))  # the one before
        self.assertTrue(self.there("paper-26.2-112.jar"))  # yours
        fourth = jar("26.2", b"fourth")
        with self.serve(fourth):
            paper.update(self.s, build("26.2", 137, fourth), lambda _: None)
        self.assertFalse(self.there("paper-26.2-135.jar"))
        self.assertTrue(self.there("paper-26.2-112.jar"))

    def test_a_bad_download_changes_nothing(self):
        with self.serve(b"tampered"), self.assertRaisesRegex(paper.PaperError, "checksum"):
            paper.update(self.s, self.b, lambda _: None)
        with self.serve(self.new, "https://elsewhere.example/x.jar"), self.assertRaisesRegex(paper.PaperError, "other than"):
            paper.update(self.s, self.b, lambda _: None)
        with self.assertRaisesRegex(paper.PaperError, "other than"):
            paper.update(self.s, self.b._replace(url="http://fill-data.papermc.io/x.jar"), lambda _: None)
        with self.assertRaisesRegex(paper.PaperError, "no checksum"):
            paper.update(self.s, self.b._replace(sha256=""), lambda _: None)
        self.assertIn("paper-26.2-112.jar", self.get("start.bat"))
        self.assertEqual(sorted(f for f in os.listdir(self.top) if f.endswith((".jar", ".part"))), ["paper-26.2-112.jar"])
        self.s.backup_first.assert_not_called()

    def test_no_update_if_the_backup_fails(self):
        self.s.backup_first.side_effect = paper.ServerError("disk full")
        with self.serve(self.new), self.assertRaisesRegex(paper.ServerError, "disk full"):
            paper.update(self.s, self.b, lambda _: None)
        self.assertIn("paper-26.2-112.jar", self.get("start.bat"))

    def test_needs_new_enough_java(self):
        with mock.patch.object(paper, "java_version", return_value=21), mock.patch.object(java, "pick", return_value=None), \
                self.assertRaisesRegex(paper.PaperError, "needs Java 25 or newer, but the start script runs Java 21"):
            paper.update(self.s, self.b, lambda _: None)
        self.assertEqual(os.listdir(self.top).count("paper-26.2-135.jar"), 0)

    def javas(self, **found):
        """Javas on the PC, by the name of their folder. The first is the one on the PATH."""
        paths = {n: self.put(os.path.join(n, "bin", "java.exe"), "", os.path.join(self.dir, "Program Files")) for n in found}
        majors = {os.path.normcase(paths[n]): major for n, major in found.items()}
        temurin = [java.Java("JDK", major, (major, 0, 0, 0, 0), os.path.dirname(os.path.dirname(paths[n]))) for n, major in found.items()]
        first = next(iter(paths.values()))
        env = mock.patch.dict(os.environ, {"PATH": os.path.dirname(first)})
        env.start()
        self.addCleanup(env.stop)

        def run(args, **_):
            major = majors[os.path.normcase(args[0])]
            return mock.Mock(stdout=b"", stderr=f'openjdk version "{"1.8.0_511" if major == 8 else major}"'.encode())
        for where, name, value in ((java, "installed", lambda: temurin[1:]), (paper.shutil, "which", lambda n: first),
                                   (paper.subprocess, "run", run), (paper, "java_version", REAL_JAVA_VERSION)):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        return paths

    def test_a_script_on_an_old_java_gets_one_that_is_installed(self):
        found, lines = self.javas(old=8, middle=21, new=25, newest=26), []
        with self.serve(self.new):
            paper.update(self.s, self.b, lines.append)
        self.assertEqual(self.get("start.bat"), f'"{found["new"]}" -Xmx2048M -Xms2048M -jar paper-26.2-135.jar nogui\r\npause\r\n')
        self.assertTrue(any(found["new"] in x for x in lines))
        self.assertEqual(paper.java_version(self.s), 25)

    def test_going_back(self):
        found = self.javas(old=21, new=25)
        for needed, runs in ((21, "java"), (25, f'"{found["new"]}"')):  # what it was, unless that was never enough
            self.put("start.bat", "@java -Xmx2G -jar paper-26.2-112.jar nogui\n")
            with self.serve(self.new):
                paper.update(self.s, self.b, lambda _: None)
            with mock.patch.object(java, "needed_for", return_value=needed):
                paper.go_back(self.s, lambda _: None)
            self.assertEqual(self.get("start.bat"), f"@{runs} -Xmx2G -jar paper-26.2-112.jar nogui\n")
        self.assertNotIn("java", paper._marks(self.s))

    def test_a_script_the_app_cannot_change(self):
        found = self.javas(old=8, new=25)
        self.put("start.bat", 'set J=java\n"%J%" -jar paper-26.2-112.jar nogui\n')
        with self.assertRaisesRegex(paper.PaperError, "can't change") as e:
            paper.update(self.s, self.b, lambda _: None)
        self.assertIn(found["new"], str(e.exception))
        self.assertFalse(self.there("paper-26.2-135.jar"))

    def test_reads_the_java_a_script_names(self):
        found = self.javas(old=8, new=25)
        for line, major in ((f'"{found["new"]}" -jar paper-26.2-112.jar', 25), (f'call "{found["new"][:-4]}" -Xmx2G -jar paper-26.2-112.jar', 25),
                            ("java -jar paper-26.2-112.jar", 8), ("java @user_jvm_args.txt @libraries/x/win_args.txt", 8)):
            self.put("start.bat", f"@echo off\n{line} nogui\n")
            self.assertEqual(paper.java_version(self.s), major, line)

    def test_starting_gives_the_script_a_java_that_fits(self):
        found = self.javas(old=8, middle=21, new=25)
        env = self.s.environment()  # Minecraft 26.2
        self.assertTrue(env["PATH"].startswith(os.path.dirname(found["new"]) + ";"))
        self.put("start.bat", "java -jar other.jar\n")
        self.assertIsNone(self.s.environment())  # nothing known about it

    def test_scheduled_updates_stay_on_the_same_version(self):
        for where, name, value in ((auto_update, "HISTORY", os.path.join(self.dir, "history.txt")),
                                   (auto_update, "_allowed", lambda s: None), (alerts, "send", mock.Mock())):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        settings.put("schedule", {"on": True, "wait": False, "servers": ["minecraft"]})
        self.assertTrue(auto_update.can_schedule(self.s))
        with mock.patch.object(auto_update, "load_servers", return_value=([self.s], [])), \
                mock.patch.object(paper, "latest", return_value=self.b) as latest, self.serve(self.new):
            self.assertEqual(auto_update.run_scheduled(), 0)
        latest.assert_called_once_with("26.2")
        self.assertEqual([line[18:] for line in auto_update.history()],
                         ["Mine: Paper updated from 26.2 build 112 to 26.2 build 135."])

    def test_tab(self):
        from manager import paper_tab
        win = mock.Mock(job=None, download=None)
        page = mock.Mock(snap=None)
        tab = paper_tab.PaperTab(win, self.s, page)
        self.assertIn("Minecraft 26.2, build 112", tab.have.text())
        self.assertFalse(tab.update_b.isEnabled())
        tab.seen, tab.newest, tab.newer = True, self.b, [build("26.3", 277, b"x")]
        tab.info = {"supported": False, "end": "2026-11-03", "java": 25}
        tab.refresh()
        self.assertTrue(tab.update_b.isEnabled() and tab.move_b.isEnabled())
        self.assertIn("stopped supporting this Minecraft version on 2026-11-03", tab.support.text())
        self.assertEqual(tab.versions.currentData().version, "26.3")

    def test_paper_row_on_game_updates(self):
        from manager import updates_page
        win = mock.Mock(job=None, download=None, servers=[self.s])
        page = updates_page.UpdatesPage(win)
        page.servers = lambda: [self.s]
        page.latest["minecraft"] = "26.2 build 135"
        page.refresh()
        row = [page.table.item(0, c).text() for c in range(4)]
        self.assertEqual(row, ["Mine", "26.2 build 112", "26.2 build 135", "Paper update available"])
