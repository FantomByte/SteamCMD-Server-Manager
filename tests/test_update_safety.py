"""Backups before every kind of update, and modpacks on the update schedule."""
import os
from unittest import mock

from manager import alerts, auto_update, backups, curseforge, mods, modpack, servers, settings
from tests.test_minecraft import Case

PACK = curseforge.Pack(7, "0.18.0-beta", "ServerFiles-0.18.0-beta.zip", 10, "https://edge.forgecdn.net/files/1/2/x.zip",
                       "ab" * 20, "https://www.curseforge.com/minecraft/modpacks/pack/files/7")


class BackupFirst(Case):
    def test_backs_up_the_world(self):
        s = self.server()
        self.put("My World/level.dat", "x")
        s.backup_first(lambda _: None)
        self.assertEqual([b["reason"] for b in backups.backups(s)], ["before update"])

    def test_a_server_without_a_world_yet_is_updated(self):
        said = []
        self.server().backup_first(said.append)
        self.assertEqual(said, ["Nothing to back up yet: the server hasn't made a world."])

    def test_not_updated_when_the_backup_fails_or_cant_be_made(self):
        s = self.server()
        self.put("My World/level.dat", "x")
        with mock.patch.object(backups, "make", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(servers.ServerError, "couldn't be backed up first. disk full"):
                s.backup_first(lambda _: None)
        with mock.patch.object(backups, "folders", return_value=[]):
            with self.assertRaisesRegex(servers.ServerError, "doesn't know where"):
                s.backup_first(lambda _: None)
        with mock.patch.object(backups, "folders", return_value=[os.path.join(self.top, "My World"),
                                                                    os.path.join(self.top, "gone")]):
            with self.assertRaisesRegex(servers.ServerError, "isn't there"):
                s.backup_first(lambda _: None)

    def test_old_setting_to_skip_backups_is_ignored(self):
        settings.put("world_backups", {"before_update": False})
        s = self.server()
        self.put("My World/level.dat", "x")
        s.backup_first(lambda _: None)
        self.assertEqual(len(backups.backups(s)), 1)

    def test_mod_updates_back_up_first(self):
        server = mock.Mock()
        with mock.patch.object(mods, "add") as add:
            mods.update(server, {"tool": None, "mods": {"a": mock.Mock(version="2")}}, lambda _: None, [])
        server.backup_first.assert_called_once()
        add.assert_called_once()
        server = mock.Mock()
        mods.update(server, {"tool": None, "mods": {}}, lambda _: None, [])
        server.backup_first.assert_not_called()  # nothing to update


class ScheduledPacks(Case):
    def setUp(self):
        super().setUp()
        self.put("mods/a.jar", b"")
        self.put("config/bcc-common.toml", 'modpackName = "Pack"\nmodpackVersion = "0.17.0-beta"\n')
        for where, name, value in ((auto_update, "HISTORY", os.path.join(self.dir, "history.txt")),
                                   (auto_update, "_allowed", lambda s: None), (alerts, "send", mock.Mock())):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.s = self.server(modpack={"slug": "pack"})
        settings.put("schedule", {"on": True, "wait": False, "servers": ["minecraft"]})

    def run_it(self):
        with mock.patch.object(auto_update, "load_servers", return_value=([self.s], [])):
            code = auto_update.run_scheduled()
        return code, [line[18:] for line in auto_update.history()]

    def test_a_modpack_server_can_be_scheduled(self):
        self.assertEqual(auto_update.pack_version(self.s), "0.17.0-beta")
        self.assertTrue(auto_update.can_schedule(self.s) and auto_update.is_pack(self.s))
        self.assertFalse(auto_update.can_check(self.s))

    def test_new_version_is_installed(self):
        curseforge.save_key("$2a$10$abc")
        with mock.patch.object(curseforge, "latest", return_value=PACK) as latest, \
                mock.patch.object(auto_update, "update_pack") as update:
            code, lines = self.run_it()
        latest.assert_called_once_with("pack")
        self.assertEqual(update.call_args.args[:2], (self.s, PACK))
        self.assertEqual((code, lines), (0, ["Mine: modpack updated from 0.17.0-beta to 0.18.0-beta."]))

    def test_same_version_is_left_alone(self):
        curseforge.save_key("$2a$10$abc")
        with mock.patch.object(curseforge, "latest", return_value=PACK._replace(version="0.17.0-beta")), \
                mock.patch.object(auto_update, "update_pack") as update:
            code, lines = self.run_it()
        update.assert_not_called()
        self.assertEqual((code, lines), (0, ["Checked for updates. Nothing new."]))

    def test_without_a_key_it_says_so(self):
        with mock.patch.object(curseforge, "latest") as latest:
            code, lines = self.run_it()
        latest.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("needs a CurseForge API key", lines[0])

    def test_update_pack_downloads_and_cleans_up(self):
        def download(pack, folder, report):
            return self.put("x.zip", b"zip", top=folder)
        with mock.patch.object(curseforge, "download", side_effect=download), \
                mock.patch.object(modpack, "update") as update:
            auto_update.update_pack(self.s, PACK, lambda _: None)
        self.assertTrue(update.call_args.args[1].endswith("x.zip"))
        self.assertFalse(self.there(".download"))
        with self.assertRaisesRegex(servers.ServerError, "only be downloaded in a browser"):
            auto_update.update_pack(self.s, PACK._replace(url=""), lambda _: None)
        with mock.patch.object(curseforge, "download", side_effect=curseforge.Error("bad checksum")):
            with self.assertRaisesRegex(servers.ServerError, "bad checksum"):
                auto_update.update_pack(self.s, PACK, lambda _: None)
        self.assertFalse(self.there(".download"))
