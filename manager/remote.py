"""Sending commands to a running server: its console, RCON, telnet or API, whichever the game has. Used by the command box on
the Log tab, the Kick and Ban buttons on the Players tab, and the warnings before a scheduled restart.

A definition says how with "commands": {"via": "rcon" | "telnet" | "console" | "satisfactory_api"}. RCON's settings come from
"rcon": {"config", "enabled", "port", "password"}, the fields of the game's own settings that hold them."""
from . import rcon, services


class RemoteError(Exception):
    pass


NEEDS = {"rcon": "Turn on RCON in the server's settings, then restart it.",
         "telnet": "Turn on telnet in the server's settings, then restart it.",
         "console": "This works only while the server runs in its own window, not as a service.",
         "satisfactory_api": "Connect the app to the server's API on the In-game settings tab first."}


HELP = {"rcon": "Commands go through RCON, which has to be on in the server's settings. After turning it on, restart the server.",
        "telnet": "Commands go through telnet, which has to be on in the server's settings.",
        "console": "Commands are typed into the server's window, so this works only while it runs in its own window, not as "
                   "a service. Answers appear in the log.",
        "satisfactory_api": "Commands go through the server's API. Connect the app to it on the In-game settings tab first."}


def how(server):
    return (server.d.get("commands") or {}).get("via")


def can_command(server):
    return bool(how(server))


def try_run(server, text):
    """Runs a command if the server can be reached, without raising. Returns whether it went through."""
    try:
        run(server, text)
        return True
    except Exception:
        return False


def _rcon_settings(server):
    spec = server.d["rcon"]
    config = server.config(spec["config"])
    files = config.files()
    values = config.load(files[0])[0] if files else {}
    password = values.get(spec["password"]) or ""
    # Some games turn RCON on by having a password, rather than with a setting of its own.
    if not values.get(spec["enabled"]) if spec.get("enabled") else not password:
        raise RemoteError(NEEDS["rcon"])
    port = values.get(spec["port"]) or spec.get("default_port") or 25575
    return int(port), password


def run(server, text):
    """Runs one command and returns what the server answered, if it answers. Raises RemoteError."""
    text = text.strip()
    if not text:
        raise RemoteError("Type a command first.")
    via = how(server)
    p = server.process()
    if not p:
        raise RemoteError(f"{server.name} isn't running.")
    if via == "rcon":
        try:
            port, password = _rcon_settings(server)
        except RemoteError:
            if getattr(server, "console", None) and services.run_typing(p.pid, text):
                return ""  # it runs in its own window, so RCON isn't needed
            raise
        try:
            return rcon.command(port, password, text)
        except (OSError, rcon.RconError) as e:
            raise RemoteError(f"RCON didn't answer: {e}. Is RCON on, and was the server restarted since?")
    if via == "telnet":
        if not server.telnet:
            raise RemoteError("This server has no telnet.")
        answer = server.telnet.run(text)
        if answer is None:
            raise RemoteError(NEEDS["telnet"])
        return answer
    if via == "satisfactory_api":
        try:
            data = server.api.call("RunCommand", {"Command": text}, timeout=15)
        except Exception as e:
            raise RemoteError(f"{e} {NEEDS['satisfactory_api'] if 'token' in str(e).lower() else ''}".strip())
        return str(data.get("CommandResult") or "")
    if via == "console":
        if not services.run_typing(p.pid, text):
            raise RemoteError("Couldn't type into the server's window. " + NEEDS["console"])
        return ""  # the answer shows up in the log
    raise RemoteError("This game can't be sent commands from outside.")


def say(server, message):
    """Shows a message to the players. True if it went out. Never raises."""
    spec = server.d.get("announce") or {}
    try:
        if spec.get("via") == "palworld_api" and server.player_api:
            return server.player_api.announce(message)
        if spec.get("via") == "telnet" and server.telnet:
            return server.telnet.say(message)
        if spec.get("command") and can_command(server):
            run(server, spec["command"].format(message=message))
            return True
    except Exception:
        return False
    return False


# ---- kicking and banning ----
def player_actions(server):
    """Which of kick and ban work for this server's online players."""
    if server.player_api:
        return ["kick", "ban"]
    return [a for a in ("kick", "ban") if (server.d.get("player_actions") or {}).get(a) and can_command(server)]


def act(server, action, name):
    """Kicks or bans someone who's online. Raises RemoteError."""
    if server.player_api:
        try:
            getattr(server.player_api, action)(name)
            return ""
        except Exception as e:
            raise RemoteError(str(e))
    template = (server.d.get("player_actions") or {}).get(action)
    if not template:
        raise RemoteError(f"This game can't {action} players from outside.")
    return run(server, template.format(name=name.replace('"', "")))
