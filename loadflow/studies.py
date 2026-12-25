"""Studies built on top of the load flow: scaling, N-1 contingency, loadability.

These are meant for quickly analysing an unknown case (final evaluation).
"""

from __future__ import annotations

import math
import statistics
import time
from dataclasses import replace
from typing import Callable

from .case_io import Case, CaseError
from .analysis import METHODS, SolverOptions, run_load_flow
from .network import build_network


def scaled_case(case: Case, load_factor: float = 1.0, gen_factor: float = 1.0) -> Case:
    """Copy of `case` with all loads (P and Q) and generator P scaled."""
    c = case.copy()
    for ld in c.tables["Load"]:
        ld["p_mw"] *= load_factor
        ld["q_mvar"] *= load_factor
    for g in c.tables["Generator"] + c.tables["ExternalGrid"]:
        g["p_mw"] *= gen_factor
    c.modified = True
    return c


TIMED = [  # name, method, only non-zero Jacobian elements
    (METHODS["nr"], "nr", True),
    ("Newton-Raphson, full Jacobian", "nr", False),
    (METHODS["fdlf"], "fdlf", True),
    (METHODS["dc"], "dc", True),
]


def timing_analysis(
    case: Case,
    options: SolverOptions,
    progress: Callable[[int, int], bool] | None = None,
    max_runs: int = 15,
    max_seconds: float = 1.5,
) -> list[dict]:
    """Compare the calculation time of the methods on the same case.

    Every method is run several times (until `max_runs` or `max_seconds`) and
    the medians are returned, because a single run is disturbed by the other
    programs on the computer.  The first run is a warm-up and is not counted.
    """
    out = []
    for k, (name, method, sparse) in enumerate(TIMED):
        # the settings of the user, but another method keeps its own iteration limit
        limit = options.max_iter if method == options.method else SolverOptions.default_max_iter(method)
        init = "flat" if options.init == "previous" else options.init
        opt = replace(options, method=method, sparse=sparse, max_iter=limit, init=init)
        rec = {"method": name, "converged": False, "iterations": 0, "total_ms": math.nan, "model_ms": math.nan,
               "solver_ms": math.nan, "jacobian_ms": math.nan, "linear_solve_ms": math.nan, "results_ms": math.nan,
               "runs": 0, "note": ""}  # fmt: skip
        try:
            run_load_flow(case, opt)
            runs, end = [], time.perf_counter() + max_seconds
            while not runs or (len(runs) < max_runs and time.perf_counter() < end):
                r = run_load_flow(case, opt)
                runs.append(r.times_ms)
        except CaseError as exc:  # the method cannot be used for this case
            rec["note"] = str(exc).splitlines()[0]
        else:
            t = {key: statistics.median(x[key] for x in runs) for key in runs[0]}
            rec.update(converged=r.converged, iterations=r.iterations, runs=len(runs), model_ms=t["model"],
                       solver_ms=t["solver"], results_ms=t["results"])  # fmt: skip
            rec["total_ms"] = statistics.median(x["model"] + x["solver"] + x["results"] for x in runs)
            if method == "nr":
                rec["jacobian_ms"], rec["linear_solve_ms"] = t["jacobian"], t["linear"]
            if not r.converged:
                rec["note"] = r.message
        out.append(rec)
        if progress and progress(k + 1, len(TIMED)) is False:
            break
    return out


def contingency_n1(
    case: Case,
    options: SolverOptions,
    progress: Callable[[int, int], bool] | None = None,
) -> list[dict]:
    """Take every in-service line and transformer out, one at a time.

    `progress(done, total)` is called after each run; if it returns False the
    study stops (used by the Cancel button in the GUI).
    Returns one dict per contingency, sorted with the worst cases first:
    1. the load flow does not converge,
    2. buses are cut off from every slack bus (most lost load first),
    3. the others, by number of violations and then by lowest voltage.
    """
    # buses already cut off before any outage are not the outage's fault
    base = build_network(case)
    already_isolated = set(base.isolated)
    # only branches that are part of the solution: the others are already out
    items = [("Line" if b.kind == "line" else "Transformer", b.row) for b in base.branches]
    out = []
    for k, (table, i) in enumerate(items):
        c = case.copy()
        row = c.tables[table][i]
        row["in_service"] = False
        rec = {"element": table, "name": row["name"], "converged": False, "iterations": 0, "isolated_buses": 0, "lost_load_mw": 0.0,
               "vm_min_pu": math.nan, "vm_min_bus": "", "vm_max_pu": math.nan, "vm_max_bus": "",
               "max_loading_percent": math.nan, "max_loading_element": "", "voltage_violations": 0,
               "overloads": 0, "p_loss_mw": math.nan, "q_loss_mvar": math.nan, "note": ""}  # fmt: skip
        try:
            r = run_load_flow(c, options)
            s = r.summary
            rec["converged"] = r.converged
            rec["iterations"] = r.iterations
            cut_off = set(r.network.isolated) - already_isolated
            rec["isolated_buses"] = len(cut_off)
            rec["lost_load_mw"] = float(sum(ld["p_mw"] for ld in case.active("Load") if ld["node"] in cut_off))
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
            return (0, 0, 0, 0)
        violations = r["voltage_violations"] + r["overloads"]
        if r["isolated_buses"]:
            return (1, -r["lost_load_mw"], -violations, r["vm_min_pu"])
        return (2, 0, -violations, r["vm_min_pu"])

    out.sort(key=severity)
    return out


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
    Returns {"factor", "load_mw", "vm_min_pu", "vm_min_bus", "curve": [(factor, vm_min)]}.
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
                "curve": curve, "load_mw": best.summary["load_p_mw"],
                "note": f"converges up to the search limit {max_factor}"}  # fmt: skip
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
            "curve": curve, "load_mw": best.summary["load_p_mw"], "note": ""}  # fmt: skip
