"""What each server did over the last days: players, CPU and memory every minute, and when it started, stopped, crashed or
was restarted. The background task (see status.py) records it, so it goes on while the app is closed."""
import contextlib
import os
import sqlite3
import time

from . import paths, settings

FILE = os.path.join(paths.DATA, "history.db")
EVERY = 60  # seconds between samples
KEEP, KEEP_EVENTS = 8 * 86400, 60 * 86400
RANGES = {"day": (86400, 120), "week": (7 * 86400, 900)}  # how far back, and how many seconds each point stands for
KINDS = {"started": "Started", "stopped": "Stopped", "crashed": "Stopped by itself, probably a crash",
         "restarted": "Restarted", "memory": "Restarted because it used too much memory",
         "hang": "Restarted because it stopped answering", "idle": "Stopped because nobody was playing",
         "asked": "Started by a friend"}
REST_OF = {"memory": {"stopped", "started", "restarted"}, "hang": {"stopped", "started", "restarted", "crashed"},
           "idle": {"stopped"}, "asked": {"started"}}
PROBLEMS = {"crashed", "memory", "hang"}


def plan():
    saved = settings.get("history")
    return {"on": False, **(saved if isinstance(saved, dict) else {})}


@contextlib.contextmanager
def _open():
    db = sqlite3.connect(FILE, timeout=5)
    try:
        db.execute("PRAGMA journal_mode=WAL")  # the app can read while the task writes
        db.execute("CREATE TABLE IF NOT EXISTS samples (server TEXT, at INTEGER, players INTEGER, cpu REAL, memory INTEGER, "
                   "PRIMARY KEY (server, at)) WITHOUT ROWID")
        db.execute("CREATE TABLE IF NOT EXISTS events (server TEXT, at REAL, kind TEXT, detail TEXT)")
        db.execute("CREATE INDEX IF NOT EXISTS events_at ON events (server, at)")
        with db:
            yield db
    finally:
        db.close()


def note(server_id, kind, detail="", at=None):
    """Keeps one event. Never raises: what's being noted matters more than the note."""
    try:
        with _open() as db:
            db.execute("INSERT INTO events VALUES (?, ?, ?, ?)", (server_id, at or time.time(), kind, detail))
    except (sqlite3.Error, OSError):
        pass


class Recorder:
    """Fed what a server looks like every few seconds, and keeps one line a minute for those that run."""

    def __init__(self, clock=time.time):
        self.clock, self.seen, self.since, self.tidied = clock, {}, clock(), 0

    def add(self, server, snap):
        if snap["running"]:
            self.seen.setdefault(server.id, []).append((server.counted(snap), snap.get("cpu") or 0, snap.get("memory") or 0))

    def save(self):
        """Call after each look. Writes when a minute has passed."""
        now = self.clock()
        if now - self.since < EVERY:
            return
        seen, self.seen, self.since, rows = self.seen, {}, now, []
        for server_id, found in seen.items():
            players = [p for p, _, _ in found if p is not None]
            rows.append((server_id, int(now), max(players) if players else None,
                         round(sum(c for _, c, _ in found) / len(found), 2), max(m for _, _, m in found)))
        try:
            with _open() as db:
                db.executemany("INSERT OR REPLACE INTO samples VALUES (?, ?, ?, ?, ?)", rows)
                if now - self.tidied > 3600:
                    db.execute("DELETE FROM samples WHERE at < ?", (now - KEEP,))
                    db.execute("DELETE FROM events WHERE at < ?", (now - KEEP_EVENTS,))
                    self.tidied = now
        except (sqlite3.Error, OSError):
            pass  # a minute is missing


def samples(server_id, span="day", now=None):
    """[(time, players or None, CPU %, memory in bytes)], oldest first, one for each step of the range that has any."""
    back, step = RANGES[span]
    if not os.path.isfile(FILE):
        return []
    with _open() as db:
        return db.execute("SELECT MIN(at), MAX(players), AVG(cpu), MAX(memory) FROM samples WHERE server = ? AND at >= ? "
                          "GROUP BY at / ? ORDER BY 1", (server_id, (now or time.time()) - back, step)).fetchall()


def events(server_id, span="day", now=None):
    """[(time, kind, detail)], newest first."""
    if not os.path.isfile(FILE):
        return []
    with _open() as db:
        found = db.execute("SELECT at, kind, detail FROM events WHERE server = ? AND at >= ? ORDER BY at DESC LIMIT 500",
                           (server_id, (now or time.time()) - RANGES[span][0])).fetchall()
    # What the app did itself is also noticed as a stop and a start. One line is enough.
    said = [(at, REST_OF[kind]) for at, kind, _ in found if kind in REST_OF]
    return [e for e in found if not any(e[1] in rest and -10 <= e[0] - at <= 900 for at, rest in said)]


