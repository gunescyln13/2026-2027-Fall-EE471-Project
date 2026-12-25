"""Qt table models and delegates for the case tables and result tables."""

from __future__ import annotations

import math

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QComboBox, QLineEdit, QStyledItemDelegate

from loadflow.case_io import INPUT_SCHEMA, Case, coerce, field_type, range_problem

# Semi-transparent backgrounds: they tint the table's own colour, so the
# theme's text colour stays readable in both light and dark Windows themes.
WARN_BG = QBrush(QColor(230, 50, 50, 90))
OFF_FG = QBrush(QColor(150, 150, 150))

# Tooltips for the columns that need an explanation.
_NOT_IN_FORMAT = " (extra column, not in the course format)"
COLUMN_HELP = {
    ("Node", "bus_type"): "Double-click to choose. slack: V and angle fixed, pv: P and V fixed, pq: P and Q fixed. "
    "Several slack buses are allowed, e.g. one for each separate part of the network.",
    ("Generator", "q_mvar"): "Reactive power of the generator. Used only when its bus is pq" + _NOT_IN_FORMAT,
    ("ExternalGrid", "p_mw"): "Scheduled active power. Used only when the bus is pv or pq; a result at a slack bus" + _NOT_IN_FORMAT,
    ("ExternalGrid", "q_mvar"): "Scheduled reactive power. Used only when the bus is pq" + _NOT_IN_FORMAT,
    ("Node", "in_service"): "Off: the whole bus is switched out, with every line, transformer, generator, load and shunt "
    "connected to it. To switch off only one of them, use in_service in its own table.",
    ("Generator", "in_service"): "Off: supplies nothing. A pv bus without another source is solved as pq" + _NOT_IN_FORMAT,
    ("ExternalGrid", "in_service"): "Off: supplies nothing. Its bus cannot be the slack without another source" + _NOT_IN_FORMAT,
    ("Load", "in_service"): "Off: the load is not supplied; the bus stays in service" + _NOT_IN_FORMAT,
    ("Shunt", "in_service"): "Off: the shunt is disconnected; the bus stays in service" + _NOT_IN_FORMAT,
}
SOURCES = ("Generator", "ExternalGrid")


def fmt_value(field: str, v) -> str:
    """Text shown for a value; the number of decimals follows the unit suffix."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if math.isnan(v):
            return "—"
        if abs(v) < 5e-7 and field.endswith(("_mw", "_mvar", "_degree")):
            v = 0.0  # rounding noise: no "-0.0000"
        if field.endswith("_pu"):
            return f"{v:.6f}"
        if field.endswith("_degree"):
            return f"{v:.4f}"
        if field.endswith(("_mw", "_mvar")):
            return f"{v:.4f}"
        if field.endswith("_ka"):
            return f"{v:.5f}"
        if field.endswith("_ms"):
            return f"{v:.3f}" if v < 10 else f"{v:.1f}"
        if field.endswith("_percent"):
            return f"{v:.2f}"
        return f"{v:.10g}"
    return str(v)


class CaseTableModel(QAbstractTableModel):
    """Editable view on case.tables[table] (a list of row dicts)."""

    edited = Signal(str)  # table name
    error = Signal(str)  # message for the user
    slack_chosen = Signal(str)  # name of a bus that has just been made slack
    note = Signal(str)  # short information for the status bar
    switched = Signal(str, int)  # table and row whose in_service was changed

    def __init__(self, case: Case, table: str, parent=None):
        super().__init__(parent)
        self.case = case
        self.table = table
        self.columns = [f for f, _, _ in INPUT_SCHEMA[table]]
        self.node_columns = [f for f, t, _ in INPUT_SCHEMA[table] if t == "node"]
        self.off_buses: set[str] = set()  # out-of-service buses, set by the main window

    # -- shape -------------------------------------------------------------
    @property
    def rows(self) -> list[dict]:
        return self.case.tables.setdefault(self.table, [])

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.ToolTipRole and orientation == Qt.Horizontal:
            return COLUMN_HELP.get((self.table, self.columns[section]))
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
        if role == Qt.ForegroundRole and (
            row.get("in_service", True) is False or any(row[f] in self.off_buses for f in self.node_columns)
        ):
            return OFF_FG  # switched off, or connected to a bus that is
        if role == Qt.ToolTipRole:
            return COLUMN_HELP.get((self.table, col))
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
        if isinstance(new, str):
            new = new.strip()
        old = row.get(col)
        if new == old:
            return False
        problem = range_problem(self.table, col, new)
        if problem is None and col == "id" and any(r["id"] == new for r in self.rows):
            problem = f"id {new} is already used in this table"
        if problem:
            self.error.emit(f"{self.table}.{col}: {problem}. The old value is kept.")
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
        if (self.table, col, new) == ("Node", "bus_type", "pv") and not self.case.has_source(row["name"]):
            self.error.emit(
                f"'{row['name']}' cannot be pv: it has no Generator or ExternalGrid to hold its voltage. Add one first."
            )
            return False
        row[col] = new
        if self.table in SOURCES and col == "node":
            self.case.source_moved(self.table, old, new)
        followed = self.case.follow_bus_voltage(self.table, row, col, old) if ftype == "node" else None
        if followed:
            self.note.emit(f"{followed} was set to the voltage of {new}: {row[followed]:g} kV")
        self.case.modified = True
        self.dataChanged.emit(index, index)
        if col == "in_service":
            self.switched.emit(self.table, index.row())
        self.edited.emit(self.table)
        if (self.table, col, new) == ("Node", "bus_type", "slack"):
            self.slack_chosen.emit(row["name"])
        return True

    # -- row operations ------------------------------------------------------
    def insert_row(self, row: dict, position: int | None = None) -> int:
        pos = len(self.rows) if position is None else position
        self.beginInsertRows(QModelIndex(), pos, pos)
        self.rows.insert(pos, row)
        self.endInsertRows()
        if self.table in SOURCES:
            self.case.source_moved(self.table, None, row["node"])
        self.case.modified = True
        self.edited.emit(self.table)
        return pos

    def remove_rows(self, positions: list[int]) -> None:
        for pos in sorted(set(positions), reverse=True):
            self.beginRemoveRows(QModelIndex(), pos, pos)
            row = self.rows.pop(pos)
            self.endRemoveRows()
            if self.table in SOURCES:
                self.case.source_moved(self.table, row["node"], None)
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

    def outside_limits(self, i: int) -> bool:
        """True if row i has a highlighted (red) cell."""
        return self.highlight is not None and any(self.highlight(self.rows[i], c) for c in self.columns)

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


class ResultProxy(QSortFilterProxyModel):
    """Sorting, and an optional filter that keeps only the rows outside their limits."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.only_outside = False

    def set_only_outside(self, on: bool):
        self.only_outside = on
        self.invalidate()

    def filterAcceptsRow(self, row, parent):
        return not self.only_outside or self.sourceModel().outside_limits(row)
