"""Studies built on top of the load flow: scaling, N-1 contingency, loadability.

These are meant for quickly analysing an unknown case (final evaluation).
"""

from __future__ import annotations

import math
from typing import Callable

from .case_io import Case
from .analysis import SolverOptions, run_load_flow


def scaled_case(case: Case, load_factor: float = 1.0, gen_factor: float = 1.0) -> Case:
    """Copy of `case` with all loads (P and Q) and generator P scaled."""
    c = case.copy()
    for ld in c.tables["Load"]:
        ld["p_mw"] *= load_factor
        ld["q_mvar"] *= load_factor
    for g in c.tables["Generator"]:
        g["p_mw"] *= gen_factor
    c.modified = True
    return c


def contingency_n1(
    case: Case,
    options: SolverOptions,
    progress: Callable[[int, int], bool] | None = None,
) -> list[dict]:
    """Take every in-service line and transformer out, one at a time.

    `progress(done, total)` is called after each run; if it returns False the
    study stops (used by the Cancel button in the GUI).
    Returns one dict per contingency, sorted with the worst cases first.
    """
    items = [("Line", i) for i, r in enumerate(case.tables["Line"]) if r.get("in_service", True)]
    items += [("Transformer", i) for i, r in enumerate(case.tables["Transformer"]) if r.get("in_service", True)]
    out = []
    for k, (table, i) in enumerate(items):
        c = case.copy()
        row = c.tables[table][i]
        row["in_service"] = False
        rec = {"element": table, "name": row["name"], "converged": False, "iterations": 0, "isolated_buses": 0,
               "vm_min_pu": math.nan, "vm_min_bus": "", "vm_max_pu": math.nan, "vm_max_bus": "",
               "max_loading_percent": math.nan, "max_loading_element": "", "voltage_violations": 0,
               "overloads": 0, "p_loss_mw": math.nan, "q_loss_mvar": math.nan, "note": ""}  # fmt: skip
        try:
            r = run_load_flow(c, options)
            s = r.summary
            rec["converged"] = r.converged
            rec["iterations"] = r.iterations
            rec["isolated_buses"] = len([n for n in r.network.isolated if _bus_in_service(case, n)])
            if r.converged:
                rec["vm_min_pu"], rec["vm_min_bus"] = s["vm_min"]
                rec["vm_max_pu"], rec["vm_max_bus"] = s["vm_max"]
                rec["voltage_violations"] = len(s["voltage_violations"])
                rec["overloads"] = len(s["overloads"])
                rec["p_loss_mw"] = s["p_loss_mw"]
                rec["q_loss_mvar"] = s["q_loss_mvar"]
                worst = _worst_loading(c, r.tables)
                rec["max_loading_percent"], rec["max_loading_element"] = worst
            else:
                rec["note"] = r.message
        except Exception as exc:  # an invalid network after removal
            rec["note"] = str(exc).splitlines()[0]
        out.append(rec)
        if progress and progress(k + 1, len(items)) is False:
            break

    def severity(r):
        if not r["converged"]:
            return (0, 0, 0)
        return (1, -(r["voltage_violations"] + r["overloads"]), r["vm_min_pu"])

    out.sort(key=severity)
    return out


def _bus_in_service(case: Case, name: str) -> bool:
    return any(r["name"] == name and r.get("in_service", True) for r in case.tables["Node"])


def _worst_loading(case: Case, tables: dict) -> tuple[float, str]:
    best = (0.0, "")
    for ln, r in zip(case.tables["Line"], tables["Result_Line"]):
        if r["loading_percent"] > best[0]:
            best = (r["loading_percent"], f"Line '{ln['name']}'")
    for tr, r in zip(case.tables["Transformer"], tables["Result_Transformer"]):
        if r["loading_percent"] > best[0]:
            best = (r["loading_percent"], f"Transformer '{tr['name']}'")
    return best


def max_loadability(
    case: Case,
    options: SolverOptions,
    step: float = 0.1,
    max_factor: float = 10.0,
    tol: float = 1e-3,
    scale_generation: bool = True,
) -> dict:
    """Largest uniform load scaling factor for which the load flow still converges.

    All loads (and, if scale_generation, generator P) are multiplied by the
    factor; the slack takes the remaining imbalance.  The factor is first
    increased in steps of `step`, then refined by bisection to `tol`.
    Returns {"factor", "vm_min_pu", "vm_min_bus", "curve": [(factor, vm_min)]}.
    """
    opt = SolverOptions(**{**options.__dict__, "init": "previous"})
    curve = []
    prev = None

    def solve(f):
        nonlocal prev
        r = run_load_flow(scaled_case(case, f, f if scale_generation else 1.0), opt, prev)
        if r.converged:
            prev = r
        return r

    lo = 1.0
    r = solve(lo)
    if not r.converged:
        return {"factor": math.nan, "vm_min_pu": math.nan, "vm_min_bus": "", "curve": [],
                "note": "the base case does not converge"}  # fmt: skip
    curve.append((lo, r.summary["vm_min"][0]))
    best = r
    hi = None
    f = lo
    while f < max_factor:
        f = round(f + step, 10)
        r = solve(f)
        if not r.converged:
            hi = f
            break
        lo, best = f, r
        curve.append((f, r.summary["vm_min"][0]))
    if hi is None:
        return {"factor": lo, "vm_min_pu": best.summary["vm_min"][0], "vm_min_bus": best.summary["vm_min"][1],
                "curve": curve, "note": f"converges up to the search limit {max_factor}"}  # fmt: skip
    while hi - lo > tol:
        mid = (lo + hi) / 2
        r = solve(mid)
        if r.converged:
            lo, best = mid, r
            curve.append((mid, r.summary["vm_min"][0]))
        else:
            hi = mid
    curve.sort()
    return {"factor": lo, "vm_min_pu": best.summary["vm_min"][0], "vm_min_bus": best.summary["vm_min"][1],
            "curve": curve, "note": ""}  # fmt: skip
