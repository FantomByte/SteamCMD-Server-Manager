"""Installing and updating Java. Nothing is downloaded or installed, and the PC's PATH isn't changed."""
import hashlib
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from manager import java, minecraft_new, services, steamcmd  # noqa: E402

LINK = "https://github.com/adoptium/temurin25-binaries/releases/download/jdk-25.0.5.1%2B2/OpenJDK25U-jre_x64_windows_hotspot_25.0.5.1_2.msi"


def answer(**more):
    return [{"version": {"openjdk_version": "25.0.5.1+2-LTS"},
             "binary": {"installer": {"link": LINK, "checksum": "AB" * 32, "size": 5, **more}}}]


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path, self.ops, self.fails, self.lines = "", [], None, []
        self.build = java.Build(java.numbers("25.0.5.1+2"), "25.0.5.1+2", LINK, "ab" * 32, 5)
        env = mock.patch.dict(os.environ, {"PATH": "", "JAVA_HOME": "", "ProgramW6432": self.dir})
        env.start()
        self.addCleanup(env.stop)
        for target, name, value in ((java, "_read_path", lambda root, key: (self.path if key == java.ENVIRONMENT else "", 2)),
                                    (java, "_write_path", self.write), (java, "latest", lambda major, kind="JRE": self.build),
                                    (java, "installed", lambda: self.have), (java, "users", lambda folder: self.used),
                                    (minecraft_new, "_download", lambda url, path, *a: open(path, "w").close()),
                                    (steamcmd, "check_signature", lambda *a: None), (services, "change", self.change)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.used, self.have = [], []

    def write(self, value, kind):
        self.path = value

    def make(self, name, version):
        folder = os.path.join(self.dir, name)
        os.makedirs(os.path.join(folder, "bin"), exist_ok=True)
        open(os.path.join(folder, "bin", "java.exe"), "w").close()
        with open(os.path.join(folder, "release"), "w") as f:
            f.write(f'IMPLEMENTOR="Eclipse Adoptium"\nJAVA_RUNTIME_VERSION="{version}-LTS"\n')
        v = java.numbers(version)
        return java.Java("JRE", v[0], v, folder)

    def on_path(self, *found):
        self.path = ";".join(j.folder + "\\bin" for j in found)
        os.environ["PATH"] = self.path

    def change(self, ops):
        self.ops += ops
        if self.fails:
            raise services.ServiceError(self.fails)
        for op in ops:
            if op["op"] == "java":
                self.assertTrue(os.path.isfile(op["msi"]))
                self.make(op["folder"], "25.0.5.1+2")
                if "FeatureEnvironment" in op["features"]:
                    self.path = op["folder"] + "\\bin;" + self.path


class Versions(Case):
    def test_numbers(self):
        order = ["21.0.13.1+2-LTS", "25.0.4+7-LTS", "25.0.4+10", "25.0.5+1", "25.0.5.1+2-LTS", "25.1"]
        self.assertEqual(sorted(order, key=java.numbers), order)
        self.assertEqual([java.label(java.numbers(v)) for v in order[:2]], ["21.0.13.1+2", "25.0.4+7"])
        self.assertEqual(java.numbers(""), ())

    def test_what_adoptium_says_is_checked(self):
        mock.patch.stopall()
        with mock.patch.object(java, "_get", return_value=answer()):
            self.assertEqual(java.latest(25).label, "25.0.5.1+2")
            with self.assertRaises(java.JavaError):
                java.latest(21)
        for bad in (answer(link="https://example.com/java.msi"), answer(link=LINK + "?x"), answer(checksum="x"), [], {}, [{}]):
            with mock.patch.object(java, "_get", return_value=bad), self.assertRaises(java.JavaError):
                java.latest(25)


class Choosing(Case):
    def test_what_minecraft_needs(self):
        for version, needed in (("1.12.2", 8), ("1.17.1", 16), ("1.20.4", 17), ("1.20.5", 21), ("1.21.11", 21), ("26.1", 25), ("26w14a", 0),
                                (None, 0)):
            self.assertEqual(java.needed_for(version), needed, version)

    def test_the_closest_that_is_new_enough(self):
        old, mid, new = self.make("old", "8.0.1+1"), self.make("mid", "21.0.1+1"), self.make("new", "25.0.1+1")
        self.have = [new, mid]
        self.on_path(old, new)
        exe = lambda j: os.path.join(j.folder, "bin", "java.exe")  # noqa: E731
        majors = {os.path.normcase(exe(j)): j.major for j in (old, mid, new)}
        with mock.patch.object(minecraft_new, "java_major", lambda p: majors[os.path.normcase(p)]):
            self.assertEqual([java.pick(n) for n in (8, 17, 21, 25, 26)], [exe(old), exe(mid), exe(mid), exe(new), None])
            self.assertEqual([java.program(n).lower() for n in (0, 8, 21, 26)], [p.lower() for p in (exe(old), exe(old), exe(mid), exe(old))])


class Installing(Case):
    def test_new(self):
        old = self.make("old", "21.0.11+10")
        self.on_path(old)
        java.install(25, self.lines.append)
        op = self.ops[0]
        self.assertEqual((op["folder"], op["keep_order"]), (os.path.join(self.dir, "Eclipse Adoptium", "jre-25"), False))
        self.assertIn("FeatureEnvironment", op["features"])
        self.assertFalse(os.path.exists(op["msi"]))
        self.assertTrue(java.current().lower().startswith(op["folder"].lower()))

    def test_there_already(self):
        self.have = [self.make("a", "25.0.4+7")]
        with self.assertRaisesRegex(java.JavaError, "already installed"):
            java.install(25, print)

    def test_a_bad_signature(self):
        with mock.patch.object(steamcmd, "check_signature", side_effect=steamcmd.SteamCmdError("not signed")), \
                self.assertRaisesRegex(java.JavaError, "not signed"):
            java.install(25, self.lines.append)
        self.assertEqual(self.ops, [])


class Updating(Case):
    def server(self, pid, name="Mod Club"):
        s = mock.Mock(d={"engine": "minecraft"})
        s.name, s.process.return_value.pid = name, pid
        return s

    def test_same_folder_and_only_its_servers_stop(self):
        j = self.make("jdk-25.0.4.7", "25.0.4+7")
        self.on_path(j)
        on, off = self.server(1), self.server(2)
        self.used = [mock.Mock(pid=1, info={"name": "java.exe"})]
        os.environ["JAVA_HOME"] = j.folder + "\\"
        java.update(j, [on, off], self.lines.append)
        self.assertEqual([c[0] for c in on.method_calls if c[0] != "process"], ["stop", "start"])
        off.stop.assert_not_called()
        self.assertEqual(self.ops[0]["folder"], j.folder)
        self.assertEqual(self.ops[0]["features"], ["FeatureMain", "FeatureEnvironment", "FeatureJarFileRunWith", "FeatureJavaHome"])

    def test_one_that_isnt_first_doesnt_take_over(self):
        new, old = self.make("a", "25.0.4+7"), self.make("b", "21.0.1+1")
        self.on_path(new, old)
        self.build = self.build._replace(version=java.numbers("25.0.5.1+2"))
        java.update(old, [], self.lines.append)
        self.assertEqual(self.ops[0]["features"], ["FeatureMain", "FeatureEnvironment"])
        self.ops.clear()
        self.on_path(new)
        java.update(old._replace(version=old.version), [], self.lines.append)
        self.assertEqual(self.ops[0]["features"], ["FeatureMain"])

    def test_servers_start_again_if_it_fails(self):
        j, s, self.fails = self.make("a", "25.0.4+7"), self.server(1), "It broke"
        self.used = [mock.Mock(pid=1, info={"name": "java.exe"})]
        with self.assertRaisesRegex(services.ServiceError, "It broke"):
            java.update(j, [s], self.lines.append)
        s.start.assert_called_once()

    def test_other_programs(self):
        j, s = self.make("a", "25.0.4+7"), self.server(1)
        self.used = [mock.Mock(pid=1, info={"name": "java.exe"}), mock.Mock(pid=9, info={"name": "javaw.exe"})]
        with self.assertRaisesRegex(java.JavaError, r"javaw.exe \(process 9\)"):
            java.update(j, [s], self.lines.append)
        s.stop.assert_not_called()

    def test_up_to_date(self):
        java.update(self.make("a", "25.0.5.1+2"), [], self.lines.append)
        self.assertEqual((self.ops, self.lines), ([], ["Java 25 is already up to date."]))


class Administrator(Case):
    def run_it(self, op, code=0, after=None):
        def run(command, **_):
            self.command = command
            self.path = after if after is not None else self.path
            return mock.Mock(returncode=code)
        with mock.patch.object(java.subprocess, "run", run):
            java.perform(op)

    def op(self, **more):
        with open(self.dir + "\\java.msi", "wb") as f:
            f.write(b"installer")
        return {"op": "java", "name": "Java 21", "msi": self.dir + "\\java.msi",
                "sha256": hashlib.sha256(b"installer").hexdigest(), "folder": "C:\\J\\21",
                "features": ["FeatureMain"], "keep_order": True, **more}

    def test_the_paths_order_is_put_back(self):
        self.path = r"C:\J\25\bin;C:\Windows;C:\J\21\bin"
        self.run_it(self.op(), after=r"C:\J\21\bin;C:\J\25\bin;C:\Windows")
        self.assertEqual(self.path, r"C:\J\25\bin;C:\Windows;C:\J\21\bin")
        self.run_it(self.op(), after=r"C:\J\21\bin;C:\New;C:\Windows")  # something else changed too, so it's left alone
        self.assertEqual(self.path, r"C:\J\21\bin;C:\New;C:\Windows")
        self.assertIn(r'INSTALLDIR="C:\J\21"', self.command)
        self.assertIn("MSIRESTARTMANAGERCONTROL=Disable", self.command)

    def test_failures(self):
        for code, text in ((1618, "Another program"), (3010, "restart"), (1603, "code 1603")):
            with self.assertRaisesRegex(services.ServiceError, text):
                self.run_it(self.op(), code)
        self.used = [mock.Mock()]
        with self.assertRaisesRegex(services.ServiceError, "started using"):
            self.run_it(self.op())
        with self.assertRaises(services.ServiceError):
            java.command(self.op(), "msi", 'C:\\x" EVIL="1', "log")

    def test_a_swapped_installer_isnt_run(self):
        op, self.command = self.op(), None
        with open(op["msi"], "wb") as f:
            f.write(b"something else")
        with self.assertRaisesRegex(services.ServiceError, "was changed"):
            self.run_it(op)
        self.assertIsNone(self.command)
        self.run_it(self.op())
        self.assertNotIn(op["msi"], self.command)
        self.assertEqual(os.listdir(self.dir), ["java.msi"])

    def test_put_first(self):
        j = self.make("a", "25.0.4+7")
        self.path = r"C:\J\21\bin;C:\Windows;" + j.folder + "\\bin\\"
        services.perform([{"op": "java_first", "name": "Java", "folder": j.folder}])
        self.assertEqual(self.path, j.folder + r"\bin;C:\J\21\bin;C:\Windows")
        with self.assertRaises(services.ServiceError):
            java.perform({"op": "java_first", "folder": self.dir})


class Page(Case):
    def test_page(self):
        from PyQt5 import QtWidgets as W
        from manager.java_page import JavaPage
        self.app = W.QApplication.instance() or W.QApplication([])
        win = mock.Mock(job=None, download=None, servers=[])
        win.run_job = lambda title, work, report=None, done=None, failed=None: (work(self.lines.append), done and done())
        with mock.patch.object(java, "wanted", return_value=25), \
                mock.patch.object(minecraft_new, "java_major", lambda p=None: 25 if p and "jre-25" in p else 21 if p else None):
            page = JavaPage(win)
            page.look()
            page.check()
            self.assertIn("isn't installed", page.state.text())
            self.assertEqual((page.install_b.text(), page.install_b.isEnabled()), ("Install Java 25…", True))
            old = self.make("old", "21.0.11+10")
            self.on_path(old)
            self.have = [old]
            page.check()
            self.assertIn("the newest Minecraft needs Java 25", page.state.text())
            self.have.append(self.make(os.path.join("Eclipse Adoptium", "jre-25"), "25.0.4+7"))
            page.check()
            self.assertEqual((page.install_b.isEnabled(), page.table.item(0, 3).text()), (False, "Used by servers, Update available"))
            page.table.selectRow(1)
            self.assertTrue(page.use_b.isEnabled() and page.update_b.isEnabled())
            page.update_it()
            self.assertEqual(self.ops[0]["folder"], self.have[1].folder)


if __name__ == "__main__":
    unittest.main()
