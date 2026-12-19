"""Where the app's own files and its data are, whether it runs from source or as the .exe."""
import ctypes
import os
import sys

FROZEN = getattr(sys, "frozen", False)
NAME = "SteamCMD Server Manager"
SOURCE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = sys._MEIPASS if FROZEN else SOURCE  # files that come with the app


def data_folder(exe, local):
    """The .exe keeps its data in the user's AppData, unless there's a settings.json next to it."""
    beside = os.path.dirname(os.path.abspath(exe))
    return beside if os.path.isfile(os.path.join(beside, "settings.json")) else os.path.join(local, NAME)


DATA = data_folder(sys.executable, os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) if FROZEN else SOURCE


def arguments(*args):
    """What to pass to sys.executable to start this app with these arguments."""
    return list(args) if FROZEN else [os.path.join(SOURCE, "main.pyw"), *args]


def leave_children_alone():
    """The .exe unpacks its libraries to a temporary folder and points Windows at them. Programs it starts, such as
    game servers, would inherit that and could load the wrong ones. Call this once the window exists."""
    if not FROZEN:
        return
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    inside = os.path.normcase(APP)
    for key, value in list(os.environ.items()):
        parts = value.split(os.pathsep)
        kept = [p for p in parts if not os.path.normcase(p).startswith(inside)]
        if key.upper() == "PATH" or key.upper().startswith("QT_") or key.upper().startswith("QML"):
            if not kept:
                del os.environ[key]
            elif kept != parts:
                os.environ[key] = os.pathsep.join(kept)
