"""Installing, updating and finding SteamCMD. Nothing is downloaded and the real SteamCMD isn't touched."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from manager import servers, settings, steamcmd  # noqa: E402


def package(name="steamcmd.exe", content=b"program"):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(name, content)
    return out.getvalue()


class SteamCmd(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.settings = os.path.join(self.dir, "settings.json")
        self.folder = os.path.join(self.dir, "steam")
        self.exe = os.path.join(self.folder, "steamcmd.exe")
        self.lines = []
        for target, name, value in ((settings, "PATH", self.settings),
                                    (steamcmd.psutil, "process_iter", lambda _: [])):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def set_version(self, version, platform="win64"):
        os.makedirs(os.path.join(self.folder, "package"), exist_ok=True)
        with open(os.path.join(self.folder, "package", f"steam_cmd_{platform}.manifest"), "w") as f:
            f.write(f'"{platform}"\n{{\n\t"version"\t\t"{version}"\n}}\n')

    def put_exe(self):
        os.makedirs(self.folder, exist_ok=True)
        open(self.exe, "w").close()

    def test_location(self):
        with mock.patch.object(steamcmd.psutil, "disk_partitions", return_value=[]), \
                mock.patch.object(steamcmd.shutil, "which", return_value=None):
            self.assertEqual(steamcmd.find(), r"C:\steamcmd\steamcmd.exe")
        with open(self.settings, "w") as f:
            json.dump({"other": 1}, f)
        steamcmd.use("C:/a/steamcmd.exe")
        self.assertEqual(steamcmd.find(), r"C:\a\steamcmd.exe")
        with open(self.settings) as f:
            self.assertEqual(json.load(f)["other"], 1)

    def test_broken_settings_are_kept(self):
        with open(self.settings, "w") as f:
            f.write("{oops")
        with self.assertRaisesRegex(settings.SettingsError, "valid JSON"):
            steamcmd.use("x")
        with open(self.settings) as f:
            self.assertEqual(f.read(), "{oops")

    def test_installed_version(self):
        self.assertIsNone(steamcmd.installed_version(self.exe))
        self.put_exe()
        self.assertIsNone(steamcmd.installed_version(self.exe))
        self.set_version(100, "win32")
        self.set_version(200)
        self.assertEqual(steamcmd.installed_version(self.exe), (200, "win64"))

    def test_target_folder(self):
        self.assertEqual(steamcmd.target_folder(self.folder), self.folder)
        self.assertEqual(steamcmd.target_folder(os.path.join(self.dir)), self.dir)
        self.put_exe()
        self.assertEqual(steamcmd.target_folder(self.dir), os.path.join(self.dir, "steamcmd"))
        os.makedirs(os.path.join(self.dir, "steamcmd", "x"))
        with self.assertRaisesRegex(steamcmd.SteamCmdError, "already has files"):
            steamcmd.target_folder(self.dir)
        with self.assertRaisesRegex(steamcmd.SteamCmdError, "special letters"):
            steamcmd.target_folder("C:\\J\u00f6rg")

    def install(self, data, signature=None, after=5):
        def run(exe, args, report):
            self.assertEqual((exe, args), (self.exe, ["+quit"]))
            if after:
                self.set_version(after)
            return 0
        with mock.patch.object(steamcmd, "fetch", side_effect=[data, b'"version" "5"']), \
                mock.patch.object(steamcmd, "_check_signature", side_effect=signature), \
                mock.patch.object(steamcmd, "run", side_effect=run) as ran:
            try:
                steamcmd.install(self.folder, self.lines.append)
            finally:
                self.ran = ran.called

    def test_install(self):
        self.install(package())
        with open(self.exe, "rb") as f:
            self.assertEqual(f.read(), b"program")
        self.assertEqual(steamcmd.find(), self.exe)

    def test_install_never_runs_an_unsigned_program(self):
        with self.assertRaisesRegex(steamcmd.SteamCmdError, "signed"):
            self.install(package(), steamcmd.SteamCmdError("signed"))
        self.assertFalse(self.ran or os.path.exists(self.folder) or os.path.exists(self.settings))

    def test_install_refuses_other_downloads_and_full_folders(self):
        for data in (b"<html>", package("other.exe")):
            with self.assertRaisesRegex(steamcmd.SteamCmdError, "wasn't a SteamCMD"):
                self.install(data)
        self.assertFalse(os.path.exists(self.folder))
        self.put_exe()
        with self.assertRaisesRegex(steamcmd.SteamCmdError, "already has files"):
            self.install(package())

    def test_signature_check_refuses_an_unsigned_file(self):
        self.put_exe()
        with self.assertRaisesRegex(steamcmd.SteamCmdError, "isn't signed by Valve"):
            steamcmd._check_signature(self.exe)
        with self.assertRaisesRegex(steamcmd.SteamCmdError, "isn't signed by Valve"):  # signed, but not by Valve
            steamcmd._check_signature(os.path.join(sys.base_prefix, "python.exe"))

    def test_update_that_does_not_take(self):
        self.put_exe()
        with mock.patch.object(steamcmd, "run", return_value=1), \
                mock.patch.object(steamcmd, "fetch", return_value=b'"version" "9"'):
            with self.assertRaisesRegex(steamcmd.SteamCmdError, "setting itself up"):
                steamcmd.update(self.exe, self.lines.append)
            self.set_version(5)
            with self.assertRaisesRegex(steamcmd.SteamCmdError, "still not the latest"):
                steamcmd.update(self.exe, self.lines.append)
            self.set_version(9)
            steamcmd.update(self.exe, self.lines.append)

    def test_one_at_a_time(self):
        busy = mock.Mock(info={"name": "SteamCMD.exe"})
        with mock.patch.object(steamcmd.psutil, "process_iter", return_value=[busy]):
            with self.assertRaisesRegex(steamcmd.SteamCmdError, "already running"):
                steamcmd.run(self.exe, [], self.lines.append)

    def test_server_update(self):
        with open(os.path.join(BASE, "definitions", "valheim.json"), encoding="utf-8") as f:
            d = json.load(f)
        d["install_dir"] = self.dir
        s, app = servers.Server(d), d["steam_app_id"]

        def fake(line):
            def run(exe, args, report, progress):
                self.assertEqual(args, ["+force_install_dir", self.dir, "+login", "anonymous", "+app_update",
                                        str(app), "validate", "+quit"])
                report(line)
                report("bye")
            return run
        with mock.patch.object(s, "process", return_value=None):
            with mock.patch.object(steamcmd, "run", side_effect=fake(f"Success! App '{app}' fully installed.")):
                s.update(self.exe, True, self.lines.append)
            with mock.patch.object(steamcmd, "run", side_effect=fake("Error!")):
                with self.assertRaisesRegex(servers.ServerError, "didn't report success"):
                    s.update(self.exe, True, self.lines.append)


if __name__ == "__main__":
    unittest.main()
