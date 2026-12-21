"""Lets friends start servers from a Discord channel. They mention the bot: "@Servers start Valheim".

It needs a bot that you make yourself at discord.com/developers, and that bot's token. It only reads one channel, only acts
on messages that mention it, and can only start the servers you allow friends to start. The token is kept in a file of its
own with the app's data and only ever sent to discord.com."""
import json
import os
import re
import time
import urllib.error
import urllib.request

from . import __version__, care, paths, portal
from .configs import atomic_write

API = "https://discord.com/api/v10"
TOKEN_FILE = os.path.join(paths.DATA, "secrets", "discord.token")
AGENT = f"DiscordBot (https://github.com/FantomByte/SteamCMD-Server-Manager, {__version__})"
EVERY, REST = 5, 600  # seconds between looks, and after Discord says no
UP_WAIT = 20 * 60  # how long to wait for a server before no longer saying that it's up


class Error(Exception):
    def __init__(self, text, code=0, wait=0):
        super().__init__(text)
        self.code, self.wait = code, wait


def token():
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def save_token(text):
    text = re.sub(r"^Bot\s+", "", text.strip())
    if not re.fullmatch(r"[\w.-]{30,200}", text):
        raise Error("That doesn't look like a bot token. Copy it from the Bot page of your application.")
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    atomic_write(TOKEN_FILE, text.encode("utf-8"))


def call(method, path, body=None, secret=None):
    request = urllib.request.Request(API + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": "Bot " + (secret or token()), "User-Agent": AGENT,
                                              "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as r:
            return json.loads(r.read(4 * 2 ** 20) or b"null")
    except urllib.error.HTTPError as e:
        wait = 0
        if e.code == 429:
            try:
                wait = float(json.loads(e.read()).get("retry_after", 5))
            except (ValueError, AttributeError, OSError):
                wait = 5
        raise Error({401: "Discord doesn't accept the token. Reset it on the Bot page and enter the new one.",
                     403: "The bot can't use that channel. Invite it to your server, and let it view the channel, read its "
                          "history and send messages.",
                     404: "Discord has no channel with that ID.", 429: "Discord asks to slow down."}.get(
                         e.code, f"Discord answered with error {e.code}."), e.code, wait)
    except (OSError, ValueError) as e:
        raise Error(f"Couldn't reach Discord: {getattr(e, 'reason', None) or e}")


def check(secret, channel):
    """(the bot's name, the channel's name). Raises Error if they don't work together."""
    if not re.fullmatch(r"\d{15,22}", channel):
        raise Error("Enter the channel's ID, which is a long number. Turn on Developer Mode in Discord under Advanced, then "
                    "right-click the channel and choose Copy Channel ID.")
    me = call("GET", "/users/@me", secret=secret)
    place = call("GET", f"/channels/{channel}", secret=secret)
    call("GET", f"/channels/{channel}/messages?limit=1", secret=secret)
    return me.get("username") or "", place.get("name") or ""


def find(servers, name):
    """The server someone means, or None if that isn't clear."""
    name = name.casefold().strip(" .!?\"'")
    for fits in (lambda n: n == name, lambda n: n.startswith(name), lambda n: name in n):
        found = [s for s in servers if name and fits(s.name.casefold())]
        if len(found) == 1:
            return found[0]
        if found:
            return None
    return None


class Bot:
    def __init__(self, state, clock=time.time):
        self.state, self.clock = state, clock
        self.me, self.channel, self.last, self.waiting = None, None, None, {}

    def allowed(self):
        """The servers friends may start, with what they look like now."""
        return [(s, self.state.snaps.get(s.id)) for s in list(self.state.servers)
                if care.rules(s.id)["friends"] and self.state.snaps.get(s.id)]

    def answer(self, text):
        """What to say to a message, without the mention."""
        pairs = self.allowed()
        m = re.match(r"\s*start\b\s*(.*)", text, re.I | re.S)
        if m and pairs:
            s = find([s for s, _ in pairs], m.group(1)[:100])
            if not s:
                return "Which one? I can start: " + ", ".join(s.name for s, _ in pairs) + "."
            if self.state.snaps[s.id]["running"]:
                return f"{s.name} is already running."
            try:
                portal.friend_start(self.state, s.id, "Discord")
            except portal.PortalError as e:
                return str(e)
            self.waiting[s.id] = self.clock()
            return f"Starting {s.name}. I'll say when it's up."
        if not pairs:
            return "There are no servers I can start."
        lines = []
        for s, snap in pairs:
            n = s.counted(snap)
            lines.append(f"{s.name}: {snap['state'].lower()}" + (f", {n} playing" if n is not None else ""))
        return "\n".join(lines) + "\nTo start one, mention me and write: start " + pairs[0][0].name

    def say(self, text, to=None):
        body = {"content": text[:1900], "allowed_mentions": {"parse": []}}
        if to:
            body["message_reference"] = {"message_id": to, "fail_if_not_exists": False}
        call("POST", f"/channels/{self.channel}/messages", body)

    def look(self, channel):
        """One round: new messages, and servers that have come up."""
        if self.me is None or channel != self.channel:
            self.me, self.channel = call("GET", "/users/@me")["id"], channel
            newest = call("GET", f"/channels/{channel}/messages?limit=1")
            self.last = newest[0]["id"] if newest else "0"  # what was said before isn't acted on
            return
        found = call("GET", f"/channels/{channel}/messages?limit=50&after={self.last}")
        for message in sorted(found, key=lambda m: int(m["id"])):
            self.last = message["id"]
            mention = re.compile(rf"<@!?{self.me}>")
            if (message.get("author") or {}).get("bot") or not mention.search(message.get("content") or ""):
                continue
            self.say(self.answer(mention.sub(" ", message["content"])), message["id"])
        for server_id, since in list(self.waiting.items()):
            server, snap = self.state.server(server_id)
            job = self.state.jobs.show(server_id) or {}
            if server and snap and snap["running"] and snap["state"] == "Running":
                del self.waiting[server_id]
                self.say(f"{server.name} is up.")
            elif not server or job.get("error") or self.clock() - since > UP_WAIT:
                del self.waiting[server_id]
                self.say(f"{server.name if server else 'The server'} didn't start. Ask the person who runs it.")

    def run(self, sleep=time.sleep):
        while True:
            wait, mine = EVERY, care.discord()
            if mine["on"] and mine["channel"] and token():
                try:
                    self.look(mine["channel"])
                except Error as e:
                    wait = max(EVERY, e.wait) if e.code not in (401, 403, 404) else REST
                    if wait == REST:
                        self.me = None
                except Exception:
                    wait = 60
            else:
                self.me = None
            sleep(wait)
