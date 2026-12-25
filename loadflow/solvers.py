"""Load flow solution methods.

All solvers work on the per-unit Network from network.py and return a
SolveResult with the complex bus voltages.

Notation (per unit):
    V_i = Vm_i * exp(j*Va_i)              complex bus voltage
    S_i = V_i * conj(sum_k Y_ik V_k)       complex power injected into the network at bus i
    P_i + jQ_i = S_i
    mismatch  dP_i = P_spec_i - P_i ,  dQ_i = Q_spec_i - Q_i
Slack buses have fixed Vm and Va; PV buses fixed P and Vm; PQ buses fixed P and Q.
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
    jacobian_s: float = 0.0  # part of time_s spent building the Jacobian
    linear_s: float = 0.0  # part of time_s spent solving J * dx = F


class SolverError(Exception):
    pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def initial_voltage(net: Network) -> np.ndarray:
    """Flat start: |V| = 1 pu at PQ buses, set point at slack/PV buses,
    every angle equal to the angle of the slack bus that feeds the bus, plus the
    phase shifts of the transformers on the way (see flat_angles)."""
    Vm = np.ones(net.n)
    Va = flat_angles(net)
    fixed = np.r_[net.slack, net.pv].astype(int)
    Vm[fixed] = net.v_set[fixed]
    return Vm * np.exp(1j * Va)


def flat_angles(net: Network) -> np.ndarray:
    """Bus angles (rad) of the network without any current.

    A transformer with a phase shift (for example 30 degrees, Yd) turns all
    angles behind it.  Starting there from the slack angle would be 30 degrees
    away from the solution, too far for Newton-Raphson.  So the shifts are
    added up along the branches, going outwards from the slack buses.
    """
    Va = np.array(net.va_ref, dtype=float)
    if not any(br.shift for br in net.branches):
        return Va
    neighbours: list[list[tuple[int, float]]] = [[] for _ in range(net.n)]
    for br in net.branches:
        neighbours[br.f].append((br.t, -br.shift))
        neighbours[br.t].append((br.f, br.shift))
    todo = [int(k) for k in net.slack]
    seen = set(todo)
    for i in todo:  # the list grows while it is read: breadth first
        for k, turn in neighbours[i]:
            if k not in seen:
                seen.add(k)
                Va[k] = Va[i] + turn
                todo.append(k)
    return Va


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
    """Polar-form Jacobian  [[dP/dVa, dP/dVm], [dQ/dVa, dQ/dVm]], full matrices.

    The textbook form: every element is computed, also the zeros.  The solver
    uses SparseJacobian (same values, much faster); this one is kept as the
    reference for the tests and for the timing analysis.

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


class SparseJacobian:
    """The same Jacobian, computed only where Ybus is not zero.

    Bus i is connected to a few buses only, so almost all of Ybus is zero (IEEE
    300: 99 %) and so is the Jacobian.  For every non-zero Y_ik let
        S_ik = V_i * conj(Y_ik * V_k)        (complex power),   S_i = sum_k S_ik
    Then, with P = Re(S) and Q = Im(S):
        dS_i/dVa_k = -j S_ik                 dS_i/dVm_k = S_ik / Vm_k         (k != i)
        dS_i/dVa_i =  j (S_i - S_ii)         dS_i/dVm_i = (S_i + S_ii) / Vm_i
    The positions of the non-zeros do not change between iterations, so they
    are found once.
    """

    def __init__(self, Ybus: np.ndarray, pv: np.ndarray, pq: np.ndarray):
        n = len(Ybus)
        self.i, self.k = np.nonzero(Ybus)
        self.y = Ybus[self.i, self.k]
        self.diag = np.flatnonzero(self.i == self.k)
        self.n = n
        # row / column of every bus in the Jacobian; -1 = not an unknown
        pvpq = np.r_[pv, pq].astype(int)
        a, m = np.full(n, -1), np.full(n, -1)
        a[pvpq] = np.arange(len(pvpq))  # dP rows and Va columns
        m[pq] = len(pvpq) + np.arange(len(pq))  # dQ rows and Vm columns
        self.size = len(pvpq) + len(pq)
        self.blocks = []  # (non-zeros used, position in the flattened matrix)
        for rows, cols in ((a, a), (a, m), (m, a), (m, m)):
            r, c = rows[self.i], cols[self.k]
            use = np.flatnonzero((r >= 0) & (c >= 0))
            self.blocks.append((use, r[use] * self.size + c[use]))

    def __call__(self, Vm: np.ndarray, Va: np.ndarray) -> np.ndarray:
        V = Vm * np.exp(1j * Va)
        S_ik = V[self.i] * np.conj(self.y * V[self.k])
        S = np.bincount(self.i, S_ik.real, self.n) + 1j * np.bincount(self.i, S_ik.imag, self.n)
        dVa, dVm = -1j * S_ik, S_ik / Vm[self.k]
        d, bus = self.diag, self.i[self.diag]
        dVa[d] += 1j * S[bus]
        dVm[d] += S[bus] / Vm[bus]
        J = np.zeros(self.size * self.size)
        for (use, pos), values in zip(self.blocks, (dVa.real, dVm.real, dVa.imag, dVm.imag)):
            J[pos] = values[use]
        return J.reshape(self.size, self.size)


def newton_raphson(
    net: Network, V0: np.ndarray, pv, pq, q_spec, tol: float, max_iter: int, sparse: bool = True
) -> SolveResult:
    t0 = time.perf_counter()
    build = SparseJacobian(net.Ybus, pv, pq) if sparse else lambda vm, va: jacobian(net.Ybus, vm, va, pv, pq)
    t_jac = t_lin = 0.0

    def done(V, ok, it, message):
        return SolveResult(V, ok, it, history, message, time.perf_counter() - t0, t_jac, t_lin)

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
            return done(V, False, it, bad)
        if err < tol:
            return done(V, True, it, f"converged in {it} iterations")
        if it == max_iter:
            break
        t1 = time.perf_counter()
        J = build(Vm, Va)
        t2 = time.perf_counter()
        try:
            dx = np.linalg.solve(J, F)  # J * dx = F
        except np.linalg.LinAlgError:
            return done(V, False, it, "singular Jacobian")
        t_jac += t2 - t1
        t_lin += time.perf_counter() - t2
        Va[pvpq] += dx[:npvpq]
        Vm[pq] += dx[npvpq:]
    return done(V, False, max_iter, f"not converged after {max_iter} iterations")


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

    P = B * theta  with  B built from 1/x of every branch (tap ratios ignored).
    A phase shift phi gives  P_ft = (theta_f - theta_t - phi) / x.
    """
    t0 = time.perf_counter()
    n = net.n
    Bdc = np.zeros((n, n))
    P = net.p_spec.copy()
    for br in net.branches:
        x = (1 / br.ys).imag
        if x == 0:
            raise SolverError("a branch has zero reactance; DC load flow is not possible")
        b = 1 / x
        Bdc[br.f, br.f] += b
        Bdc[br.t, br.t] += b
        Bdc[br.f, br.t] -= b
        Bdc[br.t, br.f] -= b
        P[br.f] += b * br.shift
        P[br.t] -= b * br.shift
    nonslack = np.setdiff1d(np.arange(n), net.slack)
    Va = net.va_ref.copy()
    if len(nonslack):
        rhs = P[nonslack] - Bdc[np.ix_(nonslack, net.slack)] @ Va[net.slack]
        try:
            Va[nonslack] = np.linalg.solve(Bdc[np.ix_(nonslack, nonslack)], rhs)
        except np.linalg.LinAlgError:
            return SolveResult(np.exp(1j * Va), False, 0, [], "singular B matrix", time.perf_counter() - t0)
    V = np.exp(1j * Va)
    return SolveResult(V, True, 1, [0.0], "DC solution (linear, no iterations)", time.perf_counter() - t0)
