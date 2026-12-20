# Builds dist\SteamCMD Server Manager.exe:  py -3.12 -m PyInstaller build.spec
import os
import sys

from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo,
                                                 VarStruct, VSVersionInfo)

sys.path.insert(0, SPECPATH)
from manager import __version__

NAME = "SteamCMD Server Manager"
numbers = tuple(int(n) for n in __version__.split(".")) + (0,)
version = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[StringFileInfo([StringTable("040904B0", [
              StringStruct("FileDescription", NAME), StringStruct("ProductName", NAME),
              StringStruct("FileVersion", __version__), StringStruct("ProductVersion", __version__),
              StringStruct("OriginalFilename", NAME + ".exe")])]),
          VarFileInfo([VarStruct("Translation", [1033, 1200])])])

a = Analysis(["main.pyw"], datas=[("definitions/*.json", "definitions"), ("manager/icon.ico", "manager"),
                                  ("manager/web/*", "manager/web"),
                                  ("LICENSE", ".")],
             excludes=["tkinter", "unittest", "pydoc"])
# Only needed for 3D graphics, and large.
unused = {"opengl32sw.dll", "d3dcompiler_47.dll", "libegl.dll", "libglesv2.dll"}
a.binaries = [b for b in a.binaries if os.path.basename(b[0]).lower() not in unused]
a.datas = [d for d in a.datas if "translations" not in d[0].lower()]
exe = EXE(PYZ(a.pure), a.scripts, a.binaries, a.datas, name=NAME, console=False, upx=False, icon="manager/icon.ico",
          version=version)
