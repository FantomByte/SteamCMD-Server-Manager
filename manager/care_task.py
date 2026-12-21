"""The background task that restarts and stops servers by the rules in care.py, and answers friends on Discord."""
import sys
import threading
import time

from . import alerts, answers, auto_update, care, discord_bot, history, portal, restarts, services, status, timed

EVERY, ASK_EVERY = 10, 60
WARNING = 5  # minutes players get before a restart over memory

SAID = {"memory": "it used more memory than the limit", "hang": "it had stopped answering"}


def end_hanging(server):
    """Stops a server that may not listen any more. It's asked first, and ended by force only if that doesn't work."""
    try:
        server.stop()
    except Exception:
        pass
    p = server.process()
    if not p:
        return
    service = server.find_service(services.list_services())
    if service and service["status"] != "stopped":
        services.change([{"op": "stop", "name": service["name"], "timeout": server.stop_timeout + 30}])
    p = server.process()
    if p:
        p.kill()
        p.wait(30)


def restart(server, why, playing, sleep=time.sleep):
    """playing: how many are on, or None if that isn't known."""
    if why == "hang":
        end_hanging(server)
        return server.start()
    if playing != 0 and restarts.can_warn(server) and restarts.announce(
            server, f"The server restarts in {WARNING} minutes, because it's low on memory."):
        before = server.process()
        sleep(WARNING * 60)
        if not before or server.process() != before:
            return  # someone else stopped or restarted it meanwhile
    server.while_stopped(lambda: None, lambda _: None)


def act(server, why, playing, sleep=time.sleep):
    """Does it and says so. Never raises."""
    at = time.time()
    doing = "stopped" if why == "idle" else "restarted"
    try:
        auto_update._allowed(server)
        if why == "idle":
            server.stop()
            reason, event = "nobody was playing", "idle"
        else:
            restart(server, why, playing, sleep)
            reason, event = SAID[why], "care"
        history.note(server.id, why, at=at)
        auto_update.record(f"{server.name}: {doing}, because {reason}.")
        alerts.send(event, f"{server.name} was {doing}", f"{server.name} was {doing}, because {reason}.")
    except Exception as e:
        auto_update.record(f"{server.name}: not {doing}. {e}")
        alerts.send("failed", f"{server.name} wasn't {doing}", f"{server.name} should have been {doing} automatically, but that "
                    f"didn't work. {e}")


class Caretaker:
    def __init__(self, state=None, keeper=None):
        self.state, self.keeper = state or portal.State(), keeper or care.Keeper()
        self.busy, self.asking, self.asked = set(), set(), {}
        self.timed = timed.Runner()

    def look(self):
        self.state.look()
        self.timed.look(list(self.state.servers), self.state.snaps, care.rules)
        for s in list(self.state.servers):
            snap, r = self.state.snaps.get(s.id), care.rules(s.id)
            if not snap or s.id in self.busy or not care.acts(r) or not snap.get("service"):
                continue
            if snap["service"]["status"] != "running":
                continue  # it's being stopped or started, or runs in a window of its own
            why = self.keeper.judge(s, snap, r)
            if why == "again":
                auto_update.record(f"{s.name}: needs another restart within an hour of the last one, so it's left alone.")
                alerts.send("failed", f"{s.name} needs another restart", f"{s.name} was restarted less than an hour ago and "
                            "already uses too much memory or doesn't answer again. It's left alone now. If its memory limit "
                            "is lower than what it normally uses, raise the limit.")
            elif why:
                self.keeper.acted(s, why)
                self._start(self.busy, s.id, act, s, why, s.counted(snap))
            elif r["hang"] and snap["running"] and s.id not in self.asking and \
                    time.monotonic() - self.asked.get(s.id, -ASK_EVERY) >= ASK_EVERY:
                self.asked[s.id] = time.monotonic()
                self._start(self.asking, s.id, self._ask, s)

    def _ask(self, server):
        self.keeper.heard(server, answers.ask(server))

    @staticmethod
    def _start(where, key, work, *args):
        where.add(key)

        def run():
            try:
                work(*args)
            finally:
                where.discard(key)
        threading.Thread(target=run, daemon=True).start()


def serve():
    """What the task runs. Ends when there's nothing to do any more or the app was replaced."""
    if not care.wanted():
        return 0
    program, caretaker = status._identity(sys.executable), Caretaker()
    bot = discord_bot.Bot(caretaker.state)
    threading.Thread(target=bot.run, daemon=True).start()
    while True:
        try:
            caretaker.look()
        except Exception:
            pass  # settings.json is being written, for example
        time.sleep(EVERY)
        busy = caretaker.busy or any((caretaker.state.jobs.show(s.id) or {}).get("running") for s in caretaker.state.servers)
        if not busy and (status._identity(sys.executable) != program or not care.wanted()):
            return 0
