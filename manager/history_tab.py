"""The History tab of a server: graphs of who played, CPU and memory, and what happened to it."""
import bisect
import datetime
import sqlite3
import time

from PyQt5 import QtCore, QtGui, QtWidgets as W

from . import history, settings, status

LEFT, RIGHT, TITLE, GAP, BOTTOM = 52, 14, 22, 14, 22  # around the graphs, in pixels
PROBLEM = "#d03b3b"


def ceiling(top):
    """A round number to end an axis on, at or above this one. Even, so that half of it is a whole number too."""
    size = 1
    while True:
        for step in (2, 4, 6, 8, 10):
            if step * size >= top:
                return step * size
        size *= 10


class Graphs(W.QWidget):
    """Players, CPU and memory above each other, along the same time. Moving the mouse over them reads them out."""

    def __init__(self, colors):
        super().__init__(minimumHeight=300)
        self.colors, self.rows, self.marks, self.start, self.end, self.step = colors, [], [], 0, 1, 60
        self.at = None  # which row is being pointed at
        self.setMouseTracking(True)
        self.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Expanding)
        self.setAccessibleName("Players, CPU and memory over time")

    def show_data(self, rows, marks, span, now):
        back, self.step = history.RANGES[span]
        self.rows, self.marks, self.start, self.end, self.at = rows, marks, now - back, now, None
        self.update()

    def series(self):
        return [("Players", [r[1] for r in self.rows], lambda v: f"{v:.0f}", 4),
                ("CPU (% of the PC)", [r[2] for r in self.rows], lambda v: f"{v:.1f}%", 10),
                ("Memory (GB)", [r[3] / 2 ** 30 for r in self.rows], lambda v: f"{v:.1f} GB", 2)]

    def x(self, at):
        return LEFT + (at - self.start) / (self.end - self.start) * (self.width() - LEFT - RIGHT)

    def paintEvent(self, _):
        c = {k: QtGui.QColor(v) for k, v in self.colors.items()}
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        small = QtGui.QFont(self.font())
        small.setPointSizeF(max(7.0, small.pointSizeF() * .88))
        height = (self.height() - BOTTOM - 2 * GAP) / 3
        for n, (name, values, text, least) in enumerate(self.series()):
            top, base = n * (height + GAP) + TITLE, n * (height + GAP) + height
            known = [v for v in values if v is not None]
            high = ceiling(max([least, *known]))
            p.setFont(self.font())
            p.setPen(c["text"])
            p.drawText(QtCore.QRectF(LEFT, top - TITLE, 300, TITLE - 4), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, name)
            p.setFont(small)
            if known:
                p.setPen(c["muted"])
                after = QtGui.QFontMetrics(self.font()).horizontalAdvance(name) + 12
                p.drawText(QtCore.QRectF(LEFT + after, top - TITLE, 200, TITLE - 4),
                           QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, f"highest {text(max(known))}")
            for part in (0, .5, 1):
                y = round(base - part * (base - top)) + .5
                p.setPen(QtGui.QPen(c["line"], 1))
                p.drawLine(QtCore.QPointF(LEFT, y), QtCore.QPointF(self.width() - RIGHT, y))
                p.setPen(c["muted"])
                p.drawText(QtCore.QRectF(0, y - 8, LEFT - 8, 16), QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter,
                           f"{high * part:g}")
            if not known:
                p.drawText(QtCore.QRectF(LEFT, top, self.width() - LEFT - RIGHT, base - top), QtCore.Qt.AlignCenter,
                           "Nothing recorded yet" if not self.rows else "The app can't see who plays on this server")
                continue
            place = lambda v: base - v / high * (base - top)  # noqa: E731
            for run in self.runs(values):
                self.draw_run(p, c, [QtCore.QPointF(self.x(self.rows[i][0]), place(values[i])) for i in run], base)
            if self.at is not None and values[self.at] is not None:
                p.setPen(QtGui.QPen(c["panel"], 2))
                p.setBrush(c["accent"])
                p.drawEllipse(QtCore.QPointF(self.x(self.rows[self.at][0]), place(values[self.at])), 5, 5)
        self.draw_time(p, c)
        for at, _, _ in self.marks:
            self.draw_mark(p, c, self.x(at))
        if self.at is not None:
            x = round(self.x(self.rows[self.at][0])) + .5
            p.setPen(QtGui.QPen(c["muted"], 1))
            p.drawLine(QtCore.QPointF(x, TITLE), QtCore.QPointF(x, self.height() - BOTTOM))

    def runs(self, values):
        """Rows that belong together. The line breaks where the server was off or nothing was known."""
        out, run = [], []
        for i, row in enumerate(self.rows):
            if values[i] is None or run and row[0] - self.rows[run[-1]][0] > 2.5 * self.step:
                if run:
                    out.append(run)
                run = []
            if values[i] is not None:
                run.append(i)
        return out + [run] if run else out

    @staticmethod
    def draw_run(p, c, points, base):
        if len(points) == 1:
            points = [points[0], points[0] + QtCore.QPointF(2, 0)]
        line = QtGui.QPainterPath(points[0])
        for q in points[1:]:
            line.lineTo(q)
        area = QtGui.QPainterPath(line)
        area.lineTo(points[-1].x(), base)
        area.lineTo(points[0].x(), base)
        wash = QtGui.QColor(c["accent"])
        wash.setAlphaF(.12)
        p.fillPath(area, wash)
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(QtGui.QPen(c["accent"], 2, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
        p.drawPath(line)

    def draw_time(self, p, c):
        week = self.end - self.start > 2 * 86400
        at = datetime.datetime.fromtimestamp(self.start).replace(minute=0, second=0, microsecond=0)
        p.setPen(c["muted"])
        while at.timestamp() <= self.end:
            if at.timestamp() >= self.start and (at.hour == 0 if week else at.hour % 4 == 0):
                x = self.x(at.timestamp())
                if LEFT + 14 < x < self.width() - RIGHT - 14:
                    p.drawText(QtCore.QRectF(x - 40, self.height() - BOTTOM + 4, 80, 16), QtCore.Qt.AlignCenter,
                               at.strftime("%a %d" if week else "%H:%M"))
            at += datetime.timedelta(hours=1)

    def draw_mark(self, p, c, x):
        """Something went wrong here: a thin line with a triangle on top."""
        p.setPen(QtGui.QPen(QtGui.QColor(PROBLEM), 1))
        p.drawLine(QtCore.QPointF(x, TITLE), QtCore.QPointF(x, self.height() - BOTTOM))
        p.setPen(QtGui.QPen(c["bg"], 1))
        p.setBrush(QtGui.QColor(PROBLEM))
        p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x - 6, TITLE + 2), QtCore.QPointF(x + 6, TITLE + 2),
                                       QtCore.QPointF(x, TITLE - 9)]))

    # ---- reading it out ----
    def mouseMoveEvent(self, event):
        if not self.rows:
            return
        at = self.start + (event.x() - LEFT) / max(1, self.width() - LEFT - RIGHT) * (self.end - self.start)
        times = [r[0] for r in self.rows]
        i = bisect.bisect_left(times, at)
        i = min((j for j in (i - 1, i) if 0 <= j < len(times)), key=lambda j: abs(times[j] - at))
        self.at = i if abs(times[i] - at) < 3 * self.step else None
        self.update()
        text = self.read_out(at)
        W.QToolTip.showText(event.globalPos() + QtCore.QPoint(12, 8), text, self) if text else W.QToolTip.hideText()

    def read_out(self, at):
        lines = []
        if self.at is not None:
            row = self.rows[self.at]
            lines.append(datetime.datetime.fromtimestamp(row[0]).strftime("%a %d %b %H:%M"))
            if row[1] is not None:
                lines.append(f"{row[1]} playing")
            lines += [f"{row[2]:.1f}% CPU", f"{row[3] / 2 ** 30:.1f} GB memory"]
        near = [m for m in self.marks if abs(self.x(m[0]) - self.x(at)) < 8]
        lines += [f"{datetime.datetime.fromtimestamp(t):%H:%M} {history.KINDS.get(kind, kind)}" for t, kind, _ in near]
        return "\n".join(lines)

    def leaveEvent(self, _):
        self.at = None
        self.update()


def moment(at):
    return datetime.datetime.fromtimestamp(at).strftime("%a %d %b %H:%M")


def lasted(seconds):
    minutes = round(seconds / 60)
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min" if minutes else "Under a minute" if seconds else "–"


class HistoryTab(W.QWidget):
    def __init__(self, win, server, colors):
        super().__init__()
        self.win, self.server = win, server
        col = W.QVBoxLayout(self)
        col.setContentsMargins(0, 12, 0, 0)
        self.off = W.QWidget()
        row = W.QHBoxLayout(self.off)
        row.setContentsMargins(0, 0, 0, 0)
        self.off_text = W.QLabel(objectName="warning", wordWrap=True)
        row.addWidget(self.off_text, 1)
        self.on_b = W.QPushButton("Start recording", objectName="primary", clicked=self.turn_on)
        row.addWidget(self.on_b)
        col.addWidget(self.off)
        row = W.QHBoxLayout()
        self.span = W.QComboBox()
        self.span.addItem("Last day", "day")
        self.span.addItem("Last week", "week")
        self.span.currentIndexChanged.connect(lambda _: self.refresh())
        row.addWidget(self.span)
        row.addStretch(1)
        self.names = history.knows_names(server)
        self.record = W.QCheckBox("Record who plays")
        self.record.setToolTip("Keeps names and times on this PC for 90 days. Tell your friends if you turn it on.")
        self.record.clicked.connect(self.set_names)
        self.record.setVisible(self.names)
        row.addWidget(self.record)
        self.view = W.QComboBox()
        for label, key in (("What happened", "events"), ("Players", "players"), ("Visits", "visits")):
            self.view.addItem(label, key)
        self.view.currentIndexChanged.connect(lambda _: self.refresh())
        row.addWidget(self.view)
        col.addLayout(row)
        self.graphs = Graphs(colors)
        col.addWidget(self.graphs, 3)
        self.table = W.QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["When", "What happened"])
        self.table.setSelectionMode(W.QTableWidget.NoSelection)
        self.table.setEditTriggers(W.QTableWidget.NoEditTriggers)
        self.table.setFocusPolicy(QtCore.Qt.NoFocus)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(110)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        col.addWidget(self.table, 1)
        self.timer = QtCore.QTimer(self, interval=60_000)
        self.timer.timeout.connect(self.refresh)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.timer.stop()

    def refresh(self):
        span, now = self.span.currentData(), time.time()
        try:
            rows, events = history.samples(self.server.id, span, now), history.events(self.server.id, span, now)
        except (sqlite3.Error, OSError) as e:
            rows, events = [], []
            self.off_text.setText(f"The history can't be read: {e}")
        else:
            self.off_text.setText("Nothing is being recorded. It's done by a background task, which also works while this app is "
                                  "closed.")
        self.off.setVisible(not status.wanted())
        self.on_b.setEnabled(not self.win.job)
        self.graphs.show_data(rows, [e for e in events if e[1] in history.PROBLEMS], span, now)
        self.record.setChecked(self.server.id in history.plan()["players"])
        self.record.setEnabled(not self.win.job)
        self.fill(events, now)

    def fill(self, events, now):
        """The table: what happened in the chosen time, or who played."""
        view = self.view.currentData()
        try:
            people, visits = history.players(self.server.id, now), history.visits(self.server.id)
        except (sqlite3.Error, OSError):
            people, visits = [], []
        self.view.setVisible(self.names and (self.record.isChecked() or bool(people)))
        if not self.view.isVisibleTo(self):
            view = "events"
        self.graphs.setVisible(view == "events")
        self.span.setVisible(view == "events")  # the other two show all there is
        if view == "events":
            heads = ["When", "What happened"]
            rows = [(moment(at), ("▲ " if kind in history.PROBLEMS else "") + history.KINDS.get(kind, kind) +
                     (f": {detail}" if detail else "")) for at, kind, detail in events]
        elif view == "players":
            heads = ["Player", "Last seen", "Last 7 days", "Last 90 days", "Visits"]
            rows = [(name, "Playing now" if now - gone < 150 else moment(gone), lasted(week), lasted(total), str(n))
                    for name, gone, week, total, n in people]
        else:
            heads = ["Came", "Player", "Stayed"]
            rows = [(moment(came), name, lasted(gone - came)) for name, came, gone in visits]
        self.table.setColumnCount(len(heads))
        self.table.setHorizontalHeaderLabels(heads)
        head = self.table.horizontalHeader()
        for c in range(len(heads)):
            wide = c == (0 if view == "players" else 1)
            head.setSectionResizeMode(c, W.QHeaderView.Stretch if wide else W.QHeaderView.ResizeToContents)
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                self.table.setItem(r, c, W.QTableWidgetItem(value))

    def set_names(self, on):
        """Starts or stops recording who plays on this server."""
        old, drop = history.plan(), False
        if not on and history.visits(self.server.id):
            drop = self.win.ask("Also delete what was recorded?", f"Who played on {self.server.name} and when, over the last 90 days. "
                                "This can't be undone.", "Delete it", "Keep it")
        others = [i for i in old["players"] if i != self.server.id]
        new = {**old, "players": others + ([self.server.id] if on else [])}
        if on:
            new["on"] = True

        def work(_):
            status.changing(lambda: settings.put("history", new), lambda: settings.put("history", old))
            if drop:
                history.forget_players(self.server.id)
        self.win.run_job("Changing what's recorded", work, done=self.refresh, failed=self.refresh)

    def turn_on(self):
        old = history.plan()
        self.win.run_job("Turning on history", lambda _: status.changing(
            lambda: settings.put("history", {**old, "on": True}), lambda: settings.put("history", old)), done=self.refresh)
