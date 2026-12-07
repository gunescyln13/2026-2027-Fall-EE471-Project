"""Load flow solution methods.

All solvers work on the per-unit Network from network.py and return a
SolveResult with the complex bus voltages.

Notation (per unit):
    V_i = Vm_i * exp(j*Va_i)              complex bus voltage
    S_i = V_i * conj(sum_k Y_ik V_k)       complex power injected into the network at bus i
    P_i + jQ_i = S_i
    mismatch  dP_i = P_spec_i - P_i ,  dQ_i = Q_spec_i - Q_i
The slack bus has fixed Vm and Va; PV buses fixed P and Vm; PQ buses fixed P and Q.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from .network import Network, Branch, make_ybus


@dataclass
class SolveResult:
    V: np.ndarray  # complex bus voltages (pu)
    converged: bool
    iterations: int
    history: list[float] = field(default_factory=list)  # max |mismatch| (pu) per iteration
    message: str = ""
    time_s: float = 0.0


class SolverError(Exception):
    pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def initial_voltage(net: Network) -> np.ndarray:
    """Flat start: |V| = 1 pu at PQ buses, set point at slack/PV buses,
    all angles equal to the slack angle."""
    Vm = np.ones(net.n)
    Va = np.full(net.n, net.va_slack)
    fixed = np.r_[net.slack, net.pv].astype(int)
    Vm[fixed] = net.v_set[fixed]
    return Vm * np.exp(1j * Va)


def power_injection(Ybus: np.ndarray, V: np.ndarray) -> np.ndarray:
    """S = V .* conj(Ybus V): complex power injected at every bus."""
    return V * np.conj(Ybus @ V)


def mismatch(net: Network, V: np.ndarray, pv: np.ndarray, pq: np.ndarray, q_spec: np.ndarray) -> np.ndarray:
    """Mismatch vector [dP(pv, pq); dQ(pq)] in pu."""
    S = power_injection(net.Ybus, V)
    pvpq = np.r_[pv, pq]
    dP = net.p_spec[pvpq] - S.real[pvpq]
    dQ = q_spec[pq] - S.imag[pq]
    return np.r_[dP, dQ]


def _check_divergence(V: np.ndarray, err: float) -> str | None:
    if not np.all(np.isfinite(V)) or not np.isfinite(err):
        return "the solution diverged (non-finite values)"
    if np.max(np.abs(V)) > 10:
        return "the solution diverged (|V| > 10 pu)"
    return None


# ---------------------------------------------------------------------------
# Newton-Raphson (polar coordinates)
# ---------------------------------------------------------------------------


def jacobian(Ybus: np.ndarray, Vm: np.ndarray, Va: np.ndarray, pv: np.ndarray, pq: np.ndarray) -> np.ndarray:
    """Polar-form Jacobian  [[dP/dVa, dP/dVm], [dQ/dVa, dQ/dVm]].

    With G + jB = Ybus and theta_ik = Va_i - Va_k:
        A_ik = Vm_i Vm_k (G_ik sin(theta_ik) - B_ik cos(theta_ik))
        C_ik = Vm_i Vm_k (G_ik cos(theta_ik) + B_ik sin(theta_ik))
        P_i = sum_k C_ik ,  Q_i = sum_k A_ik
    Off-diagonal (k != i):
        dP_i/dVa_k =  A_ik         dP_i/dVm_k = C_ik / Vm_k
        dQ_i/dVa_k = -C_ik         dQ_i/dVm_k = A_ik / Vm_k
    Diagonal:
        dP_i/dVa_i = -Q_i - B_ii Vm_i^2     dP_i/dVm_i = P_i/Vm_i + G_ii Vm_i
        dQ_i/dVa_i =  P_i - G_ii Vm_i^2     dQ_i/dVm_i = Q_i/Vm_i - B_ii Vm_i
    """
    G, B = Ybus.real, Ybus.imag
    theta = Va[:, None] - Va[None, :]
    VV = Vm[:, None] * Vm[None, :]
    A = VV * (G * np.sin(theta) - B * np.cos(theta))
    C = VV * (G * np.cos(theta) + B * np.sin(theta))
    P = C.sum(axis=1)
    Q = A.sum(axis=1)
    Gd, Bd = np.diag(G), np.diag(B)
    d = np.diag_indices(len(Vm))

    dP_dVa = A.copy()
    dP_dVa[d] = -Q - Bd * Vm**2
    dP_dVm = C / Vm[None, :]
    dP_dVm[d] = P / Vm + Gd * Vm
    dQ_dVa = -C
    dQ_dVa[d] = P - Gd * Vm**2
    dQ_dVm = A / Vm[None, :]
    dQ_dVm[d] = Q / Vm - Bd * Vm

    pvpq = np.r_[pv, pq]
    J11 = dP_dVa[np.ix_(pvpq, pvpq)]
    J12 = dP_dVm[np.ix_(pvpq, pq)]
    J21 = dQ_dVa[np.ix_(pq, pvpq)]
    J22 = dQ_dVm[np.ix_(pq, pq)]
    return np.block([[J11, J12], [J21, J22]])


def newton_raphson(net: Network, V0: np.ndarray, pv, pq, q_spec, tol: float, max_iter: int) -> SolveResult:
    t0 = time.perf_counter()
    Vm, Va = np.abs(V0).astype(float), np.angle(V0).astype(float)
    pvpq = np.r_[pv, pq].astype(int)
    npvpq = len(pvpq)
    history: list[float] = []
    V = V0.copy()
    for it in range(max_iter + 1):
        V = Vm * np.exp(1j * Va)
        F = mismatch(net, V, pv, pq, q_spec)
        err = float(np.max(np.abs(F))) if F.size else 0.0
        history.append(err)
        bad = _check_divergence(V, err)
        if bad:
            return SolveResult(V, False, it, history, bad, time.perf_counter() - t0)
        if err < tol:
            return SolveResult(V, True, it, history, f"converged in {it} iterations", time.perf_counter() - t0)
        if it == max_iter:
            break
        J = jacobian(net.Ybus, Vm, Va, pv, pq)
        try:
            dx = np.linalg.solve(J, F)  # J * dx = F
        except np.linalg.LinAlgError:
            return SolveResult(V, False, it, history, "singular Jacobian", time.perf_counter() - t0)
        Va[pvpq] += dx[:npvpq]
        Vm[pq] += dx[npvpq:]
    return SolveResult(V, False, max_iter, history, f"not converged after {max_iter} iterations", time.perf_counter() - t0)


# ---------------------------------------------------------------------------
# Fast decoupled load flow (XB version)
# ---------------------------------------------------------------------------


def fdlf_matrices(net: Network, pv, pq) -> tuple[np.ndarray, np.ndarray]:
    """B' and B'' of the XB fast decoupled method.

    B'  : built from the series reactances only (r = 0, no shunts, |t| = 1, no shift)
    B'' : -Im(Ybus) of the full network (charging, shunts and taps included)
    """
    simple = []
    for br in net.branches:
        x = (1 / br.ys).imag
        simple.append(Branch(br.kind, br.row, br.f, br.t, 1 / complex(0, x), 0j, 0j, 1 + 0j))
    Yp, _, _ = make_ybus(net.n, simple, np.zeros(net.n, dtype=complex))
    pvpq = np.r_[pv, pq].astype(int)
    Bp = -Yp.imag[np.ix_(pvpq, pvpq)]
    Bpp = -net.Ybus.imag[np.ix_(pq, pq)]
    return Bp, Bpp


def fast_decoupled(net: Network, V0: np.ndarray, pv, pq, q_spec, tol: float, max_iter: int) -> SolveResult:
    t0 = time.perf_counter()
    pvpq = np.r_[pv, pq].astype(int)
    Bp, Bpp = fdlf_matrices(net, pv, pq)
    try:
        Bp_inv = np.linalg.inv(Bp)
        Bpp_inv = np.linalg.inv(Bpp) if len(pq) else np.zeros((0, 0))
    except np.linalg.LinAlgError:
        return SolveResult(V0, False, 0, [], "singular B' or B'' matrix", time.perf_counter() - t0)
    Vm, Va = np.abs(V0).astype(float), np.angle(V0).astype(float)
    history: list[float] = []
    V = V0.copy()
    for it in range(max_iter + 1):
        V = Vm * np.exp(1j * Va)
        F = mismatch(net, V, pv, pq, q_spec)
        err = float(np.max(np.abs(F))) if F.size else 0.0
        history.append(err)
        bad = _check_divergence(V, err)
        if bad:
            return SolveResult(V, False, it, history, bad, time.perf_counter() - t0)
        if err < tol:
            return SolveResult(V, True, it, history, f"converged in {it} iterations", time.perf_counter() - t0)
        if it == max_iter:
            break
        # P half-iteration:  dP / Vm = B' * dVa
        S = power_injection(net.Ybus, V)
        dP = net.p_spec[pvpq] - S.real[pvpq]
        Va[pvpq] += Bp_inv @ (dP / Vm[pvpq])
        # Q half-iteration with the updated angles:  dQ / Vm = B'' * dVm
        if len(pq):
            V = Vm * np.exp(1j * Va)
            S = power_injection(net.Ybus, V)
            dQ = q_spec[pq] - S.imag[pq]
            Vm[pq] += Bpp_inv @ (dQ / Vm[pq])
    return SolveResult(V, False, max_iter, history, f"not converged after {max_iter} iterations", time.perf_counter() - t0)


# ---------------------------------------------------------------------------
# DC load flow
# ---------------------------------------------------------------------------


def dc_load_flow(net: Network) -> SolveResult:
    """Linear DC approximation: |V| = 1, r = 0, small angles.

    P = B * theta  with  B built from 1/x of every branch (taps ignored).
    """
    t0 = time.perf_counter()
    n = net.n
    Bdc = np.zeros((n, n))
    for br in net.branches:
        x = (1 / br.ys).imag
        if x == 0:
            raise SolverError("a branch has zero reactance; DC load flow is not possible")
        b = 1 / x
        Bdc[br.f, br.f] += b
        Bdc[br.t, br.t] += b
        Bdc[br.f, br.t] -= b
        Bdc[br.t, br.f] -= b
    nonslack = np.array([i for i in range(n) if i != net.slack], dtype=int)
    Va = np.full(n, net.va_slack)
    if len(nonslack):
        rhs = net.p_spec[nonslack] - Bdc[nonslack, net.slack] * net.va_slack
        try:
            Va[nonslack] = np.linalg.solve(Bdc[np.ix_(nonslack, nonslack)], rhs)
        except np.linalg.LinAlgError:
            return SolveResult(np.exp(1j * Va), False, 0, [], "singular B matrix", time.perf_counter() - t0)
    V = np.exp(1j * Va)
    return SolveResult(V, True, 1, [0.0], "DC solution (linear, no iterations)", time.perf_counter() - t0)
