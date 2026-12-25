"""Reading, writing and validating case files.

The course format (docs/EE471_Case_Data_Format.pdf) stores every table
column-wise:  {"Load": {"id": [0, 1], "node": ["Bus 2", "Bus 3"], ...}}.
Inside the program we keep each table row-wise, as a list of dicts, because
that is what the user interface edits (one dict = one row = one element).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Table schema
# ---------------------------------------------------------------------------
# For every input table: (field name, type, default value for a new row).
# Types: "int", "float", "str", "bool", "node" (name of a row in Node) and
# "choice:a|b|c" (string restricted to a few values).

INPUT_SCHEMA: dict[str, list[tuple[str, str, object]]] = {
    "Network": [
        ("schema_version", "str", "v2"),
        ("name", "str", "New case"),
        ("base_mva", "float", 100.0),
        ("f_hz", "float", 50.0),
    ],
    "Node": [
        ("id", "int", 0),
        ("name", "str", ""),
        ("base_kv", "float", 1.0),
        ("node_type", "str", "b"),
        ("bus_type", "choice:pq|pv|slack", "pq"),
        ("min_vm_pu", "float", 0.9),
        ("max_vm_pu", "float", 1.1),
        ("in_service", "bool", True),
    ],
    "ExternalGrid": [
        ("id", "int", 0),
        ("node", "node", ""),
        ("vm_pu", "float", 1.0),
        ("va_degree", "float", 0.0),
        # not in the course format: scheduled injection, used when the bus is
        # not the slack (pv: P only, pq: P and Q)
        ("p_mw", "float", 0.0),
        ("q_mvar", "float", 0.0),
        ("min_p_mw", "float", 0.0),
        ("max_p_mw", "float", 0.0),
        ("min_q_mvar", "float", 0.0),
        ("max_q_mvar", "float", 0.0),
        ("in_service", "bool", True),  # not in the course format
        ("name", "str", ""),
    ],
    "Generator": [
        ("id", "int", 0),
        ("node", "node", ""),
        ("p_mw", "float", 0.0),
        ("vm_pu", "float", 1.0),
        ("q_mvar", "float", 0.0),  # not in the course format: used only when the bus is pq
        ("min_p_mw", "float", 0.0),
        ("max_p_mw", "float", 0.0),
        ("min_q_mvar", "float", 0.0),
        ("max_q_mvar", "float", 0.0),
        ("in_service", "bool", True),  # not in the course format
        ("name", "str", ""),
    ],
    "Load": [
        ("id", "int", 0),
        ("node", "node", ""),
        ("p_mw", "float", 0.0),
        ("q_mvar", "float", 0.0),
        ("in_service", "bool", True),  # not in the course format
        ("name", "str", ""),
    ],
    "Shunt": [
        ("id", "int", 0),
        ("node", "node", ""),
        ("p_mw", "float", 0.0),
        ("q_mvar", "float", 0.0),
        ("nom_u_kv", "float", 1.0),
        ("sections", "int", 1),
        ("maximum_sections", "int", 1),
        ("in_service", "bool", True),  # not in the course format
        ("name", "str", ""),
    ],
    "Line": [
        ("id", "int", 0),
        ("from_node", "node", ""),
        ("to_node", "node", ""),
        ("length_km", "float", 1.0),
        ("r_ohm_per_km", "float", 0.0),
        ("x_ohm_per_km", "float", 0.0),
        ("c_nf_per_km", "float", 0.0),
        ("g_us_per_km", "float", 0.0),
        ("max_i_ka", "float", 1.0),
        ("in_service", "bool", True),
        ("name", "str", ""),
    ],
    "Transformer": [
        ("id", "int", 0),
        ("hv_node", "node", ""),
        ("lv_node", "node", ""),
        ("sn_mva", "float", 100.0),
        ("vn_hv_kv", "float", 1.0),
        ("vn_lv_kv", "float", 1.0),
        ("vk_percent", "float", 10.0),
        ("vkr_percent", "float", 0.0),
        ("pfe_kw", "float", 0.0),
        ("i0_percent", "float", 0.0),
        ("shift_degree", "float", 0.0),
        ("tap_side", "choice:hv|lv", "hv"),
        ("tap_pos", "int", 0),
        ("tap_neutral", "int", 0),
        ("min_tap", "int", 0),
        ("max_tap", "int", 0),
        ("tap_step_percent", "float", 0.0),
        ("tap_step_degree", "float", 0.0),
        ("tap_changer_type", "str", "ratio"),
        ("in_service", "bool", True),
        ("name", "str", ""),
    ],
}

INPUT_TABLES = list(INPUT_SCHEMA)

RESULT_TABLES = [
    "Result_Node",
    "Result_Line",
    "Result_Transformer",
    "Result_ExternalGrid",
    "Result_Generator",
    "Result_Load",
    "Result_Shunt",
]

# Prefix used when a new element gets an automatic name ("Load 12", ...).
NAME_PREFIX = {
    "Node": "Bus",
    "ExternalGrid": "ExtGrid",
    "Generator": "Gen",
    "Load": "Load",
    "Shunt": "Shunt",
    "Line": "Line",
    "Transformer": "Transformer",
}


BUS_TYPES = ("slack", "pv", "pq")
NO_SLACK = "ERROR: no slack bus: set bus_type = slack for at least one bus in the Node table"


class CaseError(Exception):
    """Raised when a case file cannot be read or is inconsistent."""


def field_type(table: str, name: str) -> str:
    for fname, ftype, _ in INPUT_SCHEMA.get(table, []):
        if fname == name:
            return ftype
    return "str"


# Values that would make the model meaningless (division by zero, negative
# ratings).  They are refused when typed and reported when found in a file.
POSITIVE = {
    "Network": ["base_mva", "f_hz"],
    "Node": ["base_kv", "max_vm_pu"],
    "ExternalGrid": ["vm_pu"],
    "Generator": ["vm_pu"],
    "Shunt": ["nom_u_kv"],
    "Line": ["length_km"],
    "Transformer": ["sn_mva", "vn_hv_kv", "vn_lv_kv", "vk_percent"],
}
NOT_NEGATIVE = {
    "Node": ["min_vm_pu"],
    "Shunt": ["sections", "maximum_sections"],
    "Line": ["max_i_ka"],
    "Transformer": ["vkr_percent", "pfe_kw"],
}


def range_problem(table: str, name: str, value) -> str | None:
    """Text describing why `value` is not possible for this field, or None."""
    if name in POSITIVE.get(table, []) and value <= 0:
        return f"{name} must be greater than 0 (got {value:g})"
    if name in NOT_NEGATIVE.get(table, []) and value < 0:
        return f"{name} cannot be negative (got {value:g})"
    return None


def _to_number(value) -> float:
    if isinstance(value, str):
        text = value.strip()
        if text.count(",") == 1 and "." not in text:
            text = text.replace(",", ".")  # decimal comma: 1,05
        try:
            return float(text)
        except ValueError:
            raise ValueError(f"'{value}' is not a number") from None
    return float(value)


def coerce(value, ftype: str):
    """Convert a value (e.g. text typed in the GUI) to the field type.

    Raises ValueError when the text cannot be converted.
    """
    if ftype == "bool":
        if isinstance(value, str):
            v = value.strip().lower()
            if v in ("true", "1", "yes", "y", "evet"):
                return True
            if v in ("false", "0", "no", "n", "hayir", "hayır"):
                return False
            raise ValueError(f"'{value}' is not a boolean")
        return bool(value)
    if ftype == "int":
        f = _to_number(value)
        if not f.is_integer():
            raise ValueError(f"'{value}' is not an integer")
        return int(f)
    if ftype == "float":
        f = _to_number(value)
        if math.isnan(f) or math.isinf(f):
            raise ValueError("value must be a finite number")
        return f
    if ftype.startswith("choice:"):
        options = ftype.split(":", 1)[1].split("|")
        v = str(value).strip()
        if v not in options:
            raise ValueError(f"'{value}' must be one of {options}")
        return v
    return "" if value is None else str(value)


# ---------------------------------------------------------------------------
# Case container
# ---------------------------------------------------------------------------


@dataclass
class Case:
    """A power system case: input tables (+ optional reference results).

    tables[name] is a list of row dicts, e.g. tables["Load"][0]["p_mw"].
    reference holds the Result_* tables found in the file. They describe the
    case exactly as loaded, so they are only valid while `modified` is False.
    """

    tables: dict[str, list[dict]] = field(default_factory=dict)
    reference: dict[str, list[dict]] = field(default_factory=dict)
    path: str | None = None
    modified: bool = False

    # -- convenience accessors -------------------------------------------
    @property
    def name(self) -> str:
        net = self.tables.get("Network") or [{}]
        return str(net[0].get("name", "case"))

    @property
    def base_mva(self) -> float:
        return float(self.tables["Network"][0]["base_mva"])

    @property
    def f_hz(self) -> float:
        return float(self.tables["Network"][0]["f_hz"])

    def node_names(self) -> list[str]:
        return [str(r["name"]) for r in self.tables.get("Node", [])]

    def copy(self) -> "Case":
        """Independent copy (rows are flat dicts, so copying each row is enough)."""
        return Case(
            tables={t: [dict(r) for r in rows] for t, rows in self.tables.items()},
            reference=self.reference,  # never edited
            path=self.path,
            modified=self.modified,
        )

    def active(self, table: str) -> list[dict]:
        """Rows of `table` that are in service."""
        return [r for r in self.tables.get(table, []) if r.get("in_service", True)]

    # -- editing helpers used by the GUI and the studies ------------------
    def new_row(self, table: str, bus: str | None = None) -> dict:
        """Return a new row for `table` filled with defaults, unique id/name.

        `bus` is the bus to connect it to (default: the first one).  Rated
        voltages are taken from the bus, so the new element fits the network.
        """
        rows = self.tables.setdefault(table, [])
        row = {name: default for name, _, default in INPUT_SCHEMA[table]}
        if "id" in row:
            row["id"] = max((int(r.get("id", -1)) for r in rows), default=-1) + 1
        if table in NAME_PREFIX:
            prefix = NAME_PREFIX[table]
            used = {str(r.get("name")) for r in rows}
            k = row.get("id", len(rows))
            if table == "Node":
                k += 1  # buses are numbered from 1 in the IEEE cases
            while f"{prefix} {k}" in used:
                k += 1
            row["name"] = f"{prefix} {k}"
        nodes = self.tables.get("Node", [])
        kv = {r["name"]: r["base_kv"] for r in nodes}
        names = list(kv)
        if table == "Node" and nodes:  # same voltage level and limits as `bus`
            like = next((r for r in nodes if r["name"] == bus), nodes[-1])
            for f in ("base_kv", "min_vm_pu", "max_vm_pu"):
                row[f] = like[f]
        elif names:
            first = bus if bus in kv else names[0]
            others = [n for n in names if n != first] or [first]
            if table in ("ExternalGrid", "Generator", "Load", "Shunt"):
                row["node"] = first
            if table == "Shunt":
                row["nom_u_kv"] = kv[first]
            if table == "Line":  # a line joins buses of the same voltage level
                row["from_node"] = first
                row["to_node"] = next((n for n in others if kv[n] == kv[first]), others[0])
            if table == "Transformer":
                second = next((n for n in others if kv[n] != kv[first]), others[0])
                hv, lv = (second, first) if kv[second] > kv[first] else (first, second)
                row.update(hv_node=hv, lv_node=lv, vn_hv_kv=kv[hv], vn_lv_kv=kv[lv])
        if table == "Network":
            row.pop("id", None)
        return row

    def rename_node(self, old: str, new: str) -> None:
        """Rename a bus and update every reference to it."""
        for table, schema in INPUT_SCHEMA.items():
            node_fields = [f for f, t, _ in schema if t == "node"]
            for row in self.tables.get(table, []):
                for f in node_fields:
                    if row.get(f) == old:
                        row[f] = new

    def follow_bus_voltage(self, table: str, row: dict, name: str, old: str) -> str | None:
        """After row[name] moved from bus `old` to another bus: a rated voltage that
        was equal to the old bus voltage takes the new one.  Returns its field name."""
        rated = {("Shunt", "node"): "nom_u_kv", ("Transformer", "hv_node"): "vn_hv_kv", ("Transformer", "lv_node"): "vn_lv_kv"}
        f = rated.get((table, name))
        kv = {r["name"]: r["base_kv"] for r in self.tables["Node"]}
        if f is None or old not in kv or row[f] != kv[old] or kv[row[name]] == kv[old]:
            return None
        row[f] = kv[row[name]]
        return f

    def references_to(self, node: str) -> list[str]:
        """List elements that are connected to bus `node`."""
        out = []
        for table, schema in INPUT_SCHEMA.items():
            node_fields = [f for f, t, _ in schema if t == "node"]
            for row in self.tables.get(table, []):
                if any(row.get(f) == node for f in node_fields):
                    out.append(f"{table} '{row.get('name', row.get('id'))}'")
        return out

    # -- bus types: chosen in Node.bus_type, not derived from the elements --
    def bus_type(self, name: str) -> str:
        return next((r["bus_type"] for r in self.tables.get("Node", []) if r["name"] == name), "")

    def set_bus_type(self, name: str, bus_type: str) -> None:
        for r in self.tables.get("Node", []):
            if r["name"] == name:
                r["bus_type"] = bus_type

    def slack_buses(self) -> list[str]:
        return [r["name"] for r in self.tables.get("Node", []) if r["bus_type"] == "slack"]

    def has_source(self, name: str) -> bool:
        """True if a Generator or ExternalGrid can hold the voltage of this bus."""
        return any(r["node"] == name for t in ("Generator", "ExternalGrid") for r in self.tables.get(t, []))

    def solved_types(self) -> dict[str, str]:
        """The type each bus is solved with.  It differs from the chosen type when
        the elements that hold the voltage are missing or out of service:

        pv without an in-service Generator/ExternalGrid     -> pq
        slack whose Generators/ExternalGrids are all off    -> pq
        (a slack bus that never had one is kept: an ideal source is assumed)
        """
        sources = [r for t in ("Generator", "ExternalGrid") for r in self.tables.get(t, [])]
        present = {r["node"] for r in sources}
        active = {r["node"] for r in sources if r.get("in_service", True)}
        out = {}
        for r in self.tables.get("Node", []):
            n, bt = r["name"], r["bus_type"]
            if (bt == "pv" and n not in active) or (bt == "slack" and n in present - active):
                bt = "pq"
            out[n] = bt
        return out

    def source_moved(self, table: str, old: str | None, new: str | None) -> None:
        """Adjust bus types after a Generator/ExternalGrid moved from `old` to `new`
        (None = the element was added or deleted).

        A pq bus that gets its first Generator becomes pv.  An ExternalGrid
        does not change the type: the user decides if that bus is the slack.
        A pv bus that loses its last Generator, or its last source, becomes pq.
        """
        if old is not None and self.bus_type(old) == "pv":
            gens_left = any(g["node"] == old for g in self.tables["Generator"])
            if not self.has_source(old) or (table == "Generator" and not gens_left):
                self.set_bus_type(old, "pq")
        if new is not None and table == "Generator" and self.bus_type(new) == "pq":
            if sum(g["node"] == new for g in self.tables["Generator"]) == 1:
                self.set_bus_type(new, "pv")

    def update_bus_types(self) -> None:
        """Derive all bus types from the elements (files without bus_type).

        Data format, section 2.2: the slack bus is the bus with the
        ExternalGrid, pv buses are buses with a Generator, all others are pq.
        """
        slack = {r["node"] for r in self.tables.get("ExternalGrid", [])}
        pv = {r["node"] for r in self.tables.get("Generator", [])}
        for row in self.tables.get("Node", []):
            n = row["name"]
            row["bus_type"] = "slack" if n in slack else ("pv" if n in pv else "pq")


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _columns_to_rows(table: dict) -> list[dict]:
    keys = list(table.keys())
    lengths = {len(v) for v in table.values()}
    if len(lengths) > 1:
        raise CaseError("columns of a table have different lengths")
    return [dict(zip(keys, values)) for values in zip(*table.values())]


def _rows_to_columns(rows: list[dict], fields: list[str]) -> dict:
    return {f: [r.get(f) for r in rows] for f in fields}


def _clean_rows(table: str, rows: list[dict]) -> list[dict]:
    """Coerce each value to its schema type; fill missing fields with defaults."""
    schema = INPUT_SCHEMA[table]
    out = []
    for i, raw in enumerate(rows):
        row = {}
        for fname, ftype, default in schema:
            v = raw.get(fname, default)
            if v is None or (isinstance(v, float) and math.isnan(v)):
                v = default
            try:
                row[fname] = coerce(v, ftype if not ftype.startswith("choice") else "str")
            except ValueError as exc:
                raise CaseError(f"{table} row {i}, field '{fname}': {exc}") from None
        # keep unknown extra columns so that saving does not lose data
        for k, v in raw.items():
            if k not in row:
                row[k] = v
        out.append(row)
    return out


def _read_json(path: Path) -> dict[str, list[dict]]:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise CaseError("the JSON file must contain one object of tables")
    return {name: _columns_to_rows(tbl) for name, tbl in data.items()}


def _read_excel(path: Path) -> dict[str, list[dict]]:
    import openpyxl  # imported here so the JSON-only path does not need it

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    out = {}
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue
        header = [str(h) for h in rows[0] if h is not None]
        data = []
        for r in rows[1:]:
            if r is None or all(v is None for v in r):
                continue
            data.append(dict(zip(header, r)))
        out[ws.title] = data
    wb.close()
    return out


def load_case(path: str | Path) -> Case:
    """Read a case from a .json or .xlsx file."""
    path = Path(path)
    suffix = path.suffix.lower()
    try:
        if suffix == ".json":
            raw = _read_json(path)
        elif suffix in (".xlsx", ".xlsm"):
            raw = _read_excel(path)
        else:
            raise CaseError(f"unsupported file type '{suffix}' (use .json or .xlsx)")
    except (OSError, json.JSONDecodeError) as exc:
        raise CaseError(f"cannot read {path.name}: {exc}") from None

    for required in ("Network", "Node"):
        if required not in raw or not raw[required]:
            raise CaseError(f"table '{required}' is missing or empty")

    case = Case(path=str(path))
    for table in INPUT_TABLES:
        case.tables[table] = _clean_rows(table, raw.get(table, []))
    for table in RESULT_TABLES:
        if table in raw:
            case.reference[table] = raw[table]
    for row in case.tables["Node"]:
        row["bus_type"] = row["bus_type"].strip().lower()
    if not any("bus_type" in r for r in raw["Node"]):
        case.update_bus_types()
    # Wrong data does not stop the file from opening: the interface shows the
    # messages of validate_case, and the load flow does not run until they are fixed.
    return case


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def case_to_dict(case: Case, results: dict[str, list[dict]] | None = None) -> dict:
    out = {}
    for table in INPUT_TABLES:
        rows = case.tables.get(table, [])
        fields = [f for f, _, _ in INPUT_SCHEMA[table]]
        extra = [k for r in rows for k in r if k not in fields]
        fields += list(dict.fromkeys(extra))
        out[table] = _rows_to_columns(rows, fields)
    if results:
        for table in RESULT_TABLES:
            rows = results.get(table)
            if rows:
                out[table] = _rows_to_columns(rows, list(rows[0].keys()))
    return out


def _json_safe(obj):
    """Replace NaN (isolated buses) with None so the JSON is standard."""
    if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
        return None
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    return obj


def save_case(case: Case, path: str | Path, results: dict[str, list[dict]] | None = None) -> None:
    """Save the case (and optionally computed Result_* tables) as JSON or Excel."""
    path = Path(path)
    data = case_to_dict(case, results)
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        write_excel(data, path)
    else:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(_json_safe(data), fh, indent=2)


def write_excel(tables: dict[str, dict], path: str | Path) -> None:
    """Write column-wise tables to an Excel workbook, one sheet per table."""
    import openpyxl

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, cols in tables.items():
        ws = wb.create_sheet(title=name[:31])
        keys = list(cols.keys())
        ws.append(keys)
        n = len(cols[keys[0]]) if keys else 0
        for i in range(n):
            row = []
            for k in keys:
                v = cols[k][i]
                if isinstance(v, float) and math.isnan(v):
                    v = None
                row.append(v)
            ws.append(row)
    wb.save(path)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_case(case: Case) -> list[str]:
    """Check references and basic data sanity.

    Returns a list of messages starting with "ERROR" (the load flow cannot
    run) or "WARNING" (it can run but the user should know).
    """
    msgs: list[str] = []
    t = case.tables
    if not t.get("Network"):
        return ["ERROR: Network table is empty"]
    # out-of-service elements cannot disturb the solution, so they are not checked
    for table in INPUT_TABLES:
        fields = POSITIVE.get(table, []) + [f for f in NOT_NEGATIVE.get(table, []) if f != "max_i_ka"]
        for row in case.active(table):
            for f in fields:
                problem = range_problem(table, f, row[f])
                if problem:
                    msgs.append(f"ERROR: {table} '{row.get('name', '')}': {problem}")

    names = case.node_names()
    seen = set()
    for n in names:
        if n in seen:
            msgs.append(f"ERROR: duplicate bus name '{n}'")
        seen.add(n)
    for row in t.get("Node", []):
        if row["min_vm_pu"] > row["max_vm_pu"]:
            msgs.append(f"WARNING: bus '{row['name']}' has min_vm_pu > max_vm_pu")
        if row.get("bus_type") not in BUS_TYPES:
            msgs.append(f"ERROR: bus '{row['name']}' has bus_type '{row.get('bus_type')}' (use slack, pv or pq)")

    for table, schema in INPUT_SCHEMA.items():
        node_fields = [f for f, ft, _ in schema if ft == "node"]
        for i, row in enumerate(t.get(table, [])):
            label = f"{table} '{row.get('name', i)}'"
            for f in node_fields:
                if row.get(f) not in seen:
                    msgs.append(f"ERROR: {label}: {f} = '{row.get(f)}' is not a bus name")
        ids = [r.get("id") for r in t.get(table, []) if "id" in r]
        if len(ids) != len(set(ids)):
            msgs.append(f"WARNING: {table} has duplicate ids")

    kv = {r["name"]: r["base_kv"] for r in t.get("Node", [])}

    def off_voltage(rated, bus):
        """True if a rated voltage is more than 20 % away from the bus voltage."""
        return kv.get(bus, 0) > 0 and rated > 0 and abs(rated / kv[bus] - 1) > 0.2

    for row in case.active("Line"):
        if row["from_node"] == row["to_node"]:
            msgs.append(f"ERROR: Line '{row['name']}' connects a bus to itself")
        z = abs(complex(row["r_ohm_per_km"], row["x_ohm_per_km"])) * row["length_km"]
        if z == 0 and row["length_km"] > 0:
            msgs.append(f"ERROR: Line '{row['name']}' has zero impedance: enter r_ohm_per_km and x_ohm_per_km")
        if row["r_ohm_per_km"] < 0:
            msgs.append(f"WARNING: Line '{row['name']}' has a negative resistance")
        if row["max_i_ka"] <= 0:
            msgs.append(f"WARNING: Line '{row['name']}' has no current rating (max_i_ka), so its loading is not computed")
        if off_voltage(kv.get(row["from_node"], 0), row["to_node"]):
            msgs.append(
                f"WARNING: Line '{row['name']}' connects different voltage levels ({row['from_node']}: "
                f"{kv[row['from_node']]:g} kV, {row['to_node']}: {kv[row['to_node']]:g} kV); use a Transformer"
            )
    for row in case.active("Transformer"):
        if row["hv_node"] == row["lv_node"]:
            msgs.append(f"ERROR: Transformer '{row['name']}' connects a bus to itself")
        for side in ("hv", "lv"):
            rated, bus = row[f"vn_{side}_kv"], row[f"{side}_node"]
            if off_voltage(rated, bus):
                msgs.append(
                    f"WARNING: Transformer '{row['name']}' has vn_{side}_kv = {rated:g} kV at the {kv[bus]:g} kV bus "
                    f"'{bus}'; this acts as an off-nominal tap"
                )
        if row["tap_step_degree"] and row["tap_pos"] != row["tap_neutral"]:
            msgs.append(
                f"WARNING: Transformer '{row['name']}' has tap_step_degree; the course model does not use it "
                "(enter the phase shift in shift_degree)"
            )
        if row["vkr_percent"] > row["vk_percent"]:
            msgs.append(f"ERROR: Transformer '{row['name']}' has vkr_percent > vk_percent")
        if not (row["min_tap"] <= row["tap_pos"] <= row["max_tap"]):
            msgs.append(f"WARNING: Transformer '{row['name']}' tap_pos is outside [min_tap, max_tap]")
    for row in case.active("Shunt"):
        if off_voltage(row["nom_u_kv"], row["node"]):
            msgs.append(
                f"WARNING: Shunt '{row['name']}' has nom_u_kv = {row['nom_u_kv']:g} kV at the "
                f"{kv[row['node']]:g} kV bus '{row['node']}'; its power changes with (V / nom_u_kv)^2"
            )
        if row["sections"] > row["maximum_sections"]:
            msgs.append(f"WARNING: Shunt '{row['name']}' has sections > maximum_sections")
    for table in ("Generator", "ExternalGrid"):
        for row in case.active(table):
            for q in ("p_mw", "q_mvar"):
                if row[f"min_{q}"] > row[f"max_{q}"]:
                    msgs.append(f"WARNING: {table} '{row['name']}' has min_{q} > max_{q}")
    for row in case.active("Generator"):
        lo, hi = row["min_p_mw"], row["max_p_mw"]
        if lo < hi and not lo <= row["p_mw"] <= hi:  # lo = hi = 0: limits not given
            msgs.append(f"WARNING: Generator '{row['name']}' has p_mw = {row['p_mw']:g} outside [{lo:g}, {hi:g}]")

    eg, gens = case.active("ExternalGrid"), case.active("Generator")
    solved = case.solved_types()
    chosen_slack = [r for r in t.get("Node", []) if r.get("bus_type") == "slack"]
    slack_left = any(r.get("in_service", True) and solved[r["name"]] == "slack" for r in chosen_slack)
    if not slack_left:
        why = [
            f"'{r['name']}' is out of service" if not r.get("in_service", True)
            else f"every ExternalGrid/Generator at '{r['name']}' is out of service"
            for r in chosen_slack
        ]  # fmt: skip
        msgs.append(NO_SLACK + (f" ({'; '.join(why)})" if why else ""))
    for row in case.active("Node"):
        n, bt = row["name"], row.get("bus_type")
        if bt == "pv" and not case.has_source(n):
            msgs.append(f"WARNING: bus '{n}' is pv but has no Generator or ExternalGrid; it is solved as pq")
        elif bt == "pv" and solved[n] == "pq":
            msgs.append(f"WARNING: the generation at pv bus '{n}' is out of service; the bus is solved as pq")
        elif bt == "slack" and not case.has_source(n):
            msgs.append(f"WARNING: slack bus '{n}' has no ExternalGrid or Generator; it is held at 1.0 pu and 0 degrees")
        elif bt == "slack" and solved[n] == "pq" and slack_left:  # else NO_SLACK says it
            msgs.append(
                f"WARNING: every ExternalGrid/Generator at slack bus '{n}' is out of service, so it cannot be the "
                "slack; the bus is solved as pq"
            )
    for g in eg:
        if solved.get(g["node"]) == "pq" and g["p_mw"] == 0 and g["q_mvar"] == 0:
            msgs.append(
                f"WARNING: ExternalGrid '{g['name']}' is at the pq bus '{g['node']}' with p_mw = q_mvar = 0, so it "
                "supplies nothing. Set the bus to slack, or enter its p_mw and q_mvar"
            )

    # generators at the same bus must agree on the voltage set point
    vset: dict[str, float] = {}
    for g in gens:
        if g["node"] in vset and abs(vset[g["node"]] - g["vm_pu"]) > 1e-9:
            msgs.append(f"WARNING: generators at '{g['node']}' have different vm_pu; the first is used")
        vset.setdefault(g["node"], g["vm_pu"])
    for g in gens:
        if solved.get(g["node"]) == "slack" and any(e["node"] == g["node"] for e in eg):
            msgs.append(
                f"WARNING: Generator '{g['name']}' is at the slack bus; its vm_pu is ignored "
                "(the ExternalGrid set point is used)"
            )
    return msgs
