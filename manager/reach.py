""""Can players reach it?": the checks behind the button on a server's Overview tab.

1. Is the server listening on its ports on this PC?
2. Does Windows Firewall let other computers in?
3. What's this network's public address? (asked of api.ipify.org, which only learns that address)
4. For games that Steam lists: does Steam's server list see it at that address? Steam can only see it if the ports are
   open from the internet, so that's the real test of port forwarding.

A definition says what to check with "reach": {"ports": [{"setting", "default", "offset", "count", "protocol"}], "steam",
"steam_when", "note"}."""
import json
import re
import subprocess
import urllib.request

import psutil

from .configs import ConfigError

IP_URL = "https://api.ipify.org"
STEAM_URL = "https://api.steampowered.com/ISteamApps/GetServersAtAddress/v1/?addr={ip}"
TIMEOUT = 10


def _value(server, spec):
    """A setting the definition points at, falling back to its default."""
    if spec.get("argument"):
        found = server.argument(spec["argument"])
        if found and found.isdigit():
            return int(found)
    if spec.get("setting"):
        try:
            found = server._setting(spec["setting"])
        except (ConfigError, OSError, StopIteration):
            found = None
        if found not in (None, ""):
            return found
    if spec.get("from_log") and server.log:
        found = server.log.facts.get(spec["from_log"], "")
        m = re.search(r"(\d+)\s*$", str(found))
        if m:
            return int(m.group(1))
    return spec.get("default")


def ports(server):
    """[(first, last, "UDP" | "TCP" | "TCP and UDP")] that players need."""
    out = []
    for spec in (server.d.get("reach") or {}).get("ports", []):
        if spec.get("when") and not _value(server, {"setting": spec["when"]}):
            continue
        try:
            first = int(_value(server, spec)) + spec.get("offset", 0)
        except (TypeError, ValueError):
            continue
        out.append((first, first + spec.get("count", 1) - 1, spec.get("protocol", "UDP")))
    return out


def describe(found):
    return ", ".join((f"{a}" if a == b else f"{a} to {b}") + f" ({p})" for a, b, p in found)


def listening(server):
    """{(port, "TCP" | "UDP")} that the server's program has open, or None if it isn't running."""
    p = server.process()
    if not p:
        return None
    try:
        conns = p.net_connections("inet") if hasattr(p, "net_connections") else p.connections("inet")
    except psutil.Error:
        return None
    found = set()
    for c in conns:
        if c.type == 2:  # SOCK_DGRAM
            found.add((c.laddr.port, "UDP"))
        elif c.status == psutil.CONN_LISTEN:
            found.add((c.laddr.port, "TCP"))
    return found


def missing_locally(needed, open_ports):
    """The needed ports the server doesn't have open. Ranges count as open if their first port is."""
    gone = []
    for first, last, protocol in needed:
        kinds = ["TCP", "UDP"] if protocol == "TCP and UDP" else [protocol]
        if not any((first, k) in open_ports for k in kinds):
            gone.append((first, last, protocol))
    return gone


# ---- the internet ----
def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "SteamCMDServerManager"})
    with urllib.request.build_opener().open(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")


def public_ip():
    text = _get(IP_URL).strip()
    if not re.fullmatch(r"[\d.]+|[0-9a-fA-F:]+", text):
        raise OSError("the answer wasn't an address")
    return text


def steam_sees(ip, app):
    """[(game port, query address)] that Steam's server list has for this game at this address."""
    data = json.loads(_get(STEAM_URL.format(ip=ip)))
    servers = (data.get("response") or {}).get("servers") or []
    return [(s.get("gameport"), s.get("addr")) for s in servers if int(s.get("appid") or 0) == int(app)]


# ---- Windows Firewall ----
def firewall_rules(program):
    """[(action, enabled)] of the inbound rules for this program. Empty if there are none or they can't be read."""
    try:
        out = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", "name=all", "dir=in", "verbose"],
                             capture_output=True, stdin=subprocess.DEVNULL, timeout=30,
                             creationflags=subprocess.CREATE_NO_WINDOW).stdout.decode("oem", "replace")
    except (OSError, subprocess.SubprocessError):
        return []
    return rules_for(out, program)


def rules_for(text, program):
    found, want = [], program.lower()
    for block in re.split(r"\r?\n\s*\r?\n", text):
        fields = dict((k.strip().lower(), v.strip()) for k, v in re.findall(r"^([^:\r\n]+):\s*(.*)$", block, re.M))
        if fields.get("program", "").lower() == want:
            found.append((fields.get("action", "").lower(), fields.get("enabled", "").lower() in ("yes", "ja", "oui")))
    return found


# ---- all of it ----
def check(server, steps=lambda _: None):
    """[(ok: True/False/None, text)] lines for the page. None means "can't tell". Call from a worker thread."""
    lines, spec = [], server.d.get("reach") or {}
    if spec.get("note"):
        lines.append((None, spec["note"]))
    needed = ports(server)
    steps("Looking at the server's ports…")
    open_ports = listening(server)
    if open_ports is None:
        lines.append((False, f"{server.name} isn't running, so nothing can reach it. Start it, then check again."))
    elif needed:
        gone = missing_locally(needed, open_ports)
        lines.append((not gone, f"It's listening on its ports: {describe(needed)}." if not gone else
                      f"It isn't listening on {describe(gone)} yet. If it's still starting, check again in a minute. "
                      "Otherwise check the port in its settings."))
    steps("Checking Windows Firewall…")
    rules = firewall_rules(server.exe)
    if any(a == "block" and on for a, on in rules):
        lines.append((False, "Windows Firewall blocks the server's program. Click Allow in Windows Firewall."))
    elif any(a == "allow" and on for a, on in rules):
        lines.append((True, "Windows Firewall allows the server's program."))
    else:
        lines.append((None, "Windows Firewall has no rule for the server's program, so it may block it. Click Allow in "
                            "Windows Firewall to be sure."))
    steps("Finding your public address…")
    try:
        ip = public_ip()
        lines.append((None, f"Your public address is {ip}. Players outside your network connect to it."))
    except (OSError, ValueError) as e:
        lines.append((None, f"Couldn't find your public address: {e}"))
        ip = None
    listed = spec.get("steam") and (not spec.get("steam_when") or str(_value(server, {"setting": spec["steam_when"]["setting"]}))
                                    in [str(v) for v in spec["steam_when"]["values"]])
    if ip and listed and open_ports is not None:
        steps("Asking Steam's server list…")
        try:
            seen = steam_sees(ip, server.d["brand"]["app"])
            if seen:
                lines.append((True, f"Steam's server list sees it at {ip}:{seen[0][0]}, so players outside your "
                                    "network can reach it."))
            else:
                lines.append((False, "Steam's server list doesn't see it at your public address. A server that has just "
                              "started can take a few minutes to appear. If it still doesn't, forward "
                              f"{describe(needed) or 'its ports'} on your router to this PC."))
        except (OSError, ValueError, KeyError) as e:
            lines.append((None, f"Couldn't ask Steam: {e}"))
    elif needed:
        why = ("Start it to check whether players outside your network can reach it." if listed and open_ports is None else
               "Steam doesn't list this server, so the app can't check it from outside." if spec.get("steam") else
               "This game can't be checked from outside.")
        lines.append((None, f"{why} For players outside your network, forward {describe(needed)} on your router to this PC."))
    return lines
