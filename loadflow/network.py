"""Per-unit network model and bus admittance matrix (Ybus).

Every branch (line or transformer) is reduced to one common model:

        from bus                                     to bus
          o--[ ideal t:1 ]--+---[ y_s ]---+---------o
                            |             |
                          y_sh_f        y_sh_t
                            |             |
                           ---           ---

i.e. an ideal transformer with complex ratio t on the from side followed by
a pi-circuit.  For a line t = 1 and y_sh_f = y_sh_t = Y/2.  For a
transformer the from side is the HV side and the pi-circuit comes from the
T-equivalent of the data format (star-delta transformation).

Writing the currents into the branch at both ends:
    I_f = (y_s + y_sh_f) / |t|^2 * V_f  -  y_s / conj(t) * V_t
    I_t = -y_s / t * V_f                +  (y_s + y_sh_t) * V_t
so the four 2x2 entries Yff, Yft, Ytf, Ytt are added into Ybus.
All quantities are per unit on S_base = base_mva and the bus base_kv.
"""

from __future__ import annotations

import cmath
import math
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from .case_io import Case, CaseError, validate_case

SLACK, PV, PQ = "slack", "pv", "pq"


@dataclass
class Branch:
    kind: str  # "line" or "trafo"
    row: int  # index of the row in the case table
    f: int  # from bus (HV bus for a transformer), internal index
    t: int  # to bus (LV bus for a transformer)
    ys: complex  # series admittance of the pi-circuit
    ysh_f: complex  # shunt admittance at the from end (after the ideal trafo)
    ysh_t: complex  # shunt admittance at the to end
    tap: complex = 1.0 + 0.0j  # complex ratio t of the ideal transformer

    @property
    def shift(self) -> float:
        """Phase shift (rad): without current, the angle at t is the angle at f minus this."""
        return cmath.phase(self.tap)


@dataclass
class Network:
    base_mva: float
    f_hz: float
    bus_names: list[str]  # connected, in-service buses (internal order)
    base_kv: np.ndarray
    bus_type: list[str]
    slack: np.ndarray  # one or more slack buses
    pv: np.ndarray
    pq: np.ndarray
    v_set: np.ndarray  # voltage magnitude set point (slack and PV buses)
    va_ref: np.ndarray  # radians: own angle at a slack bus, elsewhere the angle of the slack that feeds it
    p_gen: np.ndarray  # scheduled generation (pu), excluding the slack's own P
    q_gen: np.ndarray  # scheduled reactive generation at pq buses (pu)
    p_load: np.ndarray  # pu
    q_load: np.ndarray  # pu
    y_shunt: np.ndarray  # shunt admittance to ground at each bus (pu)
    q_min: np.ndarray  # sum of generator Q limits at each bus (pu)
    q_max: np.ndarray
    branches: list[Branch]
    Ybus: np.ndarray
    Yf: np.ndarray  # I_from = Yf @ V
    Yt: np.ndarray  # I_to   = Yt @ V
    isolated: list[str] = field(default_factory=list)  # buses left out
    warnings: list[str] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.bus_names)

    @property
    def index(self) -> dict[str, int]:
        return {name: i for i, name in enumerate(self.bus_names)}

    @property
    def p_spec(self) -> np.ndarray:
        """Scheduled net injection P = generation - load (pu)."""
        return self.p_gen - self.p_load

    @property
    def q_spec(self) -> np.ndarray:
        return self.q_gen - self.q_load


# ---------------------------------------------------------------------------
# Element models
# ---------------------------------------------------------------------------


def line_model(row: dict, kv: float, base_mva: float, f_hz: float) -> tuple[complex, complex]:
    """Return (y_series, y_shunt_total) in pu for a line (data format 2.7)."""
    z_base = kv**2 / base_mva  # ohm
    L = row["length_km"]
    z_ohm = complex(row["r_ohm_per_km"], row["x_ohm_per_km"]) * L
    y_siemens = complex(row["g_us_per_km"] * 1e-6, 2 * math.pi * f_hz * row["c_nf_per_km"] * 1e-9) * L
    z_pu = z_ohm / z_base
    y_pu = y_siemens * z_base
    return 1.0 / z_pu, y_pu


def transformer_model(row: dict, kv_hv: float, kv_lv: float, base_mva: float) -> tuple[complex, complex, complex]:
    """Return (y_series, y_shunt_each_end, t) in pu for a transformer (data format 2.8).

    The T-circuit (z_k/2 - Y_m - z_k/2) is turned into a pi-circuit with a
    star-delta transformation; when Y_m = 0 it is just the series z_k.
    """
    sn = row["sn_mva"]
    vn_lv = row["vn_lv_kv"]
    # series short-circuit impedance, referred to the LV side, system base
    ratio_lv = (vn_lv / kv_lv) ** 2
    z_k = row["vk_percent"] / 100 * (base_mva / sn) * ratio_lv
    r_k = row["vkr_percent"] / 100 * (base_mva / sn) * ratio_lv
    x_k = math.sqrt(max(z_k**2 - r_k**2, 0.0))
    zk = complex(r_k, x_k)

    # magnetizing admittance (always inductive: use |i0_percent|)
    y_m = abs(row["i0_percent"]) / 100 * (sn / base_mva) / ratio_lv
    g_m = row["pfe_kw"] / 1000 / base_mva / ratio_lv
    b_m = math.sqrt(max(y_m**2 - g_m**2, 0.0))
    Ym = complex(g_m, -b_m)

    if Ym == 0:
        z_series, y_sh = zk, 0j
    else:
        z_a = zk / 2
        z_m = 1 / Ym
        z_series = (z_a**2 + 2 * z_a * z_m) / z_m
        y_sh = 1 / (z_a + 2 * z_m)

    # off-nominal turns ratio: tap position + rated/base voltage mismatch
    n_tap = 1 + (row["tap_pos"] - row["tap_neutral"]) * row["tap_step_percent"] / 100
    v_r_hv = row["vn_hv_kv"] * (n_tap if row["tap_side"] == "hv" else 1.0)
    v_r_lv = row["vn_lv_kv"] * (n_tap if row["tap_side"] == "lv" else 1.0)
    t_mag = (v_r_hv / kv_hv) / (v_r_lv / kv_lv)
    t = t_mag * cmath.exp(1j * math.radians(row["shift_degree"]))
    return 1 / z_series, y_sh, t


def shunt_admittance(row: dict, kv_bus: float, base_mva: float) -> complex:
    """Shunt admittance in pu (data format 2.6).

    S = sections*(p + jq) is consumed at V = nom_u_kv.  For a constant
    admittance S = |V|^2 * conj(Y), so Y = conj(S) / |V|^2 (both in pu).
    """
    s_pu = row["sections"] * complex(row["p_mw"], row["q_mvar"]) / base_mva
    v_nom_pu = row["nom_u_kv"] / kv_bus
    return s_pu.conjugate() / v_nom_pu**2


def branch_matrices(br: Branch) -> tuple[complex, complex, complex, complex]:
    """The 2x2 admittance entries (Yff, Yft, Ytf, Ytt) of one branch."""
    t = br.tap
    yff = (br.ys + br.ysh_f) / abs(t) ** 2
    yft = -br.ys / t.conjugate()
    ytf = -br.ys / t
    ytt = br.ys + br.ysh_t
    return yff, yft, ytf, ytt


# ---------------------------------------------------------------------------
# Building the network
# ---------------------------------------------------------------------------


def _in_service(row: dict) -> bool:
    return bool(row.get("in_service", True))


def connected_buses(case: Case) -> tuple[dict[str, str], list[str]]:
    """Follow the in-service branches from every in-service slack bus.

    Returns {bus: slack bus that feeds it} and the slack buses that turned out
    to be in the same connected network as an earlier one.
    """
    adj: dict[str, list[str]] = {r["name"]: [] for r in case.active("Node")}
    for table, a, b in (("Line", "from_node", "to_node"), ("Transformer", "hv_node", "lv_node")):
        for r in case.active(table):
            if r[a] in adj and r[b] in adj:
                adj[r[a]].append(r[b])
                adj[r[b]].append(r[a])
    reached: dict[str, str] = {}
    parallel = []
    for sl, bt in case.solved_types().items():
        if bt != SLACK or sl not in adj:
            continue
        if sl in reached:
            parallel.append(sl)
            continue
        reached[sl] = sl
        queue = deque([sl])
        while queue:
            for nb in adj[queue.popleft()]:
                if nb not in reached:
                    reached[nb] = sl
                    queue.append(nb)
    return reached, parallel


def supply_warnings(case: Case, reached: dict[str, str], parallel: list[str]) -> list[str]:
    """Messages about parallel slack buses and buses without supply."""
    out = [
        f"WARNING: slack buses '{reached[sl]}' and '{sl}' are in the same connected network. Both hold their "
        "voltage and angle, so the power each one supplies depends on their set points"
        for sl in parallel
    ]
    lost = [r["name"] for r in case.active("Node") if r["name"] not in reached]
    if lost and reached:
        out.append(
            "WARNING: buses not connected to a slack bus are left out of the analysis (choose a slack bus in "
            "that part to solve it too): " + ", ".join(lost)
        )
    return out


def check_case(case: Case) -> list[str]:
    """All messages the user should see before a run: data and connectivity."""
    return validate_case(case) + supply_warnings(case, *connected_buses(case))


def build_network(case: Case) -> Network:
    """Convert a case into the per-unit network model used by the solvers."""
    problems = validate_case(case)
    errors = [p for p in problems if p.startswith("ERROR")]
    if errors:
        raise CaseError("\n".join(errors))
    warnings = [p for p in problems if p.startswith("WARNING")]

    T = case.tables
    base_mva, f_hz = case.base_mva, case.f_hz
    kv_of = {r["name"]: float(r["base_kv"]) for r in T["Node"]}
    live_nodes = [r["name"] for r in T["Node"] if _in_service(r)]

    # Keep only the buses that a slack bus feeds.  Separate islands are solved
    # together, each with its own slack bus.  A line or transformer carries no
    # current when it, or the bus at either end, is out of service.
    reached, parallel = connected_buses(case)
    warnings += supply_warnings(case, reached, parallel)
    bus_names = [n for n in live_nodes if n in reached]
    isolated = [r["name"] for r in T["Node"] if r["name"] not in reached]
    idx = {n: i for i, n in enumerate(bus_names)}
    n = len(bus_names)
    base_kv = np.array([kv_of[b] for b in bus_names])

    # --- bus types and injections ------------------------------------------
    # The type is the one chosen in the Node table (see Case.solved_types for
    # the exceptions).  The set points come from the in-service elements at the bus:
    #   slack: V and angle of the ExternalGrid, else V of the Generator at 0 deg
    #   pv:    V of the Generator, else V of the ExternalGrid
    solved = case.solved_types()
    bus_type = [solved[b] for b in bus_names]
    v_set = np.ones(n)
    va_own = np.zeros(n)
    p_gen = np.zeros(n)
    q_gen = np.zeros(n)
    q_min = np.zeros(n)
    q_max = np.zeros(n)
    has_gen = np.zeros(n, dtype=bool)
    has_grid = np.zeros(n, dtype=bool)
    for table, seen in (("Generator", has_gen), ("ExternalGrid", has_grid)):
        for g in case.active(table):
            k = idx.get(g["node"])
            if k is None:
                continue
            p_gen[k] += g["p_mw"] / base_mva
            if bus_type[k] == PQ:
                q_gen[k] += g["q_mvar"] / base_mva
            q_min[k] += g["min_q_mvar"] / base_mva
            q_max[k] += g["max_q_mvar"] / base_mva
            grid_at_slack = table == "ExternalGrid" and bus_type[k] == SLACK
            if not seen[k] and (table == "Generator" or grid_at_slack or not has_gen[k]):
                v_set[k] = g["vm_pu"]
            if not seen[k] and grid_at_slack:
                va_own[k] = math.radians(g["va_degree"])
            seen[k] = True
    va_ref = np.array([va_own[k] if bus_type[k] == SLACK else va_own[idx[reached[b]]] for k, b in enumerate(bus_names)])

    p_load = np.zeros(n)
    q_load = np.zeros(n)
    for ld in case.active("Load"):
        k = idx.get(ld["node"])
        if k is not None:
            p_load[k] += ld["p_mw"] / base_mva
            q_load[k] += ld["q_mvar"] / base_mva

    y_shunt = np.zeros(n, dtype=complex)
    for sh in case.active("Shunt"):
        k = idx.get(sh["node"])
        if k is not None:
            y_shunt[k] += shunt_admittance(sh, base_kv[k], base_mva)

    # --- branches ---------------------------------------------------------
    branches: list[Branch] = []
    for i, r in enumerate(T["Line"]):
        if not _in_service(r):
            continue
        f, t = idx.get(r["from_node"]), idx.get(r["to_node"])
        if f is None or t is None:
            continue
        ys, ysh = line_model(r, base_kv[f], base_mva, f_hz)
        branches.append(Branch("line", i, f, t, ys, ysh / 2, ysh / 2))
    for i, r in enumerate(T["Transformer"]):
        if not _in_service(r):
            continue
        f, t = idx.get(r["hv_node"]), idx.get(r["lv_node"])
        if f is None or t is None:
            continue
        ys, ysh, tap = transformer_model(r, base_kv[f], base_kv[t], base_mva)
        branches.append(Branch("trafo", i, f, t, ys, ysh, ysh, tap))

    Ybus, Yf, Yt = make_ybus(n, branches, y_shunt)

    return Network(
        base_mva=base_mva,
        f_hz=f_hz,
        bus_names=bus_names,
        base_kv=base_kv,
        bus_type=bus_type,
        slack=np.array([i for i in range(n) if bus_type[i] == SLACK], dtype=int),
        pv=np.array([i for i in range(n) if bus_type[i] == PV], dtype=int),
        pq=np.array([i for i in range(n) if bus_type[i] == PQ], dtype=int),
        v_set=v_set,
        va_ref=va_ref,
        p_gen=p_gen,
        q_gen=q_gen,
        p_load=p_load,
        q_load=q_load,
        y_shunt=y_shunt,
        q_min=q_min,
        q_max=q_max,
        branches=branches,
        Ybus=Ybus,
        Yf=Yf,
        Yt=Yt,
        isolated=isolated,
        warnings=warnings,
    )


def make_ybus(n: int, branches: list[Branch], y_shunt: np.ndarray):
    """Assemble Ybus (n x n) and the branch matrices Yf, Yt (m x n)."""
    m = len(branches)
    Ybus = np.zeros((n, n), dtype=complex)
    Yf = np.zeros((m, n), dtype=complex)
    Yt = np.zeros((m, n), dtype=complex)
    for k, br in enumerate(branches):
        yff, yft, ytf, ytt = branch_matrices(br)
        f, t = br.f, br.t
        Ybus[f, f] += yff
        Ybus[f, t] += yft
        Ybus[t, f] += ytf
        Ybus[t, t] += ytt
        Yf[k, f], Yf[k, t] = yff, yft
        Yt[k, f], Yt[k, t] = ytf, ytt
    Ybus[np.diag_indices(n)] += y_shunt
    return Ybus, Yf, Yt
