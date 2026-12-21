"""Each game's picture, icon and colour. The pictures come from Steam and are kept with the app's data, so the app doesn't
have to contain artwork that isn't its own. Without them, a game gets a plain tile with its initials.

Minecraft isn't on Steam. A modpack server shows its pack's logo from CurseForge (that needs the CurseForge key), else the
icon the pack gives the server list, and a vanilla server shows the icon of minecraft.net."""
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

from PyQt5 import QtCore, QtGui

from . import curseforge, paths
from .configs import atomic_write

FOLDER = os.path.join(paths.DATA, "art")
STORE = "https://store.steampowered.com/api/appdetails?filters=basic&appids="
ICONS = "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/"
MINECRAFT = "https://www.minecraft.net/etc.clientlibs/minecraftnet/clientlibs/clientlib-site/resources/android-icon-192x192.png"
HOSTS = ("store.steampowered.com", "www.minecraft.net", "media.forgecdn.net", "papermc.io")
PAPER = "https://papermc.io/assets/logo/256x.png"
LIMIT, KEEP = 5 * 2 ** 20, 60 * 24 * 3600
WIDTH, HEIGHT = 150, 70


def _fetch(url):
    place = urllib.parse.urlsplit(url)
    host = place.hostname or ""
    if place.scheme != "https" or not (host in HOSTS or host.endswith(".steamstatic.com")):
        raise ValueError("That isn't from the game's own site")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "SteamCMD-Server-Manager"}), timeout=15) as r:
        return r.read(LIMIT)


def brand_of(server):
    """The server's game's brand, with the pictures Minecraft servers use in place of Steam's."""
    brand = dict(server.d.get("brand") or {})
    if server.d.get("engine") != "minecraft" or brand.get("app"):
        return brand
    vanilla = {"key": "minecraft", "url": MINECRAFT}
    slug = ""
    if os.path.isdir(os.path.join(server.dir, "mods")):
        from . import modpack
        slug = re.sub(r"[^\w-]", "", modpack.options(server)["slug"])
    from . import paper
    if slug:
        brand.update(key="curseforge-" + slug, slug=slug, own=os.path.join(server.dir, "server-icon.png"), fallback=vanilla)
    elif paper.is_paper(server):
        brand.update(key="paper", url=PAPER, fallback=vanilla)
    else:
        brand.update(vanilla)
    return brand


def ident(brand):
    """What the brand's pictures are kept under."""
    return str(int(brand["app"])) if brand.get("app") else brand.get("key") or ""


def _path(brand, kind):
    return os.path.join(FOLDER, f"{ident(brand)}_{kind}." + ("jpg" if brand.get("app") else "png"))


def get(brand):
    """Downloads what's missing or old. Returns whether anything is new."""
    news = False
    for kind in ("header", "icon"):
        if kind == "header" and not brand.get("app"):
            continue  # Minecraft's picture is made from its icon
        path = _path(brand, kind)
        if os.path.isfile(path) and time.time() - os.path.getmtime(path) < KEEP:
            continue
        try:
            if kind == "header":
                url = json.loads(_fetch(STORE + str(int(brand["app"]))))[str(brand["app"])]["data"]["header_image"]
            elif brand.get("url"):
                url = brand["url"]
            elif brand.get("slug"):
                if not curseforge.key():
                    continue
                url = curseforge.logo(brand["slug"])
                if not url:
                    continue
            elif re.fullmatch(r"[0-9a-f]{40}", brand.get("icon") or ""):
                url = f"{ICONS}{int(brand.get('icon_app') or brand['app'])}/{brand['icon']}.jpg"
            else:
                continue
            data = _fetch(url)
            if not QtGui.QImage.fromData(data).isNull():
                os.makedirs(FOLDER, exist_ok=True)
                atomic_write(path, data)
                news = True
        except (OSError, ValueError, KeyError, TypeError, curseforge.Error):
            pass  # it's only decoration
    return news


class Loader(QtCore.QObject):
    """Gets pictures in the background and says which games have new ones."""
    ready = QtCore.pyqtSignal(str)

    def load(self, brands):
        wanted = {}
        for b in brands:
            for one in (b, b.get("fallback")):
                if one and ident(one) and (one.get("app") or one.get("url") or one.get("slug")):
                    wanted[ident(one)] = one

        def work():
            for b in wanted.values():
                try:
                    if get(b):
                        self.ready.emit(ident(b))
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
    initials = "".join(w[0] for w in re.findall(r"[^\W_]+", name)[:2]).upper() or ("?" if name else "")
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


def _icon(brand):
    """The best picture there is for the brand's icon, or an empty one."""
    if brand.get("app"):
        return QtGui.QPixmap(_path(brand, "icon"))
    for path in (_path(brand, "icon") if ident(brand) else "", brand.get("own"),
                 _path(brand["fallback"], "icon") if brand.get("fallback") else ""):
        pix = QtGui.QPixmap(path) if path and os.path.isfile(path) else QtGui.QPixmap()
        if not pix.isNull():
            return pix
    return QtGui.QPixmap()


def header(brand, name, ratio=1.0):
    pix = QtGui.QPixmap(_path(brand, "header")) if brand.get("app") else QtGui.QPixmap()
    logo = QtGui.QPixmap() if brand.get("app") else _icon(brand)
    if pix.isNull():
        pix = _tile(name, color_of(brand, name), WIDTH * 2, HEIGHT * 2)
    if not logo.isNull():
        pix = _tile("", color_of(brand, name), WIDTH * 2, HEIGHT * 2)
        p = QtGui.QPainter(pix)
        p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
        side = HEIGHT * 2 - 24
        p.drawPixmap(QtCore.QRect((WIDTH * 2 - side) // 2, 12, side, side), _rounded(logo, side, side, 12, 1))
        p.end()
    pix = _rounded(pix, WIDTH, HEIGHT, 6, ratio)
    pix.setDevicePixelRatio(ratio)
    return pix


def icon(brand, name, dot, edge):
    """The game's icon with a dot for the server's state in the corner."""
    pix = _icon(brand)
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
