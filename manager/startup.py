"""Starting the app when the person signs in to Windows, into the notification area.

Normally it's an entry in the person's own start-up list (the Run key), which needs no permission. As administrator it's a
scheduled task that runs at sign-in with the highest rights the person has, without asking each time; making or removing
that task needs Windows' permission once. Settings that aren't about Windows live in settings.json: tray, close_to_tray."""
import subprocess
import sys
import winreg
from xml.sax.saxutils import escape

from . import auto_update, paths, services, settings

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE = paths.NAME
TRAY_ARG = "--tray"
NO_WINDOW = 0x08000000
MODES = (("off", "Don't start it by itself"), ("normal", "Start it when I sign in to Windows"),
         ("admin", "Start it as administrator when I sign in"))


def task_name():
    return auto_update.task_name() + " - Start at sign-in"


def program():
    """(program, arguments) that start the app in the notification area."""
    exe = sys.executable
    if not paths.FROZEN and exe.lower().endswith("python.exe"):
        exe = exe[:-len("python.exe")] + "pythonw.exe"  # no console window
    return exe, subprocess.list2cmdline(paths.arguments(TRAY_ARG))


def command_line():
    exe, args = program()
    return subprocess.list2cmdline([exe]) + " " + args


def _run_value():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, VALUE)[0]
    except OSError:
        return None


def _has_task():
    try:
        return subprocess.run(["schtasks", "/query", "/tn", task_name()], capture_output=True, stdin=subprocess.DEVNULL,
                              creationflags=NO_WINDOW).returncode == 0
    except OSError:
        return False


def mode():
    """"admin", "normal" or "off"."""
    if _has_task():
        return "admin"
    return "normal" if _run_value() else "off"


def is_current():
    """Whether what starts at sign-in is this copy of the app, such as after it was moved."""
    value = _run_value()
    return value is None or value == command_line()


def task_xml(sid):
    exe, args = program()
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Starts {paths.NAME} in the notification area when you sign in.</Description></RegistrationInfo>
  <Triggers><LogonTrigger><Enabled>true</Enabled><UserId>{escape(sid)}</UserId><Delay>PT10S</Delay></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{escape(sid)}</UserId><LogonType>InteractiveToken</LogonType>
    <RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>false</StartWhenAvailable><ExecutionTimeLimit>PT0S</ExecutionTimeLimit><Priority>5</Priority></Settings>
  <Actions Context="Author"><Exec><Command>{escape(exe)}</Command><Arguments>{escape(args)}</Arguments></Exec></Actions>
</Task>
"""


def _set_run(on):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if on:
            winreg.SetValueEx(key, VALUE, 0, winreg.REG_SZ, command_line())
        else:
            try:
                winreg.DeleteValue(key, VALUE)
            except FileNotFoundError:
                pass


def set_mode(new):
    """Changes how the app starts at sign-in. Call from a worker thread: as administrator, or leaving that, it may wait for
    Windows' permission prompt."""
    if new not in dict(MODES):
        raise ValueError(new)
    had_task = _has_task()
    if new == "admin":
        services.change([{"op": "schedule", "name": task_name(), "xml": task_xml(auto_update._my_sid())}])
        _set_run(False)
    else:
        if had_task:
            services.change([{"op": "unschedule", "name": task_name()}])
        _set_run(new == "normal")
    if new != "off" and not tray_on():
        settings.put("tray", True)  # it starts hidden, so it needs its icon


def tray_on():
    return settings.get("tray") is not False


def close_to_tray():
    return tray_on() and settings.get("close_to_tray") is not False
