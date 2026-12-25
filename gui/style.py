"""Text size and colours of the whole program."""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QFontMetrics, QPalette
from PySide6.QtWidgets import QApplication, QTableView

DEFAULT_PT = 11
MIN_PT, MAX_PT = 8, 20

# Without this the box is filled with the Windows accent colour even when it is
# not ticked (dark theme), so it looks switched on.
CHECKBOX = "QCheckBox::indicator:unchecked { background: palette(window); border: 1px solid gray; }"


def text_size() -> int:
    return QApplication.font().pointSize()


def set_text_size(pt: int) -> None:
    f = QFont(QApplication.font())
    f.setPointSize(max(MIN_PT, min(MAX_PT, pt)))
    QApplication.setFont(f)


def apply_style() -> None:
    """Called once, right after the QApplication is created."""
    QApplication.setStyle("Fusion")
    pal = QPalette()
    # soft stripes on table rows; the theme's own stripes are strong enough to look selected
    pal.setColor(QPalette.AlternateBase, QColor(128, 128, 128, 35))
    QApplication.setPalette(pal)
    set_text_size(DEFAULT_PT)


def fit_rows(view: QTableView) -> None:
    """Row height that fits the current text size."""
    view.verticalHeader().setDefaultSectionSize(QFontMetrics(QApplication.font()).height() + 8)
