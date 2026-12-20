"""Sends a command to a 7 Days to Die server through its telnet console.
The port and password come from the server's own settings file, so there's nothing to set up here."""
import socket
import time

from .configs import ConfigError


class SevenDaysTelnet:
    ANSWERS = {"shutdown": "Shutting server down", "saveworld": "World saved"}

    def __init__(self, config):
        self.config = config

    def send(self, command, timeout=30):
        """True once the server confirms the command. False if telnet can't be used."""
        return self._session(command, self.ANSWERS[command], timeout)

    def say(self, message):
        """Shows a message in the game's chat. False if telnet can't be used."""
        return self._session('say "' + message.replace('"', "'") + '"', None, 3)

    def _session(self, command, answer, timeout):
        try:
            files = self.config.files()
            settings = self.config.load(files[0])[0] if files else {}
            if not settings.get("TelnetEnabled"):
                return False
            # Only ever this PC: the password would otherwise cross the network unencrypted.
            with socket.create_connection(("127.0.0.1", settings["TelnetPort"]), timeout=5) as s:
                seen = self._read(s, ("enter password:", "Connected with 7DTD server"), 5)
                if "enter password:" in seen:
                    s.sendall((settings.get("TelnetPassword") or "").encode() + b"\r\n")
                    seen = self._read(s, ("Connected with 7DTD server", "Password incorrect"), 5)
                if "Connected with 7DTD server" not in seen:
                    return False
                s.sendall(command.encode() + b"\r\n")
                if answer is None:
                    self._read(s, ("\n",), timeout)
                    return True
                return answer in self._read(s, (answer,), timeout)
        except (OSError, ConfigError, KeyError, TypeError, OverflowError):
            return False

    @staticmethod
    def _read(s, wanted, timeout):
        """Everything received until one of the wanted texts arrives, or the time is up."""
        raw, end = b"", time.time() + timeout
        while time.time() < end:
            s.settimeout(max(0.1, end - time.time()))
            try:
                chunk = s.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            raw += chunk
            text = raw.decode("utf-8", "replace")
            if any(w in text for w in wanted):
                return text
        return raw.decode("utf-8", "replace")
