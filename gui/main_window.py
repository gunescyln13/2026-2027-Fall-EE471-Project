"""Main window of the EE471 load flow tool."""

from __future__ import annotations

import html
import math
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSplitter,
    QSpinBox,
    QTabWidget,
    QTableView,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from loadflow.analysis import INIT_MODES, METHODS, LoadFlowResult, SolverOptions, run_load_flow
from loadflow.case_io import INPUT_TABLES, Case, CaseError, case_to_dict, load_case, save_case, validate_case, write_excel
from loadflow.network import check_case, connected_buses
from loadflow.results import compare_with_reference
from loadflow.studies import contingency_n1, max_loadability, scaled_case, timing_analysis

from .models import CaseTableModel, ChoiceDelegate, ResultProxy, ResultTableModel, fmt_value
from .plot import BusPlot, LinePlot
from .style import CHECKBOX, DEFAULT_PT, fit_rows, set_text_size, text_size

APP_NAME = "EE471 Load Flow"


def resource_dir() -> Path:
    """Folder with bundled data (cases) - also works inside the PyInstaller .exe."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parents[1]


def browse_dir() -> Path:
    """Folder the Open dialog starts in: the real 'cases' folder next to the
    program (in the .exe, _MEIPASS is a hidden temporary folder)."""
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else resource_dir()
    return base / "cases" if (base / "cases").is_dir() else base


CASE_FILTER = "Case files (*.json *.xlsx *.xlsm);;JSON (*.json);;Excel (*.xlsx *.xlsm)"


# ---------------------------------------------------------------------------
# Background worker so that long runs do not freeze the window
# ---------------------------------------------------------------------------


class Worker(QThread):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(int, int)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs
        self.cancelled = False

    def report(self, k: int, n: int) -> bool:
        self.progress.emit(k, n)
        return not self.cancelled

    def run(self):
        try:
            self.done.emit(self.fn(*self.args, **self.kwargs))
        except CaseError as exc:
            self.failed.emit(str(exc))
        except Exception:  # show unexpected errors instead of crashing
            self.failed.emit(traceback.format_exc())


# ---------------------------------------------------------------------------
# Small dialogs
# ---------------------------------------------------------------------------


class ScaleDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Scale loads / generation")
        form = QFormLayout(self)
        self.load = QDoubleSpinBox(decimals=4, minimum=0.0, maximum=100.0, value=1.0, singleStep=0.05)
        self.gen = QDoubleSpinBox(decimals=4, minimum=0.0, maximum=100.0, value=1.0, singleStep=0.05)
        form.addRow("Load factor (P and Q of every load)", self.load)
        form.addRow("Generator P factor (every Generator)", self.gen)
        form.addRow(QLabel("The slack bus supplies the remaining imbalance."))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)


GREEN, RED, AMBER = "#2e9e4f", "#e5484d", "#c77700"  # readable on light and dark backgrounds


def messages_html(msgs: list[str]) -> str:
    """ERROR / WARNING / INFO messages as a coloured list, errors first."""
    order = {"ERROR": RED, "WARNING": AMBER, "INFO": "gray"}
    items = []
    for kind, color in order.items():
        for m in msgs:
            if m.startswith(kind + ": "):
                text = html.escape(m[len(kind) + 2 :])
                items.append(f"<li><b style='color:{color}'>{kind.capitalize()}</b> — {text}</li>")
    return "<ul>" + "".join(items) + "</ul>"


class MessagesDialog(QDialog):
    """Scrollable list of problems in the case data."""

    def __init__(self, title: str, intro: str, msgs: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(760, min(260 + 40 * len(msgs), 620))
        lay = QVBoxLayout(self)
        view = QTextBrowser()
        view.setHtml(f"<p>{intro}</p>{messages_html(msgs)}")
        lay.addWidget(view)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


class TableDialog(QDialog):
    """Shows rows of dicts in a sortable table with an Excel export button."""

    def __init__(self, title: str, rows: list[dict], text: str = "", highlight=None, plot: tuple | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1100, 650)
        self.rows = rows
        lay = QVBoxLayout(self)
        if text:
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            lay.addWidget(lbl)
        if plot:
            p = LinePlot()
            p.set_data(*plot)
            lay.addWidget(p, 1)
        view = make_result_view(ResultTableModel(rows, highlight=highlight))
        lay.addWidget(view, 2)
        btns = QHBoxLayout()
        exp = QPushButton("Export to Excel…")
        exp.clicked.connect(self.export)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        btns.addStretch()
        btns.addWidget(exp)
        btns.addWidget(close)
        lay.addLayout(btns)

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export", "", "Excel (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        cols = list(self.rows[0].keys()) if self.rows else []
        write_excel({self.windowTitle()[:31]: {c: [r[c] for r in self.rows] for c in cols}}, path)


def _short_list(items: list[str], n: int = 12) -> str:
    return ", ".join(items[:n]) + (f" and {len(items) - n} more" if len(items) > n else "")


def make_result_view(model) -> QTableView:
    proxy = ResultProxy()
    proxy.setSourceModel(model)
    proxy.setSortRole(Qt.UserRole)
    view = QTableView()
    view.setModel(proxy)
    view.setSortingEnabled(True)
    view.sortByColumn(-1, Qt.AscendingOrder)
    view.setSelectionBehavior(QAbstractItemView.SelectRows)
    view.setAlternatingRowColors(True)
    view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    view.horizontalHeader().setResizeContentsPrecision(25)
    fit_rows(view)
    view._proxy = proxy  # keep a reference
    return view


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.case: Case | None = None
        self.result: LoadFlowResult | None = None
        self.result_case: Case | None = None  # copy of the case the result belongs to
        self.result_stale = False
        self.last_solution: LoadFlowResult | None = None  # last converged run, for "previous" start
        self.worker: Worker | None = None
        self.input_models: dict[str, CaseTableModel] = {}
        self.input_views: dict[str, QTableView] = {}

        self.resize(1500, 900)
        self._build_menus()
        self._build_ui()
        self._update_title()
        self.statusBar().showMessage("Open a case (File → Open case… or File → Sample cases)")

    # ------------------------------------------------------------------ UI
    def _build_menus(self):
        mb = self.menuBar()
        m = mb.addMenu("&File")
        self._action(m, "&Open case…", self.open_dialog, QKeySequence.Open)
        self.samples_menu = m.addMenu("Sample cases")
        for sub, pattern in (("json", "*.json"), ("excel", "*.xlsx")):
            files = sorted(
                (resource_dir() / "cases" / sub).glob(pattern),
                key=lambda p: int("".join(ch for ch in p.stem if ch.isdigit()) or 0),
            )
            if not files:
                continue
            if not self.samples_menu.isEmpty():
                self.samples_menu.addSeparator()
            for p in files:
                a = QAction(f"{p.stem}  ({'JSON' if sub == 'json' else 'Excel'})", self)
                a.triggered.connect(lambda _=False, path=p: self.open_case(path))
                self.samples_menu.addAction(a)
        m.addSeparator()
        self._action(m, "&Save case", self.save, QKeySequence.Save)
        self._action(m, "Save case &as…", self.save_as, QKeySequence.SaveAs)
        self._action(m, "&Export results…", self.export_results, "Ctrl+E")
        m.addSeparator()
        self._action(m, "E&xit", self.close, QKeySequence.Quit)

        m = mb.addMenu("&Analysis")
        self._action(m, "&Run load flow", self.run, "F5")
        self._action(m, "&Validate case data", self.validate)
        m.addSeparator()
        self._action(m, "&Scale loads / generation…", self.scale)
        self._action(m, "&N-1 contingency analysis…", self.n1)
        self._action(m, "&Maximum loadability…", self.loadability)
        self._action(m, "&Timing analysis…", self.timing)

        m = mb.addMenu("&View")
        self._action(m, "&Larger text", lambda: self._set_text_size(text_size() + 1), "Ctrl++")
        self._action(m, "&Smaller text", lambda: self._set_text_size(text_size() - 1), "Ctrl+-")
        self._action(m, "&Normal text size", lambda: self._set_text_size(DEFAULT_PT), "Ctrl+0")

        m = mb.addMenu("&Help")
        self._action(m, "&Quick guide", self.quick_guide, "F1")
        self._action(m, "&About", self.about)

    def _set_text_size(self, pt: int):
        set_text_size(pt)
        for view in self.findChildren(QTableView):
            fit_rows(view)
        # widgets with their own style sheet do not follow the application font
        for w in self.findChildren(QWidget):
            if w.styleSheet():
                w.setFont(QApplication.font())
        self.menuBar().setFont(QApplication.font())  # otherwise its height is one step behind and items disappear
        self._show_short_summary()
        self.statusBar().showMessage(f"Text size {text_size()} pt")

    def _action(self, menu, text, slot, shortcut=None):
        a = QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        a.triggered.connect(slot)
        menu.addAction(a)
        return a

    def _build_ui(self):
        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_solver_panel())
        self.main_tabs = QTabWidget()
        splitter.addWidget(self.main_tabs)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([380, 1120])
        self.setCentralWidget(splitter)

        # --- input tables
        self.input_tabs = QTabWidget()
        page = QWidget()
        pl = QVBoxLayout(page)
        pl.setContentsMargins(0, 0, 0, 0)
        self.problems = QLabel()  # "1 error, 2 warnings" line, hidden when the data are fine
        self.problems.setTextFormat(Qt.RichText)
        self.problems.setMargin(6)
        self.problems.linkActivated.connect(lambda _: self.validate())
        self.problems.hide()
        pl.addWidget(self.problems)
        pl.addWidget(self.input_tabs)
        self.main_tabs.addTab(page, "Case data")
        # --- results
        self.result_tabs = QTabWidget()
        self.main_tabs.addTab(self.result_tabs, "Results")
        self.summary_view = QTextBrowser()
        self.result_tabs.addTab(self.summary_view, "Summary")
        self.result_views: dict[str, QTableView] = {}
        self.limit_filters: dict[str, QCheckBox] = {}
        for key in ["Buses", "Lines", "Transformers", "Generators", "External grid", "Loads", "Shunts"]:
            v = make_result_view(ResultTableModel([]))
            self.result_views[key] = v
            if key in ("Loads", "Shunts"):  # nothing to violate
                self.result_tabs.addTab(v, key)
                continue
            page = QWidget()
            pl = QVBoxLayout(page)
            box = QCheckBox()
            box.setStyleSheet(CHECKBOX)
            box.toggled.connect(v._proxy.set_only_outside)
            self.limit_filters[key] = box
            pl.addWidget(box)
            pl.addWidget(v)
            self.result_tabs.addTab(page, key)
            if key == "Buses":
                self.result_tabs.addTab(self._build_plots(), "Voltage plots")
        self.conv_plot = LinePlot()
        self.result_tabs.addTab(self.conv_plot, "Convergence")
        ref = QWidget()
        rl = QVBoxLayout(ref)
        self.ref_label = QLabel()
        self.ref_label.setWordWrap(True)
        rl.addWidget(self.ref_label)
        self.ref_view = make_result_view(ResultTableModel([]))
        rl.addWidget(self.ref_view)
        self.result_tabs.addTab(ref, "Reference check")
        self.summary_view.setHtml("<p>No results yet. Open a case and press <b>Run</b> (F5).</p>")

    def _build_plots(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        bar = QHBoxLayout()
        hint = QLabel("Move the mouse over a plot to read a bus. Red = outside min_vm_pu … max_vm_pu.")
        save = QPushButton("Save as image…")
        save.clicked.connect(self.save_plots)
        bar.addWidget(hint)
        bar.addStretch()
        bar.addWidget(save)
        lay.addLayout(bar)
        self.plots = QWidget()  # both plots, saved together
        pl = QVBoxLayout(self.plots)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(0)
        self.vm_plot, self.va_plot = BusPlot(), BusPlot()
        pl.addWidget(self.vm_plot, 1)
        pl.addWidget(self.va_plot, 1)
        lay.addWidget(self.plots, 1)
        return page

    def save_plots(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save plots", self._default_name("_voltages.png"), "PNG image (*.png)")
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
        if self.plots.grab().save(path):
            self.statusBar().showMessage(f"Saved {path}")
        else:
            QMessageBox.critical(self, "Save failed", f"Could not write {path}")

    def _build_solver_panel(self) -> QWidget:
        panel = QWidget()
        lay = QVBoxLayout(panel)

        box = QGroupBox("Solution method")
        bl = QVBoxLayout(box)
        self.method = QComboBox()
        for key, label in METHODS.items():
            self.method.addItem(label, key)
        self.method.currentIndexChanged.connect(self._method_changed)
        bl.addWidget(self.method)
        lay.addWidget(box)

        box = QGroupBox("Parameters")
        form = QFormLayout(box)
        self.tol = QLineEdit("1e-8")
        self.tol.setToolTip("Convergence tolerance: largest |ΔP| or |ΔQ| in per unit")
        form.addRow("Tolerance (pu)", self.tol)
        self.max_iter = QSpinBox(minimum=1, maximum=100000, value=20)
        form.addRow("Max. iterations", self.max_iter)
        self.init = QComboBox()
        for key, label in INIT_MODES.items():
            self.init.addItem(label, key)
        form.addRow("Start", self.init)
        self.qlim = QCheckBox("Enforce generator Q limits")
        self.qlim.setStyleSheet(CHECKBOX)
        self.qlim.setToolTip(
            "PV buses whose generator Q leaves [min_q_mvar, max_q_mvar] are switched to PQ at the limit.\n"
            "The reference results in the case files are computed WITHOUT Q limits."
        )
        form.addRow(self.qlim)
        lay.addWidget(box)

        self.run_btn = QPushButton("Run load flow  (F5)")
        self.run_btn.setMinimumHeight(44)
        f = self.run_btn.font()
        f.setBold(True)
        self.run_btn.setFont(f)
        self.run_btn.clicked.connect(self.run)
        lay.addWidget(self.run_btn)

        self.short_summary = QLabel()
        self.short_summary.setWordWrap(True)
        self.short_summary.setTextFormat(Qt.RichText)
        self.short_summary.setAlignment(Qt.AlignTop)
        lay.addWidget(self.short_summary)
        lay.addStretch()
        self._method_changed()
        return panel

    def _method_changed(self):
        m = self.method.currentData()
        self.max_iter.setValue(SolverOptions.default_max_iter(m))
        is_dc = m == "dc"
        for w in (self.tol, self.max_iter, self.init, self.qlim):
            w.setEnabled(not is_dc)

    # ------------------------------------------------------------ case data
    def _populate_inputs(self):
        while self.input_tabs.count():  # clear() would keep the tables of the previous case in memory
            page = self.input_tabs.widget(0)
            self.input_tabs.removeTab(0)
            page.deleteLater()
        self.input_models.clear()
        self.input_views.clear()
        for table in INPUT_TABLES:
            model = CaseTableModel(self.case, table)
            model.edited.connect(self._on_edited)
            model.error.connect(lambda msg: QMessageBox.warning(self, "Invalid value", msg))
            # ask after the cell editor has closed
            model.slack_chosen.connect(lambda bus: QTimer.singleShot(0, lambda: self._slack_chosen(bus)))
            model.switched.connect(self._switched)
            model.note.connect(self.statusBar().showMessage)
            view = QTableView()
            view.setModel(model)
            view.setItemDelegate(ChoiceDelegate(lambda: self.case, table, view))
            view.setSelectionBehavior(QAbstractItemView.SelectRows)
            view.setAlternatingRowColors(True)
            view.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed)
            view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
            view.horizontalHeader().setResizeContentsPrecision(25)  # rows measured for the width: fast in large cases
            fit_rows(view)
            if table != "Network":
                QShortcut(QKeySequence.Delete, view, lambda t=table: self.delete_rows(t), context=Qt.WidgetShortcut)
            page = QWidget()
            pl = QVBoxLayout(page)
            if table != "Network":
                bar = QHBoxLayout()
                for text, slot in [("Add", self.add_row), ("Duplicate", self.duplicate_rows), ("Delete", self.delete_rows)]:
                    b = QPushButton(text)
                    b.clicked.connect(lambda _=False, t=table, s=slot: s(t))
                    bar.addWidget(b)
                hint = QLabel("Double-click a cell to edit. Units are in the column names (data format document).")
                hint.setStyleSheet("color: gray")
                bar.addWidget(hint)
                bar.addStretch()
                pl.addLayout(bar)
            pl.addWidget(view)
            self.input_models[table] = model
            self.input_views[table] = view
            self.input_tabs.addTab(page, f"{table} ({len(self.case.tables[table])})")
        self._grey_out()
        self._state = self._supply_state()
        self._show_problems()

    def _show_problems(self):
        """One line above the tables with the number of problems in the case data."""
        msgs = check_case(self.case)
        errors = sum(m.startswith("ERROR") for m in msgs)
        parts = [(errors, "error", RED), (len(msgs) - errors, "warning", AMBER)]
        text = ", ".join(f"<b style='color:{c}'>{n} {word}{'s' if n > 1 else ''}</b>" for n, word, c in parts if n)
        tail = "the load flow cannot run until the errors are fixed" if errors else "the load flow can run"
        self.problems.setText(f"{text} in the case data — {tail}. <a href='show' style='color:#4c9aff'>Show</a>")
        self.problems.setVisible(bool(msgs))

    def _grey_out(self):
        """Rows connected to an out-of-service bus are shown grey, like the bus itself."""
        off = {r["name"] for r in self.case.tables["Node"] if not r["in_service"]}
        for table, model in self.input_models.items():
            if model.off_buses != off:
                model.off_buses = off
                self.input_views[table].viewport().update()

    def _supply_state(self) -> tuple[set[str], list[str]]:
        """Buses fed by a slack bus, and the current validation messages."""
        return set(connected_buses(self.case)[0]), validate_case(self.case)

    def _switched(self, table: str, row: int):
        """An in_service box was clicked: explain what else changes."""
        r = self.case.tables[table][row]
        lines = []
        if table == "Node" and not r["in_service"]:
            refs = self.case.references_to(r["name"])
            if refs:
                lines.append(
                    f"{r['name']} is out of service, so everything connected to it is switched out too: "
                    + _short_list(refs)
                    + ". Their own in_service boxes do not change, so they return together with the bus. "
                    "To switch off only one of them, use in_service in its own table."
                )
        self._warn_consequences(self._state, lines)

    def _warn_consequences(self, before: tuple[set[str], list[str]], lines: list[str]):
        """Warn about buses that have lost their supply since `before`, and about new data problems."""
        (old_fed, old_msgs), (fed, msgs) = before, self._supply_state()
        nodes = self.case.tables["Node"]
        lost = [r["name"] for r in nodes if r["in_service"] and r["name"] in old_fed - fed]
        if lost and fed:  # with no slack at all, the message below says it
            load = sum(ld["p_mw"] for ld in self.case.active("Load") if ld["node"] in lost)
            lines.append(
                f"No longer connected to a slack bus: {_short_list(lost)}"
                + (f" (load {load:.2f} MW)" if load else "")
                + ". Left out of the analysis until it is reconnected or that part gets its own slack bus."
            )
        lines += [m.split(": ", 1)[1] for m in msgs if m not in old_msgs]
        if lines:
            # show the message after the click has been handled
            QTimer.singleShot(0, lambda: QMessageBox.warning(self, "Check the network", "\n\n".join(lines)))

    def _refresh_tab_titles(self):
        for i, table in enumerate(INPUT_TABLES):
            self.input_tabs.setTabText(i, f"{table} ({len(self.case.tables[table])})")

    def _on_edited(self, table: str):
        if table in ("Generator", "ExternalGrid"):
            self.input_models["Node"].refresh()  # the bus type may have changed with the element
        self._grey_out()
        self._state = self._supply_state()
        self._show_problems()
        if self.result is not None:
            self.result_stale = True
            self._show_short_summary()
        self._refresh_tab_titles()
        self._update_title()

    def _slack_chosen(self, bus: str):
        """A bus was made slack: move the slack there, or keep several slack buses?"""
        others = [n for n in self.case.slack_buses() if n != bus]
        if not others:
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Slack bus")
        box.setText(f"{', '.join(others)} is already slack. Move the slack to {bus}, or keep both?")
        box.setInformativeText(
            f"Move: {', '.join(others)} becomes pv if it has a Generator, otherwise pq.\n"
            "Keep both: useful when the two buses are in separate parts of the network."
        )
        move = box.addButton(f"Move to {bus}", QMessageBox.AcceptRole)
        box.addButton("Keep both", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is move:
            with_gen = {g["node"] for g in self.case.tables["Generator"]}
            for n in others:
                self.case.set_bus_type(n, "pv" if n in with_gen else "pq")
            self.input_models["Node"].refresh()

    def _selected_rows(self, table: str) -> list[int]:
        view = self.input_views[table]
        return sorted({i.row() for i in view.selectionModel().selectedRows()})

    def add_row(self, table: str):
        if table == "Node" or self.case.node_names():
            # connect it to the bus selected in the Node table, if there is one
            selected = self._selected_rows("Node")
            bus = self.case.tables["Node"][selected[0]]["name"] if selected else None
            row = self.case.new_row(table, bus)
            pos = self.input_models[table].insert_row(row)
            view = self.input_views[table]
            view.selectRow(pos)
            view.scrollTo(self.input_models[table].index(pos, 0))
            todo = {
                "Node": f"{row.get('base_kv', 0):g} kV, not connected yet: add a line or transformer to it",
                "ExternalGrid": "choose its bus; set bus_type = slack in the Node table if it is the slack",
                "Generator": "choose its bus and enter p_mw, vm_pu and the limits",
                "Load": "choose its bus and enter p_mw and q_mvar",
                "Shunt": "choose its bus and enter q_mvar (negative = capacitor)",
                "Line": "choose its two buses and enter r_ohm_per_km, x_ohm_per_km and max_i_ka",
                "Transformer": "choose its two buses and enter sn_mva and vk_percent",
            }[table]
            self.statusBar().showMessage(f"{row['name']} added — {todo}")
        else:
            QMessageBox.information(self, APP_NAME, "Add a bus (Node) first.")

    def duplicate_rows(self, table: str):
        rows = self._selected_rows(table)
        if not rows:
            QMessageBox.information(self, APP_NAME, "Select the row(s) to duplicate.")
            return
        model = self.input_models[table]
        for r in rows:
            new = dict(self.case.tables[table][r])
            fresh = self.case.new_row(table)
            if "id" in new:
                new["id"] = fresh["id"]
            new["name"] = fresh["name"]
            if table == "Node":
                new["bus_type"] = "pq"  # the copy has no generator and must not become a second slack
            model.insert_row(new)
        if table == "Node":
            QMessageBox.information(self, APP_NAME, "The new bus is not connected yet: add a line or transformer to it.")

    def delete_rows(self, table: str):
        rows = self._selected_rows(table)
        if not rows:
            QMessageBox.information(self, APP_NAME, "Select the row(s) to delete (click the row numbers).")
            return
        before = self._state
        if table == "Node":
            names = [self.case.tables["Node"][r]["name"] for r in rows]
            refs = [ref for n in names for ref in self.case.references_to(n)]
            if refs:
                ans = QMessageBox.question(
                    self,
                    "Delete bus",
                    f"{len(refs)} element(s) are connected to the selected bus(es):\n  "
                    + "\n  ".join(refs[:15])
                    + ("\n  …" if len(refs) > 15 else "")
                    + "\n\nDelete these elements too?",
                    QMessageBox.Yes | QMessageBox.Cancel,
                )
                if ans != QMessageBox.Yes:
                    return
                self._delete_connected(set(names))
        self.input_models[table].remove_rows(rows)
        self.statusBar().showMessage(f"{len(rows)} row(s) deleted from {table}")
        self._warn_consequences(before, [])

    def _delete_connected(self, names: set[str]):
        fields = {"from_node", "to_node", "hv_node", "lv_node", "node"}
        for table, model in self.input_models.items():
            if table == "Node":
                continue
            pos = [i for i, r in enumerate(self.case.tables[table]) if any(r.get(f) in names for f in fields)]
            if pos:
                model.remove_rows(pos)

    # ---------------------------------------------------------------- files
    def _confirm_discard(self) -> bool:
        if self.case is None or not self.case.modified:
            return True
        ans = QMessageBox.question(
            self, APP_NAME, "The case has unsaved changes. Discard them?", QMessageBox.Discard | QMessageBox.Cancel
        )
        return ans == QMessageBox.Discard

    def open_dialog(self):
        if not self._confirm_discard():
            return
        start = str(getattr(self, "_last_dir", None) or browse_dir())
        path, _ = QFileDialog.getOpenFileName(self, "Open case", start, CASE_FILTER)
        if path:
            self._last_dir = str(Path(path).parent)
            self.open_case(path, confirm=False)

    def open_case(self, path, confirm=True):
        if confirm and not self._confirm_discard():
            return
        try:
            case = load_case(path)
        except CaseError as exc:
            QMessageBox.critical(self, "Cannot open case", str(exc))
            return
        case.modified = False
        self.case = case
        self.result = self.last_solution = None
        self.result_stale = False
        self._populate_inputs()
        self._clear_results()
        self.main_tabs.setCurrentIndex(0)
        self._update_title()
        msgs = check_case(case)
        self.statusBar().showMessage(f"Opened {Path(path).name}" + (f" — {len(msgs)} problem(s) in the data" if msgs else ""))
        if msgs:
            MessagesDialog("Case data", f"{html.escape(Path(path).name)} was opened, but check these points:", msgs, self).exec()

    def save(self):
        if self.case is None:
            return
        # never overwrite the bundled sample cases: ask for a new file name
        samples = {(resource_dir() / "cases").resolve()}
        if browse_dir().name == "cases":
            samples.add(browse_dir().resolve())
        if not self.case.path or samples & set(Path(self.case.path).resolve().parents):
            return self.save_as()
        self._save_to(self.case.path)

    def save_as(self):
        if self.case is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save case as", self._default_name("_modified.json"), "JSON (*.json);;Excel (*.xlsx)")
        if path:
            self._save_to(path)

    def _save_to(self, path):
        try:
            save_case(self.case, path)
        except OSError as exc:
            QMessageBox.critical(self, "Save failed", str(exc))
            return
        self.case.path = str(path)
        self.case.modified = False
        self._update_title()
        self.statusBar().showMessage(f"Saved {path}")

    def _default_name(self, suffix: str) -> str:
        if self.case and self.case.path:
            p = Path(self.case.path)
            return str(Path.home() / (p.stem + suffix))
        return str(Path.home() / ("case" + suffix))

    def export_results(self):
        if self.result is None:
            QMessageBox.information(self, APP_NAME, "Run a load flow first.")
            return
        if not self.result.converged:
            QMessageBox.warning(self, APP_NAME, "The last load flow did not converge, so there are no results to export.")
            return
        if self.result_stale:
            QMessageBox.warning(
                self, APP_NAME, "The case was edited after the last run, so the results do not belong to it. Run again (F5) first."
            )
            return
        path, flt = QFileDialog.getSaveFileName(
            self, "Export results", self._default_name("_results.xlsx"), "Excel workbook (*.xlsx);;JSON case with results (*.json)"
        )
        if not path:
            return
        try:
            if path.lower().endswith(".json"):
                save_case(self.case, path, self.result.tables)
            else:
                if not path.lower().endswith(".xlsx"):
                    path += ".xlsx"
                data = case_to_dict(self.case, self.result.tables)
                s = self.result.summary
                rows = [
                    ("case", self.case.name),
                    ("method", METHODS[self.result.method]),
                    ("converged", self.result.converged),
                    ("iterations", self.result.iterations),
                    ("total active power loss (MW)", s["p_loss_mw"]),
                    ("total reactive power loss (MVAR)", s["q_loss_mvar"]),
                    ("total generation P (MW)", s["gen_p_mw"]),
                    ("total generation Q (MVAR)", s["gen_q_mvar"]),
                    ("total load P (MW)", s["load_p_mw"]),
                    ("total load Q (MVAR)", s["load_q_mvar"]),
                ]
                summary = {"Summary": {"quantity": [r[0] for r in rows], "value": [r[1] for r in rows]}}
                write_excel({**summary, **data}, path)
        except OSError as exc:
            QMessageBox.critical(self, "Export failed", str(exc))
            return
        self.statusBar().showMessage(f"Results exported to {path}")

    # ------------------------------------------------------------- running
    def _options(self) -> SolverOptions | None:
        try:
            tol = float(self.tol.text())
            if not (tol > 0):
                raise ValueError
        except ValueError:
            QMessageBox.warning(self, APP_NAME, "Tolerance must be a positive number, e.g. 1e-8")
            return None
        return SolverOptions(
            method=self.method.currentData(),
            tolerance=tol,
            max_iter=self.max_iter.value(),
            init=self.init.currentData(),
            enforce_q_limits=self.qlim.isChecked(),
        )

    def _busy(self) -> bool:
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, APP_NAME, "A calculation is still running.")
            return True
        if self.case is None:
            QMessageBox.information(self, APP_NAME, "Open a case first.")
            return True
        return False

    def run(self):
        if self._busy():
            return
        opt = self._options()
        if opt is None:
            return
        if not self._data_ok():
            return
        self.run_btn.setEnabled(False)
        self.statusBar().showMessage(f"Running {METHODS[opt.method]}…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        case = self.case.copy()  # the user may keep editing while it runs
        previous = self.last_solution
        self.worker = Worker(run_load_flow, case, opt, previous)
        self.worker.done.connect(lambda res: self._run_finished(res, case))
        self.worker.failed.connect(self._run_failed)
        self.worker.start()

    def _data_ok(self) -> bool:
        """Show the errors in the case data, if any, instead of starting a calculation."""
        errors = [m for m in validate_case(self.case) if m.startswith("ERROR")]
        if errors:
            self.statusBar().showMessage("Not run: there are errors in the case data")
            MessagesDialog("Case data errors", "The calculation did not start. Fix these errors first:", errors, self).exec()
        return not errors

    def _run_finished(self, res: LoadFlowResult, case: Case):
        QApplication.restoreOverrideCursor()
        self.run_btn.setEnabled(True)
        self.result = res
        self.result_case = case
        self.result_stale = False
        if res.converged:
            self.last_solution = res
        self._show_results()
        self.main_tabs.setCurrentIndex(1)
        self.result_tabs.setCurrentIndex(0)
        state = "converged" if res.converged else "NOT converged"
        self.statusBar().showMessage(f"{METHODS[res.method]}: {state}, {res.iterations} iterations, {res.time_s * 1000:.1f} ms")
        if not res.converged:
            hints = "\n".join(f"•  {h}" for h in res.hints)
            QMessageBox.warning(self, "Not converged", f"No solution: {res.message}. No results are shown.\n\n{hints}")

    def _run_failed(self, msg: str):
        QApplication.restoreOverrideCursor()
        self.run_btn.setEnabled(True)
        self.statusBar().showMessage("Load flow failed")
        QMessageBox.critical(self, "Load flow failed", msg)

    # ------------------------------------------------------------- results
    def _clear_results(self, text: str = "<p>No results yet. Press <b>Run</b> (F5).</p>"):
        self.summary_view.setHtml(text)
        for key in self.result_views:
            self._set_view(key, [])
        self.vm_plot.set_data([], [])
        self.va_plot.set_data([], [])
        self.conv_plot.set_data([], [])
        self.ref_view._proxy.setSourceModel(ResultTableModel([]))
        self.ref_label.setText("")
        self.short_summary.setText("")

    def _show_short_summary(self):
        res = self.result
        if res is None:
            self.short_summary.setText("")
            return
        s = res.summary
        state = f"— {res.iterations} iterations, {res.time_s * 1000:.1f} ms</p>"
        if res.converged:
            text = (
                f"<p><b style='color:{GREEN}'>Converged</b> {state}"
                f"<p style='font-size:{text_size() + 4}pt'>P loss: <b>{s['p_loss_mw']:.4f} MW</b><br>"
                f"Q loss: <b>{s['q_loss_mvar']:.4f} MVAR</b></p>"
                f"<p>V min: {s['vm_min'][0]:.4f} pu ({s['vm_min'][1]})<br>V max: {s['vm_max'][0]:.4f} pu ({s['vm_max'][1]})</p>"
            )
        else:
            text = f"<p><b style='color:{RED}'>NOT converged</b> {state}<p>No solution, so no results are shown.</p>"
        if self.result_stale:
            text += f"<p style='color:{AMBER}'><b>The case was edited after this run — press Run again.</b></p>"
        self.short_summary.setText(text)

    def _show_results(self):
        res, case = self.result, self.result_case
        for i in range(1, self.result_tabs.count()):
            self.result_tabs.setTabEnabled(i, res.converged)
        if not res.converged:
            self._clear_results(self._not_converged_html(res, case))
            self._show_short_summary()
            return
        T, R = case.tables, res.tables
        net = res.network
        types = {n: net.bus_type[i] for i, n in enumerate(net.bus_names)}
        self._show_short_summary()

        # --- buses
        limits = {r["name"]: r for r in T["Node"]}
        bus_rows = []
        for r in R["Result_Node"]:
            nd = limits[r["node"]]
            bus_rows.append(
                {
                    "node": r["node"],
                    "type": types.get(r["node"], "isolated" if nd["in_service"] else "out of service"),
                    "base_kv": nd["base_kv"],
                    "vm_pu": r["vm_pu"],
                    "va_degree": r["va_degree"],
                    "p_mw": r["p_mw"],
                    "q_mvar": r["q_mvar"],
                    "min_vm_pu": nd["min_vm_pu"],
                    "max_vm_pu": nd["max_vm_pu"],
                }
            )

        def v_bad(row, col):
            v = row.get("vm_pu")
            return col == "vm_pu" and isinstance(v, float) and not math.isnan(v) and not (row["min_vm_pu"] - 1e-9 <= v <= row["max_vm_pu"] + 1e-9)

        self._set_view("Buses", bus_rows, v_bad)

        # --- voltage and angle of every solved bus
        solved = [r for r in bus_rows if not math.isnan(r["va_degree"])]
        names = [r["node"] for r in solved]
        if res.method == "dc":
            self.vm_plot.set_data([], [], title="Bus voltage magnitude", note="DC load flow: |V| = 1 pu at every bus")
        else:
            out = sum(v_bad(r, "vm_pu") for r in solved)
            self.vm_plot.set_data(
                names, [r["vm_pu"] for r in solved], [r["min_vm_pu"] for r in solved], [r["max_vm_pu"] for r in solved],
                title=f"Bus voltage magnitude — {out} of {len(solved)} buses outside the limits", ylabel="|V| (pu)", unit="pu",
            )  # fmt: skip
        self.va_plot.set_data(names, [r["va_degree"] for r in solved], title="Bus voltage angle", ylabel="θ (degrees)", unit="degrees")

        def load_bad(row, col):
            return col == "loading_percent" and row.get(col, 0) > 100

        lines = [{"name": ln["name"], "from_node": ln["from_node"], "to_node": ln["to_node"], "in_service": ln["in_service"], **r}
                 for ln, r in zip(T["Line"], R["Result_Line"])]  # fmt: skip
        self._set_view("Lines", lines, load_bad)
        trafos = [{"name": t["name"], "hv_node": t["hv_node"], "lv_node": t["lv_node"], "in_service": t["in_service"], **r}
                  for t, r in zip(T["Transformer"], R["Result_Transformer"])]  # fmt: skip
        self._set_view("Transformers", trafos, load_bad)

        def q_bad(row, col):
            supplies = row["in_service"] and row["node"] in types
            return supplies and col == "q_mvar" and not (row["min_q_mvar"] - 1e-6 <= row["q_mvar"] <= row["max_q_mvar"] + 1e-6)

        gens = [{"name": g["name"], "node": g["node"], "in_service": g["in_service"], **r, "min_q_mvar": g["min_q_mvar"], "max_q_mvar": g["max_q_mvar"]}
                for g, r in zip(T["Generator"], R["Result_Generator"])]  # fmt: skip
        self._set_view("Generators", gens, q_bad)
        egs = [{"name": g["name"], "node": g["node"], "in_service": g["in_service"], **r, "min_q_mvar": g["min_q_mvar"], "max_q_mvar": g["max_q_mvar"]}
               for g, r in zip(T["ExternalGrid"], R["Result_ExternalGrid"])]  # fmt: skip
        self._set_view("External grid", egs, q_bad)
        self._set_view("Loads", [{"name": x["name"], "node": x["node"], "in_service": x["in_service"], **r} for x, r in zip(T["Load"], R["Result_Load"])])
        self._set_view("Shunts", [{"name": x["name"], "node": x["node"], "in_service": x["in_service"], **r} for x, r in zip(T["Shunt"], R["Result_Shunt"])])

        # --- convergence plot
        if res.method != "dc" and res.history:
            self.conv_plot.set_data(
                range(len(res.history)), res.history,
                title=f"{METHODS[res.method]} — max |mismatch| per iteration",
                xlabel="iteration (all Q-limit loops in sequence)" if res.switched_to_pq else "iteration",
                ylabel="max |ΔP|,|ΔQ| (pu)", log_y=True, hline=res.options.tolerance,
            )  # fmt: skip
        else:
            self.conv_plot.set_data([], [], title="DC load flow is solved directly (no iterations)")

        # --- reference comparison
        if case.reference and not case.modified and res.method != "dc" and res.converged and not res.options.enforce_q_limits:
            diffs = compare_with_reference(case.reference, R)
            rows = [{"table": t, "field": f, "max_abs_difference": d, "where": w} for t, f, d, w in diffs]
            self.ref_view._proxy.setSourceModel(ResultTableModel(rows))
            worst = max((d for _, f, d, _ in diffs if f in ("vm_pu",)), default=0)
            self.ref_label.setText(
                "Largest absolute difference between this run and the reference results stored in the case file "
                f"(Result_* tables). Largest voltage difference: {worst:.2e} pu."
            )
        else:
            self.ref_view._proxy.setSourceModel(ResultTableModel([]))
            why = (
                "the case has no reference results" if not case.reference
                else "the case was modified (reference results apply only to the case as given)" if case.modified
                else "reference results are computed with the AC load flow, without Q limits"
            )  # fmt: skip
            self.ref_label.setText(f"No comparison: {why}.")

        self.summary_view.setHtml(self._summary_html(res, case))

    def _set_view(self, key, rows, highlight=None):
        model = ResultTableModel(rows, highlight=highlight)
        self.result_views[key]._proxy.setSourceModel(model)
        if key in self.limit_filters:
            n = sum(model.outside_limits(i) for i in range(len(rows)))
            self.limit_filters[key].setText(f"Show only rows outside the limits ({n} of {len(rows)})")

    def _not_converged_html(self, res: LoadFlowResult, case: Case) -> str:
        hints = "".join(f"<li>{html.escape(x)}</li>" for x in res.hints)
        return (
            f"<h2>{html.escape(case.name)} — {METHODS[res.method]}</h2>"
            f"<p><b style='color:{RED}'>NOT converged</b> — {res.message}.</p>"
            "<p>The last iterate is not a solution of the load flow, so no voltages, flows, losses or plots are shown.</p>"
            f"<h3>What to check or try</h3><ul>{hints}</ul>"
            + (f"<h3>Messages</h3>{messages_html(res.warnings)}" if res.warnings else "")
        )

    def _summary_html(self, res: LoadFlowResult, case: Case) -> str:
        s = res.summary
        o = res.options
        h = [f"<h2>{case.name} — {METHODS[res.method]}</h2>"]
        h.append(f"<p><b style='color:{GREEN}'>Converged</b> — ")
        h.append(f"{res.iterations} iterations in total, {res.time_s * 1000:.1f} ms (solver: {res.message}).</p>")
        if res.method != "dc":
            h.append(
                f"<p>Tolerance {o.tolerance:g} pu, max. iterations {o.max_iter}, start: {INIT_MODES[o.init]}, "
                f"Q limits {'enforced' if o.enforce_q_limits else 'not enforced'}.</p>"
            )  # fmt: skip
        else:
            h.append("<p><i>DC load flow: |V| = 1 pu, lossless, reactive power is not computed.</i></p>")
        if res.warnings:
            h.append("<h3>Messages</h3>" + messages_html(res.warnings))
        t = res.times_ms
        h.append(
            f"<p>Time: {t['model'] + t['solver'] + t['results']:.1f} ms = data check and Ybus {t['model']:.1f} + "
            f"solver {t['solver']:.1f} + flows and losses {t['results']:.1f} ms. "
            "Compare the methods with Analysis → Timing analysis.</p>"
        )
        h.append("<h3>Totals</h3><table cellpadding='4' border='1' style='border-collapse:collapse'>")
        rows = [
            ("<b>Total active power loss</b>", f"<b>{s['p_loss_mw']:.4f} MW</b>"),
            ("<b>Total reactive power loss</b>", f"<b>{s['q_loss_mvar']:.4f} MVAR</b>"),
            ("Generation (ExternalGrid + Generators)", f"{s['gen_p_mw']:.4f} MW, {s['gen_q_mvar']:.4f} MVAR"),
            ("Loads", f"{s['load_p_mw']:.4f} MW, {s['load_q_mvar']:.4f} MVAR"),
            ("Shunts (consumed)", f"{s['shunt_p_mw']:.4f} MW, {s['shunt_q_mvar']:.4f} MVAR"),
            ("Slack bus supply",
             "<br>".join(f"{r['node']}: {r['p_mw']:.4f} MW, {r['q_mvar']:.4f} MVAR" for r in res.tables["Slack"])),
            ("Lowest voltage", f"{s['vm_min'][0]:.5f} pu at {s['vm_min'][1]}"),
            ("Highest voltage", f"{s['vm_max'][0]:.5f} pu at {s['vm_max'][1]}"),
            ("Buses / lines / transformers in the solution",
             f"{res.network.n} / {sum(b.kind == 'line' for b in res.network.branches)} / "
             f"{sum(b.kind == 'trafo' for b in res.network.branches)}"),
        ]  # fmt: skip
        h += [f"<tr><td>{a}</td><td>{b}</td></tr>" for a, b in rows]
        h.append("</table>")

        def lst(title, items, fmt):
            if not items:
                return f"<h3>{title}</h3><p style='color:{GREEN}'>None.</p>"
            out = [f"<h3>{title} ({len(items)})</h3><ul>"]
            out += [f"<li>{fmt(i)}</li>" for i in items[:50]]
            if len(items) > 50:
                out.append(f"<li>… {len(items) - 50} more</li>")
            out.append("</ul>")
            return "".join(out)

        h.append(lst("Voltage limit violations", s["voltage_violations"],
                     lambda v: f"{v[0]}: {v[1]:.4f} pu (limits {v[2]}–{v[3]})"))  # fmt: skip
        h.append(lst("Overloaded branches (loading > 100 %)", s["overloads"], lambda v: f"{v[0]} {v[1]}: {v[2]:.1f} %"))
        if res.method != "dc":
            h.append(lst("Reactive power outside generator limits", s["q_limit_violations"],
                         lambda v: f"{v[0]} {v[1]}: {v[2]:.2f} MVAR (limits {v[3]} … {v[4]})"))  # fmt: skip
        return "".join(h)

    # ---------------------------------------------------------- tools
    def validate(self):
        if self.case is None:
            return
        msgs = check_case(self.case)
        if msgs:
            MessagesDialog("Validation", "Check these points in the case data:", msgs, self).exec()
        else:
            QMessageBox.information(self, "Validation", "No problems found.")

    def scale(self):
        if self._busy():
            return
        dlg = ScaleDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        new = scaled_case(self.case, dlg.load.value(), dlg.gen.value())
        self.case.tables = new.tables
        self.case.modified = True
        for m in self.input_models.values():
            m.case = self.case
            m.refresh()
        self._on_edited("Load")
        self.statusBar().showMessage(f"Loads × {dlg.load.value()}, generator P × {dlg.gen.value()}")

    def _run_study(self, title, fn, *args, on_done, progress=False):
        if self._busy():
            return
        opt = self._options()
        if opt is None or not self._data_ok():
            return
        case = self.case.copy()
        dlg = QProgressDialog(f"{title}…", "Cancel", 0, 0, self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setWindowTitle(title)
        self.worker = w = Worker(fn, case, opt, *args)
        if progress:
            w.kwargs["progress"] = w.report

            def upd(k, n):
                dlg.setMaximum(n)
                dlg.setValue(k)

            w.progress.connect(upd)
        dlg.canceled.connect(lambda: setattr(w, "cancelled", True))
        w.done.connect(lambda r: (dlg.reset(), on_done(r, opt)))
        w.failed.connect(lambda m: (dlg.reset(), QMessageBox.critical(self, title, m)))
        w.start()
        dlg.show()

    def n1(self):
        def done(rows, opt):
            bad = sum(1 for r in rows if not r["converged"] or r["isolated_buses"] or r["voltage_violations"] or r["overloads"])
            text = (
                f"N-1 contingency analysis of '{self.case.name}' with {METHODS[opt.method]}: "
                f"{len(rows)} branch outages, {bad} with non-convergence, isolated buses, voltage violations or overloads. "
                "Worst cases first: no convergence, then buses cut off from every slack bus, then the number of violations. "
                "Each row is the result with that single branch out of service."
            )
            if rows and not any(r["converged"] for r in rows):
                text += " <b>No outage converges: check first that the case itself converges (Run, F5).</b>"

            def hl(row, col):
                return (col == "converged" and not row["converged"]) or (col in ("voltage_violations", "overloads") and row[col] > 0) \
                    or (col in ("isolated_buses", "lost_load_mw") and row[col] > 0) or (col == "max_loading_percent" and row[col] > 100)  # fmt: skip

            TableDialog("N-1 contingency", rows, text, hl, parent=self).exec()

        self._run_study("N-1 contingency analysis", contingency_n1, on_done=done, progress=True)

    def loadability(self):
        def done(r, opt):
            if math.isnan(r["factor"]):
                QMessageBox.warning(self, "Maximum loadability", r.get("note", "failed"))
                return
            text = (
                f"All loads (and generator P) scaled by the same factor. The load flow converges up to "
                f"<b>λ = {r['factor']:.3f}</b> (total load {r['load_mw']:.1f} MW). "
                f"Lowest voltage there: {r['vm_min_pu']:.4f} pu at {r['vm_min_bus']}. {r['note']}"
            )
            rows = [{"load_factor": f, "vm_min_pu": v} for f, v in r["curve"]]
            plot = ([f for f, _ in r["curve"]], [v for _, v in r["curve"]], "Lowest bus voltage vs. load factor", "load factor λ", "V min (pu)")
            TableDialog("Maximum loadability", rows, text, plot=plot, parent=self).exec()

        self._run_study("Maximum loadability", max_loadability, on_done=done)

    def timing(self):
        def done(rows, opt):
            n = {t: len(self.case.active(t)) for t in ("Node", "Line", "Transformer")}
            text = (
                f"Calculation time of '{self.case.name}' ({n['Node']} buses, {n['Line'] + n['Transformer']} branches) "
                "in milliseconds, median of several runs. <b>total = model + solver + results</b>: "
                "model = data check and Ybus, solver = the iterations (for Newton-Raphson, jacobian and linear_solve are the parts "
                "of it), results = flows and losses. "
            )
            sparse, full = rows[0], rows[1] if len(rows) > 1 else None
            if full and sparse["jacobian_ms"] > 0 and full["jacobian_ms"] > 0:
                text += (
                    f"Most elements of the Jacobian are zero; computing only the others is "
                    f"<b>{full['jacobian_ms'] / sparse['jacobian_ms']:.1f} times</b> as fast as computing all of them, with the same result."
                )
            TableDialog("Timing analysis", rows, text, lambda row, col: col == "converged" and not row["converged"], parent=self).exec()

        self._run_study("Timing analysis", timing_analysis, on_done=done, progress=True)

    # ------------------------------------------------------------- help
    def quick_guide(self):
        QMessageBox.information(
            self,
            "Quick guide",
            "1. File → Open case… (JSON or Excel in the course format) or File → Sample cases.\n"
            "2. Edit data in the 'Case data' tabs: double-click a cell; tick 'in_service' to switch elements on/off; "
            "use Add / Duplicate / Delete to change components. Bus references are chosen from a list.\n"
            "   A new element is connected to the bus selected in the Node table. Deleting a bus also deletes "
            "the elements connected to it. Both 1.05 and 1,05 are accepted.\n"
            "3. Choose the solution method and its parameters on the left, then press Run (F5).\n"
            "4. Results: Summary (losses, limits), per-element tables (red = limit violation; tick the box above a table to see only "
            "those rows), voltage and angle plots, convergence plot "
            "and the comparison with the reference results stored in the file.\n"
            "5. Analysis menu: scaling, N-1 contingency, maximum loadability, timing of the methods.\n"
            "6. View menu: larger or smaller text (Ctrl++ / Ctrl+-).\n"
            "7. File → Save case as… stores the modified case; File → Export results… writes an Excel/JSON file.",
        )

    def about(self):
        QMessageBox.about(
            self,
            "About",
            f"<b>{APP_NAME}</b><br>EE471 Power System Analysis I — 2026–2027 Fall term project.<br>"
            "Newton–Raphson, Fast Decoupled and DC load flow for cases in the course JSON format.",
        )

    # ------------------------------------------------------------ misc
    def _update_title(self):
        if self.case is None:
            self.setWindowTitle(APP_NAME)
            return
        name = Path(self.case.path).name if self.case.path else self.case.name
        self.setWindowTitle(f"{APP_NAME} — {name}{' *' if self.case.modified else ''}")

    def closeEvent(self, event):
        if self._confirm_discard():
            event.accept()
        else:
            event.ignore()
