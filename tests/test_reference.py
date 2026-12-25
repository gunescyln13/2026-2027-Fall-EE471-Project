"""Validate the load flow against the reference results in the case files.

Run with:  python -m pytest
"""

from pathlib import Path

import math
import numpy as np
import pytest

from loadflow import SolverOptions, load_case, run_load_flow, save_case
from loadflow.case_io import CaseError, validate_case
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


def _ieee(n):
    return load_case(ROOT / "cases" / "json" / f"ieee{n}.json")


def _voltages(result):
    return {r["node"]: (r["vm_pu"], r["va_degree"]) for r in result.tables["Result_Node"]}


def _same_state(a, b, shift=0.0):
    """Same voltages; angles may differ by a constant (another reference)."""
    va, vb = _voltages(a), _voltages(b)
    for bus in va:
        assert vb[bus][0] == pytest.approx(va[bus][0], abs=1e-7), bus
        assert vb[bus][1] + shift == pytest.approx(va[bus][1], abs=1e-5), bus


@pytest.mark.parametrize("method", ["nr", "fdlf"])
def test_moving_the_slack_keeps_the_operating_point(method):
    opt = SolverOptions(method, max_iter=100)
    base_case = _ieee(14)
    base = run_load_flow(base_case, opt)
    grid = base.tables["Result_ExternalGrid"][0]
    # Bus 2 (generator) becomes slack; the external grid at Bus 1 now has a
    # scheduled P and Q equal to what it supplied as slack
    case = base_case.copy()
    case.set_bus_type("Bus 1", "pq")
    case.set_bus_type("Bus 2", "slack")
    case.tables["ExternalGrid"][0].update(p_mw=grid["p_mw"], q_mvar=grid["q_mvar"])
    moved = run_load_flow(case, opt)
    assert moved.converged
    _same_state(base, moved, shift=_voltages(base)["Bus 2"][1])
    gen2 = moved.tables["Result_Generator"][0]  # the slack generator's P is now a result
    assert gen2["p_mw"] == pytest.approx(base_case.tables["Generator"][0]["p_mw"], abs=1e-3)
    assert moved.summary["p_loss_mw"] == pytest.approx(base.summary["p_loss_mw"], abs=1e-3)
    # same with the external grid bus as pv
    case.set_bus_type("Bus 1", "pv")
    _same_state(base, run_load_flow(case, opt), shift=_voltages(base)["Bus 2"][1])


def test_generator_at_pq_bus_uses_its_q():
    case = _ieee(14)
    base = run_load_flow(case)
    for g, r in zip(case.tables["Generator"], base.tables["Result_Generator"]):
        g["q_mvar"] = r["q_mvar"]
        case.set_bus_type(g["node"], "pq")
    r = run_load_flow(case)
    assert len(r.network.pv) == 0
    _same_state(base, r)


def test_two_slack_buses_in_one_network():
    case = _ieee(14)
    base = run_load_flow(case)
    vm, va = _voltages(base)["Bus 3"]
    grid = {**case.tables["ExternalGrid"][0], "id": 1, "name": "Grid 2", "node": "Bus 3", "vm_pu": vm, "va_degree": va}
    case.tables["ExternalGrid"].append(grid)
    case.set_bus_type("Bus 3", "slack")
    r = run_load_flow(case)
    _same_state(base, r)
    assert [x["node"] for x in r.tables["Slack"]] == ["Bus 1", "Bus 3"]
    assert any("same connected network" in w for w in r.warnings)
    s = r.summary
    assert s["gen_p_mw"] - s["load_p_mw"] - s["shunt_p_mw"] == pytest.approx(s["p_loss_mw"], abs=1e-6)


@pytest.mark.parametrize("method", ["nr", "fdlf", "dc"])
def test_two_islands_each_with_its_own_slack(method):
    opt = SolverOptions(method, max_iter=100)
    a, b = _ieee(14), _ieee(30)
    ra, rb = run_load_flow(a, opt), run_load_flow(b, opt)
    both, other = a.copy(), b.copy()
    for old in b.node_names():
        other.rename_node(old, "B " + old)
    for row in other.tables["Node"]:
        row["name"] = "B " + row["name"]
    for table in both.tables:
        if table != "Network":
            both.tables[table] += other.tables[table]
    r = run_load_flow(both, opt)
    assert r.converged and not r.network.isolated
    expected = {**_voltages(ra), **{"B " + k: v for k, v in _voltages(rb).items()}}
    got = _voltages(r)
    for bus, (vm, va) in expected.items():
        assert got[bus] == (pytest.approx(vm, abs=1e-7), pytest.approx(va, abs=1e-5))
    assert r.summary["p_loss_mw"] == pytest.approx(ra.summary["p_loss_mw"] + rb.summary["p_loss_mw"], abs=1e-4)
    # without its slack the second island is left out and reported
    for row in both.tables["Node"]:
        if row["name"].startswith("B ") and row["bus_type"] == "slack":
            row["bus_type"] = "pq"
    r = run_load_flow(both, opt)
    assert len(r.network.isolated) == 30
    assert any("left out" in w for w in r.warnings)


def test_bus_type_rules(tmp_path):
    case = _ieee(14)
    # a slack bus without ExternalGrid or Generator works, with a warning
    case.set_bus_type("Bus 1", "pq")
    case.set_bus_type("Bus 4", "slack")
    assert any("Bus 4" in m and "1.0 pu" in m for m in validate_case(case))
    r = run_load_flow(case)
    assert r.converged and _voltages(r)["Bus 4"] == (pytest.approx(1.0), pytest.approx(0.0))
    s = r.summary
    assert s["gen_p_mw"] - s["load_p_mw"] - s["shunt_p_mw"] == pytest.approx(s["p_loss_mw"], abs=1e-6)
    # the chosen types survive saving; a file without a slack opens but does not run
    case.set_bus_type("Bus 4", "pq")
    for name in ("no_slack.json", "no_slack.xlsx"):
        save_case(case, tmp_path / name)
        again = load_case(tmp_path / name)
        assert again.bus_type("Bus 1") == "pq" and not again.slack_buses()
        with pytest.raises(CaseError, match="no slack bus"):
            run_load_flow(again)
    # a generator that only passes through a pq bus with an external grid leaves it pq
    gen = {**case.new_row("Generator"), "node": "Bus 1"}
    case.tables["Generator"].append(gen)
    case.source_moved("Generator", None, "Bus 1")
    assert case.bus_type("Bus 1") == "pv"
    gen["node"] = "Bus 4"
    case.source_moved("Generator", "Bus 1", "Bus 4")
    assert (case.bus_type("Bus 1"), case.bus_type("Bus 4")) == ("pq", "pv")
    # adding / removing a generator: pq <-> pv; an external grid changes nothing
    gen = {**case.new_row("Generator"), "node": "Bus 5"}
    case.tables["Generator"].append(gen)
    case.source_moved("Generator", None, "Bus 5")
    assert case.bus_type("Bus 5") == "pv"
    case.tables["Generator"].remove(gen)
    case.source_moved("Generator", "Bus 5", None)
    assert case.bus_type("Bus 5") == "pq"
    case.tables["ExternalGrid"].append({**case.new_row("ExternalGrid"), "node": "Bus 5"})
    case.source_moved("ExternalGrid", None, "Bus 5")
    assert case.bus_type("Bus 5") == "pq"


@pytest.mark.parametrize("method", ["nr", "fdlf", "dc"])
@pytest.mark.parametrize("table", ["Generator", "Load", "Shunt"])
def test_switched_off_equals_deleted(table, method):
    opt = SolverOptions(method, max_iter=100)
    off, deleted = _ieee(30), _ieee(30)
    off.tables[table][0]["in_service"] = False
    del deleted.tables[table][0]
    a, b = run_load_flow(off, opt), run_load_flow(deleted, opt)
    assert a.converged and b.converged
    _same_state(a, b)
    s, d = a.summary, b.summary
    for key in ("p_loss_mw", "gen_p_mw", "load_p_mw", "shunt_q_mvar"):
        assert s[key] == pytest.approx(d[key], abs=1e-6)
    assert a.tables[f"Result_{table}"][0]["p_mw"] == 0 and a.tables[f"Result_{table}"][0]["q_mvar"] == 0


def test_generator_out_of_service_makes_its_bus_pq():
    case = _ieee(14)
    case.tables["Generator"][1]["in_service"] = False  # the only generator at Bus 3
    r = run_load_flow(case)
    net = r.network
    assert net.bus_type[net.index["Bus 3"]] == "pq" and case.bus_type("Bus 3") == "pv"
    assert _voltages(r)["Bus 3"][0] != pytest.approx(1.01, abs=1e-4)
    assert any("Bus 3" in w and "solved as pq" in w for w in r.warnings)
    # a second generator at the bus keeps it pv
    case.tables["Generator"].append({**case.new_row("Generator"), "node": "Bus 3", "vm_pu": 1.01})
    r = run_load_flow(case)
    assert r.network.bus_type[net.index["Bus 3"]] == "pv"
    assert _voltages(r)["Bus 3"][0] == pytest.approx(1.01)


def test_slack_source_out_of_service():
    case = _ieee(14)
    case.tables["ExternalGrid"][0]["in_service"] = False
    with pytest.raises(CaseError, match="no slack bus.*Bus 1"):
        run_load_flow(case)
    case.set_bus_type("Bus 2", "slack")
    r = run_load_flow(case)
    assert r.converged and [x["node"] for x in r.tables["Slack"]] == ["Bus 2"]
    # the slack bus itself out of service
    case = _ieee(14)
    case.tables["Node"][0]["in_service"] = False
    with pytest.raises(CaseError, match="'Bus 1' is out of service"):
        run_load_flow(case)


def test_bus_out_of_service_takes_its_elements_out():
    case = _ieee(14)
    case.tables["Node"][2]["in_service"] = False  # Bus 3: generator, load, two lines
    r = run_load_flow(case)
    other = _ieee(14)
    for table in ("Line", "Generator", "Load"):
        other.tables[table] = [x for x in other.tables[table] if "Bus 3" not in (x.get("node"), x.get("from_node"), x.get("to_node"))]
    del other.tables["Node"][2]
    ref = run_load_flow(other)
    assert r.converged and r.network.n == 13
    for bus, v in _voltages(ref).items():
        assert _voltages(r)[bus] == pytest.approx(v, abs=1e-7)
    assert r.summary["load_p_mw"] == pytest.approx(259.0 - 94.2)


def test_in_service_is_optional_and_saved(tmp_path):
    import json

    case = _ieee(14)
    assert all(g["in_service"] for g in case.tables["Generator"])  # the course files do not have the column
    case.tables["Load"][0]["in_service"] = False
    for name in ("off.json", "off.xlsx"):
        save_case(case, tmp_path / name)
        again = load_case(tmp_path / name)
        assert [x["in_service"] for x in again.tables["Load"]] == [False] + [True] * 10
    # a case saved while no slack is available can be opened again
    case.tables["ExternalGrid"][0]["in_service"] = False
    save_case(case, tmp_path / "x.json")
    assert json.loads((tmp_path / "x.json").read_text())["ExternalGrid"]["in_service"] == [False]
    assert load_case(tmp_path / "x.json").bus_type("Bus 1") == "slack"


def test_values_are_checked():
    from loadflow.case_io import coerce, range_problem

    assert coerce("1,05", "float") == 1.05 and coerce(" 3 ", "int") == 3
    for bad, ftype in (("abc", "float"), ("", "float"), ("1.5", "int"), ("nan", "float"), ("1.000,5", "float")):
        with pytest.raises(ValueError):
            coerce(bad, ftype)
    assert range_problem("Line", "length_km", 0.0) and range_problem("Transformer", "vn_hv_kv", -1.0)
    assert range_problem("Line", "x_ohm_per_km", -1.0) is None  # series capacitor, used in IEEE 300
    # a bad value in a file: the case opens, the message names it, the load flow does not run
    case = _ieee(14)
    case.tables["Generator"][0]["vm_pu"] = 0.0
    with pytest.raises(CaseError, match="Generator 'Gen 0': vm_pu must be greater than 0"):
        run_load_flow(case)
    case.tables["Generator"][0]["in_service"] = False
    assert run_load_flow(case).converged


def test_new_elements_fit_their_bus():
    case = _ieee(14)  # Bus 1: 135 kV, Bus 9: 0.208 kV
    kv = {r["name"]: r["base_kv"] for r in case.tables["Node"]}
    shunt = case.new_row("Shunt", "Bus 9")
    assert (shunt["node"], shunt["nom_u_kv"]) == ("Bus 9", kv["Bus 9"])
    assert case.new_row("Node", "Bus 1")["base_kv"] == 135 and case.new_row("Node", "Bus 9")["base_kv"] == 0.208
    line = case.new_row("Line", "Bus 9")
    assert line["from_node"] == "Bus 9" and kv[line["to_node"]] == kv["Bus 9"]
    tr = case.new_row("Transformer", "Bus 9")
    assert kv[tr["hv_node"]] > kv[tr["lv_node"]]
    assert (tr["vn_hv_kv"], tr["vn_lv_kv"]) == (kv[tr["hv_node"]], kv[tr["lv_node"]])
    # moving it: the rated voltage follows, unless the user has set another value
    shunt["node"] = "Bus 1"
    assert case.follow_bus_voltage("Shunt", shunt, "node", "Bus 9") == "nom_u_kv" and shunt["nom_u_kv"] == 135
    shunt.update(nom_u_kv=140.0, node="Bus 9")
    assert case.follow_bus_voltage("Shunt", shunt, "node", "Bus 1") is None and shunt["nom_u_kv"] == 140.0


@pytest.mark.parametrize("method", ["nr", "fdlf"])
def test_no_results_without_convergence(method):
    from loadflow.studies import scaled_case

    # stopped too early: the mismatch is still falling
    r = run_load_flow(_ieee(14), SolverOptions(method, max_iter=2))
    assert not r.converged and r.tables == {} and r.summary == {}
    assert any("MW/MVAR, at Bus" in h for h in r.hints)
    assert any("increase Max. iterations" in h for h in r.hints)
    # loaded beyond the limit
    r = run_load_flow(scaled_case(_ieee(14), 6.0), SolverOptions(method, max_iter=50))
    assert not r.converged and r.tables == {} and r.summary == {} and r.hints
    with pytest.raises(KeyError):
        r.summary["p_loss_mw"]


def test_purely_resistive_line():
    case = _ieee(14)
    case.tables["Line"][3]["x_ohm_per_km"] = 0.0
    assert run_load_flow(case).converged
    assert run_load_flow(case, SolverOptions(init="dc")).converged
    for method in ("fdlf", "dc"):
        with pytest.raises(CaseError, match="zero reactance in Line 3"):
            run_load_flow(case, SolverOptions(method))


def test_previous_start_without_previous_solution():
    failed = run_load_flow(_ieee(14), SolverOptions(max_iter=1))
    for previous in (None, failed):
        r = run_load_flow(_ieee(14), SolverOptions(init="previous"), previous)
        assert r.converged and any("flat start was used" in w for w in r.warnings)


def test_check_case_reports_buses_without_supply():
    from loadflow.network import check_case

    case = _ieee(14)
    assert check_case(case) == []
    for ln in case.tables["Line"]:
        if "Bus 14" in (ln["from_node"], ln["to_node"]):
            ln["in_service"] = False
    msgs = check_case(case)
    assert len(msgs) == 1 and msgs[0].endswith(": Bus 14")
    assert run_load_flow(case).warnings == msgs


def test_n1_ranks_lost_load_first():
    case = load_case(ROOT / "cases" / "json" / "ieee30.json")
    load_at = {}
    for ld in case.tables["Load"]:
        load_at[ld["node"]] = load_at.get(ld["node"], 0.0) + ld["p_mw"]
    # a bus that is already cut off must not be counted for every outage
    case.tables["Node"].append({**case.tables["Node"][-1], "id": 999, "name": "Lonely bus"})
    rows = contingency_n1(case, SolverOptions("nr"))
    n_islands = sum(1 for r in rows if r["isolated_buses"])
    assert n_islands == 3
    ranks = [0 if not r["converged"] else 1 if r["isolated_buses"] else 2 for r in rows]
    assert ranks == sorted(ranks)
    lost = [r["lost_load_mw"] for r in rows if r["isolated_buses"]]
    assert lost == sorted(lost, reverse=True)
    assert lost[0] == pytest.approx(load_at["Bus 26"])


@pytest.mark.parametrize("name", ["ieee14", "ieee118", "ieee300"])
def test_sparse_jacobian_equals_full_jacobian(name):
    from loadflow import solvers

    net = run_load_flow(load_case(ROOT / "cases" / "json" / f"{name}.json")).network
    rng = np.random.default_rng(1)
    build = solvers.SparseJacobian(net.Ybus, net.pv, net.pq)
    for _ in range(3):
        Vm, Va = rng.uniform(0.9, 1.1, net.n), rng.uniform(-0.6, 0.6, net.n)
        full = solvers.jacobian(net.Ybus, Vm, Va, net.pv, net.pq)
        assert np.abs(build(Vm, Va) - full).max() < 1e-9


def test_timing_analysis():
    from loadflow.studies import timing_analysis

    case = load_case(ROOT / "cases" / "json" / "ieee14.json")
    rows = timing_analysis(case, SolverOptions("nr"), max_runs=2)
    assert [r["converged"] for r in rows] == [True] * 4
    assert rows[0]["iterations"] == rows[1]["iterations"] == 4
    assert all(0 < r["solver_ms"] < r["total_ms"] for r in rows)
    case.tables["Line"][3]["x_ohm_per_km"] = 0.0  # only Newton-Raphson can solve this
    rows = timing_analysis(case, SolverOptions("nr"), max_runs=1)
    assert [r["converged"] for r in rows] == [True, True, False, False]
    assert "zero reactance" in rows[2]["note"]


def test_phase_shift_between_voltage_levels():
    """A 30 degree vector group turns the angles behind the transformers and changes nothing else."""
    plain, turned = _ieee(14), _ieee(14)
    for t in turned.tables["Transformer"][:3]:  # 4-7, 4-9 and 5-6 join the two voltage levels
        t["shift_degree"] = 30.0
    behind = {f"Bus {k}" for k in range(6, 15)}
    for opt in (SolverOptions(), SolverOptions(init="dc"), SolverOptions("fdlf", max_iter=100), SolverOptions("dc")):
        want, got = run_load_flow(plain, opt), run_load_flow(turned, opt)
        assert got.converged and got.iterations == want.iterations
        for a, b in zip(want.tables["Result_Node"], got.tables["Result_Node"]):
            assert b["vm_pu"] == pytest.approx(a["vm_pu"], abs=1e-7)
            assert b["va_degree"] == pytest.approx(a["va_degree"] - (30 if a["node"] in behind else 0), abs=1e-5)
        for a, b in zip(want.tables["Result_Transformer"], got.tables["Result_Transformer"]):
            assert b["p_hv_mw"] == pytest.approx(a["p_hv_mw"], abs=1e-4)


def test_copy_is_independent():
    case = load_case(ROOT / "cases" / "json" / "ieee14.json")
    c = case.copy()
    c.tables["Load"][0]["p_mw"] = 999.0
    c.tables["Line"].pop()
    assert case.tables["Load"][0]["p_mw"] != 999.0
    assert len(case.tables["Line"]) == len(c.tables["Line"]) + 1


def test_studies_run():
    case = load_case(ROOT / "cases" / "json" / "ieee14.json")
    rows = contingency_n1(case, SolverOptions("nr"))
    assert len(rows) == 15 + 5
    # Transformer 3 is the only branch to Bus 8 (no load there)
    assert [(r["name"], r["isolated_buses"], r["lost_load_mw"]) for r in rows if r["isolated_buses"]] == [("Transformer 3", 1, 0.0)]
    assert rows[0]["name"] == "Transformer 3"  # all outages converge, so islanding comes first
    res = max_loadability(case, SolverOptions("nr"), step=0.5)
    assert res["factor"] > 1.5
    assert scaled_case(case, 2.0).tables["Load"][0]["p_mw"] == pytest.approx(2 * case.tables["Load"][0]["p_mw"])
