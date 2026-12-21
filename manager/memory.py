"""Whether the PC has enough free memory to start one more server. When it runs out, every server slows down or crashes.

What a server needs is the most it used over the last days (history.py). A Minecraft server without a history needs what its
settings give Java. For others it isn't known, and then only a PC that's nearly full counts as a problem."""
import os
import re
import time

import psutil

from . import history, settings

GB = 2 ** 30
DEFAULT = {"on": True, "spare_gb": 1.0}
UNKNOWN = 2 * GB  # what a server nothing is known about has to find at least
LOADING = 10 * 60  # seconds after its start in which a server may still be growing to its usual size


def plan():
    saved = settings.get("memory_check")
    return {**DEFAULT, **(saved if isinstance(saved, dict) else {})}


def java_limit(server):
    """What a Minecraft server's settings let Java use, with something for Java itself, or None."""
    if server.d.get("engine") != "minecraft":
        return None
    from .minecraft import memory_file
    name = memory_file(server.dir, server.d.get("start_script") or "")
    try:
        with open(os.path.join(server.dir, name), encoding="utf-8", errors="replace") as f:
            lines = [x for x in f if not re.match(r"\s*(#|rem\b|::)", x, re.I)]
    except OSError:
        return None
    m = re.search(r"(?<!\S)-Xmx(\d+)([gmk]?)", " ".join(lines), re.I)
    return m and int(int(m.group(1)) * {"g": GB, "m": 2 ** 20, "k": 1024, "": 1}[m.group(2).lower()] * 1.1)


def needs(server):
    """Bytes, or None if that isn't known."""
    return history.peak(server.id) or java_limit(server)


def still_coming(server, servers, snaps, promised=None):
    """What other servers that have just been started will still take. promised: {id: when it was asked to start}"""
    total, now = 0, time.time()
    for s in servers:
        snap = snaps.get(s.id) or {}
        since = snap.get("started") if snap.get("running") else (promised or {}).get(s.id)
        if s.id != server.id and since and now - since < LOADING:
            total += max(0, (needs(s) or UNKNOWN) - (snap.get("memory") or 0 if snap.get("running") else 0))
    return total


def shortage(server, servers=(), snaps=None, promised=None):
    """None if it fits, or else {"needs": bytes or None, "free": bytes}. Free is what's left for this server."""
    p = plan()
    if not p["on"]:
        return None
    need = needs(server)
    free = psutil.virtual_memory().available - p["spare_gb"] * GB - still_coming(server, servers, snaps or {}, promised)
    return {"needs": need, "free": max(0, free)} if free < (need or UNKNOWN) else None


def explain(server, short):
    need = (f"{server.name} usually uses up to {short['needs'] / GB:.1f} GB" if short["needs"] else
            f"It isn't known yet how much memory {server.name} uses")
    return (f"{need}, and the PC has about {short['free'] / GB:.1f} GB left for it. When memory runs out, all servers get slow or "
            "crash.")
