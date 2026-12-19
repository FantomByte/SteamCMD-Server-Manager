"""Installing and updating UE4SS, with a made-up release. Nothing is downloaded."""
import hashlib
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
from manager import auto_update, mods, servers, settings, ue4ss, updates  # noqa: E402

MODS = "BPModLoaderMod : 1\r\nConsoleEnablerMod : 1\r\n\r\n; Built-in keybinds, do not move up!\r\nKeybinds : 1\r\n"
FILES = {"dwmapi.dll": "loader2", "ue4ss/UE4SS.dll": "dll2", "ue4ss/Mods/mods.txt": MODS,
         "ue4ss/UE4SS-settings.ini": "[General]\r\nbUseUObjectArrayCache = true\r\nNew = 1\r\n[Debug]\r\nGuiConsoleEnabled = 1\r\n",
         "ue4ss/Mods/BPModLoaderMod/Scripts/main.lua": "new", "ue4ss/Mods/shared/Types.lua": "new"}
REPO = "https://github.com/Okaetsu/RE-UE4SS/releases/download/"


def package(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return out.getvalue()


class Ue4ss(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for target, name, value in ((settings, "PATH", os.path.join(self.dir, "s.json")),
                                    (auto_update, "HISTORY", os.path.join(self.dir, "h.txt"))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        with open(os.path.join(BASE, "definitions", "palworld.json"), encoding="utf-8") as f:
            self.server = servers.Server({**json.load(f), "install_dir": os.path.join(self.dir, "pal")})
        self.server.backups = os.path.join(self.dir, "backups")
        self.server.process = lambda: None
        self.base = ue4ss.place(self.server)
        os.makedirs(self.base)

    def put(self, **files):
        for name, text in files["files"].items():
            path = os.path.join(self.base, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", newline="", encoding="utf-8") as f:
                f.write(text)

    def get(self, name):
        with open(os.path.join(self.base, name), newline="") as f:
            return f.read()

    def install(self, files=FILES, version="v2", sha=None):
        data = package(files)
        release = updates.Release(version, "", REPO + "x", sha or hashlib.sha256(data).hexdigest(), len(data))
        with mock.patch.object(updates, "_open", side_effect=lambda _: io.BytesIO(data)):
            return ue4ss.install(self.server, release, lambda _: None)

    def test_new_install(self):
        self.assertFalse(ue4ss.state(self.server)["installed"])
        self.assertIsNone(self.install())
        self.assertEqual(ue4ss.state(self.server), {"installed": True, "on": True, "version": "v2", "about": "", "problem": ""})
        self.assertIn("bUseUObjectArrayCache = false\r\nNew = 1", self.get("ue4ss/UE4SS-settings.ini"))
        self.assertIn("GuiConsoleEnabled = 0", self.get("ue4ss/UE4SS-settings.ini"))
        self.assertEqual(sorted(os.listdir(self.base)), ["dwmapi.dll", "ue4ss"])

    def old(self):
        self.put(files={"PalServer-Win64-Shipping-Cmd.exe": "game", "dwmapi.dll": "loader1", "UE4SS.dll": "dll1",
                        "UE4SS-settings.ini": "GuiConsoleEnabled = 1\r\n", "UE4SS_Signatures/x.lua": "old",
                        "UE4SS.log": "[1] a\n[2] Fatal Error: AOB scans\nUnable to find\n\n[3] b\n",
                        "Mods/mods.txt": "\ufeffBPModLoaderMod : 0\r\nMine : 1\r\nOther : 0\r\n\r\nKeybinds : 1\r\n",
                        "Mods/BPModLoaderMod/Scripts/main.lua": "old", "Mods/Mine/Scripts/main.lua": "mine",
                        "Mods/shared/Types.lua": "old", "Mods/shared/mine/lib.lua": "lib"})

    def test_moves_an_old_layout(self):
        self.old()
        self.assertEqual(ue4ss.state(self.server)["problem"], "AOB scans Unable to find")
        backup = self.install()
        self.assertEqual(sorted(os.listdir(self.base)), ["PalServer-Win64-Shipping-Cmd.exe", "dwmapi.dll", "ue4ss"])
        self.assertEqual([self.get("ue4ss/Mods/" + n) for n in ("BPModLoaderMod/Scripts/main.lua", "Mine/Scripts/main.lua",
                                                               "shared/Types.lua", "shared/mine/lib.lua")],
                         ["new", "mine", "new", "lib"])
        text = self.get("ue4ss/Mods/mods.txt")
        self.assertIn("BPModLoaderMod : 0", text)
        self.assertLess(text.index("Mine : 1"), text.index("; Built-in"))
        self.assertTrue(text.endswith("Keybinds : 1\r\n"))
        self.assertIn("GuiConsoleEnabled = 0", self.get("ue4ss/UE4SS-settings.ini"))
        self.assertEqual(ue4ss.state(self.server)["problem"], "")
        with open(os.path.join(backup, "UE4SS.dll")) as f:
            self.assertEqual(f.read(), "dll1")
        self.assertTrue(os.path.exists(os.path.join(backup, "UE4SS_Signatures", "x.lua")))

    def test_update_keeps_settings_and_stays_off(self):
        self.install(version="v1")
        self.put(files={"ue4ss/UE4SS-settings.ini": "GuiConsoleEnabled = 1\r\nGone = 5\r\n"})
        ue4ss.turn(self.server, False)
        self.assertFalse(ue4ss.state(self.server)["on"])
        self.install({**FILES, "ue4ss/UE4SS.dll": "dll3"}, "v3")
        s = ue4ss.state(self.server)
        self.assertEqual((s["version"], s["on"]), ("v3", False))
        text = self.get("ue4ss/UE4SS-settings.ini")
        self.assertIn("GuiConsoleEnabled = 1", text)
        self.assertNotIn("Gone", text)
        ue4ss.turn(self.server, True)
        self.assertTrue(ue4ss.state(self.server)["on"])
        self.put(files={"ue4ss/UE4SS.dll": "replaced by hand"})
        self.assertIsNone(ue4ss.state(self.server)["version"])

    def everything(self):
        return {os.path.relpath(os.path.join(r, f), self.base): open(os.path.join(r, f), "rb").read()
                for r, _, fs in os.walk(self.base) for f in fs}

    def test_bad_releases_change_nothing(self):
        self.old()
        before = self.everything()
        for files, sha in ((FILES, "0" * 64), ({"UE4SS.dll": "x"}, None), ({**FILES, "../evil.dll": "x"}, None),
                           ({**FILES, "C:/evil.dll": "x"}, None)):
            with self.assertRaises(ue4ss.Ue4ssError):
                self.install(files, sha=sha)
            self.assertEqual(self.everything(), before)

    def test_puts_the_old_one_back_if_replacing_fails(self):
        self.old()
        before, real = self.everything(), os.replace

        def replace(a, b):
            if b.endswith("dwmapi.dll"):
                raise PermissionError(13, "in use")
            real(a, b)
        with mock.patch.object(ue4ss.os, "replace", replace), self.assertRaisesRegex(ue4ss.Ue4ssError, "put back"):
            self.install()
        self.assertEqual(self.everything(), before)

    def test_mods_json_and_mods_with_a_dll(self):
        mod = lambda n, on: {"mod_name": n, "mod_enabled": on}
        merged = json.loads(ue4ss.merge_json(json.dumps([mod("A", True), mod("B", True), mod("Keybinds", True)]),
                                             json.dumps([mod("Mine", True), mod("a", False), mod("Keybinds", True)])))
        self.assertEqual(merged, [mod("A", False), mod("B", True), mod("Mine", True), mod("Keybinds", True)])
        self.assertEqual(ue4ss.merge_json("[]x", "[]"), "[]x")
        self.install()
        self.assertEqual(ue4ss.program_mods(self.server), [])
        self.put(files={"ue4ss/Mods/Schema/dlls/main.dll": "x", "ue4ss/UE4SS.log": "[1] UE4SS - v3.0.1 Beta #0 - Git SHA #c2a\n"})
        self.assertEqual(ue4ss.program_mods(self.server), ["Schema"])
        self.assertEqual(ue4ss.state(self.server)["about"], "v3.0.1 (c2a)")

    def test_not_while_running(self):
        self.server.process = lambda: True
        with self.assertRaisesRegex(ue4ss.Ue4ssError, "Stop the server"):
            self.install()

    def test_picks_the_players_download(self):
        asset = lambda name: {"name": name, "digest": "sha256:" + "a" * 64, "size": 1, "browser_download_url": REPO + name}
        for names, wanted in ((["UE4SS-Palworld_zDev.zip", "UE4SS-Palworld.zip"], "UE4SS-Palworld.zip"),
                              (["UE4SS-Palworld-g22-zDev.zip", "UE4SS-Palworld-g22.zip"], "UE4SS-Palworld-g22.zip"),
                              (["UE4SS-Palworld_zDev.zip"], None)):
            data = json.dumps({"tag_name": "t", "assets": [asset(n) for n in names]}).encode()
            with mock.patch.object(updates, "_open", return_value=io.BytesIO(data)):
                if wanted:
                    self.assertTrue(ue4ss.latest(self.server).url.endswith("/" + wanted))
                else:
                    self.assertRaises(ue4ss.Ue4ssError, ue4ss.latest, self.server)

    def test_due_only_when_asked_for(self):
        release = updates.Release("v3", "", "", "", 0)
        with mock.patch.object(ue4ss, "latest", return_value=release):
            self.assertIsNone(mods.due(self.server))
            mods.set_automatic(self.server, True)
            self.assertIsNone(mods.due(self.server))  # not installed
            self.install()
            self.assertEqual(mods.due(self.server)["tool"], release)
            self.install(version="v3")
            self.assertIsNone(mods.due(self.server))
            mods.set_automatic(self.server, False)
            self.assertFalse(mods.automatic(self.server))

    def test_the_schedule_updates_it_even_if_the_game_is_current(self):
        release = updates.Release("v3", "", "", "", 0)
        settings.put("schedule", {"on": True, "servers": ["palworld"], "wait": False})
        self.server.installed_build = lambda: {"build": "5", "branch": "public"}
        with mock.patch.object(auto_update, "load_servers", return_value=([self.server], [])), \
                mock.patch.object(auto_update, "latest", return_value={"palworld": "5"}), \
                mock.patch.object(mods, "due", return_value={"tool": release, "mods": {}}), \
                mock.patch.object(ue4ss, "install") as install, mock.patch.object(self.server, "update") as update:
            self.assertEqual(auto_update.run_scheduled(), 0)
        install.assert_called_once()
        update.assert_not_called()
        self.assertIn("mods updated to UE4SS v3", auto_update.history()[-1])


if __name__ == "__main__":
    unittest.main()
