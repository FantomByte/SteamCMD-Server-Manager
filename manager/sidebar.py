"""The servers in the sidebar: in the order you choose, some of them in folders.

The order is kept in settings.json as "sidebar": a list of server ids and folders, {"folder": name, "open": true,
"servers": [ids]}. Servers it doesn't mention yet, such as a new one, go at the end."""
from PyQt5 import QtCore, QtWidgets as W

from . import settings

KEY, WIDTH_KEY = "sidebar", "sidebar_width"
WIDTH, NARROWEST, WIDEST = 214, 150, 480
ROLE = QtCore.Qt.UserRole


# ---- the saved order ----
def arrange(saved, ids):
    """The saved order, made to fit these server ids: gone ones left out, new ones added at the end."""
    ids, seen, out = list(ids), set(), []
    known = set(ids)

    def keep(i):
        if isinstance(i, str) and i in known and i not in seen:
            seen.add(i)
            return True
        return False
    for entry in saved if isinstance(saved, list) else []:
        if isinstance(entry, dict) and isinstance(entry.get("folder"), str) and entry["folder"].strip():
            out.append({"folder": entry["folder"].strip(), "open": entry.get("open") is not False,
                        "servers": [i for i in entry.get("servers") or [] if keep(i)]})
        elif keep(entry):
            out.append(entry)
    return out + [i for i in ids if i not in seen]


def order(layout):
    """The server ids from top to bottom."""
    out = []
    for entry in layout:
        out += entry["servers"] if isinstance(entry, dict) else [entry]
    return out


def saved_layout(ids):
    return arrange(settings.get(KEY), ids)


def width():
    w = settings.get(WIDTH_KEY)
    return max(NARROWEST, min(WIDEST, w)) if isinstance(w, int) else WIDTH


# ---- the tree ----
def is_folder(item):
    return bool(item) and item.data(0, ROLE) is None


class ServerTree(W.QTreeWidget):
    """Servers and folders. Drag to reorder or to put a server in a folder; right-click for more."""
    chosen = QtCore.pyqtSignal(str)  # a server's id
    changed = QtCore.pyqtSignal()  # the order or the folders

    def __init__(self):
        super().__init__(objectName="nav")
        self.setHeaderHidden(True)
        self.setIndentation(14)
        self.setRootIsDecorated(True)
        self.setIconSize(QtCore.QSize(26, 26))
        self.setTextElideMode(QtCore.Qt.ElideRight)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.setDragDropMode(W.QAbstractItemView.InternalMove)
        self.setDefaultDropAction(QtCore.Qt.MoveAction)
        self.setDropIndicatorShown(True)
        self.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.menu)
        self.currentItemChanged.connect(self._picked)
        self.itemExpanded.connect(lambda _: self.changed.emit())
        self.itemCollapsed.connect(lambda _: self.changed.emit())
        self.items = {}  # server id: item
        self.folder_icon = self.style().standardIcon(W.QStyle.SP_DirIcon)

    # ---- building ----
    def _server_item(self, server_id, name, icon):
        item = W.QTreeWidgetItem([name])
        item.setIcon(0, icon)
        item.setData(0, ROLE, server_id)
        item.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable | QtCore.Qt.ItemIsDragEnabled)
        self.items[server_id] = item
        return item

    def _folder_item(self, name):
        item = W.QTreeWidgetItem([name])
        item.setIcon(0, self.folder_icon)
        item.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsDragEnabled | QtCore.Qt.ItemIsDropEnabled)
        return item

    def build(self, layout, names, icons):
        """layout as arrange() gives it; names and icons: {server id: ...}."""
        self.blockSignals(True)
        self.clear()
        self.items = {}
        for entry in layout:
            if isinstance(entry, dict):
                folder = self._folder_item(entry["folder"])
                self.addTopLevelItem(folder)
                for i in entry["servers"]:
                    folder.addChild(self._server_item(i, names[i], icons[i]))
                folder.setExpanded(entry["open"])
            else:
                self.addTopLevelItem(self._server_item(entry, names[entry], icons[entry]))
        self.blockSignals(False)

    def layout(self):
        out = []
        for n in range(self.topLevelItemCount()):
            item = self.topLevelItem(n)
            if is_folder(item):
                out.append({"folder": item.text(0), "open": item.isExpanded(),
                            "servers": [item.child(c).data(0, ROLE) for c in range(item.childCount())]})
            else:
                out.append(item.data(0, ROLE))
        return out

    def put(self, server_id, name, icon):
        """Adds a server at the end, or renames one that's there."""
        item = self.items.get(server_id)
        if item:
            item.setText(0, name)
            item.setIcon(0, icon)
        else:
            self.addTopLevelItem(self._server_item(server_id, name, icon))
            self.changed.emit()

    def take(self, server_id):
        item = self.items.pop(server_id, None)
        if item:
            (item.parent() or self.invisibleRootItem()).removeChild(item)
            self.changed.emit()

    def choose(self, server_id):
        item = self.items.get(server_id)
        if item:
            if item.parent():
                item.parent().setExpanded(True)
            self.setCurrentItem(item)

    def unchoose(self):
        self.blockSignals(True)
        self.setCurrentItem(None)
        self.clearSelection()
        self.blockSignals(False)

    def _picked(self, item, _):
        if item and not is_folder(item):
            self.chosen.emit(item.data(0, ROLE))

    # ---- dragging ----
    def dropEvent(self, event):
        moving, target = self.currentItem(), self.itemAt(event.pos())
        onto = self.dropIndicatorPosition() == W.QAbstractItemView.OnItem
        into = target if onto else (target.parent() if target else None)
        if moving is None or (onto and not is_folder(target)) or (is_folder(moving) and into is not None):
            event.ignore()  # servers only go into folders, and folders only go at the top
            return
        super().dropEvent(event)
        self.setCurrentItem(moving)
        self.changed.emit()

    # ---- the menu ----
    def folders(self):
        return [self.topLevelItem(n) for n in range(self.topLevelItemCount()) if is_folder(self.topLevelItem(n))]

    def menu(self, at):
        item = self.itemAt(at)
        menu = W.QMenu(self)
        if item and not is_folder(item):
            move = menu.addMenu("Move to folder")
            for folder in self.folders():
                if folder is not item.parent():
                    move.addAction(folder.text(0), lambda f=folder: self.move_into(item, f))
            if item.parent():
                move.addAction("Out of the folder", lambda: self.move_into(item, None))
            if move.actions():
                move.addSeparator()
            move.addAction("New folder…", lambda: self.new_folder(item))
        elif item:
            menu.addAction("Rename folder…", lambda: self.rename(item))
            menu.addAction("Remove folder", lambda: self.remove_folder(item))
        if item:
            menu.addSeparator()
            menu.addAction("Move up", lambda: self.shift(item, -1)).setEnabled(self._index(item) > 0)
            menu.addAction("Move down", lambda: self.shift(item, 1)).setEnabled(
                self._index(item) < self._siblings(item) - 1)
        else:
            menu.addAction("New folder…", lambda: self.new_folder(None))
        menu.exec_(self.viewport().mapToGlobal(at))

    def _parent(self, item):
        return item.parent() or self.invisibleRootItem()

    def _index(self, item):
        return self._parent(item).indexOfChild(item)

    def _siblings(self, item):
        return self._parent(item).childCount()

    def _move(self, item, parent, index):
        """Moves an item, keeping it chosen and its folder open or closed."""
        was_open, chosen = item.isExpanded(), self.currentItem() is item
        self.blockSignals(True)
        self._parent(item).removeChild(item)
        parent = parent or self.invisibleRootItem()
        parent.insertChild(max(0, min(index, parent.childCount())), item)
        item.setExpanded(was_open)
        if parent is not self.invisibleRootItem():
            parent.setExpanded(True)
        if chosen:
            self.setCurrentItem(item)
        self.blockSignals(False)
        self.changed.emit()

    def shift(self, item, by):
        self._move(item, item.parent(), self._index(item) + by)

    def move_into(self, item, folder):
        if folder is None:
            self._move(item, None, self.indexOfTopLevelItem(item.parent()) + 1)
        else:
            self._move(item, folder, folder.childCount())

    def _ask_name(self, title, now=""):
        name, ok = W.QInputDialog.getText(self, title, "Folder name:", text=now)
        name = name.strip()
        if not ok or not name or name == now:
            return None
        if any(f.text(0) == name for f in self.folders()):
            W.QMessageBox.information(self, title, f"There's already a folder called {name}.")
            return None
        return name

    def new_folder(self, server_item):
        name = self._ask_name("New folder")
        if not name:
            return
        folder = self._folder_item(name)
        top = (server_item.parent() or server_item) if server_item else None
        self.insertTopLevelItem(self.indexOfTopLevelItem(top) if top else self.topLevelItemCount(), folder)
        folder.setExpanded(True)
        if server_item:
            self.move_into(server_item, folder)
        else:
            self.changed.emit()

    def rename(self, folder):
        name = self._ask_name("Rename folder", folder.text(0))
        if name:
            folder.setText(0, name)
            self.changed.emit()

    def remove_folder(self, folder):
        """The servers in it stay, where the folder was."""
        at = self.indexOfTopLevelItem(folder)
        chosen = self.currentItem()
        self.blockSignals(True)
        children = folder.takeChildren()
        self.takeTopLevelItem(at)
        self.insertTopLevelItems(at, children)
        if chosen in children:
            self.setCurrentItem(chosen)
        self.blockSignals(False)
        self.changed.emit()
