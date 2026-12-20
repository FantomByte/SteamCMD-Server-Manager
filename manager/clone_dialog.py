"""The "Make a copy" dialog on a server's Overview tab."""
import os

from PyQt5 import QtWidgets as W

from . import clone


class CopyDialog(W.QDialog):
    def __init__(self, win, server, others):
        super().__init__(win)
        self.server, self.spec = server, clone.spec(server)
        self.setWindowTitle(f"Make a copy of {server.name}")
        self.resize(620, 0)
        col = W.QVBoxLayout(self)
        col.addWidget(W.QLabel(
            f"Copies {server.name}'s files, settings and mods to a new folder, and moves its ports so both can run at "
            f"the same time. {server.name} itself isn't changed.", wordWrap=True))

        form = W.QFormLayout()
        names = {s.name.lower() for s in [server] + list(others)}
        name, n = f"{server.name} (test)", 2
        while name.lower() in names:
            name, n = f"{server.name} (test {n})", n + 1
        self.name = W.QLineEdit(name)
        form.addRow("Name", self.name)

        parent, base = os.path.dirname(server.dir), os.path.basename(server.dir)
        folder, n = os.path.join(parent, base + " test"), 2
        while os.path.exists(folder):
            folder, n = os.path.join(parent, f"{base} test {n}"), n + 1
        self.folder = W.QLineEdit(folder)
        row = W.QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.folder, 1)
        row.addWidget(W.QPushButton("Browse…", clicked=self.browse))
        form.addRow("Folder", row)

        self.world = W.QCheckBox("Copy the world too")
        self.world.setChecked(True)
        if self.spec.get("template"):
            self.world.setEnabled(False)
            self.world.setToolTip(self.spec["template"])
        form.addRow("", self.world)
        self.world_note = W.QLabel("", objectName="muted", wordWrap=True)
        form.addRow("", self.world_note)
        self.world.toggled.connect(self.explain)

        self.ports = clone.ports(server)
        self.move = W.QSpinBox()
        self.move.setRange(-60000, 60000)
        self.move.setValue(clone.offset(server, others))
        self.move.valueChanged.connect(self.explain)
        self.preview = W.QLabel("", objectName="muted", wordWrap=True)
        if self.ports:
            form.addRow("Move its ports by", self.move)
            form.addRow("", self.preview)
        col.addLayout(form)

        notes = [self.spec["note"]] if self.spec.get("note") else []
        if not self.spec.get("ports"):
            notes.append("The app doesn't know this game's ports, so the copy keeps the same ones. Change them in its "
                         "settings before you run both.")
        if server.process():
            notes.append(f"{server.name} is running. The app asks it to save first, but files it has open may be left "
                         "out, so the copy's world can be a few minutes behind.")
        for text in notes:
            col.addWidget(W.QLabel(text, objectName="muted", wordWrap=True))

        row = W.QHBoxLayout()
        row.addStretch(1)
        row.addWidget(W.QPushButton("Cancel", clicked=self.reject))
        row.addWidget(W.QPushButton("Make the copy", objectName="primary", clicked=self.go))
        col.addLayout(row)
        self.explain()

    def explain(self):
        if self.world.isChecked():
            self.world_note.setText("The copy starts with the same world, players and admins.")
        else:
            self.world_note.setText("The copy has the same settings and mods, and makes a new world when it first starts.")
        by, span = self.move.value(), self.spec.get("span", 1)
        lines = []
        for label, port in self.ports:
            new = port + by
            lines.append(f"{label}: {port} → {new}" + (f" to {new + span - 1}" if span > 1 else ""))
        self.preview.setText("\n".join(lines))
        self.layout().activate()
        self.resize(self.width(), self.sizeHint().height())

    def browse(self):
        path = W.QFileDialog.getExistingDirectory(self, "Choose where the copy goes", os.path.dirname(self.folder.text()))
        if path:
            self.folder.setText(os.path.normpath(os.path.join(path, os.path.basename(self.folder.text()))))

    def go(self):
        if not self.name.text().strip():
            return W.QMessageBox.information(self, "Name", "Give the copy a name.")
        if not os.path.isabs(self.folder.text().strip()):
            return W.QMessageBox.information(self, "Folder", "Choose a whole folder path, such as D:\\Servers\\Test.")
        self.accept()

    def choices(self):
        return self.name.text().strip(), self.folder.text().strip(), self.move.value(), self.world.isChecked()
