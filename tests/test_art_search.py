"""Minecraft servers' pictures, and searching a settings form."""
import os
import unittest
from unittest import mock

from PyQt5 import QtCore, QtGui, QtWidgets as W

from manager import art, curseforge
from manager.config_form import ConfigForm
from tests.test_minecraft import Case

APP = W.QApplication.instance() or W.QApplication([])


def png(color):
    image = QtGui.QImage(16, 16, QtGui.QImage.Format_RGB32)
    image.fill(QtGui.QColor(color))
    data = QtCore.QBuffer()
    data.open(QtCore.QIODevice.WriteOnly)
    image.save(data, "PNG")
    return bytes(data.data())


def color_of(pix):
    return QtGui.QColor(pix.toImage().pixel(pix.width() // 2, pix.height() // 2)).name()


class Pictures(Case):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(art, "FOLDER", os.path.join(self.dir, "art"))
        p.start()
        self.addCleanup(p.stop)

    def test_vanilla_server_gets_the_minecraft_icon(self):
        brand = art.brand_of(self.server())
        self.assertEqual((art.ident(brand), brand["url"]), ("minecraft", art.MINECRAFT))
        with mock.patch.object(art, "_fetch", return_value=png("#00ff00")) as fetch:
            self.assertTrue(art.get(brand))
        fetch.assert_called_once_with(art.MINECRAFT)  # no header picture is asked for
        self.assertEqual(color_of(art._icon(brand)), "#00ff00")

    def test_paper_server_gets_papers_logo(self):
        from tests.test_paper import jar
        self.put("paper-26.2-112.jar", jar("26.2"))
        self.put("start.bat", "java -jar paper-26.2-112.jar nogui\n")
        brand = art.brand_of(self.server())
        self.assertEqual((art.ident(brand), brand["url"], art.ident(brand["fallback"])), ("paper", art.PAPER, "minecraft"))
        with mock.patch.object(art.urllib.request, "urlopen") as opened:
            opened.return_value.__enter__.return_value.read.return_value = png("#ffffff")
            self.assertTrue(art.get(brand))  # papermc.io is allowed
        self.assertEqual(color_of(art._icon(brand)), "#ffffff")

    def test_modpack_server_gets_its_logo_from_curseforge(self):
        self.put("mods/a.jar", b"")
        brand = art.brand_of(self.server(modpack={"slug": "all-the-mods-11"}))
        self.assertEqual(art.ident(brand), "curseforge-all-the-mods-11")
        with mock.patch.object(art, "_fetch") as fetch:
            self.assertFalse(art.get(brand))  # there's no key to ask CurseForge with
        fetch.assert_not_called()
        curseforge.save_key("$2a$10$abc")
        url = "https://media.forgecdn.net/avatars/thumbnails/1/2/256/256/logo.png"
        with mock.patch.object(curseforge, "logo", return_value=url) as logo, \
                mock.patch.object(art, "_fetch", return_value=png("#ff0000")) as fetch:
            self.assertTrue(art.get(brand))
        logo.assert_called_once_with("all-the-mods-11")
        fetch.assert_called_once_with(url)
        self.assertEqual(color_of(art._icon(brand)), "#ff0000")

    def test_modpack_without_a_logo_uses_its_server_icon_then_minecrafts(self):
        self.put("mods/a.jar", b"")
        brand = art.brand_of(self.server(modpack={"slug": "pack"}))
        self.assertTrue(art._icon(brand).isNull())
        os.makedirs(art.FOLDER)
        with open(art._path(brand["fallback"], "icon"), "wb") as f:
            f.write(png("#00ff00"))
        self.assertEqual(color_of(art._icon(brand)), "#00ff00")
        self.put("server-icon.png", png("#0000ff"))
        self.assertEqual(color_of(art._icon(brand)), "#0000ff")
        self.assertFalse(art.header(brand, "Mine").isNull())
        loader = art.Loader()
        with mock.patch.object(art.threading, "Thread") as thread:
            loader.load([brand])
        work = thread.call_args.kwargs["target"]
        with mock.patch.object(art, "get", return_value=True) as get:
            work()
        self.assertEqual([c.args[0]["key"] for c in get.call_args_list], ["curseforge-pack", "minecraft"])

    def test_curseforge_logo_address(self):
        found = [{"slug": "other"}, {"slug": "pack", "logo": {"thumbnailUrl": "https://media.forgecdn.net/t.png", "url": "u"}}]
        with mock.patch.object(curseforge, "_ask", return_value=found):
            self.assertEqual(curseforge.logo("pack"), "https://media.forgecdn.net/t.png")
            self.assertEqual(curseforge.logo("nothing"), "")

    def test_pictures_only_come_from_the_games_own_sites(self):
        for url in ("https://media.forgecdn.net.evil.com/x.png", "http://www.minecraft.net/x.png", "https://example.com/x.png"):
            with self.assertRaises(ValueError):
                art._fetch(url)


class Search(Case):
    def test_search_shows_only_matching_settings(self):
        s = self.server()
        form = ConfigForm(s, s.config(s.configs[0].id))
        form.show()
        visible = lambda: [form.fields[i]["label"] for i, w in form.widgets.items() if w.isVisibleTo(form)]
        everything = visible()
        self.assertGreater(len(everything), 5)
        form.search.setText("rcon")
        some = visible()
        self.assertTrue(some and len(some) < len(everything))
        self.assertTrue(all("rcon" in r[4] for r in form.rows if r[3].isVisibleTo(form)))
        self.assertFalse(form.nothing.isVisibleTo(form))
        form.search.setText("no such setting here")
        self.assertEqual(visible(), [])
        self.assertTrue(form.nothing.isVisibleTo(form))
        form.reload()  # what's typed still applies
        self.assertEqual(visible(), [])
        form.search.clear()
        self.assertEqual(visible(), everything)


if __name__ == "__main__":
    unittest.main()
