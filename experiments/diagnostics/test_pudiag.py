"""Checks of the prototype against itself. Run with ``pytest experiments/diagnostics``
in an environment that has pandapower and the perunit wheel."""

import copy
import json

import numpy as np
import pandapower.networks as pn
import pytest

import scenarios
from pudiag import diagnose
from pudiag.evidence import loadability
from pudiag.network import kernel_problem, unloaded_start

HEALTHY = ["case9", "case14", "case30", "case118", "case300", "mv_oberrhein", "example_multivoltage", "create_cigre_network_mv"]


@pytest.mark.parametrize("name", HEALTHY)
def test_healthy_networks_raise_no_alarm(name):
    report = diagnose(getattr(pn, name)())
    assert [d.code for d in report.diagnostics if d.severity != "note"] == []
    assert report.power_flow["converged"]


@pytest.mark.parametrize("name", HEALTHY)
def test_continuation_reaches_full_load_on_healthy_networks(name):
    net = getattr(pn, name)()
    problem = kernel_problem(copy.deepcopy(net))
    assert loadability(problem, unloaded_start(net, problem))["factor"] == 1.0


def test_diagnose_leaves_the_network_alone():
    net, _ = scenarios.SCENARIOS["oberrhein_load_x1000"]()
    before = {name: net[name].copy() for name in ("bus", "load", "line", "trafo", "switch", "ext_grid")}
    had_results = "_ppc" in net and net._ppc is not None
    diagnose(net)
    for name, table in before.items():
        assert net[name].equals(table), name
    assert ("_ppc" in net and net._ppc is not None) == had_results


@pytest.mark.parametrize("name, code, place", [
    ("case118_load_x1000", "PU0240", ("load", 10)),
    ("oberrhein_line_x0", "PU0213", ("line", 34)),
    ("case118_line_x0", "PU0201", ("line", 8)),
    ("oberrhein_trafo_swapped", "PU0208", ("trafo", 114)),
    ("oberrhein_tap_pos", "PU0210", ("trafo", 114)),
    ("case118_gen_vm_kv", "PU0220", ("gen", 5)),
    ("oberrhein_bus_vn_wrong", "PU0230", ("bus", 192)),
    ("case118_trafo_shift", "PU0301", ("trafo", 0)),
])
def test_the_first_finding_names_the_faulty_element(name, code, place):
    net, _ = scenarios.SCENARIOS[name]()
    first = diagnose(net).sorted()[0]
    assert (first.code, first.location.table, first.location.index) == (code, *place)


def test_a_verified_fix_makes_the_power_flow_converge():
    import pandapower as pp
    net, _ = scenarios.SCENARIOS["case118_load_x1000"]()
    with pytest.raises(pp.LoadflowNotConverged):
        pp.runpp(net)
    fix = next(f for f in diagnose(net).sorted()[0].fixes if f.verified)
    for edit in fix.edits:
        net[edit.table].at[edit.index, edit.column] = edit.value
    pp.runpp(net)
    assert net.converged and 0.9 < net.res_bus.vm_pu.min()


def test_an_island_is_an_error_although_runpp_returns_normally():
    import pandapower as pp
    net, info = scenarios.SCENARIOS["oberrhein_island"]()
    pp.runpp(net)
    assert net.converged
    first = diagnose(net).sorted()[0]
    assert first.code == "PU0102" and first.severity == "error"
    switch = info["location"][0][1]
    assert any(edit.table == "switch" and edit.index == switch and fix.verified for fix in first.fixes for edit in fix.edits)


def test_the_solver_finds_a_culprit_the_data_checks_cannot_see():
    # case118 has no usable ratings and the load is too small a multiple of its
    # peers for the data check; only taking it out shows what it does.
    net = pn.case118()
    net.load.loc[10, ["p_mw", "q_mvar"]] *= 80.0
    report = diagnose(net)
    first = report.sorted()[0]
    assert (first.code, first.location.table, first.location.index) == ("PU0402", "load", 10)


def test_reports_are_json_and_text():
    net, _ = scenarios.SCENARIOS["oberrhein_length_m"]()
    report = diagnose(net)
    data = json.loads(report.to_json())
    assert data["schema"] == "pudiag/0" and data["diagnostics"][0]["location"]["table"] == "line"
    assert report.to_text().startswith("error[PU0203]")


def test_case57_as_shipped_is_flagged():
    report = diagnose(pn.case57())
    assert [d.code for d in report.errors()] == ["PU0501"]
    assert np.isclose(report.errors()[0].value, 0.7199, atol=1e-3)


@pytest.mark.parametrize("name", ["GBreducednetwork", "case24_ieee_rts"])
def test_phase_shifters_and_long_cables_are_not_alarms(name):
    # Quadrature boosters shift by a few degrees on purpose; the cable of the
    # reliability test system generates more reactive power than its rating.
    report = diagnose(getattr(pn, name)())
    assert [d.code for d in report.diagnostics if d.severity != "note"] == []


def test_an_equivalent_with_negative_resistances_is_one_note():
    report = diagnose(pn.case145())
    assert not [d for d in report.diagnostics if d.code == "PU0202"]
    assert sum(d.code == "PU0204" and d.location.column == "r_ohm_per_km" for d in report.diagnostics) == 1
