"""Each game's picture, icon and colour. The pictures come from Steam and are kept with the app's data, so the app doesn't
have to contain artwork that isn't its own. Without them, a game gets a plain tile with its initials."""
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

from PyQt5 import QtCore, QtGui

from . import paths
from .configs import atomic_write

FOLDER = os.path.join(paths.DATA, "art")
STORE = "https://store.steampowered.com/api/appdetails?filters=basic&appids="
ICONS = "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/"
LIMIT, KEEP = 5 * 2 ** 20, 60 * 24 * 3600
WIDTH, HEIGHT = 150, 70


def _fetch(url):
    place = urllib.parse.urlsplit(url)
    host = place.hostname or ""
    if place.scheme != "https" or not (host == "store.steampowered.com" or host.endswith(".steamstatic.com")):
        raise ValueError("That isn't from Steam")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "SteamCMD-Server-Manager"}), timeout=15) as r:
        return r.read(LIMIT)


def _path(brand, kind):
    return os.path.join(FOLDER, f"{int(brand['app'])}_{kind}.jpg")


def get(brand):
    """Downloads what's missing or old. Returns whether anything is new."""
    news = False
    for kind in ("header", "icon"):
        path = _path(brand, kind)
        if os.path.isfile(path) and time.time() - os.path.getmtime(path) < KEEP:
            continue
        try:
            if kind == "header":
                url = json.loads(_fetch(STORE + str(int(brand["app"]))))[str(brand["app"])]["data"]["header_image"]
            elif re.fullmatch(r"[0-9a-f]{40}", brand.get("icon") or ""):
                url = f"{ICONS}{int(brand.get('icon_app') or brand['app'])}/{brand['icon']}.jpg"
            else:
                continue
            data = _fetch(url)
            if not QtGui.QImage.fromData(data).isNull():
                os.makedirs(FOLDER, exist_ok=True)
                atomic_write(path, data)
                news = True
        except (OSError, ValueError, KeyError, TypeError):
            pass  # it's only decoration
    return news


class Loader(QtCore.QObject):
    """Gets pictures in the background and says which games have new ones."""
    ready = QtCore.pyqtSignal(int)

    def load(self, brands):
        wanted = [b for b in brands if b.get("app")]

        def work():
            for b in wanted:
                try:
                    if get(b):
                        self.ready.emit(int(b["app"]))
                except RuntimeError:
                    return  # the app was closed meanwhile
        threading.Thread(target=work, daemon=True).start()


# ---- colours ----
def _light(color):
    parts = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in color.getRgbF()[:3]]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def contrast(a, b):
    x, y = sorted((_light(QtGui.QColor(a)), _light(QtGui.QColor(b))), reverse=True)
    return (x + 0.05) / (y + 0.05)


def color_of(brand, name):
    if brand.get("color"):
        return brand["color"]
    return QtGui.QColor.fromHsl(sum(map(ord, name)) * 47 % 360, 120, 120).name()


def style(color, background):
    """The game's colour for the main button and the selected tab, made light or dark enough to see."""
    c, dark = QtGui.QColor(color), _light(QtGui.QColor(background)) < 0.2
    for _ in range(20):
        if contrast(c.name(), background) >= 3:
            break
        c = c.lighter(112) if dark else c.darker(112)
    text = max(("#ffffff", "#101416"), key=lambda t: contrast(t, c.name()))
    return (f"QPushButton#primary:enabled {{ background: {c.name()}; color: {text}; border-color: {c.name()}; }}"
            f"QTabBar::tab:selected {{ border-bottom-color: {c.name()}; }}")


# ---- pictures ----
def _tile(name, color, width, height):
    pix = QtGui.QPixmap(width, height)
    pix.fill(QtGui.QColor(color))
    p = QtGui.QPainter(pix)
    font = QtGui.QFont("Segoe UI", -1, QtGui.QFont.DemiBold)
    font.setPixelSize(round(height * 0.45))
    p.setFont(font)
    p.setPen(QtGui.QColor(max(("#ffffff", "#101416"), key=lambda t: contrast(t, color))))
    initials = "".join(w[0] for w in re.findall(r"[^\W_]+", name)[:2]).upper() or "?"
    p.drawText(pix.rect(), QtCore.Qt.AlignCenter, initials)
    p.end()
    return pix


def _rounded(pix, width, height, radius, ratio):
    w, h = round(width * ratio), round(height * ratio)
    pix = pix.scaled(w, h, QtCore.Qt.KeepAspectRatioByExpanding, QtCore.Qt.SmoothTransformation)
    out = QtGui.QPixmap(w, h)
    out.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(out)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    shape = QtGui.QPainterPath()
    shape.addRoundedRect(QtCore.QRectF(0, 0, w, h), radius * ratio, radius * ratio)
    p.setClipPath(shape)
    p.drawPixmap((w - pix.width()) // 2, (h - pix.height()) // 2, pix)
    p.end()
    return out


def header(brand, name, ratio=1.0):
    pix = QtGui.QPixmap(_path(brand, "header")) if brand.get("app") else QtGui.QPixmap()
    if pix.isNull():
        pix = _tile(name, color_of(brand, name), WIDTH * 2, HEIGHT * 2)
    pix = _rounded(pix, WIDTH, HEIGHT, 6, ratio)
    pix.setDevicePixelRatio(ratio)
    return pix


def icon(brand, name, dot, edge):
    """The game's icon with a dot for the server's state in the corner."""
    pix = QtGui.QPixmap(_path(brand, "icon")) if brand.get("app") else QtGui.QPixmap()
    if pix.isNull():
        pix = _tile(name, color_of(brand, name), 64, 64)
    out = QtGui.QPixmap(64, 64)
    out.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(out)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.drawPixmap(0, 0, _rounded(pix, 56, 56, 10, 1))
    p.setPen(QtGui.QPen(QtGui.QColor(edge), 5))
    p.setBrush(QtGui.QColor(dot))
    p.drawEllipse(37, 37, 24, 24)
    p.end()
    return QtGui.QIcon(out)
