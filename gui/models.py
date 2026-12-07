"""Qt table models and delegates for the case tables and result tables."""

from __future__ import annotations

import math

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QComboBox, QLineEdit, QStyledItemDelegate

from loadflow.case_io import INPUT_SCHEMA, Case, coerce, field_type

# Semi-transparent backgrounds: they tint the table's own colour, so the
# theme's text colour stays readable in both light and dark Windows themes.
WARN_BG = QBrush(QColor(230, 50, 50, 90))
OFF_FG = QBrush(QColor(150, 150, 150))
AUTO_BG = QBrush(QColor(128, 128, 128, 60))

# Fields the user cannot edit in the input tables (computed automatically).
READ_ONLY = {("Node", "bus_type")}


def fmt_value(field: str, v) -> str:
    """Text shown for a value; the number of decimals follows the unit suffix."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if math.isnan(v):
            return "—"
        if field.endswith("_pu"):
            return f"{v:.6f}"
        if field.endswith("_degree"):
            return f"{v:.4f}"
        if field.endswith(("_mw", "_mvar")):
            return f"{v:.4f}"
        if field.endswith("_ka"):
            return f"{v:.5f}"
        if field.endswith("_percent"):
            return f"{v:.2f}"
        return f"{v:.10g}"
    return str(v)


class CaseTableModel(QAbstractTableModel):
    """Editable view on case.tables[table] (a list of row dicts)."""

    edited = Signal(str)  # table name
    error = Signal(str)  # message for the user

    def __init__(self, case: Case, table: str, parent=None):
        super().__init__(parent)
        self.case = case
        self.table = table
        self.columns = [f for f, _, _ in INPUT_SCHEMA[table]]

    # -- shape -------------------------------------------------------------
    @property
    def rows(self) -> list[dict]:
        return self.case.tables.setdefault(self.table, [])

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal:
            return self.columns[section]
        return str(section)

    # -- data --------------------------------------------------------------
    def flags(self, index):
        if not index.isValid():
            return Qt.NoItemFlags
        col = self.columns[index.column()]
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if (self.table, col) in READ_ONLY:
            return f
        if field_type(self.table, col) == "bool":
            return f | Qt.ItemIsUserCheckable
        return f | Qt.ItemIsEditable

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        col = self.columns[index.column()]
        v = row.get(col)
        ftype = field_type(self.table, col)
        if role == Qt.DisplayRole:
            return "" if ftype == "bool" else fmt_value(col, v)
        if role == Qt.EditRole:
            return v
        if role == Qt.CheckStateRole and ftype == "bool":
            return Qt.Checked if v else Qt.Unchecked
        if role == Qt.ForegroundRole and row.get("in_service", True) is False:
            return OFF_FG
        if role == Qt.BackgroundRole and (self.table, col) in READ_ONLY:
            return AUTO_BG
        if role == Qt.ToolTipRole and (self.table, col) in READ_ONLY:
            return "Set automatically: slack = bus with the ExternalGrid, pv = bus with a Generator, otherwise pq"
        if role == Qt.TextAlignmentRole and ftype in ("int", "float"):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None

    def setData(self, index, value, role=Qt.EditRole):
        if not index.isValid():
            return False
        row = self.rows[index.row()]
        col = self.columns[index.column()]
        ftype = field_type(self.table, col)
        if role == Qt.CheckStateRole and ftype == "bool":
            value = Qt.CheckState(value) == Qt.Checked
        elif role != Qt.EditRole:
            return False
        try:
            new = coerce(value, ftype if ftype != "node" else "str")
        except (ValueError, TypeError) as exc:
            self.error.emit(f"{self.table}.{col}: {exc}")
            return False
        old = row.get(col)
        if new == old:
            return False
        if ftype == "node" and new not in self.case.node_names():
            self.error.emit(f"'{new}' is not a bus name")
            return False
        if self.table == "Node" and col == "name":
            if not new.strip():
                self.error.emit("a bus name cannot be empty")
                return False
            if new in self.case.node_names():
                self.error.emit(f"a bus named '{new}' already exists")
                return False
            self.case.rename_node(old, new)  # keep references consistent
        row[col] = new
        self.case.modified = True
        self.dataChanged.emit(index, index)
        self.edited.emit(self.table)
        return True

    # -- row operations ------------------------------------------------------
    def insert_row(self, row: dict, position: int | None = None) -> int:
        pos = len(self.rows) if position is None else position
        self.beginInsertRows(QModelIndex(), pos, pos)
        self.rows.insert(pos, row)
        self.endInsertRows()
        self.case.modified = True
        self.edited.emit(self.table)
        return pos

    def remove_rows(self, positions: list[int]) -> None:
        for pos in sorted(set(positions), reverse=True):
            self.beginRemoveRows(QModelIndex(), pos, pos)
            del self.rows[pos]
            self.endRemoveRows()
        self.case.modified = True
        self.edited.emit(self.table)

    def refresh(self):
        self.beginResetModel()
        self.endResetModel()


class ChoiceDelegate(QStyledItemDelegate):
    """Combo box editor for bus references and fixed choices."""

    def __init__(self, case_getter, table: str, parent=None):
        super().__init__(parent)
        self.case_getter = case_getter
        self.table = table

    def _choices(self, col: str) -> list[str] | None:
        ftype = field_type(self.table, col)
        if ftype == "node":
            return self.case_getter().node_names()
        if ftype.startswith("choice:"):
            return ftype.split(":", 1)[1].split("|")
        return None

    def createEditor(self, parent, option, index):
        col = index.model().columns[index.column()]
        choices = self._choices(col)
        if choices is None:
            return QLineEdit(parent)  # plain text; the model converts and checks it
        cb = QComboBox(parent)
        cb.addItems(choices)
        cb.setEditable(False)
        return cb

    def setEditorData(self, editor, index):
        if isinstance(editor, QComboBox):
            v = str(index.data(Qt.EditRole))
            i = editor.findText(v)
            editor.setCurrentIndex(max(i, 0))
        else:
            v = index.data(Qt.EditRole)
            editor.setText("" if v is None else (f"{v:.15g}" if isinstance(v, float) else str(v)))

    def setModelData(self, editor, model, index):
        if isinstance(editor, QComboBox):
            model.setData(index, editor.currentText(), Qt.EditRole)
        else:
            model.setData(index, editor.text(), Qt.EditRole)


class ResultTableModel(QAbstractTableModel):
    """Read-only table of result rows (list of dicts).

    highlight(row_dict, field) -> bool marks cells with a red background.
    """

    def __init__(self, rows: list[dict], columns: list[str] | None = None, highlight=None, parent=None):
        super().__init__(parent)
        self.rows = rows
        self.columns = columns or (list(rows[0].keys()) if rows else [])
        self.highlight = highlight

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        return self.columns[section] if orientation == Qt.Horizontal else str(section)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        col = self.columns[index.column()]
        v = row.get(col)
        if role == Qt.DisplayRole:
            return fmt_value(col, v)
        if role == Qt.UserRole:  # raw value for sorting
            if isinstance(v, float) and math.isnan(v):
                return -math.inf
            return v
        if role == Qt.TextAlignmentRole and isinstance(v, (int, float)) and not isinstance(v, bool):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.BackgroundRole and self.highlight and self.highlight(row, col):
            return WARN_BG
        return None
