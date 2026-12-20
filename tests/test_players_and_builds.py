"""Commands, player lists, the reach check, holding and going back to a build, and sharing mods. Nothing is sent anywhere."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from collections import namedtuple
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from manager import builds, modshare, mods, modtools, playerlists, rcon, reach, remote, settings  # noqa: E402

ACF = '''"AppState"
{
	"appid"		"896660"
	"buildid"		"100"
	"LastUpdated"		"1700000000"
	"InstalledDepots"
	{
		"896661"
		{
			"manifest"		"1111"
			"size"		"5"
		}
		"896662"
		{
			"manifest"		"2222"
			"size"		"6"
		}
	}
	"UserConfig"
	{
	}
}
'''


class FakeConfig:
    def __init__(self, values):
        self.values = values

    def files(self):
        return ["settings.ini"]

    def load(self, _):
        return self.values, None


class FakeServer:
    def __init__(self, folder, d=None, values=None, running=True):
        self.id, self.name, self.dir, self.exe = "valheim", "Viking", folder, os.path.join(folder, "server.exe")
        self.d = d or {}
        self.values, self.running = values or {}, running
        self.player_api = self.telnet = self.api = self.log = None
        self.backups = os.path.join(folder, "backups")

    def config(self, _):
        return FakeConfig(self.values)

    def _setting(self, spec):
        return self.values.get(spec["field"])

    def process(self):
        return mock.Mock(pid=5) if self.running else None

    def _steam_record(self):
        return os.path.join(self.dir, "steamapps", "appmanifest_896660.acf")

    def installed_build(self):
        try:
            with open(self._steam_record()) as f:
                import re
                return {"build": re.search(r'"buildid"\s*"(\d+)"', f.read()).group(1), "branch": "public"}
        except OSError:
            return None


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for target, name, value in ((settings, "PATH", os.path.join(self.dir, "settings.json")),
                                    (builds, "ROOT", os.path.join(self.dir, "builds"))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def write(self, path, text):
        path = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path


class Commands(Case):
    def test_rcon_uses_the_games_own_settings(self):
        s = FakeServer(self.dir, {"commands": {"via": "rcon"}, "rcon": {"config": "c", "enabled": "On", "port": "Port",
                                                                         "password": "Pw"}}, {"On": True, "Port": 25600, "Pw": "pw"})
        with mock.patch.object(rcon, "command", return_value="ok") as sent:
            self.assertEqual(remote.run(s, " save "), "ok")
        sent.assert_called_once_with(25600, "pw", "save")
        s.values["On"] = False
        with self.assertRaisesRegex(remote.RemoteError, "Turn on RCON"):
            remote.run(s, "save")

    def test_refuses_when_stopped_or_empty(self):
        s = FakeServer(self.dir, {"commands": {"via": "console"}}, running=False)
        with self.assertRaisesRegex(remote.RemoteError, "isn't running"):
            remote.run(s, "save")
        s.running = True
        with self.assertRaisesRegex(remote.RemoteError, "Type a command"):
            remote.run(s, "  ")

    def test_kick_and_ban_fill_in_the_name(self):
        s = FakeServer(self.dir, {"commands": {"via": "console"}, "player_actions": {"kick": 'kick "{name}"'}})
        self.assertEqual(remote.player_actions(s), ["kick"])
        with mock.patch.object(remote.services, "run_typing", return_value=True) as typed:
            remote.act(s, "kick", 'Bob "the" Builder')
        typed.assert_called_once_with(5, 'kick "Bob the Builder"')
        with self.assertRaisesRegex(remote.RemoteError, "can't ban"):
            remote.act(s, "ban", "Bob")

    def test_say_never_raises(self):
        s = FakeServer(self.dir, {"commands": {"via": "rcon"}, "rcon": {"config": "c", "enabled": "On", "port": "P",
                                                                         "password": "W"}, "announce": {"command": "announce {message}"}},
                       {"On": False})
        self.assertFalse(remote.say(s, "hi"))
        s.values.update(On=True, P=1, W="")
        with mock.patch.object(rcon, "command", return_value="") as sent:
            self.assertTrue(remote.say(s, "hi"))
        sent.assert_called_once_with(1, "", "announce hi")


class PlayerLists(Case):
    def test_saves_keep_comments_and_a_copy(self):
        s = FakeServer(os.path.join(self.dir, "server"), {"saves": [{"path": os.path.join(self.dir, "saves")}],
                                                          "player_lists": [{"id": "a", "label": "Admins", "path": "{saves}\\adminlist.txt".replace("\\", os.sep),
                                                                            "pattern": r"\d{17}"}]})
        (spec, path), = playerlists.lists(s)
        self.assertEqual(path, os.path.join(self.dir, "saves", "adminlist.txt"))
        self.assertEqual(playerlists.read(path), [])
        self.write(os.path.join("saves", "adminlist.txt"), "// List admin players ID  ONE per line\n76561198000000001\n")
        self.assertEqual(playerlists.read(path), ["76561198000000001"])
        saved = playerlists.write(s, spec, path, ["76561198000000002", " ", "76561198000000002", "76561198000000003"])
        self.assertEqual(saved, ["76561198000000002", "76561198000000003"])
        with open(path) as f:
            self.assertEqual(f.read(), "// List admin players ID  ONE per line\n76561198000000002\n76561198000000003\n")
        self.assertEqual(len(os.listdir(s.backups)), 1)
        with self.assertRaisesRegex(playerlists.ListError, "Bob"):
            playerlists.write(s, spec, path, ["Bob"])

    def test_no_list_without_a_save_folder(self):
        s = FakeServer(self.dir, {"saves": [], "player_lists": [{"id": "a", "label": "A", "path": "{saves}/x.txt"}]})
        self.assertEqual(playerlists.lists(s), [])


class Reach(Case):
    def server(self, running=True):
        s = FakeServer(self.dir, {"brand": {"app": 896660}, "reach": {
            "ports": [{"setting": {"field": "port"}, "default": 2456, "protocol": "UDP", "count": 3}],
            "steam": True, "steam_when": {"setting": {"field": "public"}, "values": ["1"]}}}, {"port": 2500, "public": "1"},
            running)
        return s

    def test_ports_come_from_settings(self):
        s = self.server()
        self.assertEqual(reach.ports(s), [(2500, 2502, "UDP")])
        self.assertEqual(reach.describe(reach.ports(s)), "2500 to 2502 (UDP)")
        s.values["port"] = None
        self.assertEqual(reach.ports(s), [(2456, 2458, "UDP")])
        self.assertEqual(reach.missing_locally([(1, 1, "TCP and UDP")], {(1, "UDP")}), [])
        self.assertEqual(reach.missing_locally([(1, 1, "TCP")], {(1, "UDP")}), [(1, 1, "TCP")])

    def test_reads_firewall_rules(self):
        text = ("Rule Name:   Viking\n----\nEnabled:   Yes\nDirection:   In\nProgram:   C:\\Games\\server.exe\n"
                "Action:   Allow\n\nRule Name:   Other\nEnabled:   Yes\nProgram:   C:\\x.exe\nAction:   Block\n\n"
                "Rule Name:   Viking block\nEnabled:   No\nProgram:   c:\\games\\SERVER.exe\nAction:   Block\n")
        self.assertEqual(reach.rules_for(text, "C:\\Games\\server.exe"), [("allow", True), ("block", False)])

    def test_whole_check(self):
        s = self.server()
        steam = json.dumps({"response": {"success": True, "servers": [
            {"addr": "1.2.3.4:2457", "gameport": 2500, "appid": 896660}, {"addr": "1.2.3.4:9", "gameport": 9, "appid": 1}]}})
        with mock.patch.object(reach, "listening", return_value={(2500, "UDP")}), \
                mock.patch.object(reach, "firewall_rules", return_value=[("allow", True)]), \
                mock.patch.object(reach, "_get", side_effect=["1.2.3.4\n", steam]) as got:
            lines = reach.check(s)
        self.assertEqual([ok for ok, _ in lines], [True, True, None, True])
        self.assertIn("1.2.3.4:2500", lines[-1][1])
        self.assertIn("addr=1.2.3.4", got.call_args_list[1][0][0])
        with mock.patch.object(reach, "listening", return_value=set()), \
                mock.patch.object(reach, "firewall_rules", return_value=[("block", True)]), \
                mock.patch.object(reach, "_get", side_effect=["1.2.3.4", json.dumps({"response": {}})]):
            lines = reach.check(s)
        self.assertEqual([ok for ok, _ in lines], [False, False, None, False])
        self.assertIn("forward 2500 to 2502 (UDP)", lines[-1][1])

    def test_unlisted_servers_only_get_advice(self):
        s = self.server(running=False)
        s.values["public"] = "0"
        with mock.patch.object(reach, "firewall_rules", return_value=[]), \
                mock.patch.object(reach, "_get", return_value="1.2.3.4") as got:
            lines = reach.check(s)
        self.assertEqual(got.call_count, 1)
        self.assertIn("isn't running", lines[0][1])
        self.assertIn("Steam doesn't list this server", lines[-1][1])


class Builds(Case):
    def server(self):
        s = FakeServer(os.path.join(self.dir, "server"), {"steam_app_id": 896660}, running=False)
        self.write(os.path.join("server", "steamapps", "appmanifest_896660.acf"), ACF)
        with open(settings.PATH, "w") as f:
            json.dump({"servers": [{"id": "valheim", "game": "valheim"}]}, f)
        return s

    def test_notes_and_holds(self):
        s = self.server()
        self.assertEqual(builds.depots(s), {"896661": "1111", "896662": "2222"})
        builds.note(s)
        builds.note(s)
        self.assertEqual(len(builds.history(s)), 1)
        self.assertIsNone(builds.previous(s))  # that's the build it's on
        self.assertIsNone(builds.held(s))
        builds.hold(s, True)
        self.assertEqual(builds.held(s), "100")
        builds.hold(s, False)
        self.assertIsNone(builds.held(s))

    def test_goes_back(self):
        s = self.server()
        builds.note(s)
        with open(s._steam_record()) as f:
            newer = f.read().replace('"100"', '"200"').replace('"1111"', '"3333"')
        with open(s._steam_record(), "w") as f:
            f.write(newer)
        old = builds.previous(s)
        self.assertEqual(old["build"], "100")
        downloaded = []

        def fake_run(exe, args, watch):
            depot = args[4]
            folder = os.path.join(self.dir, "content", depot)
            self.write(os.path.join("content", depot, "game", f"{depot}.dll"), args[5])
            downloaded.append(args[3:6])
            watch(f'Depot download complete : "{folder}" (1 files, manifest {args[5]})')
        self.write("steamcmd.exe", "")
        with mock.patch.object(builds.steamcmd, "find", return_value=os.path.join(self.dir, "steamcmd.exe")), \
                mock.patch.object(builds.steamcmd, "run", side_effect=fake_run):
            builds.roll_back(s, old, lambda _: None)
        self.assertEqual(downloaded, [["896660", "896661", "1111"], ["896660", "896662", "2222"]])
        with open(os.path.join(s.dir, "game", "896661.dll")) as f:
            self.assertEqual(f.read(), "1111")
        self.assertEqual(s.installed_build()["build"], "100")
        self.assertEqual(builds.depots(s), {"896661": "1111", "896662": "2222"})
        self.assertTrue(os.path.exists(s._steam_record() + ".before-rollback"))
        self.assertEqual(builds.held(s), "100")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "content", "896661")))

    def test_a_failed_download_changes_nothing(self):
        s = self.server()
        self.write("steamcmd.exe", "")
        old = {"build": "50", "depots": {"896661": "9"}}
        with mock.patch.object(builds.steamcmd, "find", return_value=os.path.join(self.dir, "steamcmd.exe")), \
                mock.patch.object(builds.steamcmd, "run", side_effect=lambda e, a, w: w("Depot download failed : Access Denied")):
            with self.assertRaisesRegex(builds.BuildError, "Access Denied"):
                builds.roll_back(s, old, lambda _: None)
        self.assertEqual(s.installed_build()["build"], "100")
        s.running = True
        with self.assertRaisesRegex(builds.BuildError, "Stop"):
            builds.roll_back(s, old, lambda _: None)


Mod = namedtuple("Mod", "name version key path")


class Sharing(Case):
    def server(self):
        s = FakeServer(self.dir, {"mods": {"add": "thunderstore", "source": "thunderstore", "package": "denikson/BepInExPack_Valheim",
                                           "site": "https://thunderstore.io/c/valheim/"}})
        s.name = 'Viking "One"'
        return s

    def test_profile(self):
        s = self.server()
        found = [Mod("Valheim Plus", "0.9.9.11", "ValheimPlus-ValheimPlus", ""), Mod("Loose", "", None, "")]
        tool = mock.Mock()
        tool.state.return_value = {"version": "5.4.2202", "installed": True}
        tool.name = "BepInEx"
        with mock.patch.object(modtools, "tool", return_value=tool):
            text = modshare.profile_text(s, found)
            listing = modshare.text_list(s, found)
            data = modshare.profile_file(s, found)
        self.assertTrue(text.startswith('profileName: "Viking \\"One\\""\nmods:\n  - name: "denikson-BepInExPack_Valheim"'))
        self.assertIn('  - name: "ValheimPlus-ValheimPlus"\n    version:\n      major: 0\n      minor: 9\n      patch: 9\n', text)
        self.assertNotIn("Loose", text)
        self.assertIn("https://thunderstore.io/c/valheim/p/ValheimPlus/ValheimPlus/", listing)
        self.assertIn("Loose (installed by hand)", listing)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(z.namelist(), ["export.r2x"])

    def test_code(self):
        s = self.server()
        sent = {}

        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

        def fake_open(request, timeout):
            sent["url"], sent["body"] = request.full_url, request.data
            return Answer(b'{"key": "0190-abcd"}')
        with mock.patch.object(modtools, "tool", return_value=None), \
                mock.patch.object(modshare.urllib.request, "urlopen", side_effect=fake_open):
            self.assertEqual(modshare.profile_code(s, []), "0190-abcd")
        self.assertEqual(sent["url"], modshare.UPLOAD)
        self.assertTrue(sent["body"].startswith(b"#r2modman\n"))

    def test_page_links(self):
        s = self.server()
        self.assertEqual(modshare.page(s, "A-B_C"), "https://thunderstore.io/c/valheim/p/A/B_C/")
        s.d["mods"]["add"] = "ficsit"
        self.assertEqual(modshare.page(s, "RefinedPower"), "https://ficsit.app/mod/RefinedPower")
        self.assertEqual(mods.source(s), "ficsit")


if __name__ == "__main__":
    unittest.main()
