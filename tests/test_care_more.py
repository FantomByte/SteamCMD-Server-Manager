"""The memory check before a start, messages at set times, who played, and taking the settings to another PC."""
import datetime
import json
import os
import sys
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from manager import (alerts, auto_update, care, care_task, history, memory, paths, portal, remote, restarts, services,  # noqa: E402
                     settings, status, timed, transfer)
from manager.servers import load_games, make_server  # noqa: E402
from tests import test_history_care as base  # noqa: E402

GB = 2 ** 30
Fake, snap = base.Fake, base.snap


class Memory(base.Case):
    def setUp(self):
        super().setUp()
        self.free = 10
        p = mock.patch.object(memory.psutil, "virtual_memory", lambda: mock.Mock(available=self.free * GB))
        p.start()
        self.addCleanup(p.stop)
        with history._open() as db:
            db.execute("INSERT INTO samples VALUES ('valheim', 1, 0, 1, ?)", (6 * GB,))

    def test_by_what_it_used(self):
        s = Fake()
        self.assertIsNone(memory.shortage(s))
        self.free = 6.5  # 1 GB is kept for Windows
        self.assertEqual(memory.shortage(s), {"needs": 6 * GB, "free": 5.5 * GB})
        self.assertIn("6.0 GB", memory.explain(s, memory.shortage(s)))
        settings.put("memory_check", {"on": False})
        self.assertIsNone(memory.shortage(s))

    def test_not_known(self):
        self.free = 3.5
        self.assertIsNone(memory.shortage(Fake("new", "New")))
        self.free = 2.5
        self.assertIsNone(memory.shortage(Fake("new", "New"))["needs"])

    def test_others_that_are_still_loading(self):
        other = Fake("new", "New")
        fresh = {"valheim": snap(memory=1, started=time.time() - 60)}
        self.free = 7
        self.assertIsNotNone(memory.shortage(other, [Fake(), other], fresh))  # 7 - 1 - 5 still to come
        self.assertIsNone(memory.shortage(other, [Fake(), other], {"valheim": snap(memory=1, started=time.time() - 3600)}))
        self.assertIsNotNone(memory.shortage(other, [Fake(), other], {}, {"valheim": time.time()}))

    def test_java(self):
        for text, gb in (("-Xms1G\n-Xmx8G", 8.8), ("-Xmx2048M", 2.2), ("# -Xmx9G", None)):
            with open(os.path.join(self.dir, "user_jvm_args.txt"), "w") as f:
                f.write(text)
            s = make_server(load_games()[0]["minecraft"], {"id": "mc", "install_dir": self.dir})
            self.assertEqual(memory.needs(s) and round(memory.needs(s) / GB, 1), gb)

    def test_portal_and_friends(self):
        settings.put("care", {"servers": {"valheim": {"friends": True}}})
        state, s = portal.State(), Fake()
        state.servers, state.snaps = [s], {"valheim": snap(running=False, service="stopped")}
        self.free = 5
        with self.assertRaisesRegex(portal.PortalError, "Another server has to stop first") as e:
            portal.friend_start(state, "valheim", "Discord")
        self.assertNotIsInstance(e.exception, portal.LowMemory)  # a friend can't insist
        with self.assertRaises(portal.LowMemory):
            portal.act(state, "valheim", "start", {})
        self.assertEqual(s.done, [])
        portal.act(state, "valheim", "start", {"anyway": True})
        while state.jobs.show("valheim")["running"]:
            time.sleep(.01)
        self.assertEqual(s.done, ["start"])

    def test_two_friends_at_once(self):
        state, a, b = portal.State(), Fake("valheim"), Fake("b", "B")
        state.servers = [a, b]
        self.free = 8.5
        self.assertIsNone(state.claim_memory(a))
        self.assertIsNotNone(state.claim_memory(b))


def at(text):
    return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M:%S")


class Timed(base.Case):
    def entry(self, **more):
        return {**timed.NEW, "text": "Hello", **more}

    def test_due(self):
        e = self.entry(times=["18:00"])
        self.assertTrue(timed.due(e, at("2026-12-21 17:59:55"), at("2026-12-21 18:00:05")))
        self.assertFalse(timed.due(e, at("2026-12-21 18:00:00"), at("2026-12-21 18:00:10")))
        self.assertFalse(timed.due({**e, "on": False}, at("2026-12-21 17:59:55"), at("2026-12-21 18:00:05")))
        monday = {**e, "days": [0], "times": ["00:00"]}
        self.assertTrue(timed.due(monday, at("2026-12-20 23:59:55"), at("2026-12-21 00:00:05")))
        self.assertFalse(timed.due(monday, at("2026-12-21 23:59:55"), at("2026-12-22 00:00:05")))
        hourly = self.entry(every=120)
        self.assertTrue(timed.due(hourly, at("2026-12-21 13:59:55"), at("2026-12-21 14:00:05")))
        self.assertFalse(timed.due(hourly, at("2026-12-21 12:59:55"), at("2026-12-21 13:00:05")))

    def test_words(self):
        self.assertEqual(timed.when(self.entry(every=120)), "Every 2 hours, every day")
        self.assertEqual(timed.when(self.entry(days=[4, 5])), "18:00, Fri, Sat")
        for bad in ({"text": " "}, {"text": "a\nb"}, {"days": []}):
            with self.assertRaises(ValueError):
                timed.check(self.entry(**bad))

    def test_which_servers(self):
        games = load_games()[0]
        for game, kinds in (("minecraft", ["message", "command"]), ("palworld", ["message", "command"]), ("valheim", []),
                            ("project_zomboid", []), ("terraria", [])):
            self.assertEqual(timed.kinds(make_server(games[game], {"id": game, "install_dir": self.dir})), kinds, game)

    def test_runner(self):
        now = [at("2026-12-21 17:59:55")]
        runner, s, sent = timed.Runner(lambda: now[0]), Fake(), []
        rules = lambda _: {"timed": [self.entry(times=["18:00"]), self.entry(kind="command", text="save")]}  # noqa: E731

        def look(state=None):
            for t in runner.look([s], {"valheim": state or snap()}, rules):
                t.join()
        with mock.patch.object(remote, "say", lambda *a: sent.append(a[1]) or True), \
                mock.patch.object(remote, "run", lambda *a: sent.append(a[1])):
            now[0] = at("2026-12-21 18:00:05")
            look()
            look()
            self.assertEqual(sent, ["Hello", "save"])
            now[0] = at("2026-12-22 18:00:05")  # a day passed at once: it's within two minutes, so it's sent
            look()
            self.assertEqual(len(sent), 4)
            now[0] = at("2026-12-23 19:00:00")  # the PC slept through it
            look()
            now[0] = at("2026-12-24 18:00:05")
            look(snap(running=False))
            self.assertEqual(len(sent), 4)
        for day in (25, 26):  # it's only written down once that it doesn't work
            now[0] = at(f"2026-12-{day} 18:00:05")
            with mock.patch.object(remote, "say", return_value=False), mock.patch.object(remote, "run"):
                look()
        self.assertEqual(len([x for x in auto_update.history() if "wasn't sent" in x]), 1)

    def test_turns_the_task_on(self):
        care.save_rules("valheim", {"timed": [self.entry()]})
        self.assertEqual([op["op"] for op in self.ops], ["schedule"])
        self.assertFalse(care.acts(care.rules("valheim")))
        care.save_rules("valheim", {"timed": [self.entry(on=False)]})
        self.assertEqual(self.ops[-1]["op"], "unschedule")

    def test_caretaker_sends(self):
        state = mock.Mock(servers=[Fake()], snaps={"valheim": snap()})
        keeper = care_task.Caretaker(state)
        keeper.timed = mock.Mock()
        keeper.look()
        keeper.timed.look.assert_called_once()

    def test_page(self):
        from PyQt5 import QtWidgets as W
        from manager import care_tab
        self.app = W.QApplication.instance() or W.QApplication([])
        win = mock.Mock(job=None)
        win.run_job = lambda title, work, done=None: (work(None), done and done())
        s = make_server(load_games()[0]["minecraft"], {"id": "valheim", "install_dir": self.dir})
        tab = care_tab.CareTab(win, s)
        tab.refresh(snap(service=None))
        self.assertFalse(tab.save_b.isEnabled())
        with mock.patch.object(tab, "edit_timed", return_value=self.entry()):
            tab.add_timed()
        self.assertTrue(tab.save_b.isEnabled())  # also without a service
        tab.save()
        self.assertEqual(care.rules("valheim")["timed"], [self.entry()])
        self.assertFalse(tab.save_b.isEnabled())
        tab.list.setCurrentRow(0)
        with mock.patch.object(tab, "edit_timed", return_value=self.entry(text="Bye")):
            tab.change_timed()
        self.assertEqual(care.rules("valheim")["timed"][0]["text"], "Hello")
        tab.drop_timed()
        tab.save()
        self.assertEqual(care.rules("valheim")["timed"], [])
        d = care_tab.TimedDialog(None, win, s)
        d.text.setText("Hi")
        d.times.setText("25:00")
        self.assertIsNone(d.read())
        d.times.setText("9:30, 08:00")
        d.days[6].setChecked(False)
        self.assertEqual(d.read(), self.entry(text="Hi", times=["08:00", "09:30"], days=[0, 1, 2, 3, 4, 5]))
        d.repeat.setChecked(True)
        self.assertEqual(d.read()["every"], 60)
        with mock.patch.object(timed, "send", side_effect=remote.RemoteError("RCON is off")):
            d.show()
            d.try_it()
        self.assertEqual(d.problem.text(), "RCON is off")


class Players(base.Case):
    def server(self):
        return make_server(load_games()[0]["valheim"], {"id": "valheim", "install_dir": self.dir})

    def record(self, recorder, names, seconds):
        for _ in range(seconds // 60):
            self.now += 60
            recorder.add(self.server(), {**snap(), "players": names})
            recorder.save()

    def test_off_unless_asked(self):
        self.now = 1_000_000
        self.record(history.Recorder(lambda: self.now), ["Astrid"], 600)
        self.assertEqual(history.visits("valheim"), [])

    def test_visits(self):
        settings.put("history", {"on": True, "players": ["valheim"]})
        self.now = 1_000_000
        recorder = history.Recorder(lambda: self.now)
        self.record(recorder, ["Astrid", "Bjorn"], 600)
        self.record(recorder, ["Bjorn"], 180)  # Astrid's connection dropped for a moment
        self.record(recorder, ["Astrid", "Bjorn"], 600)
        self.record(recorder, [], 1200)
        self.record(recorder, ["Astrid"], 300)
        found = history.players("valheim", self.now)
        self.assertEqual([(p[0], p[4]) for p in found], [("Astrid", 2), ("Bjorn", 1)])
        self.assertAlmostEqual(found[1][3], 1320, delta=1)
        self.assertEqual(history.players("valheim", self.now + 30 * 86400)[0][2], 0)
        settings.remove_server("valheim")
        history.forget("valheim")
        self.assertEqual((history.visits("valheim"), history.plan()["players"]), ([], []))

    def test_who_knows_names(self):
        games = load_games()[0]
        for game, knows in (("valheim", True), ("minecraft", True), ("satisfactory", False), ("core_keeper", False)):
            self.assertEqual(history.knows_names(make_server(games[game], {"id": game, "install_dir": self.dir})), knows, game)

    def test_page(self):
        from PyQt5 import QtWidgets as W
        from manager import history_tab, ui
        self.app = W.QApplication.instance() or W.QApplication([])
        win = mock.Mock(job=None)
        win.run_job = lambda title, work, done=None, failed=None: (work(None), done and done())
        tab = history_tab.HistoryTab(win, self.server(), ui.LIGHT)
        tab.refresh()
        self.assertFalse(tab.record.isChecked() or tab.view.isVisibleTo(tab))
        tab.set_names(True)
        self.assertEqual(history.plan(), {"on": True, "players": ["valheim"]})
        now = time.time()
        with history._open() as db:
            db.execute("INSERT INTO visits VALUES ('valheim', 'Astrid', ?, ?)", (now - 7200, now - 3600))
        tab.view.setCurrentIndex(1)
        self.assertEqual([tab.table.item(0, c).text() for c in (0, 2, 4)], ["Astrid", "1 h 0 min", "1"])
        tab.view.setCurrentIndex(2)
        self.assertEqual(tab.table.item(0, 2).text(), "1 h 0 min")
        win.ask.return_value = True
        tab.set_names(False)
        self.assertEqual((history.visits("valheim"), history.plan()["players"]), ([], []))
        self.assertEqual(tab.table.columnCount(), 2)


class Transfer(base.Case):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(paths, "DATA", self.dir)
        p.start()
        self.addCleanup(p.stop)
        self.file, self.old = os.path.join(self.dir, "out.json"), os.path.join(self.dir, "old", "Games", "Valheim")
        self.full = {
            "servers": [{"id": "valheim", "game": "valheim", "name": "Vikings", "install_dir": self.old, "start_script": "start.bat",
                         "backup_folders": [os.path.join(self.old, "saves"), "C:\\Other"], "arguments": ["-name", "x", "-password", "hunter22"]}],
            "schedule": {**auto_update.DEFAULT, "on": True, "servers": ["valheim", "gone"], "program": "old.exe"},
            "status": {**status.DEFAULT, "on": True, "network": True, "program": "old.exe"},
            "alerts": {"on": True, "kind": "discord", "url": "https://discord.com/api/webhooks/1/sesame"},
            "portal": {"on": True, "port": 8770, "network": True, "from": "", "password": portal.hash_password("sesame-sesame"),
                       "friends": None},
            "care": {"servers": {"valheim": {"idle_minutes": 30}}, "discord": {"on": True, "channel": "1"}, "program": "old.exe"},
            "world_backups": {"keep": 5, "folder": "Q:\\Nowhere"}, "something_new": {"token": "sesame"}}

    def put(self, data):
        with open(settings.PATH, "w") as f:
            json.dump(data, f)

    def export(self):
        self.put(self.full)
        transfer.export(self.file)
        with open(self.file) as f:
            return f.read()

    def test_nothing_secret(self):
        text = self.export()
        for secret in ("sesame", "hunter22", "hash", "old.exe", "something_new"):
            self.assertNotIn(secret, text)
        data = transfer.read(self.file)
        self.assertEqual((data["blanked"], data["settings"]["servers"][0]["arguments"]), (["valheim"], ["-name", "x", "-password", ""]))
        for before, after in (('+map x -adminpassword "a b" -log', '+map x -adminpassword "" -log'),
                              ("Map?ServerPassword=abc?Port=1", 'Map?ServerPassword=""?Port=1'), ("-port 1 -name y", "-port 1 -name y")):
            self.assertEqual(transfer._blank(before)[0], after)

    def test_on_a_new_pc(self):
        self.export()
        self.put({})
        data = transfer.read(self.file)
        here = os.path.join(self.dir, "new", "Valheim")
        os.makedirs(here)
        entry = data["settings"]["servers"][0]
        self.assertEqual(transfer.look_under(os.path.join(self.dir, "new"), entry), here)
        entry = transfer.moved(entry, here)
        self.assertEqual((entry["install_dir"], entry["backup_folders"]), (here, [os.path.join(here, "saves"), "C:\\Other"]))
        data["as_service"] = ["valheim"]
        todo = " ".join(transfer.bring_in(data, [entry]))
        now = settings.load()
        self.assertEqual((now["schedule"]["servers"], now["schedule"]["program"]), (["valheim"], sys.executable))
        self.assertFalse(now["alerts"]["on"] or now["portal"]["on"] or now["care"]["discord"]["on"])
        self.assertEqual(now["world_backups"], {"keep": 5, "folder": ""})
        self.assertEqual([op["op"] for op in self.ops], ["schedule", "schedule", "schedule", "firewall"])
        for word in ("alerts", "web portal", "Discord", "backup folder", "services", "start options"):
            self.assertIn(word, todo)
        for plan in (alerts.plan, portal.plan, restarts.schedule):
            plan()

    def test_what_this_pc_has_stays(self):
        self.export()
        mine = {"servers": [], "alerts": {"on": True, "kind": "ntfy", "url": "https://ntfy.sh/mine"},
                "portal": {**self.full["portal"], "port": 9000}, "schedule": {**auto_update.DEFAULT, "on": True}}
        self.put(mine)
        transfer.bring_in(transfer.read(self.file), [])
        now = settings.load()
        self.assertEqual((now["alerts"]["url"], now["alerts"]["kind"], now["alerts"]["on"]), ("https://ntfy.sh/mine", "ntfy", True))
        self.assertEqual(now["portal"], mine["portal"])
        kept = os.listdir(os.path.join(self.dir, "backups", "settings"))
        self.assertEqual(len(kept), 1)

    def test_undone_if_windows_says_no(self):
        self.export()
        self.put({"servers": [], "tray": False})
        with mock.patch.object(services, "change", side_effect=services.Cancelled("no")), self.assertRaises(services.Cancelled):
            transfer.bring_in(transfer.read(self.file), [])
        self.assertEqual(settings.load(), {"servers": [], "tray": False})

    def test_nothing_to_ask_windows(self):
        self.put({"servers": [], "tray": False})
        transfer.export(self.file)
        transfer.bring_in(transfer.read(self.file), [])
        self.assertEqual(self.ops, [])

    def test_odd_files(self):
        good = json.loads(self.export())

        def server(**more):
            return {"servers": [{**good["settings"]["servers"][0], **more}]}
        for change in (server(id="../x"), server(start_script="..\\evil.bat"), server(start_script="C:\\evil.bat"),
                       server(install_dir="relative"), {"servers": {}}, {"servers": server()["servers"] * 2}, {"status": []},
                       {"schedule": {**auto_update.DEFAULT, "time": "05:00</x>"}}, {"restarts": {"times": ["x"]}},
                       {"restarts": {"warn": ["x"]}}, {"status": {"port": "x"}}, {"status": {"from": "any dir=out"}}):
            with open(self.file, "w") as f:
                json.dump({**good, "settings": {**good["settings"], **change}}, f)
            with self.assertRaises(transfer.TransferError, msg=str(change)[:80]):
                transfer.read(self.file)
        for text in ("", "{}", "[1]", json.dumps({**good, "format": 2})):
            with open(self.file, "w") as f:
                f.write(text)
            with self.assertRaises(transfer.TransferError):
                transfer.read(self.file)

    def test_dialog(self):
        from PyQt5 import QtWidgets as W
        from manager.transfer_dialog import ImportDialog
        self.app = W.QApplication.instance() or W.QApplication([])
        self.export()
        here = os.path.join(self.dir, "new", "Games", "Valheim")
        os.makedirs(here)
        d = ImportDialog(None, transfer.read(self.file), 3)
        self.assertEqual(d.table.item(0, 2).text(), "Not on this PC")
        with mock.patch.object(W.QFileDialog, "getExistingDirectory", return_value=os.path.join(self.dir, "new")):
            d.look()
        self.assertEqual((d.table.item(0, 1).text(), d.table.item(0, 2).text(), d.look_b.isEnabled()), (here, "", False))
        d.table.selectRow(0)
        d.drop()
        self.assertEqual(d.entries, [])


if __name__ == "__main__":
    unittest.main()
