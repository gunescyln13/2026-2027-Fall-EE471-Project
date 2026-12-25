"""Plots drawn with QPainter (no plotting library needed)."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QToolTip, QWidget

SURFACE = QColor("white")  # plots stay white in the dark theme too: ready for slides and reports
INK, MUTED = QColor(40, 40, 40), QColor(110, 110, 110)
GRID, AXIS = QColor(225, 225, 225), QColor(120, 120, 120)
SERIES, BAD = QColor(30, 90, 180), QColor(208, 45, 45)


def nice_ticks(lo: float, hi: float, n: int = 5, integer: bool = False) -> list[float]:
    """About n round tick values (steps of 1, 2 or 5 x 10^k) inside [lo, hi]."""
    raw = max(hi - lo, 1e-12) / max(n, 1)
    mag = 10.0 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw * 0.999)
    if integer:
        step = max(1.0, round(step))
    k0, k1 = math.ceil(lo / step - 1e-9), math.floor(hi / step + 1e-9)
    return [k * step for k in range(k0, k1 + 1)]


class LinePlot(QWidget):
    """Plot y(x) with optional log10 y axis."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.x: list[float] = []
        self.y: list[float] = []
        self.title = ""
        self.xlabel = ""
        self.ylabel = ""
        self.log_y = False
        self.hline: float | None = None  # e.g. tolerance
        self.setMinimumHeight(260)

    def set_data(self, x, y, title="", xlabel="", ylabel="", log_y=False, hline=None):
        self.x, self.y = list(x), list(y)
        self.title, self.xlabel, self.ylabel = title, xlabel, ylabel
        self.log_y, self.hline = log_y, hline
        self.update()

    def _ty(self, v: float) -> float:
        if self.log_y:
            return math.log10(max(v, 1e-300))
        return v

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("white"))
        w, h = self.width(), self.height()
        th = p.fontMetrics().height()  # text height: the margins follow the text size
        left, right, top, bottom = 5 * th, th + 8, 2 * th, 2 * th + 14
        pw, ph = w - left - right, h - top - bottom
        p.setPen(QPen(QColor(40, 40, 40)))
        f = QFont(self.font())
        f.setBold(True)
        p.setFont(f)
        p.drawText(0, 0, w, top, Qt.AlignCenter, self.title)
        p.setFont(self.font())
        if not self.x or pw <= 10 or ph <= 10:
            p.drawText(self.rect(), Qt.AlignCenter, "no data")
            return
        ys = [self._ty(v) for v in self.y if math.isfinite(v)]
        if self.hline is not None:
            ys.append(self._ty(self.hline))
        y0, y1 = min(ys), max(ys)
        if self.log_y:
            y0, y1 = math.floor(y0), math.ceil(y1)
        if y1 - y0 < 1e-12:
            y0, y1 = y0 - 1, y1 + 1
        x0, x1 = min(self.x), max(self.x)
        if x1 - x0 < 1e-12:
            x0, x1 = x0 - 1, x1 + 1

        def to_px(x, y):
            return QPointF(left + (x - x0) / (x1 - x0) * pw, top + (1 - (self._ty(y) - y0) / (y1 - y0)) * ph)

        # axes and grid
        grid = QPen(QColor(225, 225, 225))
        p.setPen(QPen(QColor(120, 120, 120)))
        p.drawRect(left, top, pw, ph)
        nyt = int(y1 - y0) if self.log_y and (y1 - y0) <= 16 else 5
        for k in range(nyt + 1):
            yv = y0 + (y1 - y0) * k / nyt
            py = top + (1 - k / nyt) * ph
            p.setPen(grid)
            p.drawLine(left, int(py), left + pw, int(py))
            p.setPen(QPen(QColor(60, 60, 60)))
            label = f"1e{int(round(yv))}" if self.log_y else f"{yv:.4g}"
            p.drawText(0, int(py) - th // 2, left - 6, th, Qt.AlignRight | Qt.AlignVCenter, label)
        whole = all(float(v).is_integer() for v in self.x)  # iterations: no ticks at 0.8, 1.6, ...
        for xv in nice_ticks(x0, x1, 8, integer=whole):
            px = left + (xv - x0) / (x1 - x0) * pw
            p.drawText(int(px) - 2 * th, top + ph + 4, 4 * th, th, Qt.AlignCenter, f"{xv:.4g}")
        p.drawText(left, h - th - 4, pw, th, Qt.AlignCenter, self.xlabel)
        p.save()
        p.translate(th // 2 + 4, top + ph / 2)
        p.rotate(-90)
        p.drawText(-ph // 2, -th // 2, ph, th, Qt.AlignCenter, self.ylabel)
        p.restore()

        if self.hline is not None:
            p.setPen(QPen(QColor(200, 60, 60), 1, Qt.DashLine))
            a, b = to_px(x0, self.hline), to_px(x1, self.hline)
            p.drawLine(a, b)

        p.setPen(QPen(QColor(30, 90, 180), 2))
        pts = [to_px(x, y) for x, y in zip(self.x, self.y) if math.isfinite(y)]
        for a, b in zip(pts, pts[1:]):
            p.drawLine(a, b)
        p.setBrush(QColor(30, 90, 180))
        for pt in pts if len(pts) <= 200 else []:
            p.drawEllipse(pt, 3, 3)


class BusPlot(QWidget):
    """One value per bus, drawn as dots.

    Buses have no natural order, so the dots are not joined.  Optional lower
    and upper limits are drawn as lines; buses outside them are red and named.
    Moving the mouse over the plot shows the bus and its values.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(180)
        self.setMouseTracking(True)
        self.set_data([], [])

    def set_data(self, names, values, lo=None, hi=None, title="", ylabel="", unit="", note="no data"):
        self.names, self.values = list(names), list(values)
        self.lo, self.hi = (list(lo), list(hi)) if lo is not None else ([], [])
        self.title, self.ylabel, self.unit, self.note = title, ylabel, unit, note
        self.hover: int | None = None
        self.update()

    def is_bad(self, i: int) -> bool:
        return bool(self.lo) and not (self.lo[i] - 1e-9 <= self.values[i] <= self.hi[i] + 1e-9)

    def _area(self) -> QRectF:
        th = self.fontMetrics().height()
        # the same margins with and without limits, so that plots above each other line up
        return QRectF(5 * th, 1.8 * th, self.width() - 10.5 * th, self.height() - 1.8 * th - 2.6 * th)

    def _x(self, i: int) -> float:
        a = self._area()
        return a.left() + (i + 0.5) / len(self.names) * a.width()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), SURFACE)
        fm = self.fontMetrics()
        th, a = fm.height(), self._area()
        bold = QFont(self.font())
        bold.setBold(True)
        p.setFont(bold)
        p.setPen(INK)
        p.drawText(QRectF(0, 0, self.width(), 1.7 * th), Qt.AlignCenter, self.title)
        p.setFont(self.font())
        if not self.names or a.width() < 20 or a.height() < 20:
            p.setPen(MUTED)
            p.drawText(self.rect(), Qt.AlignCenter, self.note)
            return

        every = self.values + self.lo + self.hi
        y0, y1 = min(every), max(every)
        # room above and below the extreme dots for a bus name
        pad = max((y1 - y0) * min(0.3, (th + 8) / a.height()), 1e-3)
        y0, y1 = y0 - pad, y1 + pad

        def py(v):
            return a.bottom() - (v - y0) / (y1 - y0) * a.height()

        # grid, axes and labels
        ticks = nice_ticks(y0, y1, max(2, int(a.height() / (2.5 * th))))
        digits = max(0, -math.floor(math.log10(ticks[1] - ticks[0]) + 1e-9)) if len(ticks) > 1 else 2
        for v in ticks:
            p.setPen(GRID)
            p.drawLine(QPointF(a.left(), py(v)), QPointF(a.right(), py(v)))
            p.setPen(INK)
            p.drawText(QRectF(0, py(v) - th / 2, a.left() - 6, th), Qt.AlignRight | Qt.AlignVCenter, f"{v:.{digits}f}")
        p.setPen(AXIS)
        p.drawRect(a)
        p.setPen(INK)
        width = max(fm.horizontalAdvance(n) for n in self.names) + th
        step = max(1, math.ceil(len(self.names) * width / a.width()))
        for i in range(0, len(self.names), step):
            p.drawText(QRectF(self._x(i) - width / 2, a.bottom() + 3, width, th), Qt.AlignCenter, self.names[i])
        p.save()
        p.translate(th * 0.8, a.center().y())
        p.rotate(-90)
        p.drawText(QRectF(-a.height() / 2, -th / 2, a.height(), th), Qt.AlignCenter, self.ylabel)
        p.restore()

        # limits, one level per bus
        half = a.width() / len(self.names) / 2
        for limit, word in ((self.lo, "min"), (self.hi, "max")):
            if not limit:
                continue
            p.setPen(QPen(BAD, 1.2, Qt.DashLine))
            start = 0
            for i in range(1, len(limit) + 1):
                if i == len(limit) or limit[i] != limit[start]:  # one line per run of equal limits
                    p.drawLine(QPointF(self._x(start) - half, py(limit[start])), QPointF(self._x(i - 1) + half, py(limit[start])))
                    start = i
            text = f"{word} {limit[-1]:g}" if len(set(limit)) == 1 else word
            p.setPen(MUTED)
            p.drawText(QRectF(a.right() + 5, py(limit[-1]) - th / 2, 5.5 * th, th), Qt.AlignLeft | Qt.AlignVCenter, text)

        # dots: normal ones first, so that violations are never hidden
        r = 4.5 if len(self.names) <= 120 else 3.2
        bad = [i for i in range(len(self.names)) if self.is_bad(i)]
        bad_set = set(bad)
        p.setPen(QPen(SURFACE, 1))
        for group, color in (([i for i in range(len(self.names)) if i not in bad_set], SERIES), (bad, BAD)):
            p.setBrush(color)
            for i in group:
                p.drawEllipse(QPointF(self._x(i), py(self.values[i])), r, r)

        # names of the buses outside the limits, the farthest first, if there is room
        dots = [QRectF(self._x(i) - r, py(v) - r, 2 * r, 2 * r) for i, v in enumerate(self.values)]
        taken: list[QRectF] = []
        p.setPen(INK)
        for i in sorted(bad, key=lambda i: -max(self.lo[i] - self.values[i], self.values[i] - self.hi[i])):
            w = fm.horizontalAdvance(self.names[i]) + 4
            above = self.values[i] > self.hi[i]
            x = min(max(self._x(i) - w / 2, a.left() + 1), a.right() - w - 1)
            box = QRectF(x, py(self.values[i]) + (-r - th if above else r), w, th)
            if not any(box.intersects(t) for t in taken + dots):
                p.drawText(box, Qt.AlignCenter, self.names[i])
                taken.append(box)

        if self.hover is not None:
            x = self._x(self.hover)
            p.setPen(QPen(MUTED, 1, Qt.DotLine))
            p.drawLine(QPointF(x, a.top()), QPointF(x, a.bottom()))
            p.setPen(QPen(INK, 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(x, py(self.values[self.hover])), r + 3, r + 3)

    def mouseMoveEvent(self, event):
        a, pos = self._area(), event.position()
        i = None
        if self.names and a.contains(pos):
            i = min(len(self.names) - 1, int((pos.x() - a.left()) / a.width() * len(self.names)))
            text = f"{self.names[i]}: {self.values[i]:.4f} {self.unit}"
            if self.lo:
                text += f"\nlimits {self.lo[i]:g} to {self.hi[i]:g}" + (" (outside)" if self.is_bad(i) else "")
            QToolTip.showText(event.globalPosition().toPoint(), text, self)
        else:
            QToolTip.hideText()
        if i != self.hover:
            self.hover = i
            self.update()

    def leaveEvent(self, event):
        self.hover = None
        self.update()
