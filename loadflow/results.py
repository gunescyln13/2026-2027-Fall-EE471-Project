"""Post-processing: branch flows, losses and the Result_* tables.

The tables use the same names, fields and sign conventions as the reference
results in the case files (data format, section 3), so they can be compared
one-to-one and saved back into a case file.
"""

from __future__ import annotations

import math

import numpy as np

from .case_io import Case
from .network import Network

SQRT3 = math.sqrt(3)
NAN = float("nan")


def _i_base_ka(base_mva: float, kv: float) -> float:
    """Base current in kA:  I_base = S_base / (sqrt(3) * V_base)."""
    return base_mva / (SQRT3 * kv)


def compute_results(case: Case, net: Network, V: np.ndarray, dc: bool = False) -> dict[str, list[dict]]:
    T = case.tables
    Sb = net.base_mva
    idx = net.index
    kv_of = {r["name"]: float(r["base_kv"]) for r in T["Node"]}

    # --- bus injections ---------------------------------------------------
    if dc:
        # DC: only active power, branch flows from angle differences
        S_calc = np.zeros(net.n, dtype=complex)
        Va = np.angle(V)
        flows_f = np.zeros(len(net.branches), dtype=complex)
        for k, br in enumerate(net.branches):
            d = Va[br.f] - Va[br.t] - br.shift
            d = math.remainder(d, 2 * math.pi)  # the angles are stored between -180 and 180 degrees
            p = d / (1 / br.ys).imag
            flows_f[k] = p
            S_calc[br.f] += p
            S_calc[br.t] -= p
        flows_t = -flows_f
        I_f = np.abs(flows_f) + 0j  # |I| = |P| when |V| = 1
        I_t = I_f
    else:
        S_calc = V * np.conj(net.Ybus @ V)  # injected into the network (pu)
        I_f = net.Yf @ V
        I_t = net.Yt @ V
        f_idx = np.array([b.f for b in net.branches], dtype=int)
        t_idx = np.array([b.t for b in net.branches], dtype=int)
        flows_f = V[f_idx] * np.conj(I_f) if len(net.branches) else np.zeros(0, complex)
        flows_t = V[t_idx] * np.conj(I_t) if len(net.branches) else np.zeros(0, complex)

    Vm, Va_deg = np.abs(V), np.degrees(np.angle(V))
    if dc:
        Vm = np.ones(net.n)

    def vm(name):
        i = idx.get(name)
        return NAN if i is None else float(Vm[i])

    def va(name):
        i = idx.get(name)
        return NAN if i is None else float(Va_deg[i])

    def on(row):
        return bool(row.get("in_service", True))

    # --- shunts -------------------------------------------------------------
    res_shunt = []
    s_shunt_bus = np.zeros(net.n, dtype=complex)
    for i, sh in enumerate(T["Shunt"]):
        k = idx.get(sh["node"])
        if k is None:
            res_shunt.append({"shunt_id": sh["id"], "p_mw": NAN, "q_mvar": NAN, "vm_pu": NAN})
            continue
        if not on(sh):
            res_shunt.append({"shunt_id": sh["id"], "p_mw": 0.0, "q_mvar": 0.0, "vm_pu": float(Vm[k])})
            continue
        v_nom_pu = sh["nom_u_kv"] / net.base_kv[k]
        s = sh["sections"] * complex(sh["p_mw"], sh["q_mvar"]) * (Vm[k] / v_nom_pu) ** 2
        if dc:
            s = complex(0, 0)
        s_shunt_bus[k] += s / Sb
        res_shunt.append({"shunt_id": sh["id"], "p_mw": s.real, "q_mvar": s.imag, "vm_pu": float(Vm[k])})

    # --- loads ----------------------------------------------------------
    res_load = []
    for ld in T["Load"]:
        if ld["node"] in idx and on(ld):
            res_load.append({"load_id": ld["id"], "p_mw": ld["p_mw"], "q_mvar": 0.0 if dc else ld["q_mvar"]})
        else:
            res_load.append({"load_id": ld["id"], "p_mw": 0.0, "q_mvar": 0.0})

    # --- generators and external grid ---------------------------------------
    # Net generation needed at a bus = injection into the network + local load.
    gen_bus = S_calc + net.p_load + 1j * (0 if dc else 1) * net.q_load
    #   slack bus: the ExternalGrids take what the generators do not supply;
    #              without an ExternalGrid the generators take everything
    #   pv bus:    P is scheduled, Q is shared equally by all sources
    #   pq bus:    P and Q are both scheduled
    slack = set(net.slack.tolist())
    q_on = 0.0 if dc else 1.0  # DC load flow has no reactive power

    def at_bus(table):
        out: dict[int, list[dict]] = {}
        for g in T[table]:
            if g["node"] in idx and on(g):
                out.setdefault(idx[g["node"]], []).append(g)
        return out

    gens_at, grids_at = at_bus("Generator"), at_bus("ExternalGrid")

    def supply(table, g, k) -> tuple[float, float]:
        """P (MW) and Q (MVAR) supplied by one generator / external grid."""
        gens, grids = gens_at.get(k, []), grids_at.get(k, [])
        p_bus, q_bus = gen_bus[k].real * Sb, gen_bus[k].imag * Sb
        if k in slack:
            if table == "ExternalGrid":
                return (p_bus - sum(x["p_mw"] for x in gens)) / len(grids), q_bus / len(grids)
            if grids:
                return g["p_mw"], 0.0
            return p_bus / len(gens), q_bus / len(gens)
        if net.bus_type[k] == "pv":
            return g["p_mw"], q_bus / (len(gens) + len(grids))
        return g["p_mw"], g["q_mvar"] * q_on

    res_gen = []
    for gi, g in enumerate(T["Generator"]):
        k = idx.get(g["node"])
        if k is None or not on(g):
            res_gen.append(
                {"gen_id": g["id"], "p_mw": 0.0, "q_mvar": 0.0, "va_degree": va(g["node"]), "vm_pu": vm(g["node"])}
            )
            continue
        p, q = supply("Generator", g, k)
        res_gen.append({"gen_id": g["id"], "p_mw": p, "q_mvar": q, "va_degree": float(Va_deg[k]), "vm_pu": float(Vm[k])})

    res_eg = []
    for eg in T["ExternalGrid"]:
        k = idx.get(eg["node"])
        p, q = (0.0, 0.0) if k is None or not on(eg) else supply("ExternalGrid", eg, k)
        res_eg.append({"ext_grid_id": eg["id"], "p_mw": p, "q_mvar": q})

    # total supply at every slack bus (not a table of the course format)
    res_slack = [
        {"node": net.bus_names[k], "p_mw": gen_bus[k].real * Sb, "q_mvar": gen_bus[k].imag * Sb,
         "has_source": k in gens_at or k in grids_at}
        for k in net.slack
    ]  # fmt: skip

    # --- buses ----------------------------------------------------------
    # Net power consumed at the bus by its elements (load + shunt - generation)
    #  = -(injection into the branches) = -(S_calc - S_shunt).
    res_node = []
    for r in T["Node"]:
        k = idx.get(r["name"])
        if k is None:
            res_node.append({"node": r["name"], "vm_pu": NAN, "va_degree": NAN, "p_mw": NAN, "q_mvar": NAN})
            continue
        s_cons = (-(S_calc[k]) + s_shunt_bus[k]) * Sb
        res_node.append(
            {"node": r["name"], "vm_pu": float(Vm[k]), "va_degree": float(Va_deg[k]), "p_mw": s_cons.real, "q_mvar": s_cons.imag}
        )

    # --- branches -------------------------------------------------------
    br_of = {(b.kind, b.row): k for k, b in enumerate(net.branches)}

    res_line = []
    for i, ln in enumerate(T["Line"]):
        k = br_of.get(("line", i))
        if k is None:
            res_line.append(_empty_line(ln, vm, va))
            continue
        sf, st = flows_f[k] * Sb, flows_t[k] * Sb
        ib = _i_base_ka(Sb, kv_of[ln["from_node"]])
        i_f, i_t = abs(I_f[k]) * ib, abs(I_t[k]) * ib
        i_max = max(i_f, i_t)
        res_line.append(
            {
                "line_id": ln["id"],
                "p_from_mw": sf.real,
                "q_from_mvar": sf.imag,
                "p_to_mw": st.real,
                "q_to_mvar": st.imag,
                "pl_mw": sf.real + st.real,
                "ql_mvar": sf.imag + st.imag,
                "i_from_ka": i_f,
                "i_to_ka": i_t,
                "i_ka": i_max,
                "vm_from_pu": vm(ln["from_node"]),
                "va_from_degree": va(ln["from_node"]),
                "vm_to_pu": vm(ln["to_node"]),
                "va_to_degree": va(ln["to_node"]),
                "loading_percent": 100 * i_max / ln["max_i_ka"] if ln["max_i_ka"] else NAN,
            }
        )

    res_trafo = []
    for i, tr in enumerate(T["Transformer"]):
        k = br_of.get(("trafo", i))
        if k is None:
            res_trafo.append(_empty_trafo(tr, vm, va))
            continue
        sh_, sl_ = flows_f[k] * Sb, flows_t[k] * Sb
        i_hv = abs(I_f[k]) * _i_base_ka(Sb, kv_of[tr["hv_node"]])
        i_lv = abs(I_t[k]) * _i_base_ka(Sb, kv_of[tr["lv_node"]])
        loading = max(i_hv * tr["vn_hv_kv"], i_lv * tr["vn_lv_kv"]) * SQRT3 / tr["sn_mva"] * 100
        res_trafo.append(
            {
                "transformer_id": tr["id"],
                "p_hv_mw": sh_.real,
                "q_hv_mvar": sh_.imag,
                "p_lv_mw": sl_.real,
                "q_lv_mvar": sl_.imag,
                "pl_mw": sh_.real + sl_.real,
                "ql_mvar": sh_.imag + sl_.imag,
                "i_hv_ka": i_hv,
                "i_lv_ka": i_lv,
                "vm_hv_pu": vm(tr["hv_node"]),
                "va_hv_degree": va(tr["hv_node"]),
                "vm_lv_pu": vm(tr["lv_node"]),
                "va_lv_degree": va(tr["lv_node"]),
                "loading_percent": loading,
            }
        )

    return {
        "Result_Node": res_node,
        "Result_Line": res_line,
        "Result_Transformer": res_trafo,
        "Result_ExternalGrid": res_eg,
        "Result_Generator": res_gen,
        "Result_Load": res_load,
        "Result_Shunt": res_shunt,
        "Slack": res_slack,
    }


def _empty_line(ln, vm, va):
    return {
        "line_id": ln["id"], "p_from_mw": 0.0, "q_from_mvar": 0.0, "p_to_mw": 0.0, "q_to_mvar": 0.0,
        "pl_mw": 0.0, "ql_mvar": 0.0, "i_from_ka": 0.0, "i_to_ka": 0.0, "i_ka": 0.0,
        "vm_from_pu": vm(ln["from_node"]), "va_from_degree": va(ln["from_node"]),
        "vm_to_pu": vm(ln["to_node"]), "va_to_degree": va(ln["to_node"]), "loading_percent": 0.0,
    }  # fmt: skip


def _empty_trafo(tr, vm, va):
    return {
        "transformer_id": tr["id"], "p_hv_mw": 0.0, "q_hv_mvar": 0.0, "p_lv_mw": 0.0, "q_lv_mvar": 0.0,
        "pl_mw": 0.0, "ql_mvar": 0.0, "i_hv_ka": 0.0, "i_lv_ka": 0.0,
        "vm_hv_pu": vm(tr["hv_node"]), "va_hv_degree": va(tr["hv_node"]),
        "vm_lv_pu": vm(tr["lv_node"]), "va_lv_degree": va(tr["lv_node"]), "loading_percent": 0.0,
    }  # fmt: skip


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def summarize(case: Case, tables: dict[str, list[dict]]) -> dict:
    """Totals and limit checks shown on the summary page."""
    T = case.tables
    lines, trafos = tables["Result_Line"], tables["Result_Transformer"]
    p_loss = sum(r["pl_mw"] for r in lines) + sum(r["pl_mw"] for r in trafos)
    q_loss = sum(r["ql_mvar"] for r in lines) + sum(r["ql_mvar"] for r in trafos)
    gen_p = sum(r["p_mw"] for r in tables["Result_ExternalGrid"]) + sum(r["p_mw"] for r in tables["Result_Generator"])
    gen_q = sum(r["q_mvar"] for r in tables["Result_ExternalGrid"]) + sum(r["q_mvar"] for r in tables["Result_Generator"])
    # a slack bus without any source still supplies power
    gen_p += sum(r["p_mw"] for r in tables["Slack"] if not r["has_source"])
    gen_q += sum(r["q_mvar"] for r in tables["Slack"] if not r["has_source"])
    load_p = sum(r["p_mw"] for r in tables["Result_Load"])
    load_q = sum(r["q_mvar"] for r in tables["Result_Load"])
    sh_p = sum(r["p_mw"] for r in tables["Result_Shunt"] if not math.isnan(r["p_mw"]))
    sh_q = sum(r["q_mvar"] for r in tables["Result_Shunt"] if not math.isnan(r["q_mvar"]))

    limits = {r["name"]: (r["min_vm_pu"], r["max_vm_pu"]) for r in T["Node"]}
    v_viol = []
    vms = []
    for r in tables["Result_Node"]:
        v = r["vm_pu"]
        if math.isnan(v):
            continue
        vms.append((v, r["node"]))
        lo, hi = limits[r["node"]]
        if v < lo - 1e-9 or v > hi + 1e-9:
            v_viol.append((r["node"], v, lo, hi))

    overload = []
    for ln, r in zip(T["Line"], lines):
        if r["loading_percent"] > 100:
            overload.append(("Line", ln["name"], r["loading_percent"]))
    for tr, r in zip(T["Transformer"], trafos):
        if r["loading_percent"] > 100:
            overload.append(("Transformer", tr["name"], r["loading_percent"]))

    # Q limits: only elements that supply power (in service, at a solved bus)
    solved = {r["node"] for r in tables["Result_Node"] if not math.isnan(r["vm_pu"])}

    def supplies(g):
        return g.get("in_service", True) and g["node"] in solved

    q_viol = []
    for g, r in zip(T["Generator"], tables["Result_Generator"]):
        if not supplies(g):
            continue
        q = r["q_mvar"]
        if q > g["max_q_mvar"] + 1e-6 or q < g["min_q_mvar"] - 1e-6:
            q_viol.append(("Generator", g["name"], q, g["min_q_mvar"], g["max_q_mvar"]))
    for g, r in zip(T["ExternalGrid"], tables["Result_ExternalGrid"]):
        if not supplies(g):
            continue
        q = r["q_mvar"]
        if q > g["max_q_mvar"] + 1e-6 or q < g["min_q_mvar"] - 1e-6:
            q_viol.append(("ExternalGrid", g["name"], q, g["min_q_mvar"], g["max_q_mvar"]))

    return {
        "p_loss_mw": p_loss,
        "q_loss_mvar": q_loss,
        "gen_p_mw": gen_p,
        "gen_q_mvar": gen_q,
        "load_p_mw": load_p,
        "load_q_mvar": load_q,
        "shunt_p_mw": sh_p,
        "shunt_q_mvar": sh_q,
        "vm_min": min(vms) if vms else (NAN, ""),
        "vm_max": max(vms) if vms else (NAN, ""),
        "voltage_violations": v_viol,
        "overloads": overload,
        "q_limit_violations": q_viol,
    }


# ---------------------------------------------------------------------------
# Comparison with the reference results stored in the case file
# ---------------------------------------------------------------------------

COMPARE_FIELDS = {
    "Result_Node": ["vm_pu", "va_degree", "p_mw", "q_mvar"],
    "Result_Line": ["p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar", "pl_mw", "ql_mvar", "i_ka", "loading_percent"],
    "Result_Transformer": ["p_hv_mw", "q_hv_mvar", "p_lv_mw", "q_lv_mvar", "pl_mw", "ql_mvar", "i_hv_ka", "i_lv_ka", "loading_percent"],
    "Result_ExternalGrid": ["p_mw", "q_mvar"],
    "Result_Generator": ["p_mw", "q_mvar", "vm_pu", "va_degree"],
    "Result_Load": ["p_mw", "q_mvar"],
    "Result_Shunt": ["p_mw", "q_mvar", "vm_pu"],
}


def compare_with_reference(reference: dict, tables: dict) -> list[tuple[str, str, float, str]]:
    """Largest absolute difference per (table, field): [(table, field, diff, where)]."""
    out = []
    for table, fields in COMPARE_FIELDS.items():
        ref = reference.get(table)
        mine = tables.get(table)
        if not ref or not mine:
            continue
        ref_rows = [dict(zip(ref.keys(), v)) for v in zip(*ref.values())] if isinstance(ref, dict) else ref
        for f in fields:
            worst, where = 0.0, ""
            for i, (a, b) in enumerate(zip(mine, ref_rows)):
                if f not in a or f not in b or b[f] is None:
                    continue
                d = abs(float(a[f]) - float(b[f]))
                if math.isnan(d):
                    continue
                if d > worst:
                    worst, where = d, f"row {i}"
            out.append((table, f, worst, where))
    return out
