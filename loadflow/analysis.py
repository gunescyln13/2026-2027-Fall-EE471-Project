"""One-call entry point: case + options -> load flow result."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from .case_io import Case, CaseError
from .network import Network, build_network
from .results import compute_results, summarize
from . import solvers

METHODS = {
    "nr": "Newton-Raphson (polar)",
    "fdlf": "Fast Decoupled (XB)",
    "dc": "DC load flow (approximate)",
}


INIT_MODES = {
    "flat": "Flat start (|V| = 1 pu, slack angle)",
    "dc": "DC load flow angles",
    "previous": "Previous solution (warm start)",
}


@dataclass
class SolverOptions:
    method: str = "nr"
    tolerance: float = 1e-8  # max |power mismatch| in pu (1e-8 pu = 1e-6 MW at 100 MVA)
    max_iter: int = 20
    init: str = "flat"  # starting point, one of INIT_MODES
    enforce_q_limits: bool = False  # the reference results do NOT enforce Q limits
    max_q_loops: int = 100  # outer loops for PV -> PQ switching (one bus per loop)
    sparse: bool = True  # Newton-Raphson: compute only the non-zero Jacobian elements

    @staticmethod
    def default_max_iter(method: str) -> int:
        return {"nr": 20, "fdlf": 100, "dc": 1}[method]


@dataclass
class LoadFlowResult:
    method: str
    options: SolverOptions
    converged: bool
    iterations: int
    history: list[float]
    message: str
    time_s: float
    network: Network
    V: np.ndarray
    tables: dict[str, list[dict]]  # Result_* tables; empty if not converged
    summary: dict  # empty if not converged
    warnings: list[str] = field(default_factory=list)
    switched_to_pq: list[tuple[str, str, float]] = field(default_factory=list)  # (bus, "max"/"min", Q MVAR)
    hints: list[str] = field(default_factory=list)  # what to try when it did not converge
    # "model", "solver" (of which "jacobian" and "linear", Newton-Raphson only), "results"
    times_ms: dict[str, float] = field(default_factory=dict)


def starting_voltage(net: Network, opt: SolverOptions, previous: "LoadFlowResult | None") -> np.ndarray:
    V0 = solvers.initial_voltage(net)
    if opt.init == "dc":
        # angles from the DC load flow, magnitudes as in a flat start
        try:
            Va = np.angle(solvers.dc_load_flow(net).V)
            V0 = np.abs(V0) * np.exp(1j * Va)
        except solvers.SolverError:
            pass
    elif opt.init == "previous" and previous is not None and previous.converged:
        old = dict(zip(previous.network.bus_names, previous.V))
        fixed = set(np.r_[net.slack, net.pv].tolist())
        for i, name in enumerate(net.bus_names):
            if name in old and np.isfinite(old[name]):
                v = old[name]
                # keep the set-point magnitude at slack / PV buses
                V0[i] = (abs(V0[i]) if i in fixed else abs(v)) * np.exp(1j * np.angle(v))
        V0[net.slack] = net.v_set[net.slack] * np.exp(1j * net.va_ref[net.slack])
    return V0


def run_load_flow(case: Case, options: SolverOptions | None = None, previous: "LoadFlowResult | None" = None) -> LoadFlowResult:
    """Solve the load flow of `case` with the chosen method and options.

    `previous` is only used when options.init == "previous" (warm start).
    """
    opt = options or SolverOptions()
    if opt.method not in METHODS:
        raise ValueError(f"unknown method '{opt.method}'")
    t_start = time.perf_counter()
    net = build_network(case)
    t_model = time.perf_counter() - t_start
    t_jac = t_lin = 0.0
    warnings = list(net.warnings)
    if opt.method != "nr":  # both methods divide by the branch reactance
        table = {"line": "Line", "trafo": "Transformer"}
        no_x = [case.tables[table[b.kind]][b.row]["name"] for b in net.branches if abs((1 / b.ys).imag) < 1e-12]
        if no_x:
            raise CaseError(
                f"{METHODS[opt.method]} cannot be used: zero reactance in {', '.join(no_x[:10])}. "
                "Enter a reactance or use Newton-Raphson."
            )

    if opt.method == "dc":
        res = solvers.dc_load_flow(net)
        history, iterations, switched = res.history, res.iterations, []
    else:
        V0 = starting_voltage(net, opt, previous)
        pv, pq = net.pv.copy(), net.pq.copy()
        q_spec = net.q_spec.copy()
        history: list[float] = []
        iterations = 0
        total_time = 0.0
        switched = []
        for _ in range(opt.max_q_loops + 1):
            res = _solve(opt, net, V0, pv, pq, q_spec)
            history += res.history
            iterations += res.iterations
            total_time += res.time_s
            t_jac += res.jacobian_s
            t_lin += res.linear_s
            if not (res.converged and opt.enforce_q_limits and len(pv)):
                break
            # Q-limit check: generator Q at a PV bus = Q injected + Q load.
            # Only the worst violation is switched per loop (PV -> PQ with Q
            # fixed at the limit); this is more robust than switching all
            # violating buses at once.
            S = solvers.power_injection(net.Ybus, res.V)
            q_gen = S.imag[pv] + net.q_load[pv]
            excess = np.maximum(q_gen - net.q_max[pv], net.q_min[pv] - q_gen)
            if excess.max() <= 1e-9:
                break
            i = int(np.argmax(excess))
            bus = pv[i]
            at_max = q_gen[i] > net.q_max[bus]
            limit = net.q_max[bus] if at_max else net.q_min[bus]
            q_spec[bus] = limit - net.q_load[bus]
            switched.append((net.bus_names[bus], "max" if at_max else "min", limit * net.base_mva))
            pq = np.sort(np.r_[pq, bus])
            pv = np.delete(pv, i)
            V0 = res.V  # warm start from the last solution
        res.time_s = total_time
        if switched:
            warnings.append(
                f"INFO: {len(switched)} PV bus(es) switched to PQ at a Q limit: "
                + ", ".join(f"{b} ({s} {q:.2f} MVAR)" for b, s, q in switched)
            )
            if not res.converged:
                warnings.append(
                    "WARNING: with Q limits enforced the load flow did not converge. The generators cannot "
                    "hold the voltages within their reactive limits; the system may have no solution "
                    "(voltage collapse). Try without Q limits or add reactive support."
                )

    if opt.init == "previous" and opt.method != "dc" and (previous is None or not previous.converged):
        warnings.append("INFO: there is no previous solution yet; a flat start was used")
    tables, summary, hints = {}, {}, []
    t_start = time.perf_counter()
    if res.converged:
        tables = compute_results(case, net, res.V, dc=(opt.method == "dc"))
        summary = summarize(case, tables)
        v, bus = summary["vm_min"]
        if v < 0.7:
            warnings.append(
                f"WARNING: the voltage at {bus} is only {v:.3f} pu. The solution converged, but it is not a normal "
                "operating point (heavy overload, or the low-voltage solution of the equations). Check it with another "
                "start (DC load flow angles) or with the fast decoupled method"
            )
    else:
        # the last iterate is not a solution, so no result is computed from it
        hints = advice(opt, net, res, history, pq, q_spec if opt.method != "dc" else None)
    t_results = time.perf_counter() - t_start
    return LoadFlowResult(
        method=opt.method,
        options=opt,
        converged=res.converged,
        iterations=iterations,
        history=history,
        message=res.message,
        time_s=res.time_s,
        network=net,
        V=res.V,
        tables=tables,
        summary=summary,
        warnings=warnings,
        switched_to_pq=switched,
        hints=hints,
        times_ms={
            "model": t_model * 1e3,
            "solver": res.time_s * 1e3,
            "jacobian": t_jac * 1e3,
            "linear": t_lin * 1e3,
            "results": t_results * 1e3,
        },
    )


def advice(opt: SolverOptions, net: Network, res: solvers.SolveResult, history: list[float], pq, q_spec) -> list[str]:
    """What the user can check or try after a run that did not converge."""
    if opt.method == "dc":
        return ["The B matrix is singular: check the reactances of the lines and transformers."]
    out = []
    iterated_out = res.message.startswith("not converged after")
    if iterated_out and np.all(np.isfinite(res.V)):
        S = solvers.power_injection(net.Ybus, res.V)
        d = np.abs(net.p_spec - S.real)
        d[pq] = np.maximum(d[pq], np.abs(q_spec - S.imag)[pq])
        d[net.slack] = 0
        k = int(np.argmax(d))
        out.append(f"The largest power mismatch left is {d[k] * net.base_mva:.4g} MW/MVAR, at {net.bus_names[k]}.")
        if len(history) >= 3 and history[-1] < 0.5 * history[-3]:
            return out + ["The mismatch was still falling: increase Max. iterations."]
    if opt.enforce_q_limits:
        out.append("Try without generator Q limits.")
    if opt.method == "fdlf":
        out.append("Try Newton-Raphson: the fast decoupled method is weak when r is large compared with x.")
    if opt.init != "dc":
        out.append("Try another start: angles from the DC load flow.")
    out.append(
        "Check the last changes: a very large load, a very small or wrong line impedance, a wrong rated voltage or tap."
    )
    out.append("The network may be loaded beyond its limit: reduce the load (Analysis > Scale) and run again.")
    return out


def _solve(opt: SolverOptions, net, V0, pv, pq, q_spec) -> solvers.SolveResult:
    if opt.method == "nr":
        return solvers.newton_raphson(net, V0, pv, pq, q_spec, opt.tolerance, opt.max_iter, opt.sparse)
    if opt.method == "fdlf":
        return solvers.fast_decoupled(net, V0, pv, pq, q_spec, opt.tolerance, opt.max_iter)
    raise ValueError(opt.method)
