"""Validate the load flow against the reference results in the case files.

Run with:  python -m pytest
"""

from pathlib import Path

import math
import pytest

from loadflow import SolverOptions, load_case, run_load_flow, save_case
from loadflow.results import compare_with_reference
from loadflow.studies import contingency_n1, max_loadability, scaled_case

CASES = ["ieee14", "ieee30", "ieee57", "ieee118", "ieee300"]
ROOT = Path(__file__).resolve().parents[1]

# allowed absolute difference per field type
TOL = {"vm_pu": 1e-6, "va_degree": 1e-4, "i_ka": 1e-6, "i_hv_ka": 1e-6, "i_lv_ka": 1e-6, "loading_percent": 1e-3}
TOL_POWER = 1e-3  # MW / MVAR


def _check(case, result):
    assert result.converged, result.message
    for table, field, diff, where in compare_with_reference(case.reference, result.tables):
        tol = TOL.get(field, TOL_POWER)
        assert diff <= tol, f"{table}.{field} differs by {diff:g} at {where}"
    ref = case.reference
    p_ref = sum(r["pl_mw"] for r in ref["Result_Line"]) + sum(r["pl_mw"] for r in ref["Result_Transformer"])
    q_ref = sum(r["ql_mvar"] for r in ref["Result_Line"]) + sum(r["ql_mvar"] for r in ref["Result_Transformer"])
    assert result.summary["p_loss_mw"] == pytest.approx(p_ref, abs=1e-3)
    assert result.summary["q_loss_mvar"] == pytest.approx(q_ref, abs=1e-3)


@pytest.mark.parametrize("name", CASES)
def test_newton_raphson_matches_reference(name):
    case = load_case(ROOT / "cases" / "json" / f"{name}.json")
    _check(case, run_load_flow(case, SolverOptions("nr")))


@pytest.mark.parametrize("name", CASES)
def test_fast_decoupled_matches_reference(name):
    case = load_case(ROOT / "cases" / "json" / f"{name}.json")
    _check(case, run_load_flow(case, SolverOptions("fdlf", max_iter=100)))


@pytest.mark.parametrize("name", CASES)
def test_excel_input_gives_same_result(name):
    case = load_case(ROOT / "cases" / "excel" / f"{name}.xlsx")
    _check(case, run_load_flow(case, SolverOptions("nr")))


def test_power_balance():
    case = load_case(ROOT / "cases" / "json" / "ieee118.json")
    s = run_load_flow(case).summary
    # generation - load - shunt consumption = losses
    assert s["gen_p_mw"] - s["load_p_mw"] - s["shunt_p_mw"] == pytest.approx(s["p_loss_mw"], abs=1e-6)
    assert s["gen_q_mvar"] - s["load_q_mvar"] - s["shunt_q_mvar"] == pytest.approx(s["q_loss_mvar"], abs=1e-6)


def test_q_limits_are_respected():
    case = load_case(ROOT / "cases" / "json" / "ieee118.json")
    r = run_load_flow(case, SolverOptions("nr", enforce_q_limits=True))
    assert r.converged
    assert r.switched_to_pq
    assert not [v for v in r.summary["q_limit_violations"] if v[0] == "Generator"]


def test_out_of_service_line_and_island(tmp_path):
    case = load_case(ROOT / "cases" / "json" / "ieee14.json")
    # take every branch at Bus 8 out of service -> Bus 8 becomes an island
    for ln in case.tables["Line"]:
        if "Bus 8" in (ln["from_node"], ln["to_node"]):
            ln["in_service"] = False
    for tr in case.tables["Transformer"]:
        if "Bus 8" in (tr["hv_node"], tr["lv_node"]):
            tr["in_service"] = False
    r = run_load_flow(case)
    assert r.converged
    assert "Bus 8" in r.network.isolated
    node = next(x for x in r.tables["Result_Node"] if x["node"] == "Bus 8")
    assert math.isnan(node["vm_pu"])


def test_add_elements_and_save_roundtrip(tmp_path):
    case = load_case(ROOT / "cases" / "json" / "ieee14.json")
    bus = case.new_row("Node")
    bus["base_kv"] = 135
    case.tables["Node"].append(bus)
    line = case.new_row("Line")
    line.update(from_node="Bus 5", to_node=bus["name"], length_km=10, r_ohm_per_km=0.1, x_ohm_per_km=0.4, c_nf_per_km=10)
    case.tables["Line"].append(line)
    load = case.new_row("Load")
    load.update(node=bus["name"], p_mw=10, q_mvar=3)
    case.tables["Load"].append(load)
    r = run_load_flow(case)
    assert r.converged
    out = tmp_path / "modified.json"
    save_case(case, out, r.tables)
    again = load_case(out)
    r2 = run_load_flow(again)
    assert r2.summary["p_loss_mw"] == pytest.approx(r.summary["p_loss_mw"], abs=1e-9)
    xlsx = tmp_path / "modified.xlsx"
    save_case(case, xlsx, r.tables)
    assert run_load_flow(load_case(xlsx)).summary["p_loss_mw"] == pytest.approx(r.summary["p_loss_mw"], abs=1e-9)


def test_studies_run():
    case = load_case(ROOT / "cases" / "json" / "ieee14.json")
    rows = contingency_n1(case, SolverOptions("nr"))
    assert len(rows) == 15 + 5
    res = max_loadability(case, SolverOptions("nr"), step=0.5)
    assert res["factor"] > 1.5
    assert scaled_case(case, 2.0).tables["Load"][0]["p_mw"] == pytest.approx(2 * case.tables["Load"][0]["p_mw"])
