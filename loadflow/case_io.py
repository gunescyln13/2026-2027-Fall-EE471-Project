"""Reading, writing and validating case files.

The course format (docs/EE471_Case_Data_Format.pdf) stores every table
column-wise:  {"Load": {"id": [0, 1], "node": ["Bus 2", "Bus 3"], ...}}.
Inside the program we keep each table row-wise, as a list of dicts, because
that is what the user interface edits (one dict = one row = one element).
"""

from __future__ import annotations

import copy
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
        ("min_p_mw", "float", 0.0),
        ("max_p_mw", "float", 0.0),
        ("min_q_mvar", "float", 0.0),
        ("max_q_mvar", "float", 0.0),
        ("name", "str", ""),
    ],
    "Generator": [
        ("id", "int", 0),
        ("node", "node", ""),
        ("p_mw", "float", 0.0),
        ("vm_pu", "float", 1.0),
        ("min_p_mw", "float", 0.0),
        ("max_p_mw", "float", 0.0),
        ("min_q_mvar", "float", 0.0),
        ("max_q_mvar", "float", 0.0),
        ("name", "str", ""),
    ],
    "Load": [
        ("id", "int", 0),
        ("node", "node", ""),
        ("p_mw", "float", 0.0),
        ("q_mvar", "float", 0.0),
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


class CaseError(Exception):
    """Raised when a case file cannot be read or is inconsistent."""


def field_type(table: str, name: str) -> str:
    for fname, ftype, _ in INPUT_SCHEMA.get(table, []):
        if fname == name:
            return ftype
    return "str"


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
        f = float(value)
        if not f.is_integer():
            raise ValueError(f"'{value}' is not an integer")
        return int(f)
    if ftype == "float":
        f = float(value)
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
        return copy.deepcopy(self)

    # -- editing helpers used by the GUI and the studies ------------------
    def new_row(self, table: str) -> dict:
        """Return a new row for `table` filled with defaults, unique id/name."""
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
        names = self.node_names()
        for fname, ftype, _ in INPUT_SCHEMA[table]:
            if ftype == "node" and names:
                row[fname] = names[0]
        if table == "Transformer" and len(names) > 1:
            row["lv_node"] = names[1]
        if table == "Line" and len(names) > 1:
            row["to_node"] = names[1]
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

    def references_to(self, node: str) -> list[str]:
        """List elements that are connected to bus `node`."""
        out = []
        for table, schema in INPUT_SCHEMA.items():
            node_fields = [f for f, t, _ in schema if t == "node"]
            for row in self.tables.get(table, []):
                if any(row.get(f) == node for f in node_fields):
                    out.append(f"{table} '{row.get('name', row.get('id'))}'")
        return out

    def update_bus_types(self) -> None:
        """Make Node.bus_type consistent with the connected elements.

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
    problems = validate_case(case)
    errors = [p for p in problems if p.startswith("ERROR")]
    if errors:
        raise CaseError("\n".join(errors))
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
    try:
        if case.base_mva <= 0:
            msgs.append("ERROR: Network.base_mva must be positive")
        if case.f_hz <= 0:
            msgs.append("ERROR: Network.f_hz must be positive")
    except (KeyError, TypeError, ValueError):
        msgs.append("ERROR: Network.base_mva / f_hz missing")

    names = case.node_names()
    seen = set()
    for n in names:
        if n in seen:
            msgs.append(f"ERROR: duplicate bus name '{n}'")
        seen.add(n)
    for row in t.get("Node", []):
        if float(row.get("base_kv", 0)) <= 0:
            msgs.append(f"ERROR: bus '{row['name']}' has base_kv <= 0")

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

    for row in t.get("Line", []):
        if row["from_node"] == row["to_node"]:
            msgs.append(f"ERROR: Line '{row['name']}' connects a bus to itself")
        z = abs(complex(row["r_ohm_per_km"], row["x_ohm_per_km"])) * row["length_km"]
        if row.get("in_service", True) and z == 0:
            msgs.append(f"ERROR: Line '{row['name']}' has zero impedance")
    for row in t.get("Transformer", []):
        if row["hv_node"] == row["lv_node"]:
            msgs.append(f"ERROR: Transformer '{row['name']}' connects a bus to itself")
        if row.get("in_service", True) and (row["vk_percent"] <= 0 or row["sn_mva"] <= 0):
            msgs.append(f"ERROR: Transformer '{row['name']}' needs vk_percent > 0 and sn_mva > 0")
        if row["vkr_percent"] > row["vk_percent"]:
            msgs.append(f"ERROR: Transformer '{row['name']}' has vkr_percent > vk_percent")
        if not (row["min_tap"] <= row["tap_pos"] <= row["max_tap"]):
            msgs.append(f"WARNING: Transformer '{row['name']}' tap_pos is outside [min_tap, max_tap]")
    for row in t.get("Shunt", []):
        if row["nom_u_kv"] <= 0:
            msgs.append(f"ERROR: Shunt '{row['name']}' has nom_u_kv <= 0")

    eg = t.get("ExternalGrid", [])
    if len(eg) == 0:
        msgs.append("ERROR: no ExternalGrid (slack bus) in the case")
    elif len(eg) > 1:
        msgs.append("ERROR: more than one ExternalGrid; this tool supports a single slack bus")

    # generators at the same bus must agree on the voltage set point
    vset: dict[str, float] = {}
    for g in t.get("Generator", []):
        if g["node"] in vset and abs(vset[g["node"]] - g["vm_pu"]) > 1e-9:
            msgs.append(f"WARNING: generators at '{g['node']}' have different vm_pu; the first is used")
        vset.setdefault(g["node"], g["vm_pu"])
    for g in t.get("Generator", []):
        if eg and g["node"] == eg[0]["node"]:
            msgs.append(
                f"WARNING: Generator '{g['name']}' is at the slack bus; its vm_pu is ignored "
                "(the ExternalGrid set point is used)"
            )
    return msgs
