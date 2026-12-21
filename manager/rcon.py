"""A minimal Source RCON client, enough to send one command and read its answer."""
import re
import socket
import struct

AUTH, EXEC, AUTH_RESPONSE = 3, 2, 2


class RconError(Exception):
    pass


def _packet(request_id, kind, body):
    data = struct.pack("<ii", request_id, kind) + body.encode("utf-8") + b"\0\0"
    return struct.pack("<i", len(data)) + data


def _read(s):
    size_raw = _exactly(s, 4)
    size = struct.unpack("<i", size_raw)[0]
    if not 10 <= size <= 4110:
        raise RconError("the server sent something that isn't RCON")
    data = _exactly(s, size)
    request_id, kind = struct.unpack("<ii", data[:8])
    return request_id, kind, data[8:-2].decode("utf-8", "replace")


def _exactly(s, n):
    out = b""
    while len(out) < n:
        chunk = s.recv(n - len(out))
        if not chunk:
            raise RconError("the server closed the connection")
        out += chunk
    return out


def from_properties(path):
    """(port, password) from a Minecraft server.properties, or None if RCON is off there."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            found = dict(line.strip().split("=", 1) for line in f if "=" in line and line.lstrip()[:1] not in "#!")
    except OSError:
        return None
    password = re.sub(r"\\(u[0-9a-fA-F]{4}|.)", lambda m: chr(int(m[1][1:], 16)) if len(m[1]) == 5 else m[1],
                      found.get("rcon.password", ""))
    port = found.get("rcon.port", "")
    return (int(port) if port.isdigit() else 25575, password) if found.get("enable-rcon") == "true" and password else None


def _sign_in(s, password):
    s.sendall(_packet(1, AUTH, password or ""))
    while True:
        request_id, kind, _ = _read(s)
        if kind == AUTH_RESPONSE:
            if request_id == -1:
                raise RconError("the server didn't accept the RCON password")
            return


def sign_in(port, password, host="127.0.0.1", timeout=5):
    """Only signs in, to see whether the server still answers."""
    with socket.create_connection((host, int(port)), timeout=timeout) as s:
        _sign_in(s, password)


def command(port, password, text, host="127.0.0.1", timeout=5, closing=False):
    """Signs in and runs one command. Returns the answer. Only ever used on this PC, as RCON isn't encrypted. With closing,
    the server may hang up instead of answering."""
    with socket.create_connection((host, int(port)), timeout=timeout) as s:
        _sign_in(s, password)
        s.sendall(_packet(2, EXEC, text))
        try:
            return _read(s)[2]
        except socket.timeout:
            return ""
        except (OSError, RconError):
            if closing:
                return ""
            raise
