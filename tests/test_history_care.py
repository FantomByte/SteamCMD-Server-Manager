"""History, automatic restarts and stops, friends' access and the Discord bot. No real server, task or website is used."""
import http.client
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from manager import (alerts, answers, auto_update, care, care_task, discord_bot, history, memory, portal, services,  # noqa: E402
                     settings, status)
from manager.servers import load_games, make_server  # noqa: E402

GB = 2 ** 30


class Fake:
    in_steam = False
    stop_timeout = 1

    def __init__(self, server_id="valheim", name="Valheim", players=0):
        self.id, self.name, self.players = server_id, name, players
        self.d = {"name": name}
        self.log = self.api = self.player_api = self.telnet = None
        self.done, self.proc = [], object()

    def counted(self, snap):
        return self.players if snap["running"] else None

    def start(self):
        self.done.append("start")

    def stop(self):
        self.done.append("stop")
        self.proc = None

    def process(self):
        return self.proc

    def find_service(self, _):
        return {"name": "V", "status": "stopped"}

    def while_stopped(self, work, report):
        self.stop()
        self.start()


def snap(running=True, memory=1, started=100.0, service="running"):
    return {"running": running, "state": "Running" if running else "Stopped", "memory": memory * GB, "cpu": 5.0,
            "started": started, "service": service and {"name": "V", "status": service}, "players": [], "installed": True}


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        for target, name, value in ((settings, "PATH", "settings.json"), (history, "FILE", "history.db"),
                                    (alerts, "STOPPING", "stopping"), (auto_update, "HISTORY", "history.txt"),
                                    (discord_bot, "TOKEN_FILE", os.path.join("secrets", "discord.token"))):
            p = mock.patch.object(target, name, os.path.join(self.dir, value))
            p.start()
            self.addCleanup(p.stop)
        settings.put("servers", [{"id": "valheim", "game": "valheim", "install_dir": "x"}])
        self.ops = []
        for target, name, value in ((memory.psutil, "virtual_memory", lambda: mock.Mock(available=64 * GB)),  # not this PC's
                                    (services, "change", self.ops.extend), (auto_update, "_my_sid", lambda: "S-1-5"),
                                    (services, "is_admin", lambda: True), (services, "list_services", lambda: [])):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)


class History(Case):
    def test_one_line_a_minute(self):
        now = [1_000_000.0]
        r, s = history.Recorder(lambda: now[0]), Fake()
        for players, memory in ((0, 1), (3, 2), (1, 1)):
            s.players = players
            r.add(s, snap(memory=memory))
            r.save()
            now[0] += 25
        r.save()
        (at, players, cpu, memory), = history.samples("valheim", now=now[0])
        self.assertEqual((at, players, cpu, memory), (1_000_075, 3, 5.0, 2 * GB))

    def test_stopped_servers_and_unknown_players(self):
        now = [1_000_000.0]
        r, s = history.Recorder(lambda: now[0]), Fake(players=None)
        r.add(s, snap())
        r.add(Fake("other"), snap(running=False))
        now[0] += 61
        r.save()
        self.assertIsNone(history.samples("valheim", now=now[0])[0][1])
        self.assertEqual(history.samples("other", now=now[0]), [])

    def test_old_lines_go(self):
        now = [1_000_000.0]
        r, s = history.Recorder(lambda: now[0]), Fake()
        for _ in range(2):
            now[0] += 9 * 86400
            r.add(s, snap())
            r.save()
        self.assertEqual(len(history.samples("valheim", "week", now[0])), 1)
        with history._open() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM samples").fetchone()[0], 1)

    def test_crash_watch_notes(self):
        notes, now = [], [1000.0]
        w = alerts.CrashWatch(lambda *a: None, lambda: now[0], lambda i, kind: notes.append(kind))
        s = Fake()
        w.see(s, snap(started=900))
        w.see(s, snap(started=990))  # restarted between two looks
        w.see(s, snap(running=False))
        w.see(s, snap(started=1000))
        w.see(s, snap(running=False, service="stopped"))
        self.assertEqual(notes, ["restarted", "crashed", "started", "stopped"])

    def test_one_line_for_what_the_app_did(self):
        t = time.time() - 3600
        for at, kind in ((t, "memory"), (t + 20, "stopped"), (t + 40, "started"), (t + 2000, "stopped")):
            history.note("valheim", kind, at=at)
        self.assertEqual([k for _, k, _ in history.events("valheim")], ["stopped", "memory"])

    def test_status_task_runs_for_history(self):
        self.assertFalse(status.wanted())
        settings.put("history", {"on": True})
        self.assertTrue(status.wanted())

    def test_nothing_recorded_yet(self):
        self.assertEqual((history.samples("x"), history.events("x")), ([], []))
        self.assertFalse(os.path.exists(history.FILE))


class Counting(unittest.TestCase):
    def test_only_when_certain(self):
        games = load_games()[0]
        s = make_server(games["valheim"], {"id": "valheim", "install_dir": "x"})
        now = {"running": True, "state": "Running", "started": 100, "players": []}
        s.log.mtime = 200
        self.assertEqual(s.counted(now), 0)
        self.assertIsNone(s.counted({**now, "state": "Starting"}))
        s.log.partial = True
        self.assertIsNone(s.counted(now))
        s.log.partial, s.log.mtime = False, 50  # the log is of an earlier run
        self.assertIsNone(s.counted(now))

    def test_games_that_cannot_count(self):
        games = load_games()[0]
        self.assertFalse(care.can_count(make_server(games["core_keeper"], {"id": "c", "install_dir": "x"})))
        self.assertTrue(care.can_count(make_server(games["valheim"], {"id": "v", "install_dir": "x"})))


class Deciding(unittest.TestCase):
    def setUp(self):
        self.now, self.s = [0.0], Fake()
        self.k = care.Keeper(lambda: self.now[0])

    def run_for(self, seconds, rules, **state):
        """The first thing it wants to do, and when."""
        end = self.now[0] + seconds
        while self.now[0] < end:
            why = self.k.judge(self.s, snap(**state), {**care.DEFAULT, **rules})
            if why:
                return why
            self.now[0] += 10
        return None

    def test_idle(self):
        self.assertIsNone(self.run_for(1700, {"idle_minutes": 30}))
        self.assertEqual(self.run_for(200, {"idle_minutes": 30}), "idle")

    def test_someone_playing_or_not_knowing_starts_over(self):
        for players in (1, None):
            self.s.players = 0
            self.k.runs.clear()
            self.assertIsNone(self.run_for(1700, {"idle_minutes": 30}))
            self.s.players = players
            self.assertIsNone(self.run_for(20, {"idle_minutes": 30}))
            self.s.players = 0
            self.assertIsNone(self.run_for(1700, {"idle_minutes": 30}))

    def test_a_sleeping_pc_is_not_idle_time(self):
        self.run_for(100, {"idle_minutes": 30})
        self.now[0] += 8 * 3600
        self.assertIsNone(self.run_for(100, {"idle_minutes": 30}))

    def test_memory_has_to_stay_high(self):
        rules = {"memory_gb": 4}
        self.assertIsNone(self.run_for(170, rules, memory=5))
        self.assertIsNone(self.run_for(20, rules, memory=3))
        self.assertIsNone(self.run_for(170, rules, memory=5))
        self.assertEqual(self.run_for(30, rules, memory=5), "memory")

    def test_at_most_once_an_hour(self):
        rules = {"memory_gb": 4}
        self.now[0] = 50_000.0
        self.assertEqual(self.run_for(300, rules, memory=5), "memory")
        self.k.acted(self.s, "memory")
        self.assertEqual(self.run_for(600, rules, memory=5, started=60_000.0), "again")
        self.assertIsNone(self.run_for(600, rules, memory=5, started=60_000.0))  # said once
        self.assertEqual(self.run_for(3600, rules, memory=5, started=60_000.0), "memory")

    def hear(self, answer, times):
        for _ in range(times):
            self.k.judge(self.s, snap(), care.DEFAULT)
            self.k.heard(self.s, answer)
            self.now[0] += 60

    def test_hang(self):
        rules = {"hang": True}
        self.hear(False, 20)
        self.assertIsNone(self.run_for(20, rules))  # it never answered, so it may still be starting
        self.hear(True, 1)
        self.hear(False, 4)
        self.assertIsNone(self.run_for(20, rules))
        self.hear(None, 1)
        self.hear(False, 1)
        self.assertEqual(self.run_for(20, rules), "hang")

    def test_an_answer_ends_the_silence(self):
        self.hear(True, 1)
        self.hear(False, 4)
        self.hear(True, 1)
        self.hear(False, 3)
        self.assertIsNone(self.run_for(20, {"hang": True}))


class Acting(Case):
    def setUp(self):
        super().setUp()
        self.sent = []
        p = mock.patch.object(alerts, "send", lambda *a: self.sent.append(a))
        p.start()
        self.addCleanup(p.stop)

    def test_idle(self):
        s = Fake()
        care_task.act(s, "idle", 0)
        self.assertEqual(s.done, ["stop"])
        self.assertEqual(self.sent[0][0], "idle")
        self.assertEqual(history.events("valheim")[0][1], "idle")

    def test_memory_warns_players_first(self):
        s, slept = Fake(players=2), []
        with mock.patch.object(care_task.restarts, "can_warn", return_value=True), \
                mock.patch.object(care_task.restarts, "announce", return_value=True) as say:
            care_task.act(s, "memory", 2, slept.append)
        self.assertEqual((s.done, slept), (["stop", "start"], [300]))
        self.assertIn("5 minutes", say.call_args[0][1])
        care_task.act(s, "memory", 0, slept.append)
        self.assertEqual(slept, [300])  # nobody on, nobody to warn

    def test_hang_is_ended_by_force_only_if_needed(self):
        s = Fake()
        care_task.act(s, "hang", 0)
        self.assertEqual((s.done, self.ops), (["stop", "start"], []))
        s = Fake()
        proc = s.proc = mock.Mock()
        proc.kill.side_effect = lambda: setattr(s, "proc", None)
        s.stop = mock.Mock(side_effect=RuntimeError("no answer"))
        s.find_service = lambda _: {"name": "V", "status": "running"}
        care_task.act(s, "hang", 0)
        self.assertEqual([o["op"] for o in self.ops], ["stop"])
        proc.kill.assert_called_once()
        self.assertEqual(s.done, ["start"])

    def test_failure_is_said(self):
        s = Fake()
        s.stop = mock.Mock(side_effect=RuntimeError("no"))
        care_task.act(s, "idle", 0)
        self.assertEqual(self.sent[0][0], "failed")
        self.assertEqual(history.events("valheim"), [])

    def test_only_services_and_only_with_rules(self):
        s, state = Fake(), mock.Mock()
        state.servers = [s]
        keeper = mock.Mock()
        keeper.judge.return_value = None
        c = care_task.Caretaker(state, keeper)
        for found in (snap(service=None), snap(service="stop_pending"), snap()):
            state.snaps = {"valheim": found}
            c.look()
        keeper.judge.assert_not_called()  # no rules yet
        settings.put("care", {"servers": {"valheim": {"idle_minutes": 30}}})
        for found in (snap(service=None), snap(service="stop_pending")):
            state.snaps = {"valheim": found}
            c.look()
        keeper.judge.assert_not_called()
        state.snaps = {"valheim": snap()}
        c.look()
        keeper.judge.assert_called_once()


class Task(Case):
    def test_on_and_off(self):
        care.save_rules("valheim", {"idle_minutes": 30})
        self.assertEqual([o["op"] for o in self.ops], ["schedule"])
        self.assertIn("HighestAvailable", self.ops[0]["xml"])
        self.assertIn("--care", self.ops[0]["xml"])
        care.save_rules("valheim", {"idle_minutes": 45})
        self.assertEqual(len(self.ops), 1)  # it reads the rules itself
        care.save_rules("valheim", {"friends": True})
        self.assertEqual([o["op"] for o in self.ops], ["schedule", "unschedule"])
        self.assertTrue(care.rules("valheim")["friends"])

    def test_undone_when_windows_says_no(self):
        with mock.patch.object(services, "change", side_effect=services.Cancelled("no")):
            with self.assertRaises(services.Cancelled):
                care.save_rules("valheim", {"hang": True})
        self.assertFalse(care.wanted())

    def test_a_removed_server_takes_its_rules_along(self):
        care.save_rules("valheim", {"idle_minutes": 30})
        settings.remove_server("valheim")
        self.assertEqual(settings.servers(), [])
        self.assertEqual(care.rules("valheim"), care.DEFAULT)
        self.assertFalse(care.wanted())

    def test_older_alert_settings_get_the_new_alert_once(self):
        settings.put("alerts", {"on": True, "kind": "json", "url": "https://x", "events": ["crash"], "disk_gb": 20})
        self.assertEqual(alerts.plan()["events"], ["crash", "care", "news"])
        settings.put("alerts", {**alerts.plan(), "events": ["crash"]})
        self.assertEqual(alerts.plan()["events"], ["crash"])


class Answering(unittest.TestCase):
    def test_steam_query(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as game:
            game.bind(("127.0.0.1", 0))
            port = game.getsockname()[1]

            def reply():
                data, who = game.recvfrom(100)
                self.assertEqual(data, answers.QUERY)
                game.sendto(b"\xff\xff\xff\xffA1234", who)
            threading.Thread(target=reply, daemon=True).start()
            self.assertTrue(answers.steam([port]))
        self.assertFalse(answers.steam([port], .3))

    def test_ways(self):
        games = load_games()[0]
        ways = {g: answers.way(make_server(games[g], {"id": g, "install_dir": "x"})) for g in
                ("minecraft", "palworld", "satisfactory", "valheim", "v_rising", "core_keeper")}
        self.assertEqual(ways, {"minecraft": "minecraft", "palworld": "palworld", "satisfactory": "satisfactory",
                                "valheim": "steam", "v_rising": "steam", "core_keeper": None})

    def test_not_listed_on_steam(self):
        s = make_server(load_games()[0]["v_rising"], {"id": "v", "install_dir": "x"})
        with mock.patch.object(answers, "steam", return_value=False):
            for listed, expected in (("True", False), ("False", None)):
                with mock.patch.object(answers.reach, "_value", return_value=listed):
                    self.assertIs(answers.ask(s), expected)
            with mock.patch.object(answers.remote, "_rcon_settings", return_value=(1, "x")), \
                    mock.patch.object(answers.rcon, "sign_in"):
                self.assertTrue(answers.ask(s))

    def test_a_refusal_is_an_answer(self):
        s = mock.Mock(d={}, player_api=None)
        for code, expected in (("token", True), ("offline", False)):
            s.api.call.side_effect = answers.ApiError("x", code)
            self.assertIs(answers.ask(s), expected)


class Friends(Case):
    def setUp(self):
        super().setUp()
        settings.put("care", {"servers": {"valheim": {"friends": True}}})
        self.valheim, self.secret = Fake(), Fake("secret", "Secret")
        self.state = portal.State()
        self.state.servers = [self.valheim, self.secret]
        self.state.snaps = {"valheim": snap(False, service="stopped"), "secret": snap(False, service="stopped")}
        self.plan = {**portal.DEFAULT, "port": 0, "network": False, "password": portal.hash_password("owner password"),
                     "friends": portal.hash_password("friends password")}
        self.sessions = portal.Sessions()
        self.web = portal.make_web_server(self.state, self.sessions, self.plan)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)

    def ask(self, method, path, body=None, cookie=""):
        c = http.client.HTTPConnection("127.0.0.1", self.web.server_address[1], timeout=10)
        c.request(method, path, json.dumps(body or {}) if method == "POST" else None, {"X-Portal": "1", "Cookie": cookie})
        r = c.getresponse()
        data, cookie = json.loads(r.read()), (r.getheader("Set-Cookie") or "").split(";")[0]
        c.close()
        return r.status, data, cookie

    def test_friends_only_see_and_start_what_they_may(self):
        _, _, me = self.ask("POST", "/api/login", {"password": "friends password"})
        code, data, _ = self.ask("GET", "/api/servers", cookie=me)
        self.assertEqual([s["name"] for s in data["servers"]], ["Valheim"])
        self.assertFalse({"players", "build", "service", "examples"} & set(data["servers"][0]))
        for path in ("valheim/log", "valheim/job"):
            self.assertEqual(self.ask("GET", "/api/servers/" + path, cookie=me)[0], 403)
        for action in ("stop", "restart", "backup", "command", "kick", "update"):
            self.assertEqual(self.ask("POST", "/api/servers/valheim/" + action, cookie=me)[0], 403)
        self.assertEqual(self.ask("POST", "/api/servers/secret/start", cookie=me)[0], 409)
        self.assertEqual(self.ask("POST", "/api/servers/valheim/start", cookie=me)[0], 200)
        end = time.time() + 3
        while not self.valheim.done and time.time() < end:
            time.sleep(.02)
        self.assertEqual((self.valheim.done, self.secret.done), (["start"], []))
        self.assertEqual(history.events("valheim")[0][1:], ("asked", "the web portal"))

    def test_the_owner_still_sees_everything(self):
        _, _, me = self.ask("POST", "/api/login", {"password": "owner password"})
        with mock.patch.object(self.state, "describe", lambda s, _: {"name": s.name}):
            self.assertEqual(len(self.ask("GET", "/api/servers", cookie=me)[1]["servers"]), 2)

    def test_friends_cannot_reset_the_wrong_password_count(self):
        now = portal.Sessions()
        for _ in range(4):
            now.claim("a")
        now.claim("a")
        now.begin("a", friend=True)
        self.assertEqual(now.claim("a"), 0)
        self.assertGreater(now.claim("a"), 0)

    def test_saving_their_password(self):
        base = {"on": False, "port": 8770, "network": False, "from": ""}
        portal.save(base, "owner password", "friends password")
        self.assertTrue(portal.check_password(portal.plan()["friends"], "friends password"))
        with self.assertRaises(portal.PortalError):
            portal.save(base, "", "owner password")
        with self.assertRaises(portal.PortalError):
            portal.save(base, "friends password")
        portal.save(base)
        self.assertTrue(portal.plan()["friends"])
        portal.save(base, "", "")
        self.assertIsNone(portal.plan()["friends"])


class Discord(Case):
    def setUp(self):
        super().setUp()
        settings.put("care", {"servers": {"valheim": {"friends": True}, "v2": {"friends": True}}})
        self.state = portal.State()
        self.valheim, self.modded = Fake(), Fake("v2", "Valheim Modded")
        self.state.servers = [self.valheim, self.modded, Fake("secret", "Secret")]
        self.state.snaps = {s.id: snap(False, service="stopped") for s in self.state.servers}
        self.bot, self.said, self.messages = discord_bot.Bot(self.state), [], [{"id": "5", "content": "<@9> start valheim"}]
        p = mock.patch.object(discord_bot, "call", self.call)
        p.start()
        self.addCleanup(p.stop)

    def call(self, method, path, body=None, secret=None):
        if method == "POST":
            return self.said.append(body)
        if path == "/users/@me":
            return {"id": "9", "username": "Servers"}
        after = int(path.partition("after=")[2] or 0)
        return [m for m in reversed(self.messages) if int(m["id"]) > after]

    def hear(self, text, **author):
        self.messages.append({"id": str(len(self.messages) + 10), "content": text, "author": author})
        self.bot.look("1")
        return self.said[-1]["content"] if self.said else None

    def test_conversation(self):
        self.bot.look("1")
        self.assertEqual(self.said, [])  # what was said before it came isn't acted on
        self.assertIsNone(self.hear("start valheim"))  # not to the bot
        self.assertIsNone(self.hear("<@9> start valheim", bot=True))
        self.assertIn("Valheim: stopped", self.hear("<@9> hi"))
        self.assertNotIn("Secret", self.said[-1]["content"])
        self.assertIn("Which one?", self.hear("<@9> start secret"))
        self.assertIn("Starting Valheim Modded", self.hear("<@9> start modded"))
        self.assertIn("Starting Valheim.", self.hear("<@!9> START valheim!"))
        self.state.snaps["valheim"] = snap()
        self.bot.look("1")
        self.assertEqual(self.said[-1]["content"], "Valheim is up.")
        self.assertIn("already running", self.hear("<@9> start valheim"))
        self.assertTrue(all(m["allowed_mentions"] == {"parse": []} for m in self.said))

    def test_token(self):
        with self.assertRaises(discord_bot.Error):
            discord_bot.save_token("hello")
        discord_bot.save_token("Bot " + "a1b2" * 10 + ".x-y")
        self.assertEqual(discord_bot.token(), "a1b2" * 10 + ".x-y")
        with self.assertRaises(discord_bot.Error):
            discord_bot.check("x", "general")


class Pages(Case):
    def setUp(self):
        super().setUp()
        from PyQt5 import QtWidgets as W
        self.app = W.QApplication.instance() or W.QApplication([])
        self.win = mock.Mock(job=None, servers=[])
        self.win.run_job = lambda title, work, done=None, **_: (work(print), done and done())

    def test_automation_tab(self):
        from manager.care_tab import CareTab
        games = load_games()[0]
        tab = CareTab(self.win, make_server(games["valheim"], {"id": "valheim", "install_dir": "x"}))
        tab.refresh(snap(service=None))
        tab.idle.setChecked(True)
        self.assertFalse(tab.save_b.isEnabled())  # not a service
        tab.refresh(snap())
        self.assertTrue(tab.save_b.isEnabled())
        tab.save()
        self.assertEqual(care.rules("valheim")["idle_minutes"], 30)
        self.assertFalse(tab.save_b.isEnabled())
        tab = CareTab(self.win, make_server(games["core_keeper"], {"id": "c", "install_dir": "x"}))
        self.assertFalse(tab.idle.isEnabled() or tab.hang.isEnabled())

    def test_history_tab(self):
        from PyQt5 import QtGui
        from manager.history_tab import HistoryTab
        from manager.ui import theme
        now = time.time()
        with history._open() as db:
            db.executemany("INSERT INTO samples VALUES (?, ?, ?, ?, ?)",
                           [("valheim", int(now - i * 60), None if i < 5 else i % 3, 4.0, 2 * GB) for i in range(200) if i % 90])
        history.note("valheim", "crashed", at=now - 4000)
        tab = HistoryTab(self.win, Fake(), theme())
        tab.resize(800, 600)
        tab.refresh()
        self.assertEqual(tab.table.rowCount(), 1)
        self.assertEqual(len(tab.graphs.marks), 1)
        tab.grab()
        g = tab.graphs
        g.at = 10
        self.assertIn("GB memory", g.read_out(g.rows[10][0]))
        g.mouseMoveEvent(QtGui.QMouseEvent(QtGui.QMouseEvent.MouseMove, g.rect().center(), g.mapToGlobal(g.rect().center()),
                                           __import__("PyQt5.QtCore").QtCore.Qt.NoButton, __import__("PyQt5.QtCore").QtCore.Qt.NoButton,
                                           __import__("PyQt5.QtCore").QtCore.Qt.NoModifier))
        tab.turn_on()
        self.assertTrue(status.wanted())
        tab.refresh()
        self.assertFalse(tab.off.isVisibleTo(tab))

    def test_discord_and_portal_pages(self):
        from manager.discord_page import DiscordPage
        from manager.portal_page import PortalPage
        page = DiscordPage(self.win)
        page.on.setChecked(True)
        self.assertFalse(page.save_b.isEnabled())
        page.token.setText("a1b2" * 10)
        page.channel.setText("1" * 18)
        with mock.patch.object(discord_bot, "check", return_value=("Servers", "games")):
            page.save()
        self.assertTrue(care.wanted())
        self.assertIn("#games", page.state.text())
        page = PortalPage(self.win)
        page.password.setText("owner password")
        page.again.setText("owner password")
        page.friends.setChecked(True)
        self.assertFalse(page.save_b.isEnabled())
        page.friends_password.setText("friends password")
        self.assertTrue(page.save_b.isEnabled())
        page.save()
        self.assertTrue(portal.plan()["friends"])


if __name__ == "__main__":
    unittest.main()
