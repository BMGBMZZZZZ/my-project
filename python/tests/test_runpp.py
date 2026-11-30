"""perunit.runpp on live pandapower networks, against pandapower.runpp."""

import copy

import numpy as np
import pytest

import perunit

pp = pytest.importorskip("pandapower")
pn = pytest.importorskip("pandapower.networks")

CASES = ["case9", "case14", "case30", "case118", "case300", "case1354pegase"]


@pytest.mark.parametrize("name", CASES)
def test_result_tables_equal_pandapowers(name):
    net = getattr(pn, name)()
    theirs = copy.deepcopy(net)
    pp.runpp(theirs)
    perunit.runpp(net)
    assert net.converged
    compared = 0
    for table in ("res_bus", "res_line", "res_trafo", "res_ext_grid", "res_gen", "res_load", "res_sgen", "res_shunt"):
        ours, reference = net[table], theirs[table]
        assert list(ours.index) == list(reference.index), table
        for column in ours.columns:
            assert column in reference.columns, f"{table}.{column}"
            a, b = ours[column].to_numpy(dtype=float), reference[column].to_numpy(dtype=float)
            assert np.array_equal(np.isnan(a), np.isnan(b)), f"{table}.{column}"
            difference = np.nanmax(np.abs(a - b) / np.maximum(np.abs(b), 1.0)) if len(a) else 0.0
            assert difference < 1e-6, f"{name}: {table}.{column} differs by {difference:.2e}"
            compared += 1
    assert compared >= 25


def test_the_network_is_only_given_results():
    net = pn.case30()
    before = {name: net[name].copy() for name in ("bus", "line", "trafo", "load", "gen", "ext_grid", "shunt")}
    perunit.runpp(net)
    for name, table in before.items():
        assert net[name].equals(table), name


def test_elements_that_are_not_modelled_are_named():
    net = pn.mv_oberrhein()
    with pytest.raises(perunit.NetworkError, match=r"switch \(322 rows\)"):
        perunit.runpp(net)


def test_a_missing_value_names_the_element():
    net = pn.case14()
    net.load.loc[3, "p_mw"] = np.nan
    with pytest.raises(perunit.NetworkError, match=r"load\[3\]\.p_mw has no usable value"):
        perunit.runpp(net)
    assert net.converged is False
    net = pn.case14()
    net.line["from_bus"] = net.line.from_bus.astype(float)
    net.line.loc[2, "from_bus"] = np.nan
    with pytest.raises(perunit.NetworkError, match=r"line\[2\]\.from_bus has no value"):
        perunit.runpp(net)


def test_errors_are_value_errors_and_name_what_pandapower_does_not():
    net = pn.case14()
    net.line.loc[5, "x_ohm_per_km"] = 0.0
    with pytest.raises(ValueError, match=r"line\[5\] has no series reactance"):
        perunit.runpp(net)
    perunit.runpp(net, init="flat")  # a flat start does not divide by it
    assert net.converged


def test_no_convergence_is_an_exception_and_a_flag():
    net = pn.case14()
    net.load[["p_mw", "q_mvar"]] *= 20.0
    with pytest.raises(perunit.PowerFlowNotConverged, match="did not converge within 10 Newton steps"):
        perunit.runpp(net)
    assert net.converged is False
    assert issubclass(perunit.PowerFlowNotConverged, perunit.SolverError)


def test_options_are_checked():
    with pytest.raises(ValueError, match="init has to be"):
        perunit.runpp(pn.case9(), init="results")


def test_a_negative_no_load_current_can_be_read_as_a_capacitance():
    # case118 of pandapower's library has four transformers with a negative
    # i0_percent: line charging, written by an old MATPOWER conversion.
    net, physical = pn.case118(), pn.case118()
    assert (net.trafo.i0_percent < 0).sum() == 4
    perunit.runpp(net)
    perunit.runpp(physical, negative_i0="capacitive")
    difference = (physical.res_bus.vm_pu - net.res_bus.vm_pu).abs().max()
    assert 0.005 < difference < 0.03
    # without such transformers the option changes nothing
    a, b = pn.case30(), pn.case30()
    perunit.runpp(a)
    perunit.runpp(b, negative_i0="capacitive")
    assert a.res_bus.equals(b.res_bus)
    with pytest.raises(ValueError, match="negative_i0 has to be"):
        perunit.runpp(pn.case9(), negative_i0="physical")
