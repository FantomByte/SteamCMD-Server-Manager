"""Live player list from the REST API built into the Palworld server.
The address and admin password come from the server's own settings file, so there's nothing to set up here."""
import base64
import http.client
import json
import time

from .configs import ConfigError


class PalworldApi:
    POLL_SECONDS = 10

    def __init__(self, config):
        self.config = config
        self.next_poll = 0
        self.result = ([], None)
        self.ids = {}  # name: user id, for kicking and banning

    def _settings(self):
        files = self.config.files()
        return self.config.load(files[0])[0] if files else {}

    def _call(self, method, name, settings, timeout, body=None):
        # Only ever this PC: the password would otherwise cross the network unencrypted.
        conn = http.client.HTTPConnection("127.0.0.1", int(settings["RESTAPIPort"]), timeout=timeout)
        login = base64.b64encode(f"admin:{settings['AdminPassword']}".encode()).decode()
        try:
            headers = {"Authorization": "Basic " + login, "Accept": "application/json"}
            if body is not None:
                body, headers["Content-Type"] = json.dumps(body).encode("utf-8"), "application/json"
            conn.request(method, "/v1/api/" + name, body=body, headers=headers)
            response = conn.getresponse()
            body = response.read()
        finally:
            conn.close()
        if response.status == 401:
            raise ConfigError("the server didn't accept the admin password")
        if response.status != 200:
            raise ConfigError(f"the server answered with error {response.status}")
        return body

    def players(self, running):
        """(names, why they aren't known or None). Asks the server at most every few seconds."""
        if not running:
            self.result, self.next_poll = ([], None), 0
        elif time.time() >= self.next_poll:
            self.next_poll = time.time() + self.POLL_SECONDS
            self.result = self._players()
        return self.result

    def _players(self):
        try:
            settings = self._settings()
            if not settings.get("RESTAPIEnabled"):
                return [], "To see who's online, turn on the REST API on the Settings tab."
            if not settings.get("AdminPassword"):
                return [], "To see who's online, set an admin password on the Settings tab."
            found = json.loads(self._call("GET", "players", settings, 3))["players"]
            names = [p.get("name") or p.get("accountName") or "Unnamed player" for p in found]
            self.ids = {n: p.get("userId") for n, p in zip(names, found) if p.get("userId")}
            return names, None
        except (OSError, http.client.HTTPException, ConfigError, ValueError, KeyError, TypeError, AttributeError) as e:
            return [], f"The player list isn't available right now: {e}"

    def save_world(self):
        """Best effort before stopping; without the API the server still has its own autosave."""
        try:
            settings = self._settings()
            if settings.get("RESTAPIEnabled") and settings.get("AdminPassword"):
                self._call("POST", "save", settings, 30)
                return True
        except (OSError, http.client.HTTPException, ConfigError, ValueError, KeyError, TypeError):
            pass
        return False

    def kick(self, name, message="You were kicked from the server."):
        self._about(name, "kick", message)

    def ban(self, name, message="You were banned from the server."):
        self._about(name, "ban", message)

    def unban(self, user_id):
        self._call("POST", "unban", self._settings(), 10, {"userid": user_id})

    def _about(self, name, what, message):
        user = self.ids.get(name)
        if not user:
            raise ConfigError(f"{name} isn't online any more, or the server didn't say who they are.")
        self._call("POST", what, self._settings(), 10, {"userid": user, "message": message})

    def announce(self, message):
        """Shows a message to everyone in the game. False if the API can't be used."""
        try:
            settings = self._settings()
            if settings.get("RESTAPIEnabled") and settings.get("AdminPassword"):
                self._call("POST", "announce", settings, 10, {"message": message})
                return True
        except (OSError, http.client.HTTPException, ConfigError, ValueError, KeyError, TypeError):
            pass
        return False
