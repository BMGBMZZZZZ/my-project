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


# ---------------------------------------------------------------- found by the independent review
def test_every_scenario_report_is_strict_json():
    for name, make in scenarios.SCENARIOS.items():
        net, _ = make()
        json.loads(diagnose(net).to_json())


def test_a_fix_that_changes_nothing_is_not_verified():
    # A line so loaded that Newton needs more steps than runpp allows. Its
    # rating does not enter the power flow, so restoring it cannot be a fix.
    import pandapower as pp
    net = pp.create_empty_network()
    a, b = pp.create_bus(net, 110.0), pp.create_bus(net, 110.0)
    pp.create_ext_grid(net, a)
    pp.create_line(net, a, b, 100.0, "243-AL1/39-ST1A 110.0")
    pp.create_load(net, b, 168.5063, -0.6 * 168.5063)
    net.line.loc[0, "max_i_ka"] = 0.5
    report = diagnose(net)
    assert not any(fix.verified for d in report.diagnostics for fix in d.fixes if d.code == "PU0213")
    assert any(d.code == "PU0404" and d.severity != "note" for d in report.diagnostics)


def test_bringing_back_one_of_two_external_grids_is_not_a_verified_fix():
    net = pn.mv_oberrhein()
    net.ext_grid["in_service"] = False
    first = diagnose(net).sorted()[0]
    assert first.code == "PU0101"
    verified = [fix for fix in first.fixes if fix.verified]
    assert [len(fix.edits) for fix in verified] == [2]


def test_voltage_dependent_loads_withhold_the_solver_evidence():
    net = pn.create_dickert_lv_network(feeders_range="long", linetype="C&OHL", customer="multiple", case="bad")
    net.load["const_z_p_percent"] = 100.0
    net.load["const_z_q_percent"] = 100.0
    codes = [d.code for d in diagnose(net).diagnostics]
    assert "PU0405" in codes and "PU0501" not in codes


def test_large_customers_and_long_lines_are_notes():
    import pandapower as pp
    net = pn.mv_oberrhein(scenario="generation")
    pp.create_sgen(net, int(net.trafo.lv_bus.iloc[0]), p_mw=20.0)
    assert [d.code for d in diagnose(net).diagnostics if d.severity != "note"] == []


def test_other_solver_paths_are_not_reported_as_failures():
    for options in ({"algorithm": "fdbx"}, {"lightsim2grid": True}, {"max_iteration": "auto"}):
        report = diagnose(pn.case118(), **options)
        assert [d.code for d in report.diagnostics if d.severity != "note"] == [], options


def test_ten_and_a_half_kilovolts_on_a_ten_kilovolt_busbar_is_one_level():
    from pudiag.checks import _close
    assert _close(10.5, 10.0, 0.06) and _close(10.0, 10.5, 0.06) and not _close(20.0, 10.0, 0.06)


def test_a_transformer_rated_in_kva_is_blamed_not_its_load():
    import faults
    net, info = faults.make("cigre_mv_der", "trafo_sn_kva", 200)
    first = diagnose(net).sorted()[0]
    assert (first.code, first.location.table, first.location.index) == ("PU0242", "trafo", info["location"][0][1])
