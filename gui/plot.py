"""A small line plot drawn with QPainter (no plotting library needed)."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget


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
        left, right, top, bottom = 70, 20, 30, 45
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
            p.drawText(0, int(py) - 8, left - 6, 16, Qt.AlignRight | Qt.AlignVCenter, label)
        nxt = 5
        for k in range(nxt + 1):
            xv = x0 + (x1 - x0) * k / nxt
            px = left + k / nxt * pw
            p.drawText(int(px) - 30, top + ph + 4, 60, 16, Qt.AlignCenter, f"{xv:.4g}")
        p.drawText(left, h - 20, pw, 18, Qt.AlignCenter, self.xlabel)
        p.save()
        p.translate(14, top + ph / 2)
        p.rotate(-90)
        p.drawText(-ph // 2, -10, ph, 20, Qt.AlignCenter, self.ylabel)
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
