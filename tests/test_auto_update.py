"""Checking for game updates and updating on a schedule. Nothing is downloaded and no Windows task is made."""
import os
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from manager import auto_update, servers, services, settings, steamcmd  # noqa: E402

ANSWER = """Steam Console Client
AppID : 10, change number : 5/5, last change : Sat Dec 19 11:39:57 2026
"10"
{
"common"
{
"name" "A \\"quoted\\" { name"
}
"depots"
{
"11"
{
"manifests"
{
}
}
"branches"
{
"public"
{
"buildid" "200"
}
"beta"
{
"buildid" "300"
"pwdrequired" "1"
}
}
}
}
AppID : 20, change number : 5/5, last change : Sat Dec 19 11:39:57 2026
"20"
{
}"""


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.patch(settings, "PATH", os.path.join(self.dir, "settings.json"))
        self.patch(auto_update, "HISTORY", os.path.join(self.dir, "history.txt"))

    def patch(self, target, name, value):
        p = mock.patch.object(target, name, value)
        p.start()
        self.addCleanup(p.stop)
        return value

    def server(self, key, build="100", branch=None, online=0):
        folder = os.path.join(self.dir, key)
        os.makedirs(os.path.join(folder, "steamapps"))
        self.set_build(folder, build, branch)
        s = servers.Server({"id": key, "name": key.upper(), "install_dir": folder, "executable": "x.exe",
                            "steam_app_id": 10})
        s.online = mock.Mock(side_effect=online) if isinstance(online, list) else mock.Mock(return_value=online)
        s.update_and_restart = mock.Mock(side_effect=lambda *a: self.set_build(folder, "200", branch))
        return s

    def set_build(self, folder, build, branch=None):
        with open(os.path.join(folder, "steamapps", "appmanifest_10.acf"), "w") as f:
            f.write(f'"buildid" "{build}"\n"LastUpdated" "1"\n' + (f'"BetaKey" "{branch}"\n' if branch else ""))


class Checking(Base):
    def test_reads_steams_answer(self):
        with mock.patch.object(steamcmd, "run", side_effect=lambda e, a, report: [report(x) for x in ANSWER.splitlines()]):
            self.assertEqual(steamcmd.latest_builds(sys.executable, [10, 20]), {10: {"public": "200", "beta": "300"}})

    def test_an_empty_answer_is_an_error(self):
        with mock.patch.object(steamcmd, "run") as run, self.assertRaises(steamcmd.SteamCmdError):
            steamcmd.latest_builds(sys.executable, [10])
        self.assertEqual(run.call_count, 2)

    def test_compares_with_the_version_the_server_is_on(self):
        a, b, c = self.server("a"), self.server("b", "300", "beta"), self.server("c", "1", "gone")
        with mock.patch.object(steamcmd, "latest_builds", return_value={10: {"public": "200", "beta": "300"}}):
            found = auto_update.latest([a, b, c])
        self.assertEqual(found, {"a": "200", "b": "300"})
        self.assertEqual([auto_update.is_old(s, found.get(s.id)) for s in (a, b, c)], [True, False, False])


class Restarting(unittest.TestCase):
    def test_starts_again_even_if_the_update_fails(self):
        s = servers.Server({"id": "a", "name": "A", "install_dir": os.path.dirname(sys.executable),
                            "executable": os.path.basename(sys.executable)})
        for running in (True, False):
            with mock.patch.object(steamcmd, "check_free"), mock.patch.object(s, "process", return_value=running), \
                    mock.patch.object(s, "stop") as stop, mock.patch.object(s, "start") as start, \
                    mock.patch.object(s, "update", side_effect=servers.ServerError("no")):
                with self.assertRaises(servers.ServerError):
                    s.update_and_restart("x", False, lambda _: None)
            self.assertEqual((stop.called, start.called), (running, running))

    def test_tries_once_more_with_a_full_check(self):
        s = servers.Server({"id": "a", "name": "A", "install_dir": "x", "executable": "y"})
        no = servers.ServerError("no")
        for results, builds, works in (([None], ["2", "2"], True), ([None, None], ["1", "2"], True),
                                       ([no, None], ["2"], True), ([None, None], ["1", "1"], False), ([no, no], [], False)):
            with mock.patch.object(steamcmd, "check_free"), mock.patch.object(s, "process", return_value=None), \
                    mock.patch.object(s, "backup_first"), \
                    mock.patch.object(s, "installed_build", side_effect=[{"build": b} for b in builds]), \
                    mock.patch.object(s, "update", side_effect=results) as update:
                try:
                    s.update_and_restart("x", False, lambda _: None, None, "2")
                    worked = True
                except servers.ServerError:
                    worked = False
            self.assertEqual((worked, [c[0][1] for c in update.call_args_list]), (works, [False, True][:len(results)]))


class ForgottenBuild(Base):
    """Steam refuses the file list of an old installed build."""
    def update(self, *answers):
        s = self.server("a", branch="beta")
        del s.update_and_restart
        record, calls = os.path.join(s.dir, "steamapps", "appmanifest_10.acf"), []

        def run(exe, args, report, progress):
            calls.append((args, os.path.exists(record)))
            answer = answers[len(calls) - 1]
            if answer.startswith("Success") and not os.path.exists(record):
                self.set_build(s.dir, "200", "beta")
            report(answer)
        with mock.patch.object(steamcmd, "run", side_effect=run), mock.patch.object(s, "process", return_value=None):
            try:
                s.update("x", False, lambda _: None)
            except servers.ServerError:
                calls.append("failed")
        return calls, s.installed_build()["build"], os.listdir(os.path.dirname(record))

    def test_compares_the_files_instead(self):
        calls, build, files = self.update("Error! App '10' state is 0x6 after update job.", "Success! App '10' fully installed.")
        self.assertEqual([there for _, there in calls], [True, False])
        self.assertTrue({"validate", "-beta", "beta"} <= set(calls[1][0]))
        self.assertEqual((build, files), ("200", ["appmanifest_10.acf"]))

    def test_puts_the_record_back_if_that_fails_too(self):
        calls, build, files = self.update(*["Error! App '10' state is 0x6 after update job."] * 2)
        self.assertEqual((len(calls), calls[2], build, files), (3, "failed", "100", ["appmanifest_10.acf"]))

    def test_other_errors_leave_it_alone(self):
        calls, _, _ = self.update("Error! App '10' state is 0x202 after update job.")
        self.assertEqual((len(calls), calls[1]), (2, "failed"))


class Schedule(Base):
    PLAN = {"on": True, "day": None, "time": "04:30", "wait": True, "servers": ["a"]}

    def test_saving_only_asks_windows_when_needed(self):
        self.patch(auto_update, "_my_sid", lambda: "S-1")
        with mock.patch.object(services, "change") as change:
            auto_update.save_schedule(self.PLAN)
            self.assertEqual(change.call_args[0][0][0]["op"], "schedule")
            auto_update.save_schedule({**self.PLAN, "servers": ["a", "b"], "wait": False})
            self.assertEqual(change.call_count, 1)
            auto_update.save_schedule({**self.PLAN, "day": 2})
            self.assertEqual(change.call_count, 2)
            settings.put("schedule", {**auto_update.schedule(), "program": "C:\\old.exe"})
            self.assertTrue(auto_update.moved())
            auto_update.save_schedule({**self.PLAN, "on": False})
            self.assertEqual(change.call_args[0][0][0]["op"], "unschedule")
        self.assertFalse(auto_update.schedule()["on"])

    def test_declining_permission_keeps_the_old_schedule(self):
        with mock.patch.object(services, "change", side_effect=services.Cancelled("no")):
            with self.assertRaises(services.Cancelled):
                auto_update.save_schedule(self.PLAN)
        self.assertFalse(auto_update.schedule()["on"])

    def test_the_task(self):
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        for day, count in ((None, 7), (6, 1)):
            tree = ET.fromstring(auto_update.task_xml({**self.PLAN, "day": day}, "S-1").encode("utf-16"))
            days = tree.find(".//t:DaysOfWeek", ns)
            self.assertEqual(len(days), count)
            self.assertTrue(tree.find(".//t:StartBoundary", ns).text.endswith("T04:30:00"))
            self.assertIn("--scheduled-update", tree.find(".//t:Arguments", ns).text)
        self.assertTrue(days[0].tag.endswith("Sunday"))

    def run_with(self, found, plan=None, latest=None, admin=True, service=None):
        settings.put("schedule", {**self.PLAN, "servers": [s.id for s in found], **(plan or {})})
        clock = [0]
        for s in found:
            s.find_service = lambda _: service
        with mock.patch.object(auto_update, "load_servers", return_value=(found, [])), \
                mock.patch.object(auto_update, "load_games", return_value=({}, [])), \
                mock.patch.object(auto_update, "latest", latest or (lambda which: {s.id: "200" for s in which})), \
                mock.patch.object(services, "list_services", return_value=[]), \
                mock.patch.object(services, "is_admin", return_value=admin), \
                mock.patch.object(auto_update.time, "time", lambda: clock[0]), \
                mock.patch.object(auto_update.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n)):
            code = auto_update.run_scheduled()
        return code, "\n".join(auto_update.history())

    def test_updates_only_what_is_old(self):
        a, b = self.server("a"), self.server("b", "200")
        code, text = self.run_with([a, b])
        self.assertEqual((code, a.update_and_restart.call_count, b.update_and_restart.called), (0, 1, False))
        self.assertIn("A: updated from build 100 to 200", text)

    def test_servers_that_are_not_ticked_or_a_schedule_that_is_off(self):
        a = self.server("a")
        self.run_with([a], {"servers": []})
        self.run_with([a], {"on": False})
        a.update_and_restart.assert_not_called()

    def test_waits_for_players(self):
        a, b = self.server("a", online=[2, 1, 0]), self.server("b", online=None)
        code, text = self.run_with([a, b])
        self.assertEqual((code, a.online.call_count), (0, 3))
        self.assertEqual(text.count("Waiting"), 1)
        self.assertLess(text.index("B: updated"), text.index("A: updated"))

    def test_gives_up_if_they_keep_playing(self):
        a = self.server("a", online=3)
        _, text = self.run_with([a])
        a.update_and_restart.assert_not_called()
        self.assertIn("still playing", text)
        self.run_with([a], {"wait": False})
        a.update_and_restart.assert_called_once()

    def test_a_failure_is_recorded_and_the_rest_still_update(self):
        a, b, c = self.server("a"), self.server("b"), self.server("c")
        a.update_and_restart = mock.Mock(side_effect=servers.ServerError("It wouldn't stop."))
        code, text = self.run_with([a, b, c])
        self.assertEqual(code, 1)
        self.assertIn("A: not updated. It wouldn't stop.", text)
        self.assertIn("B: updated", text)
        self.assertIn("C: updated", text)

    def test_waits_for_another_steamcmd_but_not_forever(self):
        a, tries = self.server("a"), []

        def busy_twice(which):
            tries.append(1)
            if len(tries) < 3:
                raise steamcmd.Busy("busy")
            return {"a": "200"}
        self.assertEqual(self.run_with([a], latest=busy_twice)[0], 0)
        self.assertEqual(self.run_with([a], latest=mock.Mock(side_effect=steamcmd.Busy("busy")))[0], 1)

    def test_never_asks_for_permission_unattended(self):
        a = self.server("a")
        _, text = self.run_with([a], admin=False, service={"status": "running"})
        a.update_and_restart.assert_not_called()
        self.assertIn("isn't allowed to stop it", text)


if __name__ == "__main__":
    unittest.main()
