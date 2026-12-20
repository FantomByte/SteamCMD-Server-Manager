"""Mod tools and mods, with made-up packages. Nothing is downloaded."""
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
from manager import mods, modtools, servers, services, settings, updates  # noqa: E402
from manager.modtools import Error, Release  # noqa: E402

PACK = {"manifest.json": "{}", "Pack/winhttp.dll": "new", "Pack/doorstop_config.ini": "new", "Pack/start.sh": "x",
        "Pack/BepInEx/core/BepInEx.Preloader.dll": "new", "Pack/BepInEx/core/BepInEx.Core.dll": "new",
        "Pack/BepInEx/config/BepInEx.cfg": "new"}


def package(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return out.getvalue()


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.web = {}  # address: files of the package there
        for target, name, value in ((settings, "PATH", os.path.join(self.dir, "s.json")), (services, "list_services", lambda: []),
                                    (updates, "_open", lambda url: io.BytesIO(package(self.web[url])))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def server(self, game):
        with open(os.path.join(BASE, "definitions", game + ".json"), encoding="utf-8") as f:
            s = servers.Server({**json.load(f), "install_dir": os.path.join(self.dir, game)})
        s.backups, s.process = os.path.join(self.dir, "backups"), lambda: None
        s.backup_first = mock.Mock()  # the real one would back up the worlds on this PC
        os.makedirs(s.dir)
        return s

    def put(self, server, files):
        for name, text in files.items():
            path = os.path.join(server.dir, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)

    def get(self, server, name):
        try:
            with open(os.path.join(server.dir, name), encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def install(self, tool, files, version="2.0.0"):
        self.web["tool"] = files
        return tool.install(Release(version, "", "tool", hashlib.sha256(package(files)).hexdigest(), 0), lambda _: None)


class Tools(Case):
    def test_every_definition_is_complete(self):
        for name in os.listdir(os.path.join(BASE, "definitions")):
            s = self.server(name[:-5])
            with self.subTest(name):
                if s.d.get("engine") == "minecraft":
                    continue  # it has a Modpack tab instead
                self.assertTrue(s.d["mods"]["note"])
                tool = modtools.tool(s)
                if tool:
                    self.assertFalse(tool.state()["installed"])
                self.assertEqual(mods.installed(s), [])

    def test_bepinex_keeps_your_things(self):
        s = self.server("valheim")
        tool = modtools.tool(s)
        self.put(s, {"winhttp.dll": "old", "BepInEx/core/BepInEx.Preloader.dll": "old", "BepInEx/core/Gone.dll": "old",
                     "BepInEx/config/BepInEx.cfg": "mine", "BepInEx/plugins/Mine.dll": "mine",
                     "BepInEx/LogOutput.log": "[Info] BepInExPack Valheim version 5.4.2350\n"})
        self.assertEqual((tool.state()["version"], tool.state()["about"]), (None, "5.4.2350"))
        backup = self.install(tool, PACK)
        self.assertEqual([self.get(s, n) for n in ("winhttp.dll", "BepInEx/core/Gone.dll", "BepInEx/config/BepInEx.cfg",
                                                   "BepInEx/plugins/Mine.dll", "start.sh", "manifest.json")],
                         ["new", None, "mine", "mine", None, None])
        self.assertTrue(os.path.isfile(os.path.join(backup, "BepInEx", "core", "Gone.dll")))
        self.assertEqual(tool.state()["version"], "2.0.0")
        tool.turn(False)
        self.assertEqual((tool.state()["on"], tool.state()["version"], self.get(s, "winhttp.dll")), (False, "2.0.0", None))
        self.install(tool, PACK, "3.0.0")  # stays off
        self.assertEqual((tool.state()["on"], tool.state()["version"]), (False, "3.0.0"))
        tool.turn(True)
        self.assertTrue(tool.state()["on"])
        self.assertNotIn(".new", os.listdir(s.dir))

    def test_failures_change_nothing(self):
        s = self.server("valheim")
        tool = modtools.tool(s)
        self.install(tool, PACK, "1.0.0")
        for files in ({"readme": "x"}, {**PACK, "../evil.txt": "x"}):
            self.assertRaises(Error, self.install, tool, files)
        with self.assertRaisesRegex(Error, "doesn't match"):
            tool.install(Release("2", "", "tool", "0" * 64, 0), lambda _: None)
        self.put(s, {"BepInEx/plugins/Mine.dll": "mine"})
        with mock.patch.object(modtools.shutil, "copyfile", side_effect=OSError("in use")), self.assertRaisesRegex(Error, "put back"):
            self.install(tool, PACK)
        self.assertEqual((tool.state()["version"], self.get(s, "BepInEx/plugins/Mine.dll")), ("1.0.0", "mine"))
        s.process = lambda: True
        with self.assertRaisesRegex(Error, "Stop the server"):
            tool.turn(False)

    def test_starrupture_and_old_files(self):
        s = self.server("starrupture")
        tool, at = modtools.tool(s), "StarRupture/Binaries/Win64/"
        self.put(s, {at + "Game.exe": "game"})
        self.install(tool, {"dwmapi.dll": "1", "ModLoader/old.dll": "1", "ModLoader/modloader.ini": "1"})
        self.put(s, {at + "ModLoader/modloader.ini": "mine", at + "ModLoader/Plugins/A.dll": "a"})
        self.install(tool, {"dwmapi.dll": "2", "ModLoader/new.dll": "2", "ModLoader/modloader.ini": "2"}, "3")
        self.assertEqual([self.get(s, at + n) for n in ("Game.exe", "dwmapi.dll", "ModLoader/old.dll", "ModLoader/modloader.ini")],
                         ["game", "2", None, "mine"])
        self.assertEqual([m.name for m in mods.installed(s)], ["A"])
        tool.turn(False)
        self.assertEqual(tool.state()["version"], "3")

    def test_tshock_runs_instead_of_the_game(self):
        s = self.server("terraria")
        self.put(s, {"TerrariaServer.exe": "game", "serverconfig.txt": "port=7777\n", "start.bat": "x"})
        tool = modtools.tool(s)
        self.assertEqual((s.exe, s.modded), (s.usual_exe, False))
        self.install(tool, {"TShock.Server.exe": "t", "ServerPlugins/TShockAPI.dll": "t"})
        self.assertTrue(s.modded)
        s.script = os.path.join(s.dir, "start.bat")
        calls, running = [], iter([None, True])
        with mock.patch.object(servers.subprocess, "Popen", lambda *a, **k: calls.append((a[0], k["cwd"]))), \
                mock.patch.object(services, "is_admin", return_value=False), mock.patch.object(s, "process", lambda: next(running)):
            s.start()
        self.assertTrue(calls[0][0].startswith(f'"{s.dir}\\TShock\\TShock.Server.exe" -config '), calls)
        self.assertEqual(calls[0][1], s.dir)
        tool.turn(False)
        self.assertFalse(s.modded)
        with mock.patch.object(s, "find_service", return_value={"name": "T"}), self.assertRaisesRegex(Error, "Remove the service"):
            tool.turn(True)

    def test_says_which_dotnet_is_missing(self):
        s = self.server("terraria")
        tool, root = modtools.tool(s), os.path.join(self.dir, "dotnet")
        files = {"TShock.Server.exe": 'x"name": "Microsoft.NETCore.App",\n "version": "9.0.0"x', "ServerPlugins/TShockAPI.dll": "t"}
        os.makedirs(os.path.join(root, "shared", "Microsoft.NETCore.App", "10.0.1"))
        with mock.patch.dict(os.environ, {"DOTNET_ROOT": root, "DOTNET_ROLL_FORWARD": ""}):
            with self.assertRaisesRegex(Error, r"needs the \.NET 9 Runtime"):
                self.install(tool, files)
            self.assertFalse(tool.state()["installed"])
            os.makedirs(os.path.join(root, "shared", "Microsoft.NETCore.App", "9.0.4"))
            self.install(tool, files)
            self.assertTrue(s.modded)

    def test_version_conditions(self):
        for version, condition, ok in (("3.12.1", "^3.12.0", True), ("4.0.0", "^3.12.0", False), ("3.11.9", "^3.12.0", False),
                                       ("0.3.1", "^0.2.0", False), ("1.5.0", ">=1.0 <2.0", True), ("588266", ">=416835", True),
                                       ("400000", ">=416835", False), ("2.0.0", "1.0.0 || ^2.0.0", True), ("9.9.9", "*", True),
                                       ("1.2.9", "~1.2.3", True), ("1.3.0", "~1.2.3", False)):
            with self.subTest(version + condition):
                self.assertEqual(modtools.fits(version, condition), ok)


class Thunder(Case):
    def setUp(self):
        super().setUp()
        self.s = self.server("valheim")
        self.put(self.s, {"winhttp.dll": "x", "BepInEx/core/BepInEx.Preloader.dll": "x"})
        self.site = {"O-Lib": ("1.0.0", []), "O-Mod": ("2.0.0", ["denikson-BepInExPack_Valheim-5.4.1", "O-Lib-1.0.0"])}

        def release(owner, name):
            key = f"{owner}-{name}"
            if key not in self.site:
                raise Error("Thunderstore doesn't have that.")
            version, needs = self.site[key]
            return Release(version, "", key, None, 0), needs
        p = mock.patch.object(modtools, "thunderstore_release", release)
        p.start()
        self.addCleanup(p.stop)
        self.web.update({
            "O-Lib": {"manifest.json": '{"name": "Lib", "version_number": "1.0.0"}', "plugins/Lib.dll": "1"},
            "O-Mod": {"manifest.json": '\ufeff{"name": "Mod", "version_number": "2.0.0"}', "Mod.dll": "2", "config/mod.cfg": "new",
                      "BepInEx/patchers/P.dll": "2"}})

    def add(self, key="O-Mod"):
        mods.add(self.s, key, lambda _: None)

    def test_adds_what_it_needs_and_replaces_a_loose_copy(self):
        self.put(self.s, {"BepInEx/plugins/mod.dll": "old", "BepInEx/plugins/Other.dll": "o", "BepInEx/config/mod.cfg": "mine"})
        self.add()
        self.assertEqual([(m.name, m.version, m.key) for m in mods.installed(self.s)],
                         [("Lib", "1.0.0", "O-Lib"), ("Mod", "2.0.0", "O-Mod"), ("Other", "", None)])
        self.assertEqual([self.get(self.s, "BepInEx/" + n) for n in ("plugins/O-Mod/Mod.dll", "plugins/O-Lib/Lib.dll", "plugins/mod.dll",
                                                                     "config/mod.cfg", "patchers/O-Mod/P.dll")], ["2", "1", None, "mine", "2"])
        self.assertIn("old", [open(os.path.join(r, f)).read() for r, _, fs in os.walk(self.s.backups) for f in fs if f == "mod.dll"])

    def test_updates_only_what_is_newer(self):
        self.add()
        self.assertEqual(mods.newer(self.s), ({}, {}))
        self.site["O-Mod"] = ("2.1.0", ["O-Lib-1.0.0"])
        self.web["O-Mod"] = {"manifest.json": '{"name": "Mod", "version_number": "2.1.0"}', "Mod2.dll": "3"}
        del self.site["O-Lib"]
        found, failed = mods.newer(self.s)
        self.assertEqual((list(found), list(failed)), (["O-Mod"], ["O-Lib"]))
        self.site["O-Lib"] = ("1.0.0", [])
        mods.set_automatic(self.s, True)
        tool = modtools.Package
        with mock.patch.object(tool, "latest", return_value=Release("5", "", "", None, 0)), mock.patch.object(tool, "install") as install:
            plan, done = mods.due(self.s), []
            mods.update(self.s, plan, lambda _: None, done)
        install.assert_called_once()
        self.s.backup_first.assert_called_once()
        self.assertEqual(done, ["BepInEx 5", "O-Mod 2.1.0"])
        self.assertEqual([self.get(self.s, "BepInEx/" + n) for n in ("plugins/O-Mod/Mod.dll", "plugins/O-Mod/Mod2.dll", "patchers/O-Mod/P.dll")],
                         [None, "3", None])

    def test_remove_keeps_settings(self):
        self.add()
        to = mods.remove(self.s, next(m for m in mods.installed(self.s) if m.name == "Mod"))
        self.assertEqual([m.name for m in mods.installed(self.s)], ["Lib"])
        self.assertEqual((self.get(self.s, "BepInEx/config/mod.cfg"), self.get(self.s, "BepInEx/patchers/O-Mod/P.dll")), ("new", None))
        self.assertTrue(os.path.isfile(os.path.join(to, "plugins", "O-Mod", "Mod.dll")))

    def test_links(self):
        for text in ("https://thunderstore.io/c/valheim/p/ValheimModding/Jotunn/", "ValheimModding/Jotunn", "ValheimModding-Jotunn",
                     "https://thunderstore.io/package/ValheimModding/Jotunn/2.30.3/", "https://valheim.thunderstore.io/package/ValheimModding/Jotunn/"):
            self.assertEqual(mods.parse(self.s, text), "ValheimModding-Jotunn")
        for text in ("Jotunn", "https://example.com/p/a/b", "../a", ""):
            self.assertRaises(Error, mods.parse, self.s, text)

    def test_needs_the_loader_and_a_stopped_server(self):
        os.remove(os.path.join(self.s.dir, "BepInEx", "core", "BepInEx.Preloader.dll"))
        with self.assertRaisesRegex(Error, "Install BepInEx first"):
            self.add()
        self.s.process = lambda: True
        with self.assertRaisesRegex(Error, "Stop the server"):
            self.add()


class Satisfactory(Case):
    def test_picks_the_version_that_fits(self):
        s = self.server("satisfactory")
        self.put(s, {"Engine/Binaries/Win64/FactoryServer-Win64-Shipping.version": '{"Changelist": 500}'})

        def version(v, stability="release", game=">=400", target="WindowsServer", sml="^3.1.0"):
            return {"version": v, "stability": stability, "game_version": game,
                    "dependencies": [{"mod_id": "SML", "condition": sml, "optional": False}, {"mod_id": "X", "condition": "*", "optional": True}],
                    "targets": [{"targetName": target, "link": "/" + v, "size": 1, "hash": "a" * 64}]}

        def pick(*versions):
            with mock.patch.object(modtools, "ask_json", return_value={"data": {"mod": {"name": "M", "versions": list(versions)}}}):
                return modtools.ficsit_release(s, "M", "3.1.5")
        release, needs = pick(version("9", game=">=900"), version("8", target="Windows"), version("7", sml="^4.0.0"), version("6", "beta"),
                              version("5"))
        self.assertEqual((release.version, release.url, needs), ("5", "https://api.ficsit.app/5", {"SML": "^3.1.0"}))
        self.assertEqual(pick(version("6", "beta"), version("5", "alpha"))[0].version, "6")
        self.assertRaises(Error, pick, version("5", "alpha"))

    def test_loader_and_mods(self):
        s = self.server("satisfactory")
        tool = modtools.tool(s)
        self.put(s, {"FactoryGame/Mods/SML/SML.uplugin": '{"SemVersion": "3.1.0"}', "FactoryGame/Mods/SML/old.pak": "x"})
        self.assertEqual(tool.state()["about"], "3.1.0")
        self.install(tool, {"SML.uplugin": '{"SemVersion": "3.1.5"}', "Binaries/a.dll": "x"}, "3.1.5")
        self.assertIsNone(self.get(s, "FactoryGame/Mods/SML/old.pak"))
        self.web["M"] = {"M.uplugin": '{"FriendlyName": "My mod", "SemVersion": "1.0.0"}', "a.pak": "x"}
        with mock.patch.object(modtools, "ficsit_release", return_value=(Release("1.0.0", "", "M", None, 0), {"SML": "*"})):
            mods.add(s, "M", lambda _: None)
            self.assertEqual([m[:3] for m in mods.installed(s)], [("My mod", "1.0.0", "M")])
            tool.turn(False)
            self.assertEqual((tool.state()["on"], tool.state()["version"], len(mods.installed(s))), (False, "3.1.5", 1))


if __name__ == "__main__":
    unittest.main()
