"""A settings form generated from a config definition."""
import os

from PyQt5 import QtCore, QtWidgets as W

from .configs import KEPT, ConfigError


class NoScroll(QtCore.QObject):
    """Stops the mouse wheel changing a value while you scroll past it."""

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Wheel:
            event.ignore()
            return True
        return False


class SecretEdit(W.QWidget):
    textChanged = QtCore.pyqtSignal(str)

    def __init__(self):
        super().__init__()
        row = W.QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.edit = W.QLineEdit(echoMode=W.QLineEdit.Password)
        self.show_button = W.QPushButton("Show", checkable=True)
        self.show_button.toggled.connect(self._toggle)
        self.edit.textChanged.connect(self.textChanged)
        row.addWidget(self.edit, 1)
        row.addWidget(self.show_button)

    def allow_show(self, _):
        """A password the game has scrambled can't be shown."""
        self.show_button.setEnabled(self.edit.text() != KEPT)

    def _toggle(self, on):
        self.edit.setEchoMode(W.QLineEdit.Normal if on else W.QLineEdit.Password)
        self.show_button.setText("Hide" if on else "Show")


class ConfigForm(W.QWidget):
    save_requested = QtCore.pyqtSignal()

    def __init__(self, server, config):
        super().__init__()
        self.server, self.config = server, config
        self.no_scroll = NoScroll(self)
        self.path = None
        self.stamp = None
        self.widgets, self.initial, self.fields = {}, {}, {}
        self.applying = False
        self.running = False
        self.busy = False

        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 12, 0, 0)
        self.picker = W.QComboBox()
        self.picker.setVisible(False)
        self.picker.activated.connect(self._picked)
        outer.addWidget(self.picker)
        self.search = W.QLineEdit(placeholderText="Search settings", clearButtonEnabled=True)
        self.search.textChanged.connect(self.filter)
        outer.addWidget(self.search)
        self.warning = W.QLabel(objectName="warning", wordWrap=True)
        self.warning.hide()
        outer.addWidget(self.warning)
        if config.spec.get("intro"):
            outer.addWidget(W.QLabel(config.spec["intro"], objectName="muted", wordWrap=True))
        self.scroll = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)
        outer.addWidget(self.scroll, 1)
        foot = W.QHBoxLayout()
        self.note = W.QLabel(objectName="muted", wordWrap=True)
        self.discard = W.QPushButton("Discard changes", clicked=lambda: self.reload())
        self.save = W.QPushButton("Save", objectName="primary")
        self.save.clicked.connect(self.save_requested)
        foot.addWidget(self.note, 1)
        foot.addWidget(self.discard)
        foot.addWidget(self.save)
        outer.addLayout(foot)
        self.reload()

    # ---- loading ----
    def _choose_path(self):
        files = self.config.files()
        active = None
        if "file_value" in self.config.spec:
            choices = self.config.choices()
            source = self.config.spec.get("active_from")
            if source:
                try:
                    other = self.server.config(source["config"])
                    values, _ = other.load(other.files()[0])
                    active = next((p for v, _, p in choices if v == values[source["key"]]), None)
                except (ConfigError, OSError, IndexError):
                    pass
            self.picker.clear()
            for _, label, p in choices:
                self.picker.addItem(label + (", loads at startup" if p == active else ""), p)
            self.picker.setVisible(len(choices) > 1)
        if self.path not in files:
            self.path = active or (files[0] if files else None)
        self.picker.setCurrentIndex(max(0, self.picker.findData(self.path)))

    def _picked(self, index):
        wanted = self.picker.itemData(index)
        if wanted == self.path:
            return
        if self.changes() and W.QMessageBox.question(
                self, "Discard changes?", "Switching discards the changes you haven't saved."
                ) != W.QMessageBox.Yes:
            self.picker.setCurrentIndex(self.picker.findData(self.path))
            return
        self.path = wanted
        self.reload()

    def _file_stamp(self):
        try:
            return self.path and os.stat(self.path).st_mtime_ns
        except OSError:
            return None

    def reload(self):
        self.widgets, self.initial, self.fields, self.rows = {}, {}, {}, []
        self._choose_path()
        self.stamp = self._file_stamp()
        body = W.QWidget()
        layout = W.QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 12, 0)
        layout.setSpacing(14)
        if not self.path:
            layout.addWidget(W.QLabel(f"{self.server.name} hasn't created this file yet. Start the server once, "
                                      "then come back here.", wordWrap=True))
        else:
            try:
                values, extra = self.config.load(self.path)
            except (ConfigError, OSError) as e:
                layout.addWidget(W.QLabel(f"This file couldn't be read. {e}", wordWrap=True))
            else:
                sections = list(self.config.spec["sections"])
                if extra:
                    sections.append({"title": "Other settings in the file", "fields": extra})
                    values.update({f["id"]: f["value"] for f in extra})
                for s in sections:
                    fields = [f for f in s["fields"] if not f.get("optional") or values.get(f["id"]) is not None]
                    if not fields:
                        continue
                    s = {**s, "fields": fields}
                    layout.addWidget(self._section(s, values))
                self.initial = {i: self.value(i) for i in self.widgets}
        self.nothing = W.QLabel("No settings match.", objectName="muted")
        layout.addWidget(self.nothing)
        layout.addStretch(1)
        self.scroll.setWidget(body)
        self.search.setVisible(bool(self.rows))
        self.filter()
        self.changed()

    def filter(self, *_):
        """Shows only the settings whose name, description or key has every word typed in the search box."""
        words = self.search.text().lower().split()
        shown = set()
        for box, intro, label, field, text in self.rows:
            match = all(w in text for w in words)
            label.setVisible(match)
            field.setVisible(match)
            if match:
                shown.add(box)
        for box in {r[0] for r in self.rows}:
            box.setVisible(box in shown)
            for intro in {r[1] for r in self.rows if r[0] is box and r[1]}:
                intro.setVisible(not words)
        self.nothing.setVisible(bool(words) and bool(self.rows) and not shown)

    def _section(self, section, values):
        box = W.QGroupBox(section["title"])
        form = W.QFormLayout(box)
        form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(24)
        form.setVerticalSpacing(10)
        intro = None
        if section.get("intro"):
            intro = W.QLabel(section["intro"], objectName="muted", wordWrap=True)
            form.addRow(intro)
        for f in section["fields"]:
            widget = self._widget(f, values.get(f["id"]))
            self.fields[f["id"]], self.widgets[f["id"]] = f, widget
            label = W.QLabel(f["label"])
            label.setMinimumWidth(210)
            field = widget
            if f.get("help"):
                field = W.QWidget()
                column = W.QVBoxLayout(field)
                column.setContentsMargins(0, 0, 0, 0)
                column.setSpacing(3)
                column.addWidget(widget)
                column.addWidget(W.QLabel(f["help"], objectName="muted", wordWrap=True))
            form.addRow(label, field)
            text = " ".join(str(x) for x in (section["title"], f["label"], f.get("help") or "", f["id"], f.get("path") or ""))
            self.rows.append((box, intro, label, field, text.lower()))
            label.setBuddy(widget.edit if isinstance(widget, SecretEdit) else widget)
        return box

    def _widget(self, f, value):
        kind = f["type"]
        if value is None:
            value = f.get("default")
        if kind == "int" and value is not None and abs(value) > 2**31 - 1:
            kind = f["type"] = "readonly"
        changed = lambda *_: self._edited(f["id"])
        if kind == "bool":
            w = W.QCheckBox()
            w.setChecked(bool(value))
            w.toggled.connect(changed)
        elif kind in ("int", "float"):
            value = value or 0
            w = W.QSpinBox() if kind == "int" else W.QDoubleSpinBox()
            if kind == "float":
                w.setDecimals(2 if "max" in f else 4)
                w.setSingleStep(0.1)
            limit = 2**31 - 1
            w.setRange(min(f.get("min", -limit), value), max(f.get("max", limit), value))
            w.setValue(value)
            w.setMaximumWidth(140)
            w.setFocusPolicy(QtCore.Qt.StrongFocus)
            w.installEventFilter(self.no_scroll)
            if "min" in f and "max" in f and kind == "float":
                w.setToolTip(f"{f['min']} to {f['max']}")
            w.valueChanged.connect(changed)
        elif kind in ("choice", "file_choice"):
            w = W.QComboBox()
            options = (self.config.options(f) if kind == "choice"
                       else [(v, label) for v, label, _ in self.server.config(f["from_config"]).choices()])
            for v, label in options:
                w.addItem(label, v)
            if w.findData(value) < 0:
                w.addItem(f"{value} (not recognised)" if value else "Not set", value)
            w.setCurrentIndex(w.findData(value))
            w.setMaximumWidth(320)
            w.setFocusPolicy(QtCore.Qt.StrongFocus)
            w.installEventFilter(self.no_scroll)
            w.currentIndexChanged.connect(changed)
        elif kind in ("secret", "hashed"):
            w = SecretEdit()
            if kind == "hashed":
                w.textChanged.connect(w.allow_show)
            w.edit.setText(value or "")
            w.textChanged.connect(changed)
        elif kind == "readonly":
            w = W.QLabel("Not set" if value in (None, "") else str(value))
            w.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        else:
            w = W.QLineEdit("" if value is None else str(value))
            w.textChanged.connect(changed)
        return w

    # ---- values ----
    def value(self, field_id):
        w = self.widgets[field_id]
        if isinstance(w, W.QCheckBox):
            return w.isChecked()
        if isinstance(w, W.QComboBox):
            return w.currentData()
        if isinstance(w, W.QDoubleSpinBox):
            v = round(w.value(), w.decimals())
            return int(v) if v == int(v) else v
        if isinstance(w, W.QSpinBox):
            return w.value()
        if isinstance(w, SecretEdit):
            return w.edit.text()
        if isinstance(w, W.QLabel):
            return None
        return w.text()

    def set_value(self, field_id, value):
        w = self.widgets[field_id]
        if isinstance(w, W.QCheckBox):
            w.setChecked(value)
        elif isinstance(w, W.QComboBox):
            w.setCurrentIndex(w.findData(value))
        else:
            w.setValue(value)

    def changes(self):
        return [(self.fields[i]["path"], self.value(i)) for i in self.widgets
                if self.value(i) != self.initial.get(i)]

    def problems(self):
        return self.config.problems({i: self.value(i) for i in self.widgets}) if self.widgets else []

    def _edited(self, field_id):
        presets = self.config.spec.get("presets")
        if presets and not self.applying and field_id in self.widgets:
            self.applying = True
            try:
                if field_id == presets["key"]:
                    for i, v in presets["values"].get(self.value(field_id), {}).items():
                        self.set_value(i, v)
                elif any(field_id in group for group in presets["values"].values()):
                    self.set_value(presets["key"], presets["custom"])
            finally:
                self.applying = False
        if not self.applying:
            self.changed()

    # ---- state ----
    def set_state(self, running, busy):
        self.running, self.busy = running, busy
        if self._file_stamp() != self.stamp and not self.changes() and not busy:
            self.reload()
        else:
            self.changed()

    def changed(self):
        count, problems = len(self.changes()), self.problems()
        self.is_new = bool(self.widgets) and self.config.is_new(self.path)
        self.warning.setText("\n".join(problems))
        self.warning.setVisible(bool(problems))
        self.save.setText("Stop, save and restart" if self.running else "Save")
        self.save.setEnabled(bool(count or self.is_new) and not problems and not self.busy)
        self.discard.setEnabled(bool(count) and not self.busy)
        if count:
            text = f"{count} unsaved change{'s' if count > 1 else ''}."
            if self.running:
                text += " The server has to be stopped to save."
        else:
            text = "This file doesn't exist yet. Save creates it." if self.is_new else ""
        self.note.setText(text)
