"""NSSM-backed Windows services: listing needs no rights, changing them needs administrator."""
import base64
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import winreg
from ctypes import wintypes

import psutil

from . import paths, settings

NO_WINDOW = 0x08000000
ROOT = r"SYSTEM\CurrentControlSet\Services"
START_LABELS = {"auto": "Automatic", "delayed-auto": "Automatic (delayed)",
                "demand": "Manual", "disabled": "Disabled"}

# How a server is asked to close -> the NSSM setting for how long it then gets.
STOP_SETTINGS = {"ctrl_c": "AppStopMethodConsole", "window": "AppStopMethodWindow"}


class ServiceError(Exception):
    pass


class Cancelled(ServiceError):
    pass


def is_admin():
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def _value(key, name, default=""):
    try:
        v = winreg.QueryValueEx(key, name)[0]
        return os.path.expandvars(v) if isinstance(v, str) else v
    except OSError:
        return default


def status_of(name):
    try:
        return psutil.win_service_get(name).status()
    except psutil.NoSuchProcess:
        return "missing"
    except (psutil.Error, OSError):
        return "unknown"


def list_services():
    out = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, ROOT) as root:
        names = [winreg.EnumKey(root, i) for i in range(winreg.QueryInfoKey(root)[0])]
        for name in names:
            try:
                with winreg.OpenKey(root, name) as key:
                    image = _value(key, "ImagePath")
                    if not isinstance(image, str) or "nssm" not in image.lower():
                        continue
                    start = {2: "auto", 3: "demand", 4: "disabled"}.get(_value(key, "Start", 0), "demand")
                    if start == "auto" and _value(key, "DelayedAutostart", 0):
                        start = "delayed-auto"
                    info = {"name": name, "display": _value(key, "DisplayName") or name,
                            "start": start, "account": _value(key, "ObjectName"),
                            "depends_on": _value(key, "DependOnService", []) or [],
                            "nssm": image.strip('"')}
                    with winreg.OpenKey(key, "Parameters") as p:
                        info.update(application=_value(p, "Application"),
                                    directory=_value(p, "AppDirectory"),
                                    arguments=_value(p, "AppParameters"),
                                    # NSSM waits 1.5 seconds after each step unless told otherwise.
                                    stop_wait={k: _value(p, k, 1500) for k in STOP_SETTINGS.values()})
            except OSError:
                continue
            info["status"] = status_of(name)
            out.append(info)
    return sorted(out, key=lambda s: s["display"].lower())


def running_dependents(name, found=None):
    """Services Windows will stop along with this one."""
    return [s["name"] for s in (list_services() if found is None else found)
            if s["status"] == "running" and name.lower() in [d.lower() for d in s["depends_on"]]]


def needs_enabling(service, found):
    """Disabled services that would stop this one from starting: itself, or ones it depends on."""
    wanted = [service["name"].lower()] + [d.lower() for d in service["depends_on"]]
    return [s["name"] for s in found if s["start"] == "disabled" and s["name"].lower() in wanted]


def enable_question(service, names):
    others = [n for n in names if n != service["name"]]
    text = []
    if service["name"] in names:
        text.append(f"{service['display']} is disabled. Its startup type will change to Manual so it can run.")
    if others:
        text.append(f"It depends on {', '.join(others)}, which is disabled. That will change to Manual and start too.")
    return " ".join(text)


def find_nssm():
    for s in list_services():
        if os.path.isfile(s["nssm"]):
            return s["nssm"]
    chosen = settings.get("nssm")
    return chosen if chosen and os.path.isfile(chosen) else shutil.which("nssm")


class _KeyEvent(ctypes.Structure):
    """INPUT_RECORD holding a key press."""
    _fields_ = [("EventType", wintypes.WORD), ("bKeyDown", wintypes.BOOL), ("wRepeatCount", wintypes.WORD),
                ("wVirtualKeyCode", wintypes.WORD), ("wVirtualScanCode", wintypes.WORD),
                ("UnicodeChar", wintypes.WCHAR), ("dwControlKeyState", wintypes.DWORD)]


def type_in_console(pid, text):
    """Types a line into a program's console. Runs in its own short-lived process, because it has to join it."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                              wintypes.DWORD, wintypes.HANDLE]
    k.WriteConsoleInputW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    k.FreeConsole()
    if not k.AttachConsole(pid):
        return 1
    console = k.CreateFileW("CONIN$", 0xC0000000, 3, None, 3, 0, None)
    if console == wintypes.HANDLE(-1).value:
        return 2
    keys = [_KeyEvent(1, down, 1, 13 if c == "\r" else 0, 0, c, 0) for c in text + "\r" for down in (True, False)]
    done = wintypes.DWORD()
    ok = k.WriteConsoleInputW(console, (_KeyEvent * len(keys))(*keys), len(keys), ctypes.byref(done))
    return 0 if ok and done.value == len(keys) else 3


def run_typing(pid, text):
    r = subprocess.run([sys.executable, *paths.arguments("--type", str(pid), text)],
                       creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
    return r.returncode == 0


def _save_first(op):
    """Types the save command and waits until the world file has been written."""
    changed = lambda: os.stat(op["file"]).st_mtime_ns if os.path.exists(op["file"]) else 0
    before, end = changed(), time.time() + op["timeout"]
    if run_typing(op["pid"], op["text"]):
        while time.time() < end:
            if changed() != before:
                time.sleep(2)  # the backup copies come right after it
                return
            time.sleep(0.2)
    raise ServiceError(f"{op['name']} couldn't be asked to save, so it was left running. To stop it anyway, use All "
                       "services, but progress since its last save may be lost.")


def _close_first(op):
    """Has a Minecraft server save and close, and waits for that. The stop that follows is in time to keep its start script
    from starting it again."""
    from . import minecraft
    try:
        p = psutil.Process(op["pid"])
    except psutil.NoSuchProcess:
        return
    if not minecraft.close(op["pid"], op["properties"], op["text"]):
        raise ServiceError(f"{op['name']} couldn't be asked to save, so it was left running. Turn on RCON in its settings, "
                           "which lets the app reach it. To stop it anyway, use All services, but progress since its last "
                           "save may be lost.")
    try:
        p.wait(op["timeout"])
    except psutil.TimeoutExpired:
        raise ServiceError(f"{op['name']} is still saving {op['timeout']} seconds after being asked to stop. It was not "
                           "forced, to protect the world.")


def _run(args):
    r = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    raw = r.stdout + r.stderr
    text = raw.decode("utf-16-le" if b"\0" in raw else "oem", "replace").strip()
    if r.returncode:
        raise ServiceError(text or f"{os.path.basename(args[0])} failed with code {r.returncode}")
    return text


def _wait(name, wanted, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if status_of(name) == wanted:
            return True
        time.sleep(0.5)
    return False


def _start(name):
    if status_of(name) != "running":
        try:
            _run(["net", "start", name])
        except ServiceError as e:
            if "1069" not in str(e):
                raise
            raise ServiceError(f"Windows couldn't sign in to the account that {name} runs as. If its password has changed, enter the new "
                               "one: on the server's Service tab, click Change account.")
    if not _wait(name, "running", 30):
        raise ServiceError(f"{name} didn't reach the running state. NSSM pauses a service whose program "
                           "exits straight away, so check its script or program.")


def _stop(name, timeout):
    if status_of(name) == "stopped":
        return
    try:
        _run(["net", "stop", name, "/y"])
    except ServiceError:
        # "net stop" gives up early when a server takes time to save; keep waiting in that case.
        if status_of(name) == "running":
            raise
    if not _wait(name, "stopped", timeout):
        raise ServiceError(f"{name} is still shutting down after {timeout} seconds.")


def _install(op):
    nssm, name = op["nssm"], op["name"]
    if status_of(name) != "missing":
        raise ServiceError(f"A service called {name} already exists.")
    _run([nssm, "install", name, op["application"]])
    try:
        settings = [("AppDirectory", op["directory"]), ("DisplayName", op.get("display") or name),
                    ("Description", op.get("description") or name)]
        if op.get("arguments"):
            settings.append(("AppParameters", op["arguments"]))
        if op.get("stop_timeout"):
            # How long NSSM waits before it resorts to harsher methods.
            settings.append((STOP_SETTINGS[op.get("stop_method", "ctrl_c")], str(int(op["stop_timeout"]) * 1000)))
        if op.get("priority"):
            settings.append(("AppPriority", op["priority"]))
        for key, value in settings:
            _run([nssm, "set", name, key, value])
        _run(["sc", "config", name, "start=", op["start"]])
        from . import accounts
        if not accounts.is_system(op.get("account")):
            _set_account(op)
    except ServiceError:
        _run([nssm, "remove", name, "confirm"])
        raise


def _set_account(op):
    from . import accounts
    try:
        accounts.apply(op["name"], op["account"], op.get("secret"))
    except (accounts.AccountError, OSError) as e:
        raise ServiceError(str(e))


def _schedule(op):
    fd, path = tempfile.mkstemp(suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as f:
            f.write(op["xml"])
        _run(["schtasks", "/create", "/tn", op["name"], "/xml", path, "/f"])
        if op.get("run"):
            _run(["schtasks", "/run", "/tn", op["name"]])
    finally:
        os.remove(path)


def _unschedule(name):
    # Asking about it first, as it may have been removed by hand.
    try:
        _run(["schtasks", "/query", "/tn", name])
    except ServiceError:
        return
    _run(["schtasks", "/delete", "/tn", name, "/f"])


def _firewall(op):
    """Lets others reach one port, or stops that again."""
    try:
        _run(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={op['name']}"])
    except ServiceError:
        pass  # there wasn't one
    if op["port"]:
        _run(["netsh", "advfirewall", "firewall", "add", "rule", f"name={op['name']}", "dir=in", "action=allow",
              "protocol=TCP", f"localport={int(op['port'])}", f"remoteip={op['from']}"])


def _allow_program(op):
    """Lets other computers reach a game server's program, replacing any rules Windows made for it (such as Block rules
    from clicking Cancel on its prompt)."""
    try:
        _run(["netsh", "advfirewall", "firewall", "delete", "rule", "name=all", "dir=in", f"program={op['program']}"])
    except ServiceError:
        pass  # there weren't any
    _run(["netsh", "advfirewall", "firewall", "add", "rule", f"name={op['name']}", "dir=in", "action=allow",
          f"program={op['program']}", "enable=yes", "profile=any"])


def perform(ops):
    """Runs with administrator rights."""
    for op in ops:
        kind, name = op["op"], op["name"]
        if kind == "start":
            _start(name)
        elif kind == "stop":
            _stop(name, op.get("timeout", 60))
        elif kind == "save":
            _save_first(op)
        elif kind == "close":
            _close_first(op)
        elif kind == "set_start":
            if op["start"] not in START_LABELS:
                raise ServiceError("Unknown startup type.")
            _run(["sc", "config", name, "start=", op["start"]])
        elif kind == "set_stop_wait":
            _run([op["nssm"], "set", name, STOP_SETTINGS[op["stop_method"]], str(int(op["seconds"]) * 1000)])
        elif kind == "install":
            _install(op)
        elif kind == "set_account":
            _set_account(op)
        elif kind == "schedule":
            _schedule(op)
        elif kind == "firewall":
            _firewall(op)
        elif kind == "allow_program":
            _allow_program(op)
        elif kind in ("java", "java_first"):
            from . import java
            java.perform(op)
        elif kind == "unschedule":
            _unschedule(name)
        elif kind == "remove":
            if status_of(name) != "stopped":
                raise ServiceError("Stop the service before removing it.")
            _run([op["nssm"], "remove", name, "confirm"])
        else:
            raise ServiceError(f"Unknown action {kind}")


class _ExecInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR),
                ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]


def run_elevated(args, wait=True):
    """Start this app as administrator, with these arguments. Windows shows its permission prompt."""
    info = _ExecInfo(cbSize=ctypes.sizeof(_ExecInfo), fMask=0x40, lpVerb="runas", lpFile=sys.executable,
                     lpParameters=subprocess.list2cmdline(paths.arguments(*args)), nShow=0 if wait else 1)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ExecInfo)]
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"  # the new one outlives this one, so it can't share its files
    try:
        started = shell32.ShellExecuteExW(ctypes.byref(info))
        error = ctypes.get_last_error()
    finally:
        del os.environ["PYINSTALLER_RESET_ENVIRONMENT"]
    if not started:
        if error == 1223:
            raise Cancelled("Windows permission was declined, so nothing was changed.")
        raise ServiceError("Couldn't ask Windows for administrator permission.")
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    if wait:
        kernel32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
    kernel32.CloseHandle(info.hProcess)


def change(ops):
    """Perform service changes, asking for administrator rights only if needed."""
    if is_admin():
        return perform(ops)
    fd, result = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    try:
        payload = base64.urlsafe_b64encode(json.dumps(ops).encode()).decode()
        run_elevated(["--service-ops", payload, result])
        with open(result, encoding="utf-8") as f:
            text = f.read()
        if not text:
            raise ServiceError("The administrator step ended without finishing. Check the service's state.")
        error = json.loads(text)["error"]
        if error:
            raise ServiceError(error)
    finally:
        os.remove(result)


def change_as(op, password):
    """change() for one op that sets a service's account. The password is checked first."""
    from . import accounts
    if accounts.is_system(op["account"]):
        return change([op])
    try:
        accounts.check(op["account"], password)
        op = {**op, "secret": accounts.seal(password)}
    except accounts.AccountError as e:
        raise ServiceError(str(e))
    try:
        change([op])
    finally:
        accounts.forget(op["secret"])


def elevated_entry(payload, result):
    error = None
    try:
        perform(json.loads(base64.urlsafe_b64decode(payload)))
    except Exception as e:
        error = str(e) or type(e).__name__
    with open(result, "w", encoding="utf-8") as f:
        json.dump({"error": error}, f)
