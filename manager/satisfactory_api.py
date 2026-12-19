"""Client for the HTTPS API built into the Satisfactory server, for settings that no file holds."""
import ctypes
import http.client
import json
import os
import re
import ssl
import time
from ctypes import wintypes

from .configs import atomic_write, get_path

OPTIONS = {  # key: (label, kind, help)
    "FG.DSAutoPause": ("Pause when nobody is online", "bool", ""),
    "FG.DSAutoSaveOnDisconnect": ("Save when a player leaves", "bool", ""),
    "FG.AutosaveInterval": ("Autosave every (seconds)", "number", "300 is five minutes."),
    "FG.ServerRestartTimeSlot": ("Daily restart time", "number", "In minutes after midnight, as the server stores it."),
    "FG.NetworkQuality": ("Network quality", "number", "0 is the lowest, 3 is the highest."),
    "FG.DisableSeasonalEvents": ("Turn off seasonal events", "bool", ""),
    "FG.SendGameplayData": ("Send gameplay data to the developer", "bool", ""),
}


class ApiError(Exception):
    def __init__(self, message, code=""):
        super().__init__(message)
        self.code = code


# ---- token storage: encrypted by Windows for this user account ----
class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(name, data):
    buffer = ctypes.create_string_buffer(data, len(data))
    source, result = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), _Blob()
    call = getattr(ctypes.WinDLL("crypt32"), name)
    if not call(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ApiError("Windows couldn't protect or read the saved token.")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(ctypes.cast(result.data, ctypes.c_void_p))


class SatisfactoryApi:
    POLL_SECONDS = 10

    def __init__(self, token_file):
        self.token_file = token_file
        self.port = 7777
        self.next_poll = 0
        self.state = {"status": "offline"}

    # ---- token ----
    def token(self):
        try:
            with open(self.token_file, "rb") as f:
                return _dpapi("CryptUnprotectData", f.read()).decode()
        except (OSError, ApiError):
            return None

    def connect(self, token):
        """Check a token with the server and keep it only if it's accepted."""
        # The console may print the token inside a sentence or with line breaks around it.
        found = re.search(r"[A-Za-z0-9+/=_-]{8,}\.[0-9A-Fa-f]{16,}", token)
        if not found:
            raise ApiError("That doesn't look like an API token. Copy the whole line the console printed.")
        self.call("VerifyAuthenticationToken", token=found.group(0))
        os.makedirs(os.path.dirname(self.token_file), exist_ok=True)
        atomic_write(self.token_file, _dpapi("CryptProtectData", found.group(0).encode()))
        self.next_poll = 0

    def forget(self):
        if os.path.exists(self.token_file):
            os.remove(self.token_file)
        self.next_poll = 0

    # ---- requests ----
    def call(self, function, data=None, token=None, timeout=5):
        # The server signs its own certificate. Skipping the check is safe only because
        # this never leaves the PC: the address is always 127.0.0.1.
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=timeout, context=context)
        try:
            conn.request("POST", "/api/v1", json.dumps({"function": function, "data": data or {}}).encode(),
                         {"Content-Type": "application/json",
                          "Authorization": f"Bearer {token or self.token() or ''}"})
            response = conn.getresponse()
            status, body = response.status, response.read()
        except (OSError, http.client.HTTPException) as e:
            raise ApiError(f"The server's API didn't answer: {e}", "offline")
        finally:
            conn.close()
        try:
            reply = json.loads(body) if body.strip() else {}
        except ValueError:
            reply = {}
        code = get_path(reply, ["errorCode"])
        if status in (401, 403) or code in ("invalid_token", "insufficient_scope"):
            raise ApiError("The server didn't accept the API token.", "token")
        if code or status >= 400:
            raise ApiError(get_path(reply, ["errorMessage"]) or code or f"The server answered with error {status}.",
                           code or "")
        return get_path(reply, ["data"]) or {}

    def options(self):
        data = self.call("GetServerOptions")
        return get_path(data, ["ServerOptions"]) or {}, get_path(data, ["PendingServerOptions"]) or {}

    def poll(self, running, port):
        """Called often from the background thread; only talks to the server every few seconds."""
        if not running:
            self.state, self.next_poll = {"status": "offline"}, 0
            return self.state
        if time.time() < self.next_poll:
            return self.state
        self.next_poll = time.time() + self.POLL_SECONDS
        self.port = int(port or 7777)
        if not self.token():
            self.state = {"status": "no_token"}
            return self.state
        try:
            game = get_path(self.call("QueryServerState", timeout=3), ["ServerGameState"]) or {}
            current, pending = self.options()
            self.state = {"status": "ok", "game": game, "options": current, "pending": pending}
        except ApiError as e:
            self.state = {"status": "bad_token" if e.code == "token" else "error", "error": str(e)}
        return self.state

    # ---- changes ----
    def apply(self, options, name="", password=None):
        """options: {key: text}. password: None leaves it alone, "" removes it."""
        self.next_poll = 0
        if options:
            self.call("ApplyServerOptions", {"UpdatedServerOptions": options})
            current, pending = self.options()
            ignored = [OPTIONS.get(k, (k,))[0] for k, v in options.items()
                       if not any(same_value(get_path(m, [k]), v) for m in (current, pending))]
            if ignored:
                raise ApiError("The server didn't keep the new value for: " + ", ".join(ignored))
        if name:
            self.call("RenameServer", {"ServerName": name})
        if password is not None:
            self.call("SetClientPassword", {"Password": password})

    def save_game(self, name):
        self.call("SaveGame", {"SaveName": name}, timeout=60)


def same_value(a, b):
    if a is None:
        return False
    try:
        return float(a) == float(b)
    except ValueError:
        return str(a).lower() == str(b).lower()


def like(original, value):
    """Write a value the way the server wrote the old one: True/true/1, 300/300.0."""
    original = str(original)
    if isinstance(value, bool):
        if original in ("0", "1"):
            return str(int(value))
        return str(value).lower() if original.islower() else str(value)
    if re.fullmatch(r"-?\d+\.\d+", original):
        return f"{float(value):.{len(original.split('.')[1])}f}"
    return f"{value:g}" if abs(value) < 1e6 else str(int(value))


def is_true(text):
    return str(text).lower() in ("true", "1")
