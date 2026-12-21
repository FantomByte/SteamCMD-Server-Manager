"""Whether a running server still answers, for noticing one that hangs while its program is still there.

Each game is asked in a way that changes nothing: Minecraft's server list ping, the Palworld and Satisfactory APIs, Steam's
server query, signing in to RCON, or telnet. Some games can't be asked at all."""
import socket
import time

from . import minecraft, rcon, reach, remote
from .satisfactory_api import ApiError

QUERY = b"\xff\xff\xff\xffTSource Engine Query\x00"
WAIT = 8


def way(server):
    """How this server can be asked, or None."""
    if server.d.get("engine") == "minecraft":
        return "minecraft"
    if server.player_api:
        return "palworld"
    if server.api:
        return "satisfactory"
    if (server.d.get("reach") or {}).get("steam"):
        return "steam"
    if server.telnet:
        return "telnet"
    return "rcon" if remote.how(server) == "rcon" else None


def steam(ports, wait=3.0):
    """Whether anything on these ports of this PC answers Steam's server query."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for port in ports:
            s.sendto(QUERY, ("127.0.0.1", port))
        end = time.monotonic() + wait
        while time.monotonic() < end:
            s.settimeout(max(.05, end - time.monotonic()))
            try:
                if s.recvfrom(2048)[0].startswith(b"\xff\xff\xff\xff"):
                    return True
            except ConnectionResetError:
                continue  # Windows says that nothing listens on one of them
            except OSError:
                return False
    return False


def _rcon(server):
    port, password = remote._rcon_settings(server)
    rcon.sign_in(port, password, timeout=WAIT)
    return True


def _listed(server):
    """Whether its settings put it on Steam's server list."""
    when = server.d["reach"].get("steam_when")
    return not when or str(reach._value(server, {"setting": when["setting"]})) in [str(v) for v in when["values"]]


def ask(server):
    """True if it answers, False if it doesn't, None if this server can't be asked. Can take some seconds."""
    how = way(server)
    try:
        if how == "minecraft":
            minecraft.ping(int(server._setting({"config": "settings", "field": "server-port"}) or 25565), timeout=WAIT)
            return True
        if how == "palworld":
            found = server.player_api._settings()
            if not found.get("RESTAPIEnabled") or not found.get("AdminPassword"):
                return None
            server.player_api._call("GET", "info", found, WAIT)
            return True
        if how == "satisfactory":
            try:
                server.api.call("HealthCheck", {"ClientCustomData": ""}, timeout=WAIT)
            except ApiError as e:
                return e.code != "offline"  # refusing is an answer too
            return True
        if how == "steam":
            ports = [p for first, last, kind in reach.ports(server) if "UDP" in kind for p in range(first, min(last, first + 3) + 1)]
            if steam(sorted(set(ports))):
                return True
            if remote.how(server) == "rcon":
                try:
                    return _rcon(server)
                except remote.RemoteError:
                    pass
            return False if _listed(server) else None  # one that isn't on Steam's list doesn't answer either
        if how == "telnet":
            return server.telnet.run("version") is not None
        if how == "rcon":
            return _rcon(server)
    except remote.RemoteError:
        return None  # RCON is off
    except Exception:
        return False
    return None
