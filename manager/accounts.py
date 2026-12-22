"""Running a service as a Windows account instead of Local System. Windows needs the account's password for that and keeps it
itself. The app checks it, hands it to the step that runs as administrator, and forgets it.

The password is never on a command line, where other programs could read it. It goes in a temporary file that's encrypted by
Windows, with a key that only the administrator step is given."""
import base64
import ctypes
import os
import secrets
import tempfile
from ctypes import wintypes

SYSTEM = "LocalSystem"
SAME = 0xFFFFFFFF  # SERVICE_NO_CHANGE


class AccountError(Exception):
    pass


def me():
    """The account this app runs as."""
    return f"{os.environ.get('USERDOMAIN') or os.environ.get('COMPUTERNAME', '.')}\\{os.environ.get('USERNAME', '')}"


def is_system(account):
    return (account or SYSTEM).lower() in ("localsystem", "nt authority\\system", ".\\localsystem")


def label(account):
    return "Local System" if is_system(account) else account


def full(account):
    """The account with its domain or PC, which "." and a name by itself leave out."""
    account = account.strip()
    if "@" in account and "\\" not in account:
        return account
    domain, _, name = account.rpartition("\\")
    return f"{domain if domain not in ('', '.') else os.environ.get('COMPUTERNAME', '.')}\\{name}"


def _dll(name):
    return ctypes.WinDLL(name, use_last_error=True)


def _why(code):
    return f"{ctypes.FormatError(code).strip()} (error {code})"


def sid_of(account):
    """The account's SID as bytes. Raises AccountError if there's no such person."""
    look = _dll("advapi32").LookupAccountNameW
    look.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR,
                     ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_int)]
    size, chars, kind = wintypes.DWORD(256), wintypes.DWORD(256), ctypes.c_int()
    sid, domain = ctypes.create_string_buffer(256), ctypes.create_unicode_buffer(256)
    if not look(None, full(account), sid, ctypes.byref(size), domain, ctypes.byref(chars), ctypes.byref(kind)):
        raise AccountError(f"Windows doesn't know an account called {account}.")
    if kind.value != 1:  # a group, or one of Windows' own
        raise AccountError(f"{account} isn't a person's account.")
    return sid.raw[:8 + 4 * sid.raw[1]]


LOGON = {1326: "The user name or password isn't right. If you sign in with a PIN or your face, use the account's password instead. "
               "With a Microsoft account, that's the password of the Microsoft account.",
         1327: "Windows doesn't let this account be used like this. An account without a password can't run a service.",
         1330: "The account's password has expired. Change it first.", 1907: "The account's password has to be changed first.",
         1331: "The account is turned off.", 1909: "The account is locked after too many wrong passwords. Try again later."}


def check(account, password):
    """Raises AccountError unless the password is right. It's tried once, as wrong ones can lock an account."""
    sid_of(account)
    if not password:
        raise AccountError("Enter the account's password. An account without one can't run a service.")
    advapi, kernel = _dll("advapi32"), _dll("kernel32")
    advapi.LogonUserW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.POINTER(wintypes.HANDLE)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    domain, _, name = full(account).rpartition("\\")
    token = wintypes.HANDLE()
    if advapi.LogonUserW(name, domain or None, password, 3, 0, ctypes.byref(token)):
        kernel.CloseHandle(token)
        return
    code = ctypes.get_last_error()
    if code != 1385:  # it's right, but the account may not be used over the network, which doesn't matter here
        raise AccountError(LOGON.get(code) or f"Windows didn't accept the account: {_why(code)}")


# ---- handing over the password ----
class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _crypt(function, data, key):
    """CryptProtectData or its opposite. Readable by any account on this PC that has the key, because the administrator
    may be another account."""
    buffers = [ctypes.create_string_buffer(b, len(b)) for b in (data, key)]
    given, extra = (_Blob(len(b), ctypes.cast(b, ctypes.c_void_p)) for b in buffers)
    out, kernel = _Blob(), _dll("kernel32")
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    if not getattr(_dll("crypt32"), function)(ctypes.byref(given), None, ctypes.byref(extra), None, None, 0x4 | 0x1,
                                              ctypes.byref(out)):
        raise AccountError("The password couldn't be handed over safely, so nothing was changed.")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        kernel.LocalFree(out.data)


def seal(password):
    """What goes in the op for services.change(). Give it to forget() afterwards."""
    key = secrets.token_bytes(32)
    locked = _crypt("CryptProtectData", password.encode("utf-16-le"), key)
    fd, path = tempfile.mkstemp(suffix=".tmp")
    with os.fdopen(fd, "wb") as f:
        f.write(locked)
    return {"file": path, "key": base64.b64encode(key).decode()}


def unseal(sealed):
    with open(sealed["file"], "rb") as f:
        return _crypt("CryptUnprotectData", f.read(), base64.b64decode(sealed["key"])).decode("utf-16-le")


def forget(sealed):
    try:
        os.remove(sealed["file"])
    except OSError:
        pass


# ---- as administrator ----
class _Text(ctypes.Structure):  # LSA_UNICODE_STRING
    _fields_ = [("length", wintypes.USHORT), ("room", wintypes.USHORT), ("text", wintypes.LPWSTR)]


class _Attributes(ctypes.Structure):  # LSA_OBJECT_ATTRIBUTES
    _fields_ = [("length", wintypes.ULONG), ("root", wintypes.HANDLE), ("name", ctypes.c_void_p), ("flags", wintypes.ULONG),
                ("security", ctypes.c_void_p), ("quality", ctypes.c_void_p)]


def allow_services(sid):
    """Gives an account the right to log on as a service, which Windows wants for this. It keeps any rights it has."""
    lsa = _dll("advapi32")
    lsa.LsaOpenPolicy.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Attributes), wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    lsa.LsaAddAccountRights.argtypes = [wintypes.HANDLE, ctypes.c_char_p, ctypes.POINTER(_Text), wintypes.ULONG]
    lsa.LsaClose.argtypes = [wintypes.HANDLE]
    for f in (lsa.LsaOpenPolicy, lsa.LsaAddAccountRights, lsa.LsaNtStatusToWinError):
        f.restype = wintypes.ULONG
    policy, about = wintypes.HANDLE(), _Attributes(length=ctypes.sizeof(_Attributes))
    status = lsa.LsaOpenPolicy(None, ctypes.byref(about), 0x810, ctypes.byref(policy))  # create accounts, look up names
    if not status:
        right = "SeServiceLogonRight"
        text = _Text(len(right) * 2, len(right) * 2 + 2, right)
        status = lsa.LsaAddAccountRights(policy, sid, ctypes.byref(text), 1)
        lsa.LsaClose(policy)
    if status:
        raise AccountError(f"The account couldn't be allowed to run services: {_why(lsa.LsaNtStatusToWinError(status))}")


def apply(service, account, sealed=None):
    """Sets the account a service runs as, from its next start. Needs administrator rights."""
    if is_system(account):
        account, password = SYSTEM, ""
    else:
        password = unseal(sealed)
        allow_services(sid_of(account))
        account = full(account)
    api = _dll("advapi32")
    api.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    api.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
    api.OpenSCManagerW.restype = api.OpenServiceW.restype = wintypes.HANDLE
    api.CloseServiceHandle.argtypes = [wintypes.HANDLE]
    api.ChangeServiceConfigW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR,
                                         wintypes.LPCWSTR, ctypes.c_void_p, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                         wintypes.LPCWSTR]
    manager = api.OpenSCManagerW(None, None, 0x1)
    handle = manager and api.OpenServiceW(manager, service, 0x2)
    # A service with an account of its own can't also be allowed to use the desktop, so its type is set too.
    done = handle and api.ChangeServiceConfigW(handle, 0x10, SAME, SAME, None, None, None, None, account, password, None)
    code = ctypes.get_last_error()
    for h in (handle, manager):
        if h:
            api.CloseServiceHandle(h)
    if not done:
        raise AccountError(f"{service} couldn't be set to run as {label(account)}: {_why(code)}")


# ---- where the worlds are ----
def world_places(server):
    """[(folder for this app's account, folder for Local System)] of a game that keeps its worlds in the account's own folder."""
    from . import backups
    home = os.path.expanduser("~")
    system = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), r"System32\config\systemprofile")
    return [(f, system + f[len(home):]) for f in backups.usual_folders(server)
            if backups._within(f, home) and not backups._within(f, server.dir)]
