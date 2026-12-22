"""Cancelling an update or backup that's going on. The work runs in a thread with a token, and looks at places where it can
stop without leaving a mess. Without a token, none of this does anything.

Cancelled isn't an Exception, like KeyboardInterrupt, so code that carries on after a problem doesn't carry on after this.

What runs outside the window, such as a scheduled update, writes down that it's going on in the "working" folder. The window
shows it, and asks it to stop by putting a file next to it."""
import contextlib
import json
import os
import subprocess
import threading
import time
import uuid

import psutil

from . import paths

WORKING = os.path.join(paths.DATA, "working")
LOOK = 1  # seconds between looks for a request from the window
_here = threading.local()


class Cancelled(BaseException):
    def __init__(self, text="Cancelled.", stays_off=False):
        """stays_off: a server stopped for this mustn't be started again."""
        super().__init__(text)
        self.stays_off = stays_off


class Token:
    def __init__(self, title=""):
        self.title, self.event, self.lock = title, threading.Event(), threading.Lock()
        self.stoppers, self.shields, self.too_late = [], 0, None

    def ask(self):
        """Asks for it to stop. Returns at once; what has to be ended is ended in a thread of its own."""
        self.event.set()
        threading.Thread(target=self._stop, daemon=True).start()

    def wanted(self):
        """Whether to stop here and now."""
        return self.event.is_set() and not self.shields and not (self.too_late and self.too_late())

    def _stop(self):
        if self.wanted():
            with self.lock:
                todo = list(self.stoppers)
            for stop in todo:
                try:
                    stop()
                except Exception:
                    pass  # it ended by itself


def current():
    return getattr(_here, "token", None)


@contextlib.contextmanager
def using(token):
    """The work in here can be cancelled with this token."""
    was, _here.token = current(), token
    try:
        yield token
    finally:
        _here.token = was


def check():
    """Raises Cancelled if that was asked for. For places where it's safe to stop."""
    token = current()
    if token and token.wanted():
        raise Cancelled


@contextlib.contextmanager
def shielded():
    """What's in here is finished whatever happens, such as putting an old version back."""
    token = current()
    if token:
        token.shields += 1
    try:
        yield
    finally:
        if token:
            token.shields -= 1


@contextlib.contextmanager
def unless(too_late):
    """In here, a request to cancel is ignored once too_late() says so."""
    token = current()
    if not token:
        yield
        return
    was, token.too_late = token.too_late, too_late
    try:
        yield
    finally:
        token.too_late = was


@contextlib.contextmanager
def stopping(stop):
    """Calls stop() when cancelled while in here, for work that waits for something else, such as a program."""
    token = current()
    if not token:
        yield
        return
    with token.lock:
        token.stoppers.append(stop)
    try:
        if token.wanted():
            stop()
        yield
    finally:
        with token.lock:
            token.stoppers.remove(stop)


def sleep(seconds):
    if not current():
        return time.sleep(seconds)
    while seconds > 0:
        check()
        time.sleep(min(LOOK, seconds))
        seconds -= LOOK
    check()


def read(response, limit):
    """response.read(limit), a piece at a time."""
    if not current():
        return response.read(limit)
    out = bytearray()
    while len(out) < limit:
        check()
        piece = response.read(min(2 ** 18, limit - len(out)))
        if not piece:
            break
        out += piece
    return bytes(out)


def end_tree(pid):
    """Ends a program this app started, and what that started."""
    try:
        top = psutil.Process(pid)
        found = top.children(recursive=True) + [top]
    except psutil.Error:
        return
    for p in found:
        try:
            p.kill()
        except psutil.Error:
            pass


def run(args, timeout=None, **more):
    """subprocess.run, ended when cancelled."""
    if not current():
        return subprocess.run(args, timeout=timeout, **more)
    check()
    if more.pop("capture_output", False):
        more.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with subprocess.Popen(args, **more) as p, stopping(lambda: end_tree(p.pid)):
        try:
            out, err = p.communicate(timeout=timeout)
        except BaseException:
            end_tree(p.pid)
            raise
    check()
    return subprocess.CompletedProcess(args, p.returncode, out, err)


# ---- outside the window ----
def _born(pid):
    try:
        return psutil.Process(pid).create_time()
    except psutil.NoSuchProcess:
        return None
    except psutil.Error:
        return -1  # it's there, but can't be looked at


@contextlib.contextmanager
def shared(title):
    """The window can see and cancel the work in here, which runs in another process. Inside work that has a token already,
    this does nothing."""
    if current():
        yield current()
        return
    token, done = Token(title), threading.Event()
    note = os.path.join(WORKING, f"{os.getpid()}-{uuid.uuid4().hex[:8]}.json")

    def write():
        try:
            os.makedirs(WORKING, exist_ok=True)
            with open(note, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "born": _born(os.getpid()), "title": token.title}, f)
        except OSError:
            pass  # then it can't be cancelled, but it's done all the same

    def watch():
        while not done.wait(LOOK):
            if os.path.exists(note + ".cancel"):
                return token.ask()
    token.write = write
    write()
    threading.Thread(target=watch, daemon=True).start()
    try:
        with using(token):
            yield token
    finally:
        done.set()
        _forget(note)


def say(title):
    """Changes what the window shows for shared work."""
    token = current()
    if token and hasattr(token, "write") and token.title != title:
        token.title = title
        token.write()


def _forget(note):
    for path in (note, note + ".cancel"):
        try:
            os.remove(path)
        except OSError:
            pass


def others():
    """What's going on outside the window: [(note, title, whether it was asked to stop)]."""
    try:
        names = sorted(n for n in os.listdir(WORKING) if n.endswith(".json"))
    except OSError:
        return []
    out = []
    for name in names:
        note = os.path.join(WORKING, name)
        try:
            with open(note, encoding="utf-8") as f:
                about = json.load(f)
            born = _born(int(about["pid"]))
            if born is None or born != -1 and about["born"] != -1 and abs(born - about["born"]) > 1:
                _forget(note)  # it was cut off, for example because the PC was turned off
                continue
            out.append((note, str(about["title"]), os.path.exists(note + ".cancel")))
        except (OSError, ValueError, KeyError, TypeError):
            continue  # being written
    return out


def ask_other(note):
    with open(note + ".cancel", "w"):
        pass
