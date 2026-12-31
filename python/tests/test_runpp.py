"""perunit.runpp on live pandapower networks, against pandapower.runpp."""

import cmath
import copy
import functools
import itertools
import math
import warnings

import numpy as np
import pandas as pd
import pytest
from pi_section import pi_section, rounded

import perunit

pp = pytest.importorskip("pandapower")
pn = pytest.importorskip("pandapower.networks")

CASES = ["case9", "case14", "case30", "case118", "case300", "case1354pegase", "mv_oberrhein"]


TABLES = ("res_bus", "res_line", "res_trafo", "res_ext_grid", "res_load", "res_sgen", "res_shunt", "res_gen", "res_switch", "res_trafo3w", "res_impedance", "res_ward", "res_xward", "res_storage", "res_motor", "res_dcline")


def feeder(shift=True):
    """110 kV grid, a 110/20 kV transformer and a 20 kV feeder with a load and a static generator."""
    net = pp.create_empty_network(sn_mva=100.0)
    for vn_kv in (110.0, 110.0, 20.0, 20.0, 20.0):
        pp.create_bus(net, vn_kv)
    pp.create_ext_grid(net, 0, vm_pu=1.02)
    pp.create_line(net, 0, 1, 10.0, "149-AL1/24-ST1A 110.0")
    pp.create_transformer(net, 1, 2, "25 MVA 110/20 kV")
    pp.create_line(net, 2, 3, 2.0, "NA2XS2Y 1x240 RM/25 12/20 kV")
    pp.create_line(net, 3, 4, 2.0, "NA2XS2Y 1x240 RM/25 12/20 kV")
    pp.create_load(net, 4, 1.0, 0.2)
    pp.create_sgen(net, 3, 0.5)
    if not shift:
        net.trafo["shift_degree"] = 0.0
    return net


def loading_of_three_windings(net):
    """pandapower's, and where a transformer in service has none because one side is at a bus out of service, that of
    the other sides (difference 28 of the report of M2)."""
    t, table = net.trafo3w, net.res_trafo3w
    of_sides = [table[f"i_{side}_ka"] * t[f"vn_{side}_kv"] * math.sqrt(3.0) / t[f"sn_{side}_mva"] * 100.0 for side in ("hv", "mv", "lv")]
    return table.loading_percent.fillna(pd.concat(of_sides, axis=1).max(axis=1).where(t.in_service))


def assert_same_results(net, *, tolerance=1e-6, context="", **options):
    """Runs both on copies of ``net`` and compares every table perunit writes:
    columns and their order, row labels, dtypes, where NaN stands, values."""
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    pp.runpp(theirs, **options)
    # in pandapower's readings, which are not perunit's defaults
    if options.get("enforce_q_lims"):
        options["enforce_q_lims"] = "pandapower"
    perunit.runpp(ours, voltage_dependent_loads="pandapower", negative_i0="pandapower", **options)
    assert ours.converged is True
    if len(net.trafo3w):
        theirs.res_trafo3w["loading_percent"] = loading_of_three_windings(theirs)
    compared = 0
    for table in TABLES:
        a, b = ours[table], theirs[table]
        where = f"{context} {table}".strip()
        assert list(a.columns) == list(b.columns), where
        assert list(a.index) == list(b.index), where
        assert a.index.dtype == b.index.dtype, where
        for column in b.columns:
            assert a[column].dtype == b[column].dtype, f"{where}.{column}"
            x, y = a[column].to_numpy(dtype=float), b[column].to_numpy(dtype=float)
            assert np.array_equal(np.isnan(x), np.isnan(y)), f"{where}.{column}: {x} against {y}"
            difference = np.nanmax(np.abs(x - y) / np.maximum(np.abs(y), 1.0)) if np.isfinite(y).any() else 0.0
            assert difference < tolerance, f"{where}.{column} differs by {difference:.2e}"
            compared += 1
    return ours, theirs, compared


@pytest.mark.parametrize("name", CASES)
def test_result_tables_equal_pandapowers(name):
    _, _, compared = assert_same_results(getattr(pn, name)(), context=name)
    assert compared == 99


def test_the_split_at_a_reference_bus_follows_from_the_solution():
    # difference 24 of the report of M2
    net = pp.create_empty_network(sn_mva=1.0)
    pp.create_buses(net, 2, 20.0)
    pp.create_ext_grid(net, 0)
    pp.create_line(net, 0, 1, 6.0, "NA2XS2Y 1x240 RM/25 12/20 kV")
    pp.create_load(net, 1, 5.0, 3.5)
    pp.create_gen(net, 0, 1.0, 1.0, min_q_mvar=-1.0, max_q_mvar=8.0)
    pp.create_gen(net, 1, 1.0, 1.05, min_q_mvar=-2.0, max_q_mvar=2.0)
    # In the first round the far machine holds 1.05 p.u. and presses 34 Mvar
    # into the grid, so the one beside the grid is at its lowest. Then the far
    # one is held at 2 Mvar, and 1.3 Mvar are asked for at the grid.
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    pp.runpp(theirs, enforce_q_lims=True)
    for limits in (True, "pandapower"):
        perunit.runpp(ours, enforce_q_lims=limits)
        assert np.allclose(ours.res_bus.to_numpy(), theirs.res_bus.to_numpy(), atol=1e-7)
        assert np.allclose(ours.res_gen.q_mvar, [1.3037, 2.0], atol=1e-4) and abs(ours.res_ext_grid.q_mvar[0]) < 1e-9
    assert np.allclose(theirs.res_gen.q_mvar, [-1.0, 2.0], atol=1e-6)
    total = [n.res_gen.q_mvar[0] + n.res_ext_grid.q_mvar[0] for n in (ours, theirs)]
    assert abs(total[0] - total[1]) < 1e-6


def test_iron_losses_whose_side_is_not_given_are_at_the_high_voltage_side():
    # difference 25 of the report of M2: pandapower leaves them out
    losses = {}
    for side in ("hv", None, np.nan):
        net = three_winding_station()
        net.trafo3w["loss_side"] = pd.Series([side], index=net.trafo3w.index, dtype=object)
        perunit.runpp(net)
        losses[str(side)] = net.res_trafo3w.pl_mw.iloc[0]
    assert losses["None"] == losses["nan"] == losses["hv"]
    pp.runpp(net)
    assert net.res_trafo3w.pl_mw.iloc[0] < losses["hv"] - 0.9 * net.trafo3w.pfe_kw.iloc[0] / 1000.0
    net.trafo3w["loss_side"] = "star"
    with pytest.raises(perunit.NetworkError, match="loss_side has to be"):
        perunit.runpp(net)


def test_external_grids_and_generators_share_as_in_pandapower():
    def variant(build, shift=True):
        net = feeder(shift)
        build(net)
        return net

    variants = {
        "generator at the bus of the external grid": lambda n: pp.create_gen(n, 0, 0.5, 1.02),
        "slack generator at the bus of the external grid": lambda n: pp.create_gen(n, 0, 0.5, 1.02, slack=True),
        "two generators and two external grids at one bus": lambda n: (
            pp.create_gen(n, 0, 0.5, 1.02),
            pp.create_gen(n, 0, 0.2, 1.02),
            pp.create_ext_grid(n, 0, 1.02),
        ),
        "two generators at one bus": lambda n: (pp.create_gen(n, 3, 0.5, 1.01), pp.create_gen(n, 3, 0.2, 1.01)),
        "two generators with different reactive ranges": lambda n: (
            pp.create_gen(n, 3, 0.5, 1.01, min_q_mvar=-1, max_q_mvar=1),
            pp.create_gen(n, 3, 0.2, 1.01, min_q_mvar=-1, max_q_mvar=3),
        ),
        "one generator with limits, one without": lambda n: (
            pp.create_gen(n, 3, 0.5, 1.01, min_q_mvar=-1, max_q_mvar=1),
            pp.create_gen(n, 3, 0.2, 1.01),
        ),
    }
    for name, build in variants.items():
        assert_same_results(variant(build), context=name)
    # ranges without width, which have no share of what is asked for beyond them
    for ranges in ([(0, 0), (1, 1)], [(0, 0), (0, 0), (2, 2)], [(0, 0), (-3, 3)], [(0.5, 0.5), (0.5, 0.5)], [(-1, 2), (-1, 2)]):
        net = feeder()
        for low, high in ranges:
            pp.create_gen(net, 3, 0.1, 1.01, min_q_mvar=low, max_q_mvar=high)
        assert_same_results(net, context=f"ranges {ranges}")
    without_shift = {
        "slack generator away from the external grid": lambda n: pp.create_gen(n, 4, 0.5, 1.02, slack=True),
        "two slack generators and a generator at one bus": lambda n: (
            pp.create_gen(n, 4, 0.5, 1.02, slack=True),
            pp.create_gen(n, 4, 0.3, 1.02, slack=True),
            pp.create_gen(n, 4, 0.1, 1.02),
        ),
    }
    for name, build in without_shift.items():
        assert_same_results(variant(build, shift=False), context=name)

    # Two external grids at one bus with different slack weights: pandapower's
    # split depends on the start (it adds the weighted losses to an equal
    # split of the DC result). perunit splits by weight; the sum is the same.
    net = feeder()
    pp.create_ext_grid(net, 0, 1.02, slack_weight=3.0)
    theirs = copy.deepcopy(net)
    pp.runpp(theirs)
    perunit.runpp(net)
    assert net.res_ext_grid.p_mw.sum() == pytest.approx(theirs.res_ext_grid.p_mw.sum(), abs=1e-8)
    assert net.res_ext_grid.p_mw[1] == pytest.approx(3 * net.res_ext_grid.p_mw[0])

    # A slack generator alone balances the network: its power is the result, not its schedule.
    net = feeder(shift=False)
    pp.create_gen(net, 4, 0.5, 1.02, slack=True)
    net.ext_grid["in_service"] = False
    ours, _, _ = assert_same_results(net, context="slack generator alone")
    assert abs(ours.res_gen.p_mw[0] - 0.5) > 0.01
    assert ours.res_ext_grid.isna().all().all()


def test_what_is_out_of_service_gets_the_rows_pandapower_writes():
    # elements out of service at buses in service
    net = feeder()
    pp.create_line(net, 3, 4, 2.0, "NA2XS2Y 1x240 RM/25 12/20 kV", in_service=False)
    pp.create_transformer(net, 1, 2, "25 MVA 110/20 kV", in_service=False)
    pp.create_shunt(net, 4, 1.0, in_service=False)
    pp.create_shunt(net, 4, 0.3)
    pp.create_gen(net, 4, 0.1, 1.0, in_service=False)
    pp.create_ext_grid(net, 4, in_service=False)
    pp.create_load(net, 4, 1.0, in_service=False)
    pp.create_sgen(net, 4, 1.0, in_service=False)
    ours, _, _ = assert_same_results(net, context="elements out of service")
    assert ours.res_line.loc[3, "p_from_mw"] == 0.0 and ours.res_line.loc[3, "vm_from_pu"] > 0.9

    # elements in service at a bus out of service; the line to it stays, open at that end
    net = feeder()
    net.bus.loc[4, "in_service"] = False
    pp.create_shunt(net, 4, 1.0)
    pp.create_gen(net, 4, 0.1, 1.0)
    ours, _, _ = assert_same_results(net, context="bus out of service")
    assert abs(ours.res_line.loc[2, "q_from_mvar"]) > 0.05  # the cable still charges
    assert np.isnan(ours.res_bus.loc[4, "vm_pu"]) and ours.res_line.loc[2, "vm_to_pu"] > 1.0

    # the same at the from-side of a line and the low-voltage side of a transformer
    net = feeder()
    net.bus.loc[2, "in_service"] = False
    pp.create_ext_grid(net, 3, 1.0)
    assert_same_results(net, context="transformer bus out of service")


def test_inputs_that_pandapower_reads_and_perunit_models():
    net = feeder()
    net.trafo["leakage_resistance_ratio_hv"] = 0.3
    net.trafo["leakage_reactance_ratio_hv"] = 0.2
    assert_same_results(net, tolerance=1e-8, context="leakage shares")

    net = feeder()
    pp.create_shunt(net, 4, 1.0, p_mw=0.1)
    net.shunt["step"] = 1.5
    assert_same_results(net, context="a fraction of a shunt step")


def test_inputs_that_pandapower_reads_and_perunit_does_not_are_refused():
    def refused(change, message):
        net = feeder()
        pp.runpp(net)
        change(net)
        with pytest.raises(perunit.NetworkError, match=message):
            perunit.runpp(net)
        assert net.converged is False and net.res_bus.isna().all().all()

    refused(
        lambda n: n.__setitem__("user_pf_options", {"enforce_q_lims": True}),
        r"net.user_pf_options stores power-flow options \(enforce_q_lims\)",
    )
    refused(
        lambda n: pp.create_ext_grid(n, 0, 1.02, va_degree=5.0),
        r"bus 0 has two voltage angles: ext_grid\[0\] asks for 0 degrees, ext_grid\[1\] for 5 degrees",
    )
    refused(lambda n: pp.create_svc(n, 4, 1.0, -10.0, 1.0, 90.0), r"svc \(1 row\)")


def test_values_are_not_bent_into_shape():
    def refused(change, message):
        net = feeder()
        change(net)
        with pytest.raises(perunit.NetworkError, match=message):
            perunit.runpp(net)

    refused(lambda n: n.load.__setitem__("in_service", ["False"]), r"load\[0\]\.in_service is 'False'; the column holds True or False")
    refused(lambda n: n.load.__setitem__("bus", [3.7]), r"load\[0\]\.bus is 3\.7, not an integer")
    refused(lambda n: n.line.__setitem__("parallel", 1.9), r"line\[0\]\.parallel is 1\.9, not an integer")
    refused(lambda n: n.trafo.__setitem__("tap_pos", ["x"]), r"trafo\[0\]\.tap_pos is 'x', not a number")
    refused(lambda n: n.line.__setitem__("max_i_ka", ["a", 1, 1]), r"line\[0\]\.max_i_ka is 'a', not a number")
    refused(lambda n: n.__setitem__("line", None), r"net\.line is not a table")
    refused(lambda n: n.__delitem__("sn_mva"), r"the network has no sn_mva")

    def big_label(n):
        n.load.index = np.array([2**63 + 5], dtype=np.uint64)

    refused(big_label, r"table load has a row label too large")

    def twice(n):
        n["load"] = pd.concat([n.load, n.load[["p_mw"]]], axis=1)

    refused(twice, r"table load has the column 'p_mw' more than once")

    # what loses nothing is taken: whole numbers stored as floats, flags stored as numbers
    # (pandapower itself stops at a bus column of floats)
    net, plain = feeder(), feeder()
    net.load["bus"] = net.load.bus.astype(float)
    net.line["in_service"] = net.line.in_service.astype(int)
    perunit.runpp(net)
    perunit.runpp(plain)
    assert net.res_bus.equals(plain.res_bus)


def test_after_a_failure_no_earlier_result_is_left_standing():
    # an element perunit does not model, with results from pandapower
    def with_svc():
        net = feeder()
        pp.create_svc(net, 4, 1.0, -10.0, 1.0, 90.0)
        pp.runpp(net)
        assert net.converged and net.res_svc.notna().any().any()
        net.svc["in_service"] = False
        return net

    net = with_svc()
    net.load["p_mw"] = 5000.0
    with pytest.raises(perunit.PowerFlowNotConverged):
        perunit.runpp(net)
    assert net.converged is False
    for table in TABLES:
        assert len(net[table]) == len(net[table[4:]]) and net[table].isna().all().all(), table
    assert len(net.res_svc) == 1 and net.res_svc.isna().all().all()

    # a network that grew since its last results: the tables follow it
    net = feeder()
    pp.runpp(net)
    pp.create_bus(net, 20.0)
    pp.create_svc(net, 5, 1.0, -10.0, 1.0, 90.0)
    with pytest.raises(perunit.NetworkError, match="svc"):
        perunit.runpp(net)
    assert len(net.res_bus) == 6 and net.res_bus.isna().all().all()

    # after a success, tables of elements perunit does not model hold no stale numbers either
    for run in (perunit.runpp, perunit.rundcpp):
        net = with_svc()
        run(net)
        assert net.converged is True and net.res_svc.isna().all().all(), run


def test_the_network_is_only_given_results():
    for net in (pn.case30(), pn.case118(), feeder()):
        before = copy.deepcopy(net)
        perunit.runpp(net)
        assert set(net.keys()) == set(before.keys())
        for name in before.keys():
            if name.startswith("res_") or name == "converged":
                continue
            old, new = before[name], net[name]
            assert old.equals(new) if isinstance(old, pd.DataFrame) else old == new, name


def test_elements_that_are_not_modelled_are_named():
    net = feeder()
    pp.create_svc(net, 4, 1.0, -10.0, 1.0, 90.0)
    pp.create_asymmetric_load(net, 3, 0.1, 0.1, 0.1)
    with pytest.raises(perunit.NetworkError, match=r"asymmetric_load \(1 row\), svc \(1 row\)"):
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
    with pytest.raises(ValueError, match=r"line\[5\] has no series reactance, which a DC power flow divides by"):
        perunit.rundcpp(net)
    net.line.loc[5, "r_ohm_per_km"] = 0.0
    with pytest.raises(ValueError, match=r"line\[5\] has no series impedance"):
        perunit.runpp(net)


@pytest.mark.parametrize("shift", [0.0, 150.0])
def test_a_cable_with_a_resistance_only_is_solved(shift):
    # A data sheet of a small cable gives no more. pandapower stops with a
    # FloatingPointError, so the same cable with next to no reactance is
    # what this is held against.
    def network(x_ohm_per_km):
        net = pp.create_empty_network(sn_mva=1.0)
        for vn in (20.0, 0.4, 0.4, 0.4):
            pp.create_bus(net, vn)
        pp.create_ext_grid(net, 0, 1.0)
        pp.create_transformer_from_parameters(net, 0, 1, 0.4, 20.0, 0.4, 1.425, 6.0, 1.35, 0.3375, shift_degree=shift)
        pp.create_line_from_parameters(net, 1, 2, 0.2, 0.2067, 0.0804, 830.0, 0.27)
        pp.create_line_from_parameters(net, 2, 3, 0.03, 1.83, x_ohm_per_km, 0.0, 0.06)
        pp.create_load(net, 2, 0.05, 0.01)
        pp.create_load(net, 3, 0.015, 0.003)
        return net

    expected = network(1e-6)
    pp.runpp(expected, calculate_voltage_angles=True)
    for options in ({}, {"init": "flat"}, {"init": "continuation"}, {"algorithm": "nr_damped"}):
        net = network(0.0)
        perunit.runpp(net, **options)
        assert np.allclose(net.res_bus.vm_pu, expected.res_bus.vm_pu, rtol=0, atol=1e-8), options
        assert np.allclose(net.res_bus.va_degree, expected.res_bus.va_degree, rtol=0, atol=1e-6), options
        assert np.allclose(net.res_line.pl_mw, expected.res_line.pl_mw, rtol=0, atol=1e-8), options
    for algorithm in ("fdxb", "fdbx"):
        with pytest.raises(perunit.NetworkError, match=r"line\[1\] has no series reactance, which the fast-decoupled method divides by"):
            perunit.runpp(network(0.0), algorithm=algorithm)


def test_a_flat_start_finds_the_solution_the_dc_start_finds():
    def same(net):
        flat, dc = copy.deepcopy(net), copy.deepcopy(net)
        perunit.runpp(flat, init="flat")
        perunit.runpp(dc)
        assert np.allclose(flat.res_bus.vm_pu, dc.res_bus.vm_pu, rtol=0, atol=1e-8)
        turned = (flat.res_bus.va_degree - dc.res_bus.va_degree + 180.0) % 360.0 - 180.0
        assert np.allclose(turned, 0.0, rtol=0, atol=1e-6)

    # The angle of the reference is the start of every bus. From 0 degrees
    # one cable behind a grid at 90 degrees "converges" at 0.007 p.u.
    for angle in range(0, 360, 30):
        net = pp.create_empty_network(sn_mva=1.0)
        pp.create_buses(net, 2, 20.0)
        pp.create_ext_grid(net, 0, 1.0, va_degree=angle)
        pp.create_line(net, 0, 1, 5.0, "NA2XS2Y 1x240 RM/25 12/20 kV")
        pp.create_load(net, 1, 5.0, 1.0)
        same(net)
    # So are the vector groups on the way, whichever side feeds
    for first, second, feeder_at in itertools.product((0, 150, 330), (0, 150, 330), (0, 2)):
        net = pp.create_empty_network(sn_mva=10.0)
        for vn in (110.0, 20.0, 0.4):
            pp.create_bus(net, vn)
        pp.create_ext_grid(net, feeder_at, 1.0, va_degree=20.0)
        pp.create_transformer_from_parameters(net, 0, 1, 25.0, 110.0, 20.0, 0.4, 12.0, 14.0, 0.07, shift_degree=first)
        pp.create_transformer_from_parameters(net, 1, 2, 1.0, 20.0, 0.4, 1.0, 6.0, 1.7, 0.17, shift_degree=second)
        pp.create_load(net, 1, 0.3 if feeder_at else 8.0, 0.1)
        pp.create_load(net, 2 - feeder_at, 0.2, 0.05)
        same(net)


# every way to solve a power flow
STARTS = {
    "defaults": {},
    "flat": {"init": "flat"},
    "continuation": {"init": "continuation"},
    "step control": {"algorithm": "nr_damped"},
    "fdxb": {"algorithm": "fdxb", "max_iteration": 60},
    "fdbx": {"algorithm": "fdbx", "max_iteration": 60},
}


def test_a_generator_beside_a_busbar_is_solved_to_the_state_it_can_be_operated_at():
    # 110/20 kV, 40 MVA, 12 %, with 8 MW and 2 Mvar at the busbar and a
    # generator of 5 MW behind a cable. The equations have two solutions. By
    # hand, without the resistances and the 3 MW: at 1.05 p.u. the generator
    # feeds 1.05 (1.05 - 1) / 0.12 * 40 = 17.5 Mvar into the grid if the
    # voltages at the transformer are in phase, and 1.05 (1.05 + 1) / 0.12 *
    # 40 = 717.5 Mvar if they are half a turn apart, 17 times its rating.
    for metres, setpoint, shift in itertools.product((1, 10, 100), (0.95, 1.0, 1.05, 1.1), (0, 150)):
        net = pp.create_empty_network(sn_mva=1.0)
        pp.create_buses(net, 1, 110.0)
        pp.create_buses(net, 2, 20.0)
        pp.create_ext_grid(net, 0)
        pp.create_transformer_from_parameters(net, 0, 1, 40.0, 110.0, 20.0, 0.4, 12.0, 0.0, 0.0, shift_degree=shift)
        pp.create_line_from_parameters(net, 1, 2, metres / 1000, r_ohm_per_km=0.1, x_ohm_per_km=0.1, c_nf_per_km=300.0, max_i_ka=0.6)
        pp.create_load(net, 1, 8.0, 2.0)
        pp.create_gen(net, 2, 5.0, vm_pu=setpoint, min_q_mvar=-5.0, max_q_mvar=5.0)
        by_hand = setpoint * (setpoint - 1) / 0.12 * 40 + 2
        for start, options in STARTS.items():
            case = (metres, setpoint, shift, start)
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                perunit.runpp(net, **options)
            assert net.res_gen.q_mvar[0] == pytest.approx(by_hand, abs=0.6), case
            assert net.res_trafo.loading_percent[0] < 105, case
            # it is a solution: pandapower stays where it is
            vm, va = net.res_bus.vm_pu.to_numpy(copy=True), net.res_bus.va_degree.to_numpy(copy=True)
            pp.runpp(net, init_vm_pu=vm, init_va_degree=va, calculate_voltage_angles=True)
            assert np.allclose(net.res_bus.vm_pu, vm, rtol=0, atol=1e-7), case
            assert np.allclose(net.res_bus.va_degree, va, rtol=0, atol=1e-5), case
        # held at its limit of 5 Mvar, or at its setpoint if that takes less
        perunit.runpp(net, enforce_q_lims=True)
        busbar = 1 + 0.12 * (min(max(by_hand, -5), 5) - 2) / 40
        assert net.res_bus.vm_pu[1] == pytest.approx(busbar, abs=2e-3), (metres, setpoint, shift)


def test_a_generator_behind_a_coupler_is_solved_to_the_state_it_can_be_operated_at():
    # Two sections of a busbar with a coupler between them, the grid behind
    # 30 km of line at the first and a generator at the second, both at the
    # same voltage. The coupler is as good as a joint, so there is next to no
    # reactive power on the line, and its angle is P X / U^2.
    for vn_kv, z_ohm in itertools.product((20.0, 110.0, 380.0), (1e-5, 1e-4, 1e-3, 1e-2)):
        net = pp.create_empty_network()
        pp.create_buses(net, 3, vn_kv)
        pp.create_ext_grid(net, 0, 1.02)
        pp.create_line_from_parameters(net, 0, 1, 30.0, r_ohm_per_km=0.03, x_ohm_per_km=0.3, c_nf_per_km=0.0, max_i_ka=2.0)
        pp.create_switch(net, 1, 2, "b", z_ohm=z_ohm)
        mw = 100.0 * (vn_kv / 380.0) ** 2
        pp.create_load(net, 1, 3 * mw)
        pp.create_gen(net, 2, 2 * mw, vm_pu=1.02)
        degrees = math.degrees(mw * 9.0 / (1.02 * vn_kv) ** 2)
        for (start, options), net.sn_mva in itertools.product(STARTS.items(), (1.0, 100.0)):
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                perunit.runpp(net, **options)
            case = (vn_kv, z_ohm, net.sn_mva, start)
            assert net.res_bus.va_degree[1] == pytest.approx(-degrees, rel=0.02), case
            assert net.res_ext_grid.p_mw[0] == pytest.approx(mw, rel=2e-3), case


TWO_WINDINGS = dict(
    sn_mva=25, vn_hv_kv=110, vn_lv_kv=20, vkr_percent=0.41, vk_percent=12.0, pfe_kw=14, i0_percent=0.07, shift_degree=0,
)  # fmt: skip
THREE_WINDINGS = dict(
    vn_hv_kv=110, vn_mv_kv=20, vn_lv_kv=10, sn_hv_mva=40, sn_mv_mva=25, sn_lv_mva=15,
    vk_hv_percent=10.4, vk_mv_percent=10.4, vk_lv_percent=10.4, vkr_hv_percent=0.28, vkr_mv_percent=0.32, vkr_lv_percent=0.35,
    pfe_kw=35, i0_percent=0.89,
)  # fmt: skip
TAP = dict(tap_side="hv", tap_neutral=0, tap_pos=2, tap_min=-9, tap_max=9, tap_step_percent=1.2, tap_step_degree=0.0)
TAP2 = {f"tap2{name[3:]}": value for name, value in TAP.items()} | dict(tap2_side="lv", tap2_pos=1, tap2_step_percent=1.0)


def substation(*transformers):
    """110, 20 and 10 kV with one transformer per argument, given by the
    parameters pandapower's own functions are called with."""
    net = pp.create_empty_network(sn_mva=1.0)
    for vn_kv in (110.0, 20.0, 10.0):
        pp.create_bus(net, vn_kv)
    pp.create_ext_grid(net, 0)
    pp.create_load(net, 1, 8.0, 2.5)
    for parameters in transformers:
        if "vn_mv_kv" in parameters:
            pp.create_transformer3w_from_parameters(net, 0, 1, 2, **parameters)
        else:
            pp.create_transformer_from_parameters(net, 0, 1, **parameters)
    return net


def test_words_for_a_missing_value_in_a_column_of_text():
    # pandapower's functions leave the word "nan" where a transformer has no
    # tap changer or no type of one, depending on what was created before it
    ratio = dict(tap_changer_type="Ratio")
    without, tapped = THREE_WINDINGS, THREE_WINDINGS | TAP | ratio
    one, two = TWO_WINDINGS | TAP | ratio, TWO_WINDINGS | TAP | ratio | TAP2 | dict(tap2_changer_type="Ratio")
    networks = {
        "3w": substation(without),
        "3w with a tap changer without a type": substation(THREE_WINDINGS | TAP),
        "3w without and with": substation(without, tapped),
        "3w with and without": substation(tapped, without),
        "2w without and with": substation(TWO_WINDINGS, one),
        "2w with and without": substation(one, TWO_WINDINGS),
        "2w with one and with two": substation(one, two),
        "2w with two and with one": substation(two, one),
        "2w with two and with none": substation(two, TWO_WINDINGS),
    }
    words = 0
    for name, net in networks.items():
        for table in (net.trafo, net.trafo3w):
            words += table.select_dtypes(object).isin(perunit._native.MISSING_TEXT).to_numpy().sum()
        assert_same_results(net, context=name)
    assert words > 0
    # the same words, wherever else they may come from
    net = substation(one, two)
    expected = copy.deepcopy(net)
    perunit.runpp(expected)
    assert set(perunit._native.MISSING_TEXT) == {"nan", "None", "<NA>"}
    for word in perunit._native.MISSING_TEXT:
        for column in ("tap2_side", "tap2_changer_type", "vector_group", "name"):
            net.trafo[column] = net.trafo[column].astype(object) if column in net.trafo else None
            net.trafo.loc[0, column] = word
        perunit.runpp(net)
        assert np.array_equal(net.res_bus.vm_pu, expected.res_bus.vm_pu, equal_nan=True), word


def test_a_tap_changer_that_does_not_do_what_it_says_is_named():
    # the numbers are pandapower's; what perunit adds is the warning
    ratio = dict(tap_changer_type="Ratio")

    def warned(net):
        assert_same_results(net)
        with warnings.catch_warnings(record=True) as said:
            warnings.simplefilter("always")
            perunit.runpp(net)
        return [str(warning.message) for warning in said]

    def without(parameters, *names):
        return {name: value for name, value in parameters.items() if name not in names}

    no_effect = "[0]: the tap changer is away from its neutral position and has no effect without {}, as in pandapower."
    for table, plain in (("trafo", TWO_WINDINGS), ("trafo3w", THREE_WINDINGS)):
        assert warned(substation(plain)) == []
        assert warned(substation(plain | TAP | ratio)) == []
        assert warned(substation(plain | TAP | dict(tap_pos=0))) == []
        for missing in ("tap_side", "tap_neutral", "tap_step_percent", "tap_changer_type"):
            message, = warned(substation(without(plain | TAP | ratio, missing)))
            assert message.startswith(table + no_effect.format(missing)), message
        for position in (-9, 9):
            assert warned(substation(plain | TAP | ratio | dict(tap_pos=position))) == []
        for position in (-10, 11):
            message, = warned(substation(plain | TAP | ratio | dict(tap_pos=position)))
            assert message.startswith(f"{table}[0]: tap_pos is outside of the range from tap_min to tap_max, and is"), message
    # both tap changers of one transformer, and several transformers at once
    odd = TWO_WINDINGS | TAP | ratio | dict(tap_pos=50) | TAP2
    messages = warned(substation(odd, odd))
    assert [message.partition(",")[0] for message in messages] == [
        "trafo[0] and trafo[1]: tap_pos is outside of the range from tap_min to tap_max",
        "trafo[0] and trafo[1]: the tap changer is away from its neutral position and has no effect without tap2_changer_type",
    ]
    message, = warned(substation(TWO_WINDINGS | TAP | ratio | TAP2 | dict(tap2_changer_type="Ratio", tap2_pos=-12)))
    assert message.startswith("trafo[0]: tap2_pos is outside of the range from tap2_min to tap2_max")
    # a DC power flow says so too, a short circuit does not read tap changers
    net = substation(TWO_WINDINGS | TAP)
    with pytest.warns(UserWarning, match=r"trafo\[0\]: the tap changer"):
        perunit.rundcpp(net)
    net.ext_grid["s_sc_max_mva"], net.ext_grid["rx_max"] = 1000.0, 0.1
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.calc_sc(net, 1)


def test_a_characteristic_table_of_a_tap_changer_at_no_side_is_named_for_what_it_does():
    # its ratio is left out and its short-circuit voltage is not, as in pandapower
    def net_with(tap_pos, tap_side):
        net = pp.create_empty_network(sn_mva=10.0)
        b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0)]
        pp.create_ext_grid(net, b[0])
        pp.create_transformer_from_parameters(
            net, *b, 25.0, 110.0, 20.0, 0.5, 10.0, 0.0, 0.0, tap_side=tap_side, tap_neutral=0, tap_min=-3, tap_max=3, tap_pos=tap_pos,
            tap_changer_type="Tabular", tap_dependency_table=True, id_characteristic_table=0,
        )  # fmt: skip
        steps = range(-3, 5)
        net["trafo_characteristic_table"] = pd.DataFrame(
            {"id_characteristic": 0, "step": steps, "voltage_ratio": [1 + 0.02 * step for step in steps], "angle_deg": 0.0,
             "vk_percent": [10 + 2.0 * step for step in steps], "vkr_percent": 0.5}
        )  # fmt: skip
        pp.create_load(net, b[1], 20.0, 10.0)
        return net

    said = {}
    for tap_side in ("hv", None):
        for tap_pos in (0, 3, 4):
            net = net_with(tap_pos, tap_side)
            assert_same_results(net)
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                perunit.runpp(net)
            said[tap_side, tap_pos] = [str(warning.message) for warning in caught]
    assert said["hv", 0] == said["hv", 3] == said[None, 0] == []
    assert len(said["hv", 4]) == 1 and "tap_pos is outside of the range" in said["hv", 4][0]
    for tap_pos in (3, 4):
        message, = said[None, tap_pos]
        assert message.startswith("trafo[0]: the characteristic table gives a ratio or an angle, which has no effect without tap_side"), message


def test_330_and_minus_30_degrees_are_the_same_vector_group():
    # pandapower takes the numbers as they are: its DC run sends 53 MW around
    # the two transformers, and its AC run does not converge from there.
    def network(*shifts, second_grid=None):
        net = pp.create_empty_network(sn_mva=1.0)
        for vn in (10.0, 0.4):
            pp.create_bus(net, vn)
        pp.create_ext_grid(net, 0, va_degree=10.0)
        if second_grid is not None:
            pp.create_ext_grid(net, 1, va_degree=second_grid)
        for shift in shifts:
            pp.create_transformer_from_parameters(net, 0, 1, 1.0, 10.0, 0.4, 1.0, 6.0, 1.7, 0.7, shift_degree=shift)
        pp.create_load(net, 1, 0.8, 0.2)
        return net

    def same(net, reference):
        for run in (perunit.runpp, perunit.rundcpp, functools.partial(perunit.runpp, init="flat")):
            a, b = copy.deepcopy(net), copy.deepcopy(reference)
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                run(a)
                run(b)
            for table in ("res_trafo", "res_ext_grid"):
                x, y = (n[table].filter(regex="^(?!va_)") for n in (a, b))
                assert np.allclose(x, y, rtol=0, atol=1e-7, equal_nan=True), table
            assert np.allclose(a.res_bus.vm_pu, b.res_bus.vm_pu, rtol=0, atol=1e-9)
            turned = (a.res_bus.va_degree - b.res_bus.va_degree + 180.0) % 360.0 - 180.0
            assert np.allclose(turned, 0.0, rtol=0, atol=1e-7)

    reference = network(-30.0, -30.0)
    assert_same_dc_results(reference)
    assert_same_results(reference)
    for shifts in ((330.0, -30.0), (-30.0, 330.0), (330.0, 330.0), (690.0, -30.0)):
        same(network(*shifts), reference)
    # and between two grids: the first one, at 10 degrees, is seen at 40
    # degrees behind the transformer
    reference = network(-30.0, second_grid=38.0)
    assert_same_dc_results(reference)
    same(network(330.0, second_grid=38.0), reference)
    assert reference.res_bus.empty  # the network itself was not touched
    # a loop over three voltage levels that adds up to a full turn
    net = pp.create_empty_network(sn_mva=10.0)
    for vn in (110.0, 20.0, 0.4):
        pp.create_bus(net, vn)
    pp.create_ext_grid(net, 0)
    pp.create_transformer_from_parameters(net, 0, 1, 25.0, 110.0, 20.0, 0.4, 12.0, 14.0, 0.07, shift_degree=330.0)
    pp.create_transformer_from_parameters(net, 1, 2, 1.0, 20.0, 0.4, 1.0, 6.0, 1.7, 0.17, shift_degree=30.0)
    pp.create_transformer_from_parameters(net, 0, 2, 1.0, 110.0, 0.4, 1.0, 12.0, 1.7, 0.17, shift_degree=0.0)
    pp.create_load(net, 2, 1.0, 0.2)
    reference = copy.deepcopy(net)
    reference.trafo["shift_degree"] = [-30.0, 30.0, 0.0]
    assert_same_dc_results(reference)
    same(net, reference)


def test_transformers_in_parallel_with_different_vector_groups_are_named():
    # Dyn11 and Yyn0 at one 0.4 kV busbar: the voltage looks well, and the
    # transformers carry several times their rated current
    net = pp.create_empty_network(sn_mva=1.0)
    for vn in (10.0, 0.4):
        pp.create_bus(net, vn)
    pp.create_ext_grid(net, 0)
    for shift in (330.0, 0.0):
        pp.create_transformer_from_parameters(net, 0, 1, 1.0, 10.0, 0.4, 1.0, 6.0, 1.7, 0.7, shift_degree=shift)
    pp.create_load(net, 1, 0.8, 0.2)
    with pytest.warns(UserWarning, match=r"trafo\[0\] and trafo\[1\]: .* an angle of 30 degrees is left") as said:
        perunit.runpp(net)
    assert len(said) == 1 and said[0].filename == __file__
    assert net.res_bus.vm_pu[1] > 0.9 and net.res_trafo.loading_percent.min() > 350.0
    with pytest.warns(UserWarning, match="an angle of 30 degrees is left"):
        perunit.rundcpp(net)
    net.trafo["shift_degree"] = 330.0
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.runpp(net)
    assert net.res_trafo.loading_percent.max() < 50.0


def test_a_solution_at_which_no_network_is_operated_is_said_to_be_one():
    net = feeder()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.runpp(net)
    # a bus whose nominal voltage is not that of the transformer's winding
    net = pp.create_empty_network(sn_mva=1.0)
    pp.create_bus(net, 20.0)
    pp.create_bus(net, 1.0)
    pp.create_ext_grid(net, 0)
    pp.create_transformer(net, 0, 1, "0.4 MVA 20/0.4 kV")
    pp.create_load(net, 1, 0.1)
    with pytest.warns(UserWarning, match=r"at bus 1 the voltage is below half the nominal one, down to 0\.39\d p\.u\."):
        perunit.runpp(net)
    # a transformer whose sides were mixed up, once each
    for net in (pn.mv_oberrhein(), pn.create_cigre_network_mv()):
        sides = ["hv_bus", "lv_bus"]
        for row in net.trafo.index:
            net.trafo.loc[row, sides] = net.trafo.loc[row, sides[::-1]].to_numpy()
            said = r"the voltage is above one and a half times the nominal one, up to 3\d\.\d+ p\.u\. Look for a transformer"
            with pytest.warns(UserWarning, match=said):
                perunit.runpp(net)
            net.trafo.loc[row, sides] = net.trafo.loc[row, sides[::-1]].to_numpy()


@pytest.mark.parametrize(
    "vm_pu, said",
    [
        (0.48, r"at buses 0, 1, 2 and 3 the voltage is below half the nominal one, down to 0\.48\d* p\.u\."),
        (0.52, None),
        (1.48, None),
        (1.52, r"at buses 0, 1, 2 and 3 the voltage is above one and a half times the nominal one, up to 1\.5\d* p\.u\."),
    ],
)
def test_a_voltage_is_out_of_range_below_half_and_above_one_and_a_half(vm_pu, said):
    """The buses are named, and not the star point of a transformer or the open end of a line."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 10.0, 20.0)]
    pp.create_ext_grid(net, b[0], vm_pu=vm_pu)
    pp.create_transformer3w_from_parameters(net, *b[:3], 110.0, 20.0, 10.0, 40.0, 20.0, 20.0, 10.0, 10.0, 10.0, 0.3, 0.3, 0.3, 0.0, 0.0)
    for closed in (True, False):
        line = pp.create_line_from_parameters(net, b[1], b[3], 1.0, 0.1, 0.1, 10.0, 1.0)
        pp.create_switch(net, b[3], line, et="l", closed=closed)
    if said is None:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            perunit.runpp(net)
    else:
        with pytest.warns(UserWarning, match=said) as caught:
            perunit.runpp(net)
        assert len(caught) == 1
    assert net.res_bus.vm_pu.to_numpy() == pytest.approx([vm_pu] * 4, abs=1e-4)


def test_a_dc_power_flow_beyond_what_a_reactance_carries_or_with_setpoints_in_kv():
    """It is linear, and has a result that looks like any other."""

    def network(p_mw, vm_pu=1.0):
        net = pp.create_empty_network(sn_mva=1.0)
        a, b = pp.create_bus(net, 110.0), pp.create_bus(net, 20.0)
        pp.create_ext_grid(net, a)
        pp.create_transformer_from_parameters(net, a, b, 40.0, 110.0, 20.0, 0.0, 12.0, 0.0, 0.0, shift_degree=150.0)
        pp.create_load(net, b, p_mw)
        pp.create_gen(net, b, 0.0, vm_pu=vm_pu)
        return net

    # the transformer lets through 40 MVA / 0.12 = 333 MVA
    net = network(700.0)
    with pytest.warns(UserWarning, match=r"^trafo\[0\]: the power is up to 2\.1 times U\^2/X, the most that") as said:
        perunit.rundcpp(net)
    assert len(said) == 1 and net.res_bus.va_degree[1] == pytest.approx(-150.0 - math.degrees(700.0 * 0.12 / 40.0), abs=1e-9)
    for vm_pu in (20.0, 0.4):
        with pytest.warns(UserWarning, match=rf"^gen\[0\]: the voltage is set to .* \({vm_pu:g} p\.u\.\)\. A setpoint is per unit") as said:
            perunit.rundcpp(network(30.0, vm_pu))
        assert len(said) == 1
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.rundcpp(network(330.0))
        perunit.rundcpp(network(-330.0, vm_pu=1.5))
        perunit.rundcpp(network(30.0, vm_pu=0.5))


def test_a_setpoint_that_is_no_voltage_is_named_by_what_sets_it():
    """Not by a bus: behind a closed switch another one was named, at which nothing is."""
    net = pp.create_empty_network(sn_mva=1.0)
    buses = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 20.0, 20.0, 20.0)]
    pp.create_ext_grid(net, buses[0])
    pp.create_transformer_from_parameters(net, 0, 1, 40.0, 110.0, 20.0, 0.0, 12.0, 0.0, 0.0, shift_degree=150.0)
    pp.create_switch(net, 1, 2, "b")
    for bus in (3, 4):
        pp.create_line_from_parameters(net, 2, bus, 1.0, 0.1, 0.4, 0.0, 1.0)
    pp.create_gen(net, 2, 5.0, vm_pu=0.49)

    def told():
        with pytest.warns(UserWarning, match="the voltage is set to") as said:
            perunit.rundcpp(net)
        (message,) = (str(warning.message) for warning in said)
        return message

    # 0.49 turned by 150 degrees is 0.49000000000000005
    message = told()
    assert message.startswith("gen[0]: ") and "(0.49 p.u.)" in message
    # setpoints in columns of other names, and one that is right at the other end
    pp.create_dcline(net, 3, 4, 1.0, 0.0, 0.0, vm_from_pu=1.0, vm_to_pu=20.4)
    pp.create_xward(net, 3, 0.0, 0.0, 0.0, 0.0, 0.1, 0.5, vm_pu=10.5)
    message = told()
    assert set(message.split(": ")[0].replace(" and ", ", ").split(", ")) == {"gen[0]", "dcline[0]", "xward[0]"}
    assert "(20.4 p.u.)" in message


def test_no_convergence_is_an_exception_and_a_flag():
    net = pn.case14()
    net.load[["p_mw", "q_mvar"]] *= 20.0
    with pytest.raises(perunit.PowerFlowNotConverged, match="did not converge within 10 Newton steps"):
        perunit.runpp(net)
    assert net.converged is False
    assert issubclass(perunit.PowerFlowNotConverged, perunit.SolverError)


def test_options_are_checked():
    net = pn.case9()
    pp.runpp(net)
    before = net.res_bus.copy()
    for options, error, message in [
        ({"init": "results"}, ValueError, "init has to be"),
        ({"init": None}, ValueError, "init has to be"),
        ({"tolerance_mva": float("nan")}, ValueError, "tolerance_mva has to be a positive number"),
        ({"tolerance_mva": 0}, ValueError, "tolerance_mva has to be a positive number"),
        ({"tolerance_mva": -1.0}, ValueError, "tolerance_mva has to be a positive number"),
        ({"tolerance_mva": "1e-8"}, TypeError, "tolerance_mva has to be a number"),
        ({"max_iteration": -1}, ValueError, "max_iteration has to be between"),
        ({"max_iteration": 10**30}, ValueError, "max_iteration has to be between"),
        ({"max_iteration": 2.9}, TypeError, "max_iteration has to be an integer"),
        ({"max_iteration": None}, TypeError, "max_iteration has to be an integer"),
    ]:
        with pytest.raises(error, match=message):
            perunit.runpp(net, **options)
    # a wrong option leaves the network as it was
    assert net.converged and net.res_bus.equals(before)
    # pandapower's own defaults are understood
    perunit.runpp(net, init="auto", max_iteration="auto")
    with pytest.raises(perunit.NetworkError, match="not a pandapower network"):
        perunit.runpp(None)


def test_a_negative_no_load_current_is_a_capacitance_unless_pandapowers_reading_is_asked_for():
    # case118 of pandapower's library has four transformers with a negative
    # i0_percent: line charging, written by an old MATPOWER conversion.
    net, physical = pn.case118(), pn.case118()
    assert (net.trafo.i0_percent < 0).sum() == 4
    perunit.runpp(net, negative_i0="pandapower")
    perunit.runpp(physical)  # the default
    difference = (physical.res_bus.vm_pu - net.res_bus.vm_pu).abs().max()
    assert 0.005 < difference < 0.03
    # with positive values only, the option changes nothing
    a, b = pn.case14(), pn.case14()
    assert len(a.trafo) and (a.trafo.i0_percent >= 0).all()
    perunit.runpp(a, negative_i0="pandapower")
    perunit.runpp(b)
    assert a.res_bus.equals(b.res_bus)
    with pytest.raises(ValueError, match="negative_i0 has to be"):
        perunit.runpp(pn.case9(), negative_i0="physical")


def test_switches_and_islands_as_in_pandapower():
    cable = "NA2XS2Y 1x240 RM/25 12/20 kV"

    def build(change):
        net = feeder()
        change(net)
        return net

    def fused_and_unsupplied(n):
        joined, behind_open = pp.create_bus(n, 20.0), pp.create_bus(n, 20.0)
        pp.create_switch(n, 4, joined, "b")
        pp.create_switch(n, 4, behind_open, "b", closed=False)
        pp.create_load(n, joined, 0.3, 0.1)
        pp.create_shunt(n, joined, 0.1)
        pp.create_load(n, behind_open, 0.2)
        pp.create_sgen(n, behind_open, 0.1)
        pp.create_gen(n, behind_open, 0.1, 1.0)
        pp.create_shunt(n, behind_open, 0.1)
        pp.create_line(n, behind_open, joined, 1.0, cable)
        pp.create_switch(n, joined, 3, "l", closed=False, in_ka=0.3)

    def second_line(n, *open_at):
        pp.create_line(n, 2, 4, 3.0, cable)
        for bus in open_at:
            pp.create_switch(n, bus, 3, "l", closed=False)
        pp.create_switch(n, 3, 1, "l", in_ka=0.2)

    def second_trafo(n, *open_at):
        pp.create_transformer(n, 1, 2, "25 MVA 110/20 kV")
        for bus in open_at:
            pp.create_switch(n, bus, 1, "t", closed=False)
        pp.create_switch(n, 1, 0, "t", in_ka=0.5)

    def fused_references(n):
        other = pp.create_bus(n, 110.0)
        pp.create_switch(n, 0, other, "b")
        pp.create_ext_grid(n, other, 1.02)
        pp.create_gen(n, other, 0.2, 1.02)

    variants = {
        "buses joined by a switch, a bus behind an open one": fused_and_unsupplied,
        "line open at one end, the rest behind it unsupplied": lambda n: pp.create_switch(n, 3, 2, "l", closed=False),
        "second line open at one end": lambda n: second_line(n, 2),
        "second line open at both ends": lambda n: second_line(n, 2, 4),
        "second transformer open at the low-voltage side": lambda n: second_trafo(n, 2),
        "second transformer open at the high-voltage side": lambda n: second_trafo(n, 1),
        "second transformer open at both sides": lambda n: second_trafo(n, 1, 2),
        "external grids and a generator at buses joined by a switch": fused_references,
        "an island with a generator and no reference": lambda n: (
            n.line.__setitem__("in_service", [True, False, True]),
            pp.create_gen(n, 4, 0.5, 1.0),
        ),
        "two islands, each with a reference": lambda n: (
            n.line.__setitem__("in_service", [True, False, True]),
            pp.create_ext_grid(n, 4, 1.0),
        ),
        "a line out of service behind an open switch": lambda n: (
            n.line.__setitem__("in_service", [True, True, False]),
            pp.create_switch(n, 3, 2, "l", closed=False),
        ),
        "a bus joined to a bus out of service": lambda n: (
            pp.create_bus(n, 20.0, in_service=False),
            pp.create_switch(n, 4, 5, "b"),
            pp.create_load(n, 5, 0.3, 0.1),
        ),
    }
    for name, change in variants.items():
        assert_same_results(build(change), context=name)

    for name in ("example_simple", "create_cigre_network_mv", "create_cigre_network_lv", "simple_mv_open_ring_net"):
        assert_same_results(getattr(pn, name)(), context=name)
    assert_same_results(pn.mv_oberrhein(scenario="generation"), context="mv_oberrhein, generation")

    # buses of different voltage cannot be joined
    net = feeder()
    pp.create_switch(net, 1, 2, "b")
    with pytest.raises(perunit.NetworkError, match=r"switch\[0\]\.element joins two buses of different nominal voltage"):
        perunit.runpp(net)
    # one that is not given is not another one
    net = feeder()
    pp.create_switch(net, 1, pp.create_bus(net, np.nan), "b")
    with pytest.raises(perunit.NetworkError, match=r"bus\[\d+\]\.vn_kv has to be a positive voltage"):
        perunit.runpp(net)


def test_three_winding_transformers_impedances_and_wards_as_in_pandapower():
    def three_winding(n, **columns):
        bus = pp.create_bus(n, 10.0)
        pp.create_load(n, bus, 2.0, 0.5)
        index = pp.create_transformer3w(n, 1, 2, bus, "63/25/38 MVA 110/20/10 kV")
        n.trafo3w["shift_mv_degree"] = 150.0  # as the transformer it is in parallel with
        for column, value in columns.items():
            n.trafo3w[column] = [value]
        return index

    def tapped(side, position):
        return lambda n: three_winding(
            n, tap_side=side, tap_pos=position, tap_neutral=0, tap_step_percent=1.5, tap_changer_type="Ratio"
        )

    def impedances(n):
        pp.create_impedance(n, 2, 4, 0.02, 0.1, 40.0, rtf_pu=0.03, xtf_pu=0.12, gf_pu=0.001, bf_pu=-0.004, gt_pu=0.002, bt_pu=0.003)
        pp.create_impedance(n, 2, 4, 0.02, 0.1, 40.0, in_service=False)
        pp.create_impedance(n, 4, pp.create_bus(n, 20.0, in_service=False), 0.02, 0.1, 40.0)

    def wards(n):
        pp.create_ward(n, 4, 0.3, 0.1, 0.2, -0.4)
        pp.create_ward(n, 3, 0.3, 0.1, 0.2, -0.4, in_service=False)
        pp.create_xward(n, 4, 0.3, 0.1, 0.2, -0.4, 0.5, 2.0, 1.01)
        pp.create_xward(n, 3, 0.3, 0.1, 0.2, -0.4, 0.5, 2.0, 1.0, in_service=False)

    variants = {
        "three-winding transformer": three_winding,
        "tap changer at the high-voltage side": tapped("hv", 2),
        "tap changer at the medium-voltage side": tapped("mv", -3),
        "tap changer at the low-voltage side": tapped("lv", 1),
        "windings of different rated power, vector groups": lambda n: three_winding(
            n, sn_hv_mva=40.0, sn_mv_mva=40.0, sn_lv_mva=15.0, vk_hv_percent=12.0, vk_mv_percent=6.0, vk_lv_percent=18.0,
            vkr_hv_percent=0.3, vkr_mv_percent=0.4, vkr_lv_percent=0.5, shift_mv_degree=150.0, shift_lv_degree=30.0,
        ),
        "magnetising branch at the medium-voltage side": lambda n: three_winding(n, loss_side="mv"),
        "three-winding transformer out of service": lambda n: three_winding(n, in_service=False),
        "its low-voltage bus out of service": lambda n: (three_winding(n), n.bus.loc.__setitem__((5, "in_service"), False)),
        "its medium-voltage bus out of service": lambda n: (three_winding(n), n.bus.loc.__setitem__((2, "in_service"), False)),
        "its high-voltage bus out of service": lambda n: (three_winding(n), n.bus.loc.__setitem__((1, "in_service"), False)),
        "the only supply of the medium voltage": lambda n: (
            three_winding(n),
            n.trafo.__setitem__("in_service", False),
            n.line.loc.__setitem__((1, "in_service"), False),
        ),
        "impedances": impedances,
        "wards and extended wards": wards,
        "wards at a bus out of service": lambda n: (wards(n), n.bus.loc.__setitem__((4, "in_service"), False)),
        "wards at a bus without supply": lambda n: (wards(n), n.line.loc.__setitem__((2, "in_service"), False)),
    }
    for name, change in variants.items():
        net = feeder()
        change(net)
        assert_same_results(net, context=name)
    assert_same_results(pn.example_multivoltage(), context="example_multivoltage")

    def refused(change, message):
        net = feeder()
        change(net)
        with pytest.raises(perunit.NetworkError, match=message):
            perunit.runpp(net)

    refused(
        lambda n: three_winding(n, tap_side="mv", tap_pos=1, tap_neutral=0, tap_step_percent=1.5, tap_changer_type="Ratio", tap_at_star_point=True),
        r"trafo3w\[0\] uses a tap changer at the star point",
    )
    refused(lambda n: pp.create_impedance(n, 2, 4, 0.0, 0.0, 40.0), r"impedance\[0\] has no series impedance")
    refused(lambda n: pp.create_xward(n, 4, 0.3, 0.1, 0.2, -0.4, 0.0, 0.0, 1.01), r"xward\[0\] has no series impedance")


def test_transformers_of_one_characteristic_each_have_the_values_of_their_own_position():
    """Two units with one characteristic table, at steps 0 and 2 of it, whose
    ratios are 1 and 1.03, without load: 1 and 1 / 1.03 p.u. pandapower gives
    both the values of one row (difference 12)."""
    net = pp.create_empty_network()
    grid, *sides = (pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 20.0))
    pp.create_ext_grid(net, grid)
    for side, position in zip(sides, (0, 2), strict=True):
        pp.create_transformer_from_parameters(
            net, grid, side, 40.0, 110.0, 20.0, 0.5, 12.0, 0.0, 0.0,
            tap_side="hv", tap_neutral=0, tap_min=-9, tap_max=9, tap_step_percent=1.5, tap_pos=position, tap_changer_type="Tabular",
        )
    net.trafo["tap_dependency_table"], net.trafo["id_characteristic_table"] = True, 0
    net["trafo_characteristic_table"] = pd.DataFrame(
        dict(id_characteristic=0, step=[0, 1, 2], voltage_ratio=[1.0, 1.015, 1.03], angle_deg=0.0, vk_percent=12.0, vkr_percent=0.5)
    )
    theirs = copy.deepcopy(net)
    perunit.runpp(net)
    assert net.res_bus.vm_pu[sides].to_numpy() == pytest.approx([1.0, 1.0 / 1.03], abs=1e-12)
    pp.runpp(theirs)
    assert theirs.res_bus.vm_pu[sides].to_numpy() == pytest.approx([1.0 / 1.03] * 2, abs=1e-9)


def test_storages_motors_dc_lines_and_voltage_dependent_loads_as_in_pandapower():
    def dc_line(n, p_mw, **more):
        return pp.create_dcline(n, 1, 4, p_mw, 1.5, 0.02, 1.01, 1.0, **more)

    def shares(n, **columns):
        for column, value in columns.items():
            n.load[column] = value

    variants = {
        "storages": (True, lambda n: (
            pp.create_storage(n, 4, 0.3, 1.0, q_mvar=0.1, scaling=0.8),
            pp.create_storage(n, 3, -0.2, 1.0, in_service=False),
        )),
        "motors": (True, lambda n: (
            pp.create_motor(n, 4, 0.4, 0.85, efficiency_percent=92.0, loading_percent=70.0, scaling=1.2),
            pp.create_motor(n, 3, 0.4, 0.9, in_service=False),
        )),
        "DC line": (False, lambda n: dc_line(n, 0.4)),
        "DC line the other way": (False, lambda n: dc_line(n, -0.4)),
        "DC line without power": (False, lambda n: dc_line(n, 0.0)),
        "DC line out of service": (False, lambda n: dc_line(n, 0.4, in_service=False)),
        "DC line and a generator at one bus, with reactive limits": (False, lambda n: (
            dc_line(n, 0.4, min_q_from_mvar=-1, max_q_from_mvar=1, min_q_to_mvar=-2, max_q_to_mvar=2),
            pp.create_gen(n, 4, 0.1, 1.0, min_q_mvar=-1, max_q_mvar=3),
        )),
        "DC line to a bus out of service": (False, lambda n: (dc_line(n, 0.4), n.bus.loc.__setitem__((4, "in_service"), False))),
        "DC line to a bus without supply": (False, lambda n: (dc_line(n, 0.4), n.line.loc.__setitem__((2, "in_service"), False))),
        "load of constant impedance": (True, lambda n: shares(n, const_z_p_percent=40.0, const_z_q_percent=40.0)),
        "load of constant current": (True, lambda n: shares(n, const_i_p_percent=30.0, const_i_q_percent=30.0)),
        "loads with different shares, a static generator at their bus": (True, lambda n: (
            shares(n, const_z_p_percent=20.0, const_z_q_percent=50.0, const_i_p_percent=35.0, const_i_q_percent=10.0, scaling=1.3),
            pp.create_load(n, 3, 0.4, 0.1, const_i_p_percent=100.0, const_i_q_percent=100.0),
            pp.create_load(n, 3, 0.4, 0.1, const_z_p_percent=100.0, const_z_q_percent=100.0, in_service=False),
        )),
        "voltage-dependent load at a generator's bus": (False, lambda n: (
            shares(n, const_i_p_percent=60.0, const_i_q_percent=60.0),
            pp.create_gen(n, 4, 0.3, 1.01),
        )),
        "voltage-dependent load at the reference bus": (True, lambda n: (
            shares(n, const_i_p_percent=60.0, const_i_q_percent=60.0),
            pp.create_load(n, 0, 0.5, 0.1, const_i_p_percent=50.0, const_z_p_percent=50.0),
        )),
    }
    for name, (shift, change) in variants.items():
        net = feeder(shift)
        change(net)
        assert_same_results(net, context=name)
    assert_same_results(pn.create_cigre_network_mv(with_der="all"), context="CIGRE MV with storages")

    net = feeder()
    net.load["const_z_p_percent"], net.load["const_i_p_percent"] = 70.0, 40.0
    with pytest.raises(perunit.NetworkError, match=r"load\[0\]\.const_z_p_percent and the constant-current share add up to more than 100 percent"):
        perunit.runpp(net)


def test_voltage_dependent_loads_can_follow_their_own_shares():
    # A load of constant impedance and a static generator at one bus. In
    # pandapower's reading the generator follows the voltage too; read per
    # load, it does not.
    def build():
        net = feeder()
        net.load["const_z_p_percent"] = net.load["const_z_q_percent"] = 100.0
        pp.create_sgen(net, 4, 0.6)
        return net

    compatible, per_load = build(), build()
    perunit.runpp(compatible, voltage_dependent_loads="pandapower")
    perunit.runpp(per_load)  # the default
    vm = per_load.res_bus.vm_pu[4]
    assert abs(compatible.res_bus.vm_pu[4] - vm) > 1e-5
    # the load takes what its impedance takes at the voltage found, the generator its rated power
    assert per_load.res_load.p_mw[0] == pytest.approx(1.0 * vm**2, rel=1e-9)
    assert per_load.res_sgen.p_mw[1] == 0.6
    # and the network's balance holds: what is fed in is what is taken plus the losses
    losses = per_load.res_line.pl_mw.sum() + per_load.res_trafo.pl_mw.sum()
    assert per_load.res_ext_grid.p_mw.sum() == pytest.approx(per_load.res_load.p_mw.sum() - per_load.res_sgen.p_mw.sum() + losses, abs=1e-7)

    # with a load alone at its bus the two readings agree
    a, b = feeder(), feeder()
    for net in (a, b):
        net.load["const_i_p_percent"] = net.load["const_i_q_percent"] = 50.0
        net.sgen["in_service"] = False
    perunit.runpp(a, voltage_dependent_loads="pandapower")
    perunit.runpp(b)
    assert np.allclose(a.res_bus.vm_pu, b.res_bus.vm_pu, rtol=0, atol=1e-12)
    with pytest.raises(ValueError, match="voltage_dependent_loads has to be"):
        perunit.runpp(feeder(), voltage_dependent_loads="physical")


def test_voltage_dependent_loads_where_pandapowers_reading_cannot_be_reproduced():
    """Two loads of 4 MW at two busbars joined by a switch, one of constant
    impedance and one of constant power, and a third at a bus out of service."""
    net = pp.create_empty_network()
    source, first, second = (pp.create_bus(net, 20.0) for _ in range(3))
    dead = pp.create_bus(net, 20.0, in_service=False)
    pp.create_ext_grid(net, source, 1.05)
    pp.create_line_from_parameters(net, source, first, 5.0, 0.2, 0.35, 0.0, 0.4)
    pp.create_switch(net, first, second, "b")
    pp.create_load(net, first, 4.0, 1.0, const_z_p_percent=100.0, const_z_q_percent=100.0)
    pp.create_load(net, second, 4.0, 1.0)
    pp.create_load(net, dead, 1.0, 0.3)

    # each by its own shares
    perunit.runpp(net)
    vm = net.res_bus.vm_pu[first]
    assert net.res_load.p_mw[:2].tolist() == pytest.approx([4.0 * vm**2, 4.0], rel=1e-9) and vm > 1.02
    # by the average of what is joined, which is the same for two loads of one size. pandapower gives the row
    # the shares of the last of its buses, none here: it feeds 8 MW in and writes 8.17 for the loads (difference 10)
    perunit.runpp(net, voltage_dependent_loads="pandapower")
    theirs = copy.deepcopy(net)
    pp.runpp(theirs)
    arrives, taken = ({name: table(n) for name, n in (("ours", net), ("theirs", theirs))} for table in (
        lambda n: -n.res_line.p_to_mw[0], lambda n: n.res_load.p_mw[:2].sum()
    ))
    assert net.res_bus.vm_pu[first] == pytest.approx(vm, abs=1e-12)
    assert arrives["ours"] == pytest.approx(4.0 * vm**2 + 4.0, rel=1e-9) and taken["ours"] == pytest.approx(arrives["ours"], rel=1e-9)
    assert arrives["theirs"] == pytest.approx(8.0, rel=1e-6) and taken["theirs"] == pytest.approx(8.173, abs=1e-3)
    # a load without voltage takes nothing; NaN there in pandapower (difference 11)
    assert net.res_load.loc[2].tolist() == [0.0, 0.0] and theirs.res_load.loc[2].isna().all()


def test_a_constant_impedance_counts_with_its_voltage_for_a_reactive_limit():
    """A machine of 99 Mvar that holds 1.05 p.u. beside a ward of 40 Mvar and
    a load of 20 Mvar, both of constant impedance.

    By hand: what the line sends at that voltage, and 60 Mvar times 1.05^2.
    In pandapower's reading the machine gives the 20 Mvar of the load at rated
    voltage, 98.64 Mvar, and stays within its limit; by the physical one
    100.69 Mvar, and does not.
    """
    net = pp.create_empty_network(sn_mva=100.0)
    a, b = pp.create_bus(net, 110.0), pp.create_bus(net, 110.0)
    pp.create_ext_grid(net, a, 1.0)
    pp.create_line_from_parameters(net, a, b, 50.0, 0.1, 0.4, 0.0, 1.0)
    pp.create_gen(net, b, 10.0, vm_pu=1.05, min_q_mvar=-100.0, max_q_mvar=99.0)
    pp.create_load(net, b, 20.0, 20.0, const_z_q_percent=100.0)
    pp.create_ward(net, b, 0.0, 0.0, 0.0, 40.0)
    y = 110.0**2 / complex(5.0, 20.0)
    angle = 0.0
    for _ in range(50):  # the angle at which 10 MW less than 20 MW are sent
        sent = [(v * ((v - 1.0) * y).conjugate()).real for v in (1.05 * np.exp(1j * (angle + d)) for d in (0.0, 1e-6))]
        angle += (10.0 - 20.0 - sent[0]) / ((sent[1] - sent[0]) / 1e-6)
    v = 1.05 * np.exp(1j * angle)
    into_line = (v * ((v - 1.0) * y).conjugate()).imag
    for_the_table, needed = into_line + 40.0 * 1.05**2 + 20.0, into_line + 60.0 * 1.05**2
    assert (for_the_table, needed) == pytest.approx((98.6359, 100.6859), abs=1e-4)
    ours = assert_same_results(net, enforce_q_lims=True)[0]
    assert ours.res_gen.vm_pu[0] == pytest.approx(1.05, abs=1e-12) and ours.res_gen.q_mvar[0] == pytest.approx(for_the_table, abs=1e-6)
    perunit.runpp(net, enforce_q_lims=True)
    assert net.res_gen.q_mvar[0] == pytest.approx(99.0, abs=1e-6) and net.res_gen.vm_pu[0] < 1.05


def test_reactive_limits_as_in_pandapower():
    def limited(name, change, shift=False):
        net = feeder(shift)
        change(net)
        return assert_same_results(net, context=name, enforce_q_lims=True)[0]

    ours = limited("above its upper limit", lambda n: pp.create_gen(n, 4, 0.3, 1.03, min_q_mvar=-0.1, max_q_mvar=0.2))
    assert ours.res_gen.q_mvar[0] == pytest.approx(0.2) and ours.res_gen.vm_pu[0] < 1.03
    ours = limited("below its lower limit", lambda n: pp.create_gen(n, 4, 0.3, 0.99, min_q_mvar=-0.1, max_q_mvar=0.2))
    assert ours.res_gen.q_mvar[0] == pytest.approx(-0.1) and ours.res_gen.vm_pu[0] > 0.99
    ours = limited("within its limits", lambda n: pp.create_gen(n, 4, 0.3, 1.02, min_q_mvar=-5, max_q_mvar=5))
    assert ours.res_gen.vm_pu[0] == pytest.approx(1.02)
    variants = {
        "two generators at one bus": lambda n: (
            pp.create_gen(n, 4, 0.3, 1.03, min_q_mvar=-0.1, max_q_mvar=0.2),
            pp.create_gen(n, 4, 0.1, 1.03, min_q_mvar=-0.1, max_q_mvar=0.4),
        ),
        "two generators, one without limits": lambda n: (
            pp.create_gen(n, 4, 0.3, 1.03, min_q_mvar=-0.1, max_q_mvar=0.2),
            pp.create_gen(n, 4, 0.1, 1.03),
        ),
        "an upper limit only": lambda n: pp.create_gen(n, 4, 0.3, 1.03, max_q_mvar=0.2),
        "generators at two buses": lambda n: (
            pp.create_gen(n, 4, 0.3, 1.03, min_q_mvar=-0.1, max_q_mvar=0.2),
            pp.create_gen(n, 3, 0.2, 1.03, min_q_mvar=-0.1, max_q_mvar=0.3),
        ),
        "a generator at the bus of the external grid": lambda n: pp.create_gen(n, 0, 0.3, 1.02, min_q_mvar=-0.01, max_q_mvar=0.01),
        "generators and external grids at one bus": lambda n: (
            pp.create_gen(n, 0, 0.3, 1.02, min_q_mvar=-0.01, max_q_mvar=0.01),
            pp.create_gen(n, 0, 0.1, 1.02, min_q_mvar=-5, max_q_mvar=5),
            pp.create_ext_grid(n, 0, 1.02),
        ),
        "a slack generator is not limited": lambda n: (
            pp.create_gen(n, 4, 0.5, 1.02, slack=True, min_q_mvar=-0.01, max_q_mvar=0.01),
            n.ext_grid.__setitem__("in_service", False),
        ),
        "the end of a DC line": lambda n: pp.create_dcline(
            n, 1, 4, 0.4, 1.5, 0.02, 1.01, 1.03, min_q_to_mvar=-0.1, max_q_to_mvar=0.1, min_q_from_mvar=-50, max_q_from_mvar=50
        ),
        "static generators are held within their limits": lambda n: (
            n.sgen.__setitem__("q_mvar", 0.4),
            n.sgen.__setitem__("min_q_mvar", -0.1),
            n.sgen.__setitem__("max_q_mvar", 0.1),
            pp.create_sgen(n, 4, 0.2, -0.5, min_q_mvar=-0.2, scaling=1.5),
            pp.create_sgen(n, 4, 0.2, 0.3),
        ),
    }
    for name, change in variants.items():
        limited(name, change)
    # networks of the library in which generators reach their limits
    for name, at_a_limit in (("case39", 1), ("case118", 6), ("case24_ieee_rts", 6), ("GBreducednetwork", 38)):
        ours = assert_same_results(getattr(pn, name)(), context=name, enforce_q_lims=True)[0]
        gen = ours.gen
        reached = (ours.res_gen.q_mvar >= gen.max_q_mvar - 1e-6) | (ours.res_gen.q_mvar <= gen.min_q_mvar + 1e-6)
        assert reached.sum() == at_a_limit, name

    # without the option the limits are not looked at
    net = feeder(False)
    pp.create_gen(net, 4, 0.3, 1.03, min_q_mvar=-0.1, max_q_mvar=0.2)
    perunit.runpp(net)
    assert net.res_gen.q_mvar[0] > 0.2 and net.res_gen.vm_pu[0] == pytest.approx(1.03)


def two_inverters():
    """A 20 kV feeder with two inverters that regulate different voltages.

    The one at the end asks for more than it has, and the other one takes in
    all it can against it. With the last one at its limit, that is no longer
    called for."""
    net = pp.create_empty_network(sn_mva=1.0)
    for _ in range(4):
        pp.create_bus(net, 20.0)
    pp.create_ext_grid(net, 0, 1.0)
    for km in ((0, 1, 8.0), (1, 2, 4.0), (2, 3, 3.0)):
        pp.create_line_from_parameters(net, *km, r_ohm_per_km=0.125, x_ohm_per_km=0.11, c_nf_per_km=0.0, max_i_ka=0.4)
    pp.create_load(net, 1, 3.0, 1.0)
    pp.create_load(net, 3, 4.0, 1.5)
    pp.create_gen(net, 2, 2.0, 1.00, min_q_mvar=-3.0, max_q_mvar=3.0)
    pp.create_gen(net, 3, 2.0, 1.05, min_q_mvar=-1.0, max_q_mvar=1.0)
    return net


def left_alone_by_its_controllers(net):
    """Whether every bus with machines that have limits is at its setpoint
    within them, or at one of them on that side of the setpoint where the
    limit is what keeps the machines from holding it."""
    # generators at a bus with an external grid or a slack generator hold its
    # voltage whatever their limits are
    fixed = {*net.ext_grid.bus[net.ext_grid.in_service], *net.gen.bus[net.gen.in_service & net.gen.slack]}
    held = net.gen[net.gen.in_service & ~net.gen.bus.isin(fixed) & net.res_bus.vm_pu.reindex(net.gen.bus).notna().to_numpy()]
    for bus, machines in held.groupby("bus"):
        q = net.res_gen.q_mvar[machines.index].sum()
        above = net.res_bus.vm_pu[bus] - machines.vm_pu.iloc[0]
        lowest, highest = machines.min_q_mvar.fillna(-np.inf).sum(), machines.max_q_mvar.fillna(np.inf).sum()
        at_setpoint = abs(above) < 1e-6 and lowest - 1e-4 < q < highest + 1e-4
        if not (at_setpoint or (abs(q - highest) < 1e-4 and above < 1e-6) or (abs(q - lowest) < 1e-4 and above > -1e-6)):
            return False
    return True


def test_a_machine_takes_its_voltage_back_when_the_limit_no_longer_keeps_it_from_holding_it():
    net = two_inverters()
    # Each inverter can hold its voltage or stand at either limit. Of the nine
    # states, solved by pandapower, one is left alone by both controllers.
    right = []
    for states in itertools.product(("holds", "min_q_mvar", "max_q_mvar"), repeat=2):
        state = copy.deepcopy(net)
        for gen, at in enumerate(states):
            if at != "holds":
                state.gen.loc[gen, "in_service"] = False
                pp.create_sgen(state, net.gen.bus[gen], net.gen.p_mw[gen], net.gen[at][gen], name=gen)
        pp.runpp(state)
        state.gen["in_service"] = True
        for sgen, gen in state.sgen.name.items():
            state.res_gen.loc[gen, "q_mvar"] = state.sgen.q_mvar[sgen]
        if left_alone_by_its_controllers(state):
            right.append(state)
    (right,) = right

    ours = copy.deepcopy(net)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.runpp(ours, enforce_q_lims=True)
    assert np.allclose(ours.res_bus.vm_pu, right.res_bus.vm_pu, rtol=0, atol=1e-9)
    assert np.allclose(ours.res_bus.va_degree, right.res_bus.va_degree, rtol=0, atol=1e-7)
    assert ours.res_gen.q_mvar.to_list() == pytest.approx([3.0, 1.0], abs=1e-7)
    assert ours.res_ext_grid.q_mvar[0] == pytest.approx(right.res_ext_grid.q_mvar[0], abs=1e-7)

    # pandapower leaves the first one at its lowest reactive power, at a
    # voltage below its setpoint
    as_pandapower, _, _ = assert_same_results(net, enforce_q_lims=True)
    assert as_pandapower.res_gen.q_mvar.to_list() == pytest.approx([-3.0, 1.0], abs=1e-7)
    assert as_pandapower.res_bus.vm_pu[2] < 0.98 < 0.998 < ours.res_bus.vm_pu[2]
    assert as_pandapower.res_ext_grid.q_mvar[0] - ours.res_ext_grid.q_mvar[0] > 6.0
    assert not left_alone_by_its_controllers(as_pandapower)

    # where nothing has to be let go again the two readings agree
    net.gen["vm_pu"] = [1.0, 1.0]
    a, b = copy.deepcopy(net), copy.deepcopy(net)
    perunit.runpp(a, enforce_q_lims=True)
    perunit.runpp(b, enforce_q_lims="pandapower")
    assert a.res_bus.vm_pu.equals(b.res_bus.vm_pu) and a.res_gen.equals(b.res_gen)


@pytest.mark.parametrize("sn_mva", [1.0, 100.0])
@pytest.mark.parametrize("milliohm", [0.08, 0.2, 0.8, 8.0])
def test_two_machines_with_a_coupler_of_little_impedance_between_them(milliohm, sn_mva):
    """Two busbars of a 380 kV station with a machine each and one setpoint, and a plant that cannot reach its own. The least
    difference between the two voltages, which no table shows, drives a large reactive power through the coupler."""
    net = pp.create_empty_network(sn_mva=sn_mva)
    grid, one, two, plant = (pp.create_bus(net, 380.0) for _ in range(4))
    pp.create_ext_grid(net, grid, 1.02)
    for a, b, km in ((grid, one, 60.0), (one, plant, 15.0)):
        pp.create_line_from_parameters(net, a, b, km, 0.03, 0.27, 13.5, 2.5)
    pp.create_switch(net, one, two, "b", closed=True, z_ohm=milliohm / 1000.0)
    pp.create_load(net, one, 280.0, 0.0)
    pp.create_load(net, two, 140.0, 80.0)
    for bus, p_mw, vm_pu, most in ((one, 180.0, 1.02, 280.0), (two, 220.0, 1.02, 280.0), (plant, 290.0, 1.07, 70.0)):
        pp.create_gen(net, bus, p_mw, vm_pu, min_q_mvar=-most, max_q_mvar=most)
    perunit.runpp(net, enforce_q_lims=True)
    assert net.res_bus.vm_pu[[one, two]].tolist() == pytest.approx([1.02, 1.02], abs=1e-7)
    # 80 MW go from the second busbar to the first. With R = 2 X in the coupler and the same voltage at both of its ends twice
    # as many Mvar go the other way.
    assert net.res_gen.q_mvar[[1, 2]].tolist() == pytest.approx([80.0 - 2.0 * 80.0, 70.0], abs=1e-2)
    assert net.res_bus.vm_pu[plant] < 1.07
    # what is left for the first machine is what the plant and the lines leave
    net.gen = net.gen.drop(2)
    pp.create_sgen(net, plant, 290.0, 70.0)
    found = net.res_gen.q_mvar[0]
    perunit.runpp(net)
    assert found == pytest.approx(net.res_gen.q_mvar[0], abs=1e-3)


@pytest.mark.parametrize("nobody_means_it", [math.nan, 100.0, 9999.0])
def test_a_limit_that_nobody_means(nobody_means_it):
    """A cable of low voltage with two inverters, of which the one at its end has no limit, or the one that stands for none in
    many tables. At such a limit no network has a solution."""
    net = pp.create_empty_network(sn_mva=1.0)
    grid, station, near, far = (pp.create_bus(net, vn_kv) for vn_kv in (10.0, 0.4, 0.4, 0.4))
    pp.create_ext_grid(net, grid)
    pp.create_transformer_from_parameters(net, grid, station, 0.25, 10.0, 0.4, 1.2, 4.0, 0.0, 0.0)
    pp.create_line_from_parameters(net, station, near, 0.05, 0.206, 0.08, 0.0, 0.27)
    pp.create_line_from_parameters(net, near, far, 0.05, 0.64, 0.08, 0.0, 0.14)
    pp.create_gen(net, near, 0.0, 0.99, min_q_mvar=-0.0005, max_q_mvar=0.0005)
    pp.create_gen(net, far, 0.01, 1.01, min_q_mvar=-nobody_means_it, max_q_mvar=nobody_means_it)
    # by hand: the near one is above its setpoint and takes what it can, the far one is at its setpoint
    by_hand = copy.deepcopy(net)
    by_hand.gen = by_hand.gen.drop(0)
    pp.create_sgen(by_hand, near, 0.0, -0.0005)
    pp.runpp(by_hand)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.runpp(net, enforce_q_lims=True)
    assert net.res_bus.vm_pu.tolist() == pytest.approx(by_hand.res_bus.vm_pu.tolist(), abs=1e-7)
    assert net.res_gen.q_mvar.tolist() == pytest.approx([-0.0005, by_hand.res_gen.q_mvar[1]], abs=1e-6)
    assert net.res_bus.vm_pu[near] > 1.0 and by_hand.res_gen.q_mvar[1] == pytest.approx(0.03506, abs=1e-5)


def behind_630_kva(*feeders, apart=False):
    """Feeders of 0.4 kV, each behind a transformer of its own, from one busbar of an external grid or, `apart`, from one each. For
    every section of a feeder the length in km, the load in kW with a quarter as many kvar, and a machine: its power in kW, its
    setpoint, and its reactive power in kvar, either way."""
    net = pp.create_empty_network(sn_mva=1.0)
    for number, sections in enumerate(feeders):
        if number == 0 or apart:
            grid = pp.create_bus(net, 10.0)
            pp.create_ext_grid(net, grid)
        bus = pp.create_bus(net, 0.4, zone=number)
        pp.create_transformer_from_parameters(net, grid, bus, 0.63, 10.0, 0.4, 0.0, 6.0, 0.0, 0.0)
        for km, load_kw, (kw, setpoint, kvar) in sections:
            before, bus = bus, pp.create_bus(net, 0.4, zone=number)
            pp.create_line_from_parameters(net, before, bus, km, 0.2, 0.08, 0.0, 1.0)
            pp.create_load(net, bus, load_kw / 1e3, load_kw / 4e3)
            pp.create_gen(net, bus, kw / 1e3, setpoint, min_q_mvar=-kvar / 1e3, max_q_mvar=kvar / 1e3)
    return net


@pytest.mark.parametrize(
    "sections, at_their_most, vm_pu",
    [
        # none of them can hold its voltage, and with none of them there is no solution
        ([(0.4, 150.0, (0.0, 1.05, 100.0)), (0.2, 200.0, (200.0, 1.05, 50.0))], [0, 1], [0.93635, 0.93635]),
        # with all three at their most there is a solution too, at half the nominal voltage
        (
            [(0.4, 400.0, (200.0, 1.05, 400.0)), (0.4, 400.0, (200.0, 1.0, 300.0)), (0.1, 300.0, (600.0, 1.05, 300.0))],
            [0, 2],
            [0.98289, 1.0, 1.0465],
        ),
    ],
)
def test_machines_at_the_end_of_a_long_cable_give_their_most(sections, at_their_most, vm_pu):
    net = behind_630_kva(sections)
    by_hand = copy.deepcopy(net)
    by_hand.gen = by_hand.gen.drop(at_their_most)
    for gen in net.gen.loc[at_their_most].itertuples():
        pp.create_sgen(by_hand, gen.bus, gen.p_mw, gen.max_q_mvar)
    pp.runpp(by_hand)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.runpp(net, enforce_q_lims=True)
    assert net.res_bus.vm_pu.tolist() == pytest.approx(by_hand.res_bus.vm_pu.tolist(), abs=1e-7)
    assert net.res_gen.vm_pu.tolist() == pytest.approx(vm_pu, abs=1e-5)
    assert net.res_gen.q_mvar[at_their_most].tolist() == pytest.approx(net.gen.max_q_mvar[at_their_most].tolist(), abs=1e-7)
    assert left_alone_by_its_controllers(net)


@pytest.mark.parametrize("apart", [False, True])
def test_what_shares_no_more_than_an_external_grid_is_what_it_is_alone(apart):
    """The voltage of the external grid is given, so what is behind it on one side does not act on the other. By itself the second
    feeder had its state, and beside the first one it ended at 0.65 p.u. with two machines at a limit that they would leave.
    For every feeder: its sections, the voltages at its machines, and those that are at a limit, with Mvar."""
    first = (
        [(0.4, 400.0, (800.0, 1.0, 100.0)), (0.2, 400.0, (200.0, 1.02, 300.0)), (0.1, 300.0, (800.0, 1.02, 300.0))],
        [1.0018, 1.02, 1.0591],
        {0: -0.1, 2: -0.3},
    )
    second = (
        [(0.3, 0.0, (0.0, 1.0, 400.0)), (0.4, 0.0, (800.0, 1.0, 100.0)), (0.3, 200.0, (600.0, 1.0, 300.0))],
        [1.0, 1.3006, 1.3645],
        {1: -0.1, 2: -0.3},
    )
    # has no state that suits both machines: if the first one feeds in less, as its voltage asks for, not all of the power gets to
    # the loads
    without = ([(0.5, 350.0, (400.0, 1.02, 600.0)), (0.2, 150.0, (0.0, 1.02, 600.0))], [1.0514, 1.02], {0: 0.6})

    def solve(net):
        with warnings.catch_warnings(record=True) as said:
            warnings.simplefilter("always")
            perunit.runpp(net, enforce_q_lims=True)
        return [str(warning.message) for warning in said]

    for feeders in ([first, second], [first, second, without], [without, first, second]):
        net = behind_630_kva(*(sections for sections, _, _ in feeders), apart=apart)
        said = solve(net)
        assert net.res_gen.vm_pu.tolist() == pytest.approx([vm for _, vm_pu, _ in feeders for vm in vm_pu], abs=1e-4)
        by_hand = copy.deepcopy(net)
        at_odds = []
        for number, (sections, _, at_a_limit) in enumerate(feeders):
            buses = net.bus.index[net.bus.zone == number]
            alone = behind_630_kva(sections)
            solve(alone)
            of_alone = alone.res_bus[(alone.bus.zone == 0).to_numpy()]
            assert net.res_bus.loc[buses].to_numpy() == pytest.approx(of_alone.to_numpy(), abs=1e-6)
            machines = net.gen[net.gen.bus.isin(buses)]
            for at, mvar in at_a_limit.items():
                gen = machines.iloc[at]
                pp.create_sgen(by_hand, gen.bus, gen.p_mw, mvar)
                by_hand.gen = by_hand.gen.drop(gen.name)
            if feeders[number] is without:
                at_odds.append(machines.bus.iloc[0])
        # it is what pandapower has with the same machines at a limit
        pp.runpp(by_hand, init="results")
        assert net.res_bus.vm_pu.tolist() == pytest.approx(by_hand.res_bus.vm_pu.tolist(), abs=1e-7)
        assert len(said) == len(at_odds) and left_alone_by_its_controllers(net) == (not at_odds)
        for text, bus in zip(said, at_odds):
            assert text.startswith(f"at bus {bus} the machines are held at a reactive limit although the voltage is on the side")


@pytest.mark.parametrize(
    "sections, vm_pu, lost_mw",
    [
        # it was solved to a state in which 1.86 MW are lost, with nothing said of it
        (
            [(0.8, 300.0, (800.0, 1.0, 100.0)), (0.2, 200.0, (400.0, 0.98, 50.0)), (0.6, 0.0, (800.0, 1.0, 100.0))],
            [0.9077, 1.335, 1.4578, 1.7691],
            1.2537,
        ),
        (
            [(0.8, 300.0, (800.0, 1.0, 50.0)), (0.6, 300.0, (800.0, 0.98, 50.0)), (0.2, 300.0, (600.0, 0.98, 50.0))],
            [0.9178, 1.3022, 1.5977, 1.6355],
            1.0347,
        ),
        (
            [(0.6, 400.0, (800.0, 1.05, 50.0)), (0.6, 0.0, (600.0, 0.98, 100.0)), (0.8, 100.0, (600.0, 1.02, 50.0))],
            [0.9228, 1.304, 1.6957, 1.9329],
            1.0297,
        ),
        # with less than one and a half times the nominal voltage
        (
            [(0.4, 400.0, (200.0, 0.98, 200.0)), (0.8, 300.0, (800.0, 1.05, 100.0)), (0.2, 200.0, (400.0, 1.05, 100.0))],
            [0.9563, 0.875, 1.1815, 1.2095],
            0.5347,
        ),
        (
            [(0.8, 100.0, (400.0, 1.05, 100.0)), (0.6, 200.0, (800.0, 0.98, 50.0)), (0.2, 400.0, (400.0, 0.98, 200.0))],
            [0.9288, 1.05, 1.232, 1.2055],
            0.8295,
        ),
    ],
)
def test_a_feeder_is_solved_to_the_state_it_comes_to_whatever_else_there_is(sections, vm_pu, lost_mw):
    """With more fed in at the end of a cable than it is made for the voltage rises there, and machines take in what they can. The
    states are those that a power flow of its own came to, with loads and machines raised from nothing step by step. What is beside
    the feeder does not matter: a large network of which its losses are next to nothing, or a bus with a wrong nominal voltage, on
    its own or behind the same transformer, at which the voltage is 2 p.u. whatever happens elsewhere."""

    def nothing(net):
        pass

    def a_large_network(net):
        grid, bus = pp.create_bus(net, 110.0), pp.create_bus(net, 110.0)
        pp.create_ext_grid(net, grid)
        pp.create_line_from_parameters(net, grid, bus, 1.0, 0.03, 0.3, 0.0, 1.0)
        pp.create_load(net, bus, 100.0)

    def a_wrong_nominal_voltage(net):
        grid, bus = pp.create_bus(net, 10.0), pp.create_bus(net, 0.2)
        pp.create_ext_grid(net, grid)
        pp.create_transformer_from_parameters(net, grid, bus, 0.63, 10.0, 0.4, 0.0, 6.0, 0.0, 0.0)

    def one_in_the_same_network(net):
        bus = pp.create_bus(net, 0.2)
        pp.create_transformer_from_parameters(net, net.trafo.lv_bus[0], bus, 0.1, 0.4, 0.4, 1.0, 6.0, 0.0, 0.0)

    for beside in (nothing, a_large_network, a_wrong_nominal_voltage, one_in_the_same_network):
        net = behind_630_kva(sections)
        beside(net)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            perunit.runpp(net, enforce_q_lims=True)
        assert net.res_bus.vm_pu.iloc[1:5].tolist() == pytest.approx(vm_pu, abs=1e-4), beside.__name__
        assert net.res_line.pl_mw.iloc[:3].sum() == pytest.approx(lost_mw, abs=1e-4)
        assert left_alone_by_its_controllers(net)
        # which is said of a bus, and nothing else
        high = net.bus.index[net.res_bus.vm_pu > 1.5]
        assert len(caught) == (1 if len(high) else 0)
        for warning in caught:
            named = f"at bus {high[0]} " if len(high) == 1 else f"at buses {', '.join(map(str, high[:-1]))} and {high[-1]} "
            assert str(warning.message).startswith(f"{named}the voltage is above one and a half times the nominal one")


@pytest.mark.parametrize(
    "transformer, sections, at_a_limit, q_mvar",
    [
        # with both machines at their most there is a state that meets the conditions too, at 0.73 p.u. and with 186 kW of losses
        # instead of 11: the second one is below its setpoint there because of all the reactive power it feeds in
        (
            (0.63, 10.0, 0.4, 1.1, 6.0),
            [
                (0.482, 0.64, 0.08, 0.0969, 0.0388, None),
                (0.442, 0.125, 0.08, 0.0032, 0.0013, None),
                (0.344, 0.2, 0.08, 0.0, 0.0, (0.0783, 1.05, -0.1338, 0.1338)),
                (0.2, 0.125, 0.08, 0.0, 0.0, (0.0, 1.02, -0.1021, 0.1021)),
            ],
            {0: 0.1338},
            -0.0679,
        ),
        # at its most the second machine is above its setpoint, and if it holds that with the first one at its least there are two
        # solutions, one with 0.3 Mvar and one with more than it can feed in
        (
            (40.0, 110.0, 20.0, 0.4, 13.0),
            [
                (2.787, 0.32, 0.11, 2.1849, 0.5462, (10.7152, 1.0, 0.0, 9.5219)),
                (8.209, 0.64, 0.11, 0.0, 0.0, None),
                (18.109, 0.64, 0.11, 0.0, 0.0, (0.0, 1.02, 0.0, 7.8523)),
            ],
            {0: 0.0},
            0.2992,
        ),
    ],
)
def test_reactive_power_that_lowers_the_voltage_is_not_fed_in(transformer, sections, at_a_limit, q_mvar):
    """In cables with much more resistance than reactance a machine at the end can lower its voltage with the reactive power it
    feeds in. For every section: km, ohm and ohm per km, load in MW and Mvar, and a machine: MW, setpoint, and its limits."""
    net = pp.create_empty_network(sn_mva=1.0)
    mva, hv_kv, lv_kv, vkr, vk = transformer
    grid, bus = (pp.create_bus(net, vn_kv) for vn_kv in (hv_kv, lv_kv))
    pp.create_ext_grid(net, grid)
    pp.create_transformer_from_parameters(net, grid, bus, mva, hv_kv, lv_kv, vkr, vk, 0.0, 0.0)
    for km, r, x, p_mw, load_mvar, machine in sections:
        before, bus = bus, pp.create_bus(net, lv_kv)
        pp.create_line_from_parameters(net, before, bus, km, r, x, 0.0, 1.0)
        pp.create_load(net, bus, p_mw, load_mvar)
        if machine is not None:
            mw, setpoint, lowest, highest = machine
            pp.create_gen(net, bus, mw, setpoint, min_q_mvar=lowest, max_q_mvar=highest)
    by_hand = copy.deepcopy(net)
    for gen, mvar in at_a_limit.items():
        pp.create_sgen(by_hand, net.gen.bus[gen], net.gen.p_mw[gen], mvar)
    by_hand.gen = by_hand.gen.drop(list(at_a_limit))
    pp.runpp(by_hand)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.runpp(net, enforce_q_lims=True)
    assert net.res_bus.vm_pu.tolist() == pytest.approx(by_hand.res_bus.vm_pu.tolist(), abs=1e-7)
    assert net.res_gen.q_mvar.tolist() == pytest.approx([at_a_limit[0], q_mvar], abs=5e-5)
    assert left_alone_by_its_controllers(net)


@pytest.mark.parametrize("init", ["dc", "flat"])
@pytest.mark.parametrize("widest", [0.5, 5.0, 9999.0])
def test_a_machine_that_nothing_limits_feeds_in_the_least_that_holds_its_voltage(widest, init):
    """Two inverters on a cable of 0.4 kV. The first one holds its voltage while it takes in 0.25 Mvar, and while it feeds in
    0.48 Mvar, with 0.33 and 0.52 MW lost in the cable. By hand with the voltage at the end from the one before it."""
    net = pp.create_empty_network(sn_mva=1.0)
    grid, near, far = (pp.create_bus(net, 0.4) for _ in range(3))
    pp.create_ext_grid(net, grid)
    pp.create_line_from_parameters(net, grid, near, 0.6, 0.64, 0.083, 0.0, 1.0)
    pp.create_line_from_parameters(net, near, far, 0.16, 0.64, 0.083, 0.0, 1.0)
    pp.create_load(net, far, 0.04, 0.012)
    pp.create_gen(net, near, 0.2, 1.02, min_q_mvar=-widest, max_q_mvar=widest)
    pp.create_gen(net, far, 0.06, 1.02, min_q_mvar=-0.05, max_q_mvar=0.05)

    z, u = complex(0.64, 0.083), 0.4 * 1.02
    s = 0.06 - 0.04 + 1j * (-0.05 - 0.012)  # the second one takes in its most, for the voltage is above its setpoint
    v = u + 0j
    for _ in range(100):
        v = u + 0.16 * z * (s / v).conjugate()
    p = 0.2 + s.real - 0.16 * z.real * abs(s / v) ** 2  # what goes to the grid from the bus of the first one
    # |i|^2 = |y|^2 (u^2 + 0.4^2 - 0.8 u cos(angle)), and p = |y| (u^2 cos(zeta) - 0.4 u cos(angle + zeta))
    size, zeta = abs(0.6 * z), cmath.phase(z)
    angles = [turn * math.acos((u * u * math.cos(zeta) - p * size) / (0.4 * u)) - zeta for turn in (1, -1)]
    losses = [0.6 * z.real * abs((cmath.rect(u, angle) - 0.4) / (0.6 * z)) ** 2 + 0.16 * z.real * abs(s / v) ** 2 for angle in angles]
    assert losses == pytest.approx([0.3344, 0.5212], abs=1e-4)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.runpp(net, enforce_q_lims=True, init=init, tolerance_mva=1e-10)
    assert net.res_line.pl_mw.sum() == pytest.approx(losses[0], rel=1e-8)
    assert net.res_bus.vm_pu.tolist() == pytest.approx([1.0, 1.02, abs(v) / 0.4], rel=1e-9)
    assert net.res_bus.va_degree[near] == pytest.approx(math.degrees(angles[0]), rel=1e-8)
    assert net.res_gen.q_mvar.tolist() == pytest.approx([-0.2484, -0.05], abs=1e-4)
    assert left_alone_by_its_controllers(net)


@pytest.mark.parametrize("name", ["case24_ieee_rts", "GBnetwork"])
def test_machines_that_have_to_be_let_go_again_in_the_library(name):
    net = getattr(pn, name)()
    ours = copy.deepcopy(net)
    perunit.runpp(ours, enforce_q_lims=True)
    # In GBnetwork twelve machines without a task stand at their lowest
    # reactive power, zero, and are not to be held for how it is rounded.
    as_pandapower, _, _ = assert_same_results(net, enforce_q_lims=True)
    assert left_alone_by_its_controllers(ours)
    assert not left_alone_by_its_controllers(as_pandapower)
    assert np.nanmax(np.abs(ours.res_gen.q_mvar - as_pandapower.res_gen.q_mvar)) > 4.0


def test_tap_changers_that_turn_the_angle_and_characteristic_tables_as_in_pandapower():
    nan = float("nan")

    def tapped(table, **columns):
        def change(n):
            for column, value in columns.items():
                n[table][column] = [value]
        return change

    def three_winding(**columns):
        def change(n):
            bus = pp.create_bus(n, 10.0)
            pp.create_load(n, bus, 2.0, 0.5)
            pp.create_transformer3w(n, 1, 2, bus, "63/25/38 MVA 110/20/10 kV")
            n.trafo3w["shift_mv_degree"] = 150.0
            tapped("trafo3w", **columns)(n)
        return change

    def trafo_table(side, position):
        def change(n):
            n["trafo_characteristic_table"] = pd.DataFrame({
                "id_characteristic": [0, 0, 0, 1, 1], "step": [-1, 0, 1, 0, 1],
                "voltage_ratio": [0.95, 1.0, 1.05, 1.0, 1.1], "angle_deg": [0.0, 0.0, 2.0, 0.0, 0.0],
                "vk_percent": [11.0, 12.0, 14.0, 5.0, 5.0], "vkr_percent": [0.3, 0.41, 0.5, 0.1, 0.1],
                **{f"{kind}_{winding}_percent": nan for kind in ("vk", "vkr") for winding in ("hv", "mv", "lv")},
            })
            tapped("trafo", tap_dependency_table=True, tap_side=side, tap_pos=position, tap_neutral=0,
                   tap_step_percent=1.5, tap_changer_type="Ratio")(n)
            n.trafo["id_characteristic_table"] = pd.array([0], dtype="Int64")
        return change

    def shunt_table(step):
        def change(n):
            pp.create_shunt(n, 4, 1.0, step=step)
            n.shunt["step_dependency_table"] = True
            n.shunt["id_characteristic_table"] = pd.array([0], dtype="Int64")
            n["shunt_characteristic_table"] = pd.DataFrame(
                {"id_characteristic": [0, 0, 0], "step": [1, 2, 3], "q_mvar": [-0.5, -1.2, -2.0], "p_mw": [0.01, 0.03, 0.06]}
            )
        return change

    variants = {}
    for side in ("hv", "lv"):
        variants[f"ideal, in degrees, {side}"] = tapped(
            "trafo", tap_changer_type="Ideal", tap_side=side, tap_pos=2, tap_neutral=0, tap_step_degree=1.5, tap_step_percent=nan)
        variants[f"ideal, in percent, {side}"] = tapped(
            "trafo", tap_changer_type="Ideal", tap_side=side, tap_pos=-3, tap_neutral=0, tap_step_percent=2.0, tap_step_degree=nan)
        variants[f"symmetrical at 90 degrees, {side}"] = tapped(
            "trafo", tap_changer_type="Symmetrical", tap_side=side, tap_pos=3, tap_neutral=1, tap_step_percent=2.0, tap_step_degree=90.0)
        variants[f"ratio with an angle of 30 degrees, {side}"] = tapped(
            "trafo", tap_changer_type="Ratio", tap_side=side, tap_pos=-2, tap_neutral=0, tap_step_percent=1.5, tap_step_degree=30.0)
    variants["a ratio and an ideal tap changer"] = tapped(
        "trafo", tap_changer_type="Ratio", tap_side="hv", tap_pos=-2, tap_neutral=0, tap_step_percent=1.5,
        tap2_changer_type="Ideal", tap2_side="lv", tap2_pos=2, tap2_neutral=0, tap2_step_degree=2.0, tap2_step_percent=nan)
    variants["two ratio tap changers on one side"] = tapped(
        "trafo", tap_changer_type="Ratio", tap_side="hv", tap_pos=-2, tap_neutral=0, tap_step_percent=1.5,
        tap2_changer_type="Ratio", tap2_side="hv", tap2_pos=1, tap2_neutral=0, tap2_step_percent=2.0, tap2_step_degree=0.0)
    variants["characteristic table, high-voltage side"] = trafo_table("hv", 1)
    variants["characteristic table, low-voltage side"] = trafo_table("lv", -1)
    for side in ("hv", "mv", "lv"):
        variants[f"three windings, ideal, {side}"] = three_winding(
            tap_changer_type="Ideal", tap_side=side, tap_pos=2, tap_neutral=0, tap_step_degree=1.5, tap_step_percent=nan)
        variants[f"three windings, symmetrical, {side}"] = three_winding(
            tap_changer_type="Symmetrical", tap_side=side, tap_pos=2, tap_neutral=0, tap_step_percent=1.2, tap_step_degree=60.0)
    variants["shunt with a characteristic table"] = shunt_table(2)
    for name, change in variants.items():
        net = feeder()
        change(net)
        assert_same_results(net, context=name)

    def refused(change, message):
        net = feeder()
        change(net)
        with pytest.raises(perunit.NetworkError, match=message):
            perunit.runpp(net)

    refused(shunt_table(5), r"shunt\[0\]\.id_characteristic_table and step have no row in shunt_characteristic_table")
    refused(trafo_table("hv", 4), r"trafo\[0\]\.id_characteristic_table and tap_pos have no row in trafo_characteristic_table")
    refused(
        tapped("trafo", tap_changer_type="Ideal", tap_side="hv", tap_pos=1, tap_neutral=0, tap_step_percent=1.0, tap_step_degree=2.0),
        r'trafo\[0\]\.tap_changer_type is "Ideal", which takes a step in percent or in degrees, not both',
    )


def test_switches_with_an_impedance_as_in_pandapower():
    def behind_a_switch(n, **switch):
        bus = pp.create_bus(n, switch.pop("vn_kv", 20.0))
        pp.create_load(n, bus, 0.3, 0.1)
        pp.create_switch(n, 4, bus, "b", **switch)
        return bus

    variants = {
        "closed": lambda n: behind_a_switch(n, z_ohm=0.5, in_ka=0.1),
        "open": lambda n: behind_a_switch(n, z_ohm=0.5, closed=False),
        "to a bus out of service": lambda n: n.bus.loc.__setitem__((behind_a_switch(n, z_ohm=0.5), "in_service"), False),
        "with an impedance, without, and with a negative one": lambda n: (
            behind_a_switch(n, z_ohm=0.5), behind_a_switch(n, z_ohm=0.0), behind_a_switch(n, z_ohm=-1.0),
        ),
        "an impedance at a line switch and a transformer switch does nothing": lambda n: (
            pp.create_switch(n, 3, 2, "l", z_ohm=0.5), pp.create_switch(n, 2, 0, "t", z_ohm=0.5),
        ),
        "the only supply of a bus": lambda n: (
            n.line.loc.__setitem__((2, "in_service"), False), pp.create_switch(n, 3, 4, "b", z_ohm=0.2),
        ),
    }
    for name, change in variants.items():
        net = feeder()
        change(net)
        ours = assert_same_results(net, context=name)[0]
    assert ours.res_switch.p_from_mw[0] > 0.9  # the switch carries the load

    # From 20 to 10 kV it would be a transformer without losses; which side
    # is the first one would decide on the result.
    for name in ("bus", "element"):
        net = feeder()
        behind_a_switch(net, z_ohm=0.5, vn_kv=10.0)
        if name == "element":
            net.switch["bus"], net.switch["element"] = net.switch.element, net.switch.bus
        for run in (perunit.runpp, perunit.rundcpp):
            with pytest.raises(perunit.NetworkError, match=r"switch\[0\]\.element is a bus of another nominal voltage than bus"):
                run(net)
    net.bus.loc[5, "vn_kv"] = 21.0
    with pytest.warns(UserWarning, match=r"switch\[0\]: the two buses differ in their nominal voltage"):
        perunit.runpp(net)


def test_a_coupler_with_the_resistance_of_its_contacts_is_solved():
    # 0.1 milliohm at 380 kV is 1.4e9 per unit on pandapower's base of 1 MVA:
    # rounding alone leaves more than the tolerance of 1e-8 per unit
    def station(vn_kv, z_ohm, sn_mva=1.0):
        net = pp.create_empty_network(sn_mva=sn_mva)
        for _ in range(4):
            pp.create_bus(net, vn_kv)
        pp.create_ext_grid(net, 0, 1.02)
        cable = dict(r_ohm_per_km=0.03, x_ohm_per_km=0.3, c_nf_per_km=12.0, max_i_ka=2.0)
        pp.create_line_from_parameters(net, 0, 1, 40.0, **cable)
        pp.create_switch(net, 1, 2, "b", closed=True, z_ohm=z_ohm)
        pp.create_line_from_parameters(net, 2, 3, 30.0, **cable)
        p_mw = 30.0 * (vn_kv / 110.0) ** 2
        pp.create_load(net, 3, p_mw, 0.3 * p_mw)
        pp.create_load(net, 1, p_mw / 2, 0.1 * p_mw)
        return net

    for vn_kv in (110.0, 220.0, 380.0):
        for z_ohm in (1e-2, 1e-3, 1e-4, 1e-5):
            for options in ({}, {"algorithm": "nr_damped"}, {"algorithm": "fdxb"}, {"init": "continuation"}, {"enforce_q_lims": True}):
                net, reference = station(vn_kv, z_ohm), station(vn_kv, z_ohm, 100.0)
                perunit.runpp(net, **options)
                perunit.runpp(reference, tolerance_mva=1e-10)
                assert np.allclose(net.res_bus.vm_pu, reference.res_bus.vm_pu, rtol=0, atol=1e-9)
                for table in ("res_line", "res_switch", "res_ext_grid"):
                    a, b = net[table].filter(regex="^[pqi]_"), reference[table].filter(regex="^[pqi]_")
                    assert np.allclose(a, b, rtol=1e-6, atol=1e-4), (vn_kv, z_ohm, options, table)
    with pytest.raises(pp.LoadflowNotConverged):
        pp.runpp(station(380.0, 1e-4))
    # a nanoohm is a way of writing zero, and the way to write zero is zero
    with pytest.raises(perunit.PowerFlowNotConverged):
        perunit.runpp(station(380.0, 1e-9))
    joined, coupled = station(380.0, 0.0), station(380.0, 1e-5)
    perunit.runpp(joined)
    perunit.runpp(coupled)
    assert np.allclose(joined.res_bus.vm_pu, coupled.res_bus.vm_pu, rtol=0, atol=1e-7)


def test_a_line_with_a_negative_length_or_rating_is_refused():
    # and one with a negative resistance or reactance is not: equivalents
    # have them, case145 and case300 among them
    for column in ("length_km", "max_i_ka", "df"):
        for run in (perunit.runpp, perunit.rundcpp):
            net = feeder()
            net.line.loc[1, column] *= -1.0
            with pytest.raises(perunit.NetworkError, match=rf"line\[1\]\.{column} has to be zero or positive"):
                run(net)
            net.line.loc[1, "in_service"] = False
            net.load["in_service"] = net.sgen["in_service"] = False
            run(net)
    net = feeder()
    net.line.loc[1, ["r_ohm_per_km", "x_ohm_per_km"]] *= -1.0
    assert_same_results(net)
    # a fault does not read the rating
    net.ext_grid["s_sc_max_mva"], net.ext_grid["rx_max"] = 1000.0, 0.1
    net.sgen["in_service"] = False
    net.line.loc[1, ["max_i_ka", "df"]] = -1.0
    perunit.calc_sc(net)
    net.line.loc[1, "length_km"] = -1.0
    with pytest.raises(perunit.NetworkError, match=r"line\[1\]\.length_km has to be zero or positive"):
        perunit.calc_sc(net)


def test_row_labels_are_integers_whatever_holds_them():
    def relabelled(table, labels):
        net = feeder()
        pp.create_load(net, 3, 0.4, 0.1)
        net[table].index = labels
        return net

    reference = relabelled("load", [0, 1])
    perunit.runpp(reference)
    ways = (
        pd.Index([0.0, 1.0]),
        pd.Index([0, 1], dtype=object),
        pd.Index([0, 1.0], dtype=object),
        pd.Index([0, 1], dtype="Int64"),
        pd.Index([0, 1], dtype="int32"),
        pd.Index([0, 1], dtype="uint8"),
        pd.Index([0, 1], name="id"),
    )
    for labels in ways:
        for table in ("load", "line"):
            net = relabelled(table, labels if table == "load" else labels.append(labels[:1] + 2).rename(labels.name))
            ours, theirs, _ = assert_same_results(net, context=f"{table} {labels!r}")
            assert ours[f"res_{table}"].index.equals(net[table].index) and ours[f"res_{table}"].index.name == net[table].index.name
            assert np.array_equal(ours.res_bus.to_numpy(), reference.res_bus.to_numpy())
    # beyond what a floating-point number holds exactly, where 2**60 + 1 would be 2**60
    plain = feeder()
    perunit.runpp(plain)
    for dtype in ("int64", "Int64", object):
        net = feeder()
        net.bus.index = net.bus.index.astype("int64") + 2**60
        for table in ("ext_grid", "line", "trafo", "load", "sgen"):
            for column in (column for column in net[table] if column == "bus" or column.endswith("_bus")):
                net[table][column] = (net[table][column].astype("int64") + 2**60).astype(dtype)
        perunit.runpp(net)
        assert np.array_equal(net.res_bus.to_numpy(), plain.res_bus.to_numpy()), dtype
        assert net.res_bus.index.tolist() == [2**60 + bus for bus in range(5)]
    # a table without rows, whatever its labels would be
    net = feeder()
    empties = (
        pd.DataFrame(columns=net.gen.columns, index=[]),
        pd.DataFrame(columns=net.gen.columns),
        pd.DataFrame([], columns=net.gen.columns, index=pd.Index([])),
        net.gen.set_axis(pd.Index([], dtype=float)),
        net.gen.set_axis(pd.Index([], dtype=object)),
    )
    for empty in empties:
        net.gen = empty
        perunit.runpp(net)
        assert np.array_equal(net.res_bus.to_numpy(), assert_same_results(feeder())[0].res_bus.to_numpy())
        assert len(net.res_gen) == 0
    # labels that are no integers
    several = pd.MultiIndex.from_tuples([(0, 0), (0, 1)])
    for labels, shown in (([0.5, 1.0], "0.5"), ([0.0, np.nan], "nan"), (["load 1", 1], "'load 1'"), ([True, False], "True"), (several, "several levels"), ([1e300, 1.0], "1e\\+300"), ([2**63, 1], "too large")):
        for run in (perunit.runpp, perunit.rundcpp):
            with pytest.raises(perunit.NetworkError, match=rf"table load .*{shown}"):
                run(relabelled("load", labels))
    # a short circuit reads and writes them in the same way
    net = feeder()
    net.sgen["in_service"] = False
    net.ext_grid["s_sc_max_mva"], net.ext_grid["rx_max"] = 1000.0, 0.1
    numbered = copy.deepcopy(net)
    net.line.index = net.line.index.astype(float)
    net.bus.index = net.bus.index.astype(object)
    for one in (net, numbered):
        perunit.calc_sc(one, bus=2, branch_results=True)
    assert np.array_equal(net.res_line_sc.to_numpy(), numbered.res_line_sc.to_numpy()) and net.res_line_sc.index.dtype == float
    perunit.calc_sc(net)
    perunit.calc_sc(numbered)
    assert np.array_equal(net.res_bus_sc.to_numpy(), numbered.res_bus_sc.to_numpy())


def test_reactive_limits_that_leave_nothing_are_refused():
    def with_machine(table, low, high):
        net = feeder()
        if table == "dcline":
            pp.create_dcline(net, 3, 4, 0.5, 1.0, 0.01, 1.0, 1.0, min_q_from_mvar=low, max_q_from_mvar=high)
        else:
            q = {"q_mvar": 0.0} if table == "sgen" else {"vm_pu": 1.0}
            getattr(pp, f"create_{table}")(net, 4, 0.3, min_q_mvar=low, max_q_mvar=high, **q)
        return net

    inf = float("inf")
    for table in ("gen", "sgen", "dcline"):
        column = "q_from_mvar" if table == "dcline" else "q_mvar"
        for low, high, message in (
            (2.0, -2.0, f"min_{column} is above the highest value"),
            (inf, 3.0, f"min_{column} is infinite"),
            (-3.0, -inf, f"max_{column} is -infinite"),
        ):
            for enforced in (False, True, "pandapower"):
                net = with_machine(table, low, high)
                # what a static generator can do does not count unless asked for
                if table == "sgen" and not enforced:
                    perunit.runpp(net)
                    continue
                with pytest.raises(perunit.NetworkError, match=message):
                    perunit.runpp(net, enforce_q_lims=enforced)
                net[table]["in_service"] = False
                perunit.runpp(net, enforce_q_lims=enforced)
        # infinite on its own side is no limit, as no value is
        for enforced in (False, True):
            tables = []
            for low, high in ((-inf, inf), (np.nan, np.nan), (-1e6, 1e6)):
                net = with_machine(table, low, high)
                perunit.runpp(net, enforce_q_lims=enforced)
                tables.append(net.res_bus.to_numpy())
            assert np.allclose(tables[0], tables[1], rtol=0, atol=1e-9) and np.allclose(tables[0], tables[2], rtol=0, atol=1e-9)
    # the other end of a DC line
    net = with_machine("dcline", -1.0, 1.0)
    net.dcline[["min_q_to_mvar", "max_q_to_mvar"]] = [2.0, -2.0]
    with pytest.raises(perunit.NetworkError, match=r"dcline\[0\]\.min_q_to_mvar is above the highest value"):
        perunit.runpp(net)


def test_setpoints_that_differ_in_the_last_bit_are_the_same():
    from_volts = 0.42 / 0.4
    assert from_volts != 1.05
    for coupled in (False, True):
        for first, second in ((from_volts, 1.05), (1.05, from_volts)):
            net = feeder()
            other = 4
            if coupled:
                other = pp.create_bus(net, 20.0)
                pp.create_switch(net, 4, other, "b")
            pp.create_gen(net, 4, 0.2, first)
            pp.create_gen(net, other, 0.1, second)
            assert_same_results(net, context=f"{first} and {second}")
    net = feeder()
    pp.create_gen(net, 4, 0.2, 1.05)
    pp.create_gen(net, 4, 0.1, 1.05001)
    with pytest.raises(perunit.NetworkError, match=r"bus 4 has two voltage setpoints: gen\[0\] asks for 1\.05 p\.u\., gen\[1\] for 1\.05001 p\.u\."):
        perunit.runpp(net)
    net = feeder()
    net.ext_grid["va_degree"] = 0.1 + 0.2
    pp.create_ext_grid(net, 0, 1.02, va_degree=0.3)
    assert net.ext_grid.va_degree.nunique() == 2
    assert_same_results(net)
    assert perunit.rundcpp(net) is None
    net.ext_grid.loc[1, "va_degree"] = 0.31
    with pytest.raises(perunit.NetworkError, match=r"ext_grid\[1\]"):
        perunit.runpp(net)


def test_an_ideal_tap_changer_turns_by_half_a_turn_at_most():
    # by steps of the voltage between two positions: a chord of the circle
    ideal = TAP | dict(tap_changer_type="Ideal", tap_step_degree=np.nan, tap_min=-100, tap_max=100)
    for transformer, table in ((TWO_WINDINGS, "trafo"), (THREE_WINDINGS, "trafo3w")):
        for pos, step in ((3, 1.25), (100, 2.0), (-80, 2.5)):
            net = substation(transformer | ideal | dict(tap_pos=pos, tap_step_percent=step))
            assert_same_results(net, context=f"{table}, {pos} steps of {step} percent")
        for pos, step in ((100, 2.01), (-100, 2.5), (1, 1250.0)):
            net = substation(transformer | ideal | dict(tap_pos=pos, tap_step_percent=step))
            for run in (perunit.runpp, perunit.rundcpp):
                with pytest.raises(perunit.NetworkError, match=rf"{table}\[0\]\.tap_pos turns the voltage by more than half a turn"):
                    run(net)


def test_a_branch_that_is_too_good_to_be_true_is_named():
    net = feeder()
    net.line.loc[1, ["r_ohm_per_km", "x_ohm_per_km"]] = [0.0, 1e-300]
    with pytest.raises(perunit.NetworkError, match=r"line\[1\] has an admittance that is not finite"):
        perunit.runpp(net)
    net = feeder()
    pp.create_impedance(net, 3, 4, 0.0, 1e-300, 10.0)
    with pytest.raises(perunit.NetworkError, match=r"impedance\[0\] has an admittance that is not finite"):
        perunit.runpp(net)


def test_what_is_out_of_service_may_lack_data():
    # every type of element, every column of numbers
    out = {"in_service": False}
    cable = "NA2XS2Y 1x240 RM/25 12/20 kV"
    create = {
        "load": lambda n: pp.create_load(n, 3, 1.0, 0.2, **out),
        "sgen": lambda n: pp.create_sgen(n, 3, 1.0, 0.2, **out),
        "storage": lambda n: pp.create_storage(n, 3, 1.0, 10.0, **out),
        "motor": lambda n: pp.create_motor(n, 3, 1.0, 0.9, **out),
        "gen": lambda n: pp.create_gen(n, 3, 1.0, 1.0, **out),
        "ext_grid": lambda n: pp.create_ext_grid(n, 3, 1.0, **out),
        "line": lambda n: pp.create_line(n, 3, 4, 2.0, cable, **out),
        "trafo": lambda n: pp.create_transformer(n, 1, 2, "25 MVA 110/20 kV", **out),
        "trafo3w": lambda n: pp.create_transformer3w_from_parameters(n, 1, 2, 3, **THREE_WINDINGS | dict(vn_lv_kv=20.0), **out),
        "impedance": lambda n: pp.create_impedance(n, 3, 4, 0.01, 0.05, 10.0, **out),
        "shunt": lambda n: pp.create_shunt(n, 3, 1.0, 0.0, **out),
        "ward": lambda n: pp.create_ward(n, 3, 1.0, 0.1, 0.1, 0.1, **out),
        "xward": lambda n: pp.create_xward(n, 3, 1.0, 0.1, 0.1, 0.1, 0.1, 0.2, 1.0, **out),
        "dcline": lambda n: pp.create_dcline(n, 3, 4, 0.5, 1.0, 0.01, 1.0, 1.0, **out),
    }
    columns = 0
    for table, build in create.items():
        complete = feeder()
        build(complete)
        perunit.runpp(complete)
        row = complete[table].index[-1]
        for column in complete[table].select_dtypes("floating").columns:
            net = copy.deepcopy(complete)
            net[table].loc[row, column] = np.nan
            for run in (perunit.runpp, perunit.rundcpp):
                run(net)
            perunit.runpp(net)
            assert np.array_equal(net.res_bus.to_numpy(), complete.res_bus.to_numpy()), f"{table}.{column}"
            columns += 1
    assert columns > 100
    # in service it is missed
    net = feeder()
    pp.create_dcline(net, 3, 4, 0.5, 1.0, 0.01, 1.0, 1.0)
    for column in ("p_mw", "loss_percent", "loss_mw"):
        broken = copy.deepcopy(net)
        broken.dcline[column] = np.nan
        with pytest.raises(perunit.NetworkError, match=rf"dcline\[0\]\.{column}"):
            perunit.runpp(broken)


def assert_same_dc_results(net, *, context=""):
    """As assert_same_results, for the DC power flow. pandapower's DC run
    leaves the reactive power of an earlier AC run in its tables, so its
    copy starts without results."""
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    pp.toolbox.clear_result_tables(theirs)
    pp.rundcpp(theirs)
    perunit.rundcpp(ours, negative_i0="pandapower")
    assert ours.converged is True
    for table in TABLES:
        a, b = ours[table], theirs[table]
        where = f"{context} {table}".strip()
        assert list(a.columns) == list(b.columns) and list(a.index) == list(b.index), where
        for column in b.columns:
            x, y = a[column].to_numpy(dtype=float), b[column].to_numpy(dtype=float)
            assert np.array_equal(np.isnan(x), np.isnan(y)), f"{where}.{column}: {x} against {y}"
            difference = np.nanmax(np.abs(x - y) / np.maximum(np.abs(y), 1.0)) if np.isfinite(y).any() else 0.0
            assert difference < 1e-8, f"{where}.{column} differs by {difference:.2e}"
    return ours


def test_the_dc_power_flow_as_in_pandapower():
    cable = "NA2XS2Y 1x240 RM/25 12/20 kV"
    variants = {
        "plain": (True, lambda n: None),
        "generator, shunt, ward and extended ward at one bus": (False, lambda n: (
            pp.create_gen(n, 4, 0.3, 1.03), pp.create_shunt(n, 4, 0.5, p_mw=0.2),
            pp.create_ward(n, 4, 0.1, 0.05, 0.2, 0.1), pp.create_xward(n, 4, 0.1, 0.05, 0.2, 0.1, 0.5, 2.0, 1.02),
        )),
        "tap changer, vector group, voltage-dependent load": (True, lambda n: (
            n.trafo.__setitem__("tap_pos", 2), n.trafo.__setitem__("shift_degree", 30.0),
            n.load.__setitem__("const_z_p_percent", 50.0), n.load.__setitem__("const_i_p_percent", 20.0),
        )),
        "elements out of service": (True, lambda n: (
            pp.create_line(n, 2, 4, 3.0, cable, in_service=False), pp.create_load(n, 4, 1, in_service=False),
            pp.create_sgen(n, 4, 1, in_service=False), pp.create_shunt(n, 4, 1, p_mw=0.1, in_service=False),
            pp.create_gen(n, 4, 0.1, 1.0, in_service=False), pp.create_ext_grid(n, 4, in_service=False),
        )),
        "a bus out of service": (True, lambda n: (
            n.bus.loc.__setitem__((4, "in_service"), False), pp.create_shunt(n, 4, 1.0, p_mw=0.1), pp.create_gen(n, 4, 0.1, 1.0),
        )),
        "a bus without supply": (True, lambda n: (
            n.line.loc.__setitem__((2, "in_service"), False), pp.create_shunt(n, 4, 1.0, p_mw=0.1),
            pp.create_gen(n, 4, 0.1, 1.0), pp.create_ward(n, 4, 0.1, 0.05, 0.2, 0.1),
        )),
        "switches": (True, lambda n: (
            pp.create_switch(n, 3, 2, "l", closed=False), pp.create_switch(n, 2, 1, "l", in_ka=0.2), pp.create_switch(n, 1, 0, "t", in_ka=0.5),
        )),
        "a switch with an impedance": (True, lambda n: (
            pp.create_bus(n, 20.0), pp.create_load(n, 5, 0.3, 0.1), pp.create_switch(n, 4, 5, "b", z_ohm=0.5, in_ka=0.1),
        )),
        "three-winding transformer": (True, lambda n: (
            pp.create_bus(n, 10.0), pp.create_load(n, 5, 2.0, 0.5), pp.create_transformer3w(n, 1, 2, 5, "63/25/38 MVA 110/20/10 kV"),
            n.trafo3w.__setitem__("shift_mv_degree", 150.0),
        )),
        "impedance": (True, lambda n: pp.create_impedance(n, 2, 4, 0.02, 0.1, 40.0, rtf_pu=0.03, xtf_pu=0.12)),
        "storage and motors": (True, lambda n: (
            pp.create_storage(n, 4, 0.3, 1.0), pp.create_motor(n, 4, 0.4, 0.85, efficiency_percent=92.0),
            pp.create_motor(n, 3, 0.4, 0.85, in_service=False),
        )),
        "DC line": (False, lambda n: pp.create_dcline(n, 1, 4, 0.4, 1.5, 0.02, 1.01, 1.0)),
        "a slack generator and two external grids at one bus": (False, lambda n: (
            pp.create_gen(n, 0, 0.3, 1.02, slack=True), pp.create_ext_grid(n, 0, 1.02),
        )),
        "two reference buses": (False, lambda n: pp.create_ext_grid(n, 4, 1.0, va_degree=-1.0)),
    }
    for name, (shift, change) in variants.items():
        net = feeder(shift)
        change(net)
        assert_same_dc_results(net, context=name)
    for name in ("case9", "case118", "case145", "mv_oberrhein", "example_multivoltage", "create_cigre_network_mv"):
        ours = assert_same_dc_results(getattr(pn, name)(), context=name)
    assert ours.res_bus.q_mvar.isna().all() and (ours.res_line.pl_mw == 0).all()

    net = feeder()
    pp.create_svc(net, 4, 1.0, -10.0, 1.0, 90.0)
    pp.runpp(net)
    with pytest.raises(perunit.NetworkError, match=r"svc \(1 row\)"):
        perunit.rundcpp(net)
    assert net.converged is False and net.res_bus.isna().all().all()


def test_the_fast_decoupled_power_flow_gives_the_same_results():
    for name in ("case9", "case118", "mv_oberrhein", "GBreducednetwork"):
        newton = getattr(pn, name)()
        perunit.runpp(newton, tolerance_mva=1e-10)
        for algorithm in ("fdxb", "fdbx"):
            net = getattr(pn, name)()
            perunit.runpp(net, algorithm=algorithm, tolerance_mva=1e-10, max_iteration=200)
            for table in TABLES:
                a, b = net[table].to_numpy(dtype=float), newton[table].to_numpy(dtype=float)
                assert np.array_equal(np.isnan(a), np.isnan(b)), (name, algorithm, table)
                both = np.isfinite(a) & np.isfinite(b)
                assert np.all(np.abs(a[both] - b[both]) <= 1e-6 * np.maximum(1.0, np.abs(b[both]))), (name, algorithm, table)
    # and pandapower's fast-decoupled power flow, at its defaults
    assert_same_results(pn.case118(), context="case118, fdxb", algorithm="fdxb", tolerance=1e-5)

    net = pn.case9()
    with pytest.raises(ValueError, match="algorithm has to be"):
        perunit.runpp(net, algorithm="gs")
    with pytest.raises(ValueError, match="reactive limits are enforced with"):
        perunit.runpp(net, algorithm="fdxb", enforce_q_lims=True)
    with pytest.raises(perunit.PowerFlowNotConverged, match="within 2 fast-decoupled iterations"):
        perunit.runpp(net, algorithm="fdxb", max_iteration=2)
    # it needs more steps than Newton's method, and has 30 unless told otherwise
    net = pn.case57()
    with pytest.raises(perunit.PowerFlowNotConverged, match="within 10 fast-decoupled iterations"):
        perunit.runpp(net, algorithm="fdbx", max_iteration=10)
    perunit.runpp(net, algorithm="fdbx")


def test_a_flat_start_is_not_a_dc_start():
    # after one step the two are at different places
    left = []
    for init in ("flat", "dc", "auto"):
        with pytest.raises(perunit.PowerFlowNotConverged) as raised:
            perunit.runpp(pn.case118(), init=init, max_iteration=1)
        left.append(raised.value.mismatch_pu)
    assert left[1] == left[2] and left[0] > 1.5 * left[1]


def test_step_control_and_a_continuation_in_the_load_level():
    # where Newton's method converges, both give its result
    newton = pn.case118()
    perunit.runpp(newton)
    for options in ({"algorithm": "nr_damped"}, {"init": "continuation"}):
        net = pn.case118()
        perunit.runpp(net, **options)
        assert np.abs(net.res_bus.vm_pu - newton.res_bus.vm_pu).max() < 1e-8, options

    # A large network whose transformers turn the angle: from 0 degrees at
    # every bus Newton's method does not find its solution, from the angles
    # of the transformers it does, and the continuation arrives there too.
    reference = pn.case1888rte()
    perunit.runpp(reference)
    for init in ("flat", "continuation"):
        net = pn.case1888rte()
        perunit.runpp(net, init=init, max_iteration=30)
        assert np.abs(net.res_bus.vm_pu - reference.res_bus.vm_pu).max() < 1e-6, init

    # a network loaded beyond what it can carry: how far it has a solution
    net = pn.case57()
    net.load["scaling"] = 3.0
    with pytest.raises(perunit.PowerFlowNotConverged, match=r"solved up to 4\d\.\d % of the scheduled injections"):
        perunit.runpp(net, init="continuation", max_iteration=30)
    assert net.converged is False and net.res_bus.isna().all().all()

    # pandapower's own hard case: neither of its Newton variants solves it,
    # and the continuation says it is just beyond what the network can carry
    net = pn.case11_iwamoto()
    with pytest.raises(perunit.PowerFlowNotConverged, match=r"solved up to 99\.\d % of the scheduled injections"):
        perunit.runpp(net, init="continuation", max_iteration=30)

    with pytest.raises(ValueError, match='init="continuation" goes with'):
        perunit.runpp(pn.case9(), init="continuation", enforce_q_lims=True)


# --- found by the review of M2 -------------------------------------------------


def test_a_slack_generator_at_the_bus_of_an_external_grid_keeps_its_angle():
    net = feeder(False)
    net.ext_grid["va_degree"] = 3.0
    pp.create_gen(net, 0, 1.0, vm_pu=1.02, slack=True)
    assert_same_results(net, init="flat")
    assert_same_dc_results(net)
    # and where a switch joins the two
    net = feeder(False)
    net.ext_grid["va_degree"] = 3.0
    extra = pp.create_bus(net, 110.0)
    pp.create_switch(net, 0, extra, "b", closed=True)
    pp.create_gen(net, extra, 1.0, vm_pu=1.02, slack=True)
    assert_same_results(net, init="flat")


def test_reactive_limits_are_tested_on_the_power_that_is_written():
    # In pandapower's reading of voltage-dependent loads the power written
    # for a generator is the one for the demand at rated voltage, and that
    # one stays below the limit here, by 0.005 Mvar.
    net = feeder(False)
    net.load["const_i_q_percent"] = 100.0
    net.load["const_i_p_percent"] = 100.0
    pp.create_gen(net, 4, 0.3, 1.06, min_q_mvar=-5, max_q_mvar=6.9485)
    assert_same_results(net, enforce_q_lims=True)
    assert net.res_gen.empty  # the network itself was not touched
    ours = copy.deepcopy(net)
    perunit.runpp(ours, enforce_q_lims=True, voltage_dependent_loads="pandapower")
    assert ours.res_gen.vm_pu[0] == pytest.approx(1.06, abs=1e-12)
    # in perunit's own reading the generator feeds in more, and is held
    perunit.runpp(ours, enforce_q_lims=True)
    assert ours.res_gen.q_mvar[0] == pytest.approx(6.9485, abs=1e-6)
    assert ours.res_gen.vm_pu[0] < 1.06


@pytest.mark.parametrize("limits", [True, "pandapower"])
@pytest.mark.parametrize("share", ["const_z_q_percent", "const_i_q_percent"])
def test_what_is_written_for_a_machine_at_its_limit_is_the_limit(share, limits):
    # In pandapower's reading of voltage-dependent loads what is written for
    # a generator is what it would feed in if they took what they take at
    # rated voltage. One that is held at a limit feeds in the limit.
    net = pp.create_empty_network(sn_mva=100.0)
    pp.create_buses(net, 3, 110.0)
    pp.create_ext_grid(net, 0)
    for to_bus in (1, 2):
        pp.create_line_from_parameters(net, 0, to_bus, 50.0, r_ohm_per_km=0.1, x_ohm_per_km=0.4, c_nf_per_km=0.0, max_i_ka=1.0)
        pp.create_load(net, to_bus, 20.0, 60.0, **{share: 100.0})
    for _ in range(2):
        pp.create_gen(net, 1, 10.0, vm_pu=1.05, min_q_mvar=-50.0, max_q_mvar=45.0)
    pp.create_dcline(net, 0, 2, 10.0, 0.0, 0.0, 1.0, 1.05, min_q_to_mvar=-90.0, max_q_to_mvar=90.0, min_q_from_mvar=-90.0, max_q_from_mvar=90.0)
    perunit.runpp(net, enforce_q_lims=limits, voltage_dependent_loads="pandapower")
    assert net.res_bus.vm_pu[1] < 1.05 and net.res_bus.vm_pu[2] < 1.05
    assert net.res_gen.q_mvar.to_list() == pytest.approx([45.0, 45.0], abs=1e-6)
    assert abs(net.res_dcline.q_to_mvar[0]) == pytest.approx(90.0, abs=1e-6)
    # which is what the line and the load there take
    taken = net.res_load.q_mvar + net.res_line.q_to_mvar
    assert taken.to_list() == pytest.approx([90.0, 90.0], abs=1e-5)


@pytest.mark.parametrize("limits", [True, "pandapower"])
def test_machines_at_one_bus_whose_reactive_power_is_fixed_each_have_their_own(limits):
    net = pp.create_empty_network()
    pp.create_buses(net, 2, 110.0)
    pp.create_ext_grid(net, 0)
    pp.create_line_from_parameters(net, 0, 1, 30.0, r_ohm_per_km=0.1, x_ohm_per_km=0.4, c_nf_per_km=0.0, max_i_ka=1.0)
    pp.create_load(net, 1, 20.0, 5.0)
    for q_mvar in (-1.0, 2.0, 2.0):
        pp.create_gen(net, 1, 5.0, vm_pu=1.02, min_q_mvar=q_mvar, max_q_mvar=q_mvar)
    perunit.runpp(net, enforce_q_lims=limits)
    assert net.res_gen.q_mvar.to_list() == pytest.approx([-1.0, 2.0, 2.0], abs=1e-6)
    assert net.res_bus.q_mvar[1] == pytest.approx(5.0 - 3.0, abs=1e-6)
    # the same with the end of a DC line, which res_bus leaves out as pandapower does
    net.gen = net.gen.iloc[:2]
    pp.create_dcline(net, 0, 1, 5.0, 0.0, 0.0, 1.0, 1.02, min_q_to_mvar=1.5, max_q_to_mvar=1.5, min_q_from_mvar=-5.0, max_q_from_mvar=5.0)
    perunit.runpp(net, enforce_q_lims=limits)
    assert net.res_gen.q_mvar.to_list() == pytest.approx([-1.0, 2.0], abs=1e-6)
    assert net.res_dcline.q_to_mvar[0] == pytest.approx(-1.5, abs=1e-6)
    # beside the external grid it takes the rest
    net.gen["bus"] = np.array([0, 0], dtype=net.gen.bus.dtype)
    net.gen["vm_pu"] = 1.0
    perunit.runpp(net, enforce_q_lims=limits)
    assert net.res_gen.q_mvar.to_list() == pytest.approx([-1.0, 2.0], abs=1e-6)


def test_a_generator_beyond_its_limit_by_little_is_held():
    net = feeder(False)
    pp.create_gen(net, 4, 0.3, 1.06, min_q_mvar=-50, max_q_mvar=50)
    free = copy.deepcopy(net)
    pp.runpp(free)
    net.gen["max_q_mvar"] = free.res_gen.q_mvar[0] - 1e-5
    assert_same_results(net, enforce_q_lims=True)
    ours = copy.deepcopy(net)
    perunit.runpp(ours, enforce_q_lims=True)
    assert ours.res_gen.q_mvar[0] == pytest.approx(net.gen.max_q_mvar[0], abs=1e-7)


def test_reactive_limits_go_on_past_a_solve_that_does_not_converge():
    # case118 with limits under which the third and fourth round of solves
    # do not converge; with more generators held the last ones do. pandapower
    # goes on, and so does perunit.
    net = pn.case118()
    highest = [-2.235, -18.394, 19.189, 77.735, -52.752, 84.235, 6.746, 13.972, -13.464, -13.873, 37.053, 12.386,
               1.924, 27.192, -18.598, -8.411, 4.019, 33.256, 52.627, -4.451, 156.99, 2.401, 1.244, -1.135, 49.269,
               -44.35, -0.509, 239.982, -0.643, 7.604, -8.112, 10.003, -5.862, 5.365, 11.445, 173.063, -2.402, 15.44,
               -4.122, 48.429, -11.961, -12.191, -9.756, 81.061, 114.863, np.nan, -19.401, 5.235, 1.16, -1.77, 27.768,
               4.47, 177.539]  # fmt: skip
    width = [55.131, 51.499, 14.037, 10.828, 55.017, 10.278, 45.675, 19.439, 22.31, 33.67, 55.632, 1.121, 10.575,
             43.492, 24.274, 17.981, 57.811, 16.578, 43.136, 57.889, 46.003, 42.855, np.nan, 48.508, 17.002, 37.975,
             48.37, 53.406, 54.444, 54.33, 6.76, 23.208, 27.927, 53.609, 25.736, 16.63, 2.172, 18.037, 47.063, 2.19,
             10.735, 19.347, 32.389, 22.42, 53.076, np.nan, 34.136, 46.891, 55.847, 52.535, 8.996, 47.716,
             40.845]  # fmt: skip
    net.gen["max_q_mvar"] = highest
    net.gen["min_q_mvar"] = net.gen.max_q_mvar - np.array(width)
    import pandapower.pf.run_newton_raphson_pf as loop

    rounds, solve = [], loop._run_ac_pf_without_qlims_enforced

    def watched(ppci, options):
        out = solve(ppci, options)
        rounds.append(bool(out[1]))
        return out

    loop._run_ac_pf_without_qlims_enforced = watched
    try:
        assert_same_results(net, enforce_q_lims=True, tolerance=1e-5)
    finally:
        loop._run_ac_pf_without_qlims_enforced = solve
    assert False in rounds[:-1] and rounds[-1], rounds  # the case is what it is meant to be


def test_the_fast_decoupled_method_with_a_branch_beside_a_closed_coupler():
    # two busbars joined by a coupler, and by a line or an impedance as well
    for beside in (
        lambda n: pp.create_line(n, 2, 5, 0.1, "NA2XS2Y 1x240 RM/25 12/20 kV"),
        lambda n: pp.create_impedance(n, 2, 5, 0.01, 0.02, 10.0, rtf_pu=0.02, xtf_pu=0.03),
    ):
        net = feeder(False)
        pp.create_bus(net, 20.0)
        pp.create_switch(net, 2, 5, "b", closed=True)
        pp.create_load(net, 5, 2.0, 0.5)
        beside(net)
        expected = copy.deepcopy(net)
        perunit.runpp(expected)
        for algorithm in ("fdxb", "fdbx"):
            theirs = copy.deepcopy(net)
            pp.runpp(theirs, algorithm=algorithm)
            ours = copy.deepcopy(net)
            perunit.runpp(ours, algorithm=algorithm, max_iteration=theirs._ppc["iterations"] + 1)
            assert np.allclose(ours.res_bus.vm_pu, expected.res_bus.vm_pu, rtol=0, atol=1e-7)
            assert np.allclose(ours.res_line.p_from_mw, expected.res_line.p_from_mw, rtol=0, atol=1e-6)


@pytest.mark.parametrize("ratio, shift", [(1.05, 0.0), (1.0, 30.0), (0.95, -5.0), (1.0, 150.0), (1.02, 180.0)])
def test_an_impedance_that_stands_for_a_transformer_is_one_in_every_power_flow(ratio, shift):
    """Its ratio and its angle are in its admittances only, and a start, a DC power flow and the matrices of a
    fast-decoupled one need them on their own: half a turn off, Newton's method finds nothing."""
    net = pp.create_empty_network(sn_mva=100.0)
    grid, high, low, far = (pp.create_bus(net, vn_kv) for vn_kv in (110.0, 110.0, 20.0, 20.0))
    pp.create_ext_grid(net, grid, 1.02)
    pp.create_line_from_parameters(net, grid, high, 10.0, 0.1, 0.4, 10.0, 1.0)
    pp.create_line_from_parameters(net, low, far, 2.0, 0.2, 0.3, 200.0, 1.0)
    pp.create_load(net, far, 20.0, 5.0)
    section = copy.deepcopy(net)
    r, x = 0.01, math.sqrt(0.12**2 - 0.01**2)
    pp.create_transformer_from_parameters(net, high, low, 40.0, 110.0 * ratio, 20.0, 1.0, 12.0, 0.0, 0.0, shift_degree=shift)
    pi_section(section, high, low, r, x, 0.0, ratio, shift, 40.0)
    for options in ({}, {"init": "flat"}, {"algorithm": "fdxb"}, {"algorithm": "fdbx"}, {"algorithm": "nr_damped"}, None):
        for n in (net, section):
            if options is None:
                perunit.rundcpp(n)
            else:
                perunit.runpp(n, **options)
        for table in ("res_bus", "res_line", "res_ext_grid"):
            assert np.allclose(net[table], section[table], rtol=1e-6, atol=1e-6, equal_nan=True), (options, table)
        assert section.res_impedance.p_from_mw[0] == pytest.approx(net.res_trafo.p_hv_mw[0], rel=1e-7)
        # With the digits of a table too. Taken for a line, as an element of 150 degrees with seven digits once was, it
        # starts Newton's method half a turn off, which does not converge then
        few = rounded(section, "7 digits")
        if options is None:
            perunit.rundcpp(few)
        else:
            perunit.runpp(few, **options)
        assert np.allclose(few.res_bus.vm_pu, net.res_bus.vm_pu, rtol=1e-5, equal_nan=True), options
        apart = few.res_bus.va_degree - net.res_bus.va_degree  # half a turn has two names
        assert np.allclose(apart - 360.0 * np.round(apart / 360.0), 0.0, atol=1e-4), options


def test_the_fast_decoupled_method_takes_both_directions_of_an_impedance():
    for shift in (False, True):
        net = feeder(shift)
        pp.create_impedance(net, 2, 4, 0.02, 0.1, 40.0, rtf_pu=0.03, xtf_pu=0.12)
        expected = copy.deepcopy(net)
        perunit.runpp(expected)
        for algorithm in ("fdxb", "fdbx"):
            ours = copy.deepcopy(net)
            perunit.runpp(ours, algorithm=algorithm, max_iteration=12)  # 53 before
            assert np.allclose(ours.res_bus.vm_pu, expected.res_bus.vm_pu, atol=1e-7)
    # the same number of iterations as pandapower needs, where it converges on the same quantity
    net = feeder(False)
    pp.create_impedance(net, 2, 4, 0.02, 0.1, 40.0, rtf_pu=0.03, xtf_pu=0.12)
    theirs = copy.deepcopy(net)
    pp.runpp(theirs, algorithm="fdxb")
    perunit.runpp(net, algorithm="fdxb", max_iteration=theirs._ppc["iterations"])


def test_a_switch_that_belongs_to_nothing_is_an_error():
    net = feeder()
    pp.create_switch(net, 3, 2, "l", closed=False)
    net.switch["bus"] = 0  # not an end of line 2
    with pytest.raises(perunit.NetworkError, match=r"switch\[0\]\.bus is not a bus of the line or transformer"):
        perunit.runpp(net)
    net.switch["bus"] = 3
    net.switch["element"] = 77
    with pytest.raises(perunit.NetworkError, match=r"switch\[0\]\.element is not the index of a line"):
        perunit.runpp(net)
    net.switch["et"] = "t"
    with pytest.raises(perunit.NetworkError, match=r"switch\[0\]\.element is not the index of a transformer"):
        perunit.rundcpp(net)


def test_a_switch_with_an_impedance_between_buses_without_supply():
    net = feeder()
    a, b = pp.create_bus(net, 20.0), pp.create_bus(net, 20.0)
    pp.create_switch(net, a, b, "b", closed=True, z_ohm=0.3)
    assert_same_results(net)
    assert_same_dc_results(net)


def test_values_that_are_not_usable_are_errors_that_name_them():
    def refused(change, message, run=perunit.runpp):
        net = feeder()
        pp.create_bus(net, 10.0)
        pp.create_transformer3w(net, 1, 2, 5, "63/25/38 MVA 110/20/10 kV")
        change(net)
        with pytest.raises(perunit.NetworkError, match=message):
            run(net)

    refused(lambda net: net.trafo3w.__setitem__("vkr_hv_percent", 11.0), r"trafo3w\[0\]\.vkr_hv_percent exceeds")
    refused(lambda net: net.trafo.__setitem__("df", 0.0), r"trafo\[0\]\.df has to be positive")
    refused(lambda net: net.trafo.__setitem__("tap_pos", np.inf), r"trafo\[0\]\.tap_changer_type belongs to a tap changer with an infinite")
    refused(lambda net: net.trafo3w.__setitem__("tap_step_percent", np.inf), r"trafo3w\[0\]\.tap_changer_type belongs to")

    def infinite_shunt(net):
        pp.create_shunt(net, 3, 1.0)
        net.shunt["vn_kv"] = np.inf

    refused(infinite_shunt, r"shunt\[0\]\.vn_kv has to be positive")

    def table(net, **columns):
        net.trafo["tap_dependency_table"] = True
        net.trafo["id_characteristic_table"] = 0
        net.trafo["tap_pos"] = 1
        rows = {"id_characteristic": [0, 0], "step": [0, 1], "voltage_ratio": [1.0, 1.02], "angle_deg": [0.0, 0.0],
                "vk_percent": [12.0, 12.0], "vkr_percent": [0.4, 0.4]}  # fmt: skip
        rows.update(columns)
        net["trafo_characteristic_table"] = pd.DataFrame(rows)

    refused(lambda net: table(net, step=[1, 1]), r"have more than one row in trafo_characteristic_table")
    refused(lambda net: table(net, angle_deg=[0.0, np.nan]), r"without a voltage_ratio or an angle_deg")
    refused(lambda net: table(net, voltage_ratio=[1.0, np.nan]), r"without a voltage_ratio or an angle_deg", perunit.rundcpp)


def test_a_tabular_tap_changer_without_its_table_does_nothing():
    net = feeder()
    net.trafo["tap_changer_type"] = "Tabular"
    net.trafo["tap_dependency_table"] = False
    net.trafo["tap_pos"] = 2
    assert_same_results(net)


def test_columns_of_older_formats_that_pandapower_still_applies_are_refused():
    net = feeder()
    del net.trafo["tap_dependency_table"]
    net.trafo["tap_dependent_impedance"] = True
    with pytest.raises(perunit.NetworkError, match="net.trafo uses tap_dependent_impedance"):
        perunit.runpp(net)
    # whatever the flag says: off meant that the tap changer changes the ratio
    for flag in (True, False, None):
        net = feeder()
        del net.trafo["tap_changer_type"]
        net.trafo["tap_phase_shifter"] = flag
        with pytest.raises(perunit.NetworkError, match="net.trafo has tap_phase_shifter and no tap_changer_type"):
            perunit.rundcpp(net)
    second = feeder()
    second.trafo["tap2_phase_shifter"] = False
    second.trafo = second.trafo.drop(columns="tap2_changer_type", errors="ignore")
    with pytest.raises(perunit.NetworkError, match="net.trafo has tap2_phase_shifter and no tap2_changer_type"):
        perunit.runpp(second)
    net.trafo = net.trafo.drop(net.trafo.index)  # nothing to misread
    net.switch = net.switch.drop(net.switch.index)
    perunit.rundcpp(net)


def test_networks_in_the_format_of_another_version_are_refused():
    # As an older pandapower makes them; its own loader converts them.
    def in_format(version):
        net = feeder()
        net["format_version"] = version
        return net

    for version in ("2.14.0", "1.2.0", 1.2, "4.0.0", "10.0", ""):
        for run in (perunit.runpp, perunit.rundcpp, perunit.calc_sc, functools.partial(perunit.calc_sc, fault="1ph")):
            net = in_format(version)
            with pytest.raises(perunit.NetworkError, match=rf"in version {version} of pandapower's format .*pandapower.convert_format"):
                run(net)
            assert net.converged is False or run is not perunit.runpp
    net = in_format("3.0.0")
    perunit.runpp(net)
    # very old ones have a version only, hand-made ones neither
    net = feeder()
    del net["format_version"]
    net["version"] = "2.1.0"
    with pytest.raises(perunit.NetworkError, match=r"in version 2\.1\.0 of"):
        perunit.runpp(net)
    del net["version"]
    perunit.runpp(net)


@pytest.mark.parametrize(
    ("table", "column", "changes", "nothing"),
    [
        ("load", "const_z_percent", 100.0, (0.0, np.nan)),
        ("load", "const_i_percent", 30.0, (0.0, np.nan)),
        ("line", "imax_ka", 0.3, (np.nan,)),
        ("gen", "qmin_mvar", 0.0, (np.nan,)),
        ("gen", "qmax_mvar", 0.0, (np.nan,)),
    ],
)
def test_columns_under_a_name_of_format_3_0_are_refused_if_they_say_anything(table, column, changes, nothing):
    # pandapower 3.0.0 to 3.1.2 write format 3.0.0 with the old names
    net = feeder()
    pp.create_gen(net, 4, 0.1, 1.0)
    expected = copy.deepcopy(net)
    perunit.runpp(expected)
    net["format_version"] = "3.0.0"
    net[table][column] = np.nan
    net[table].loc[net[table].index[0], column] = changes
    for run in (perunit.runpp, perunit.rundcpp):
        with pytest.raises(perunit.NetworkError, match=rf"net.{table} has data in the column {column}, a name from an earlier"):
            run(net)
    for value in nothing:
        net[table][column] = value
        perunit.runpp(net)
        assert net.res_bus.equals(expected.res_bus)


def test_capability_curves_are_refused_under_both_names():
    for name in ("q_capability_characteristic", "q_capability_curve_characteristic"):
        net = feeder()
        pp.create_gen(net, 4, 0.1, 1.0, min_q_mvar=-1.0, max_q_mvar=1.0)
        net[name] = pd.DataFrame({"id_q_capability_characteristic": [0], "p_mw": [0.0], "q_min_mvar": [-1.0], "q_max_mvar": [1.0]})
        perunit.runpp(net)  # without limits they change nothing
        with pytest.raises(perunit.NetworkError, match=f"net.{name} holds capability curves"):
            perunit.runpp(net, enforce_q_lims=True)


def test_only_numbers_are_numbers_and_only_flags_are_flags():
    for column, values, shown in [
        ("p_mw", ["4.0"], "'4.0'"),
        ("bus", ["4"], "'4'"),
    ]:
        net = feeder()
        net.load[column] = values
        with pytest.raises(perunit.NetworkError, match=rf"load\[0\]\.{column} is {shown}, not a number"):
            perunit.runpp(net)
    net = feeder()
    net.load["p_mw"] = pd.to_datetime([1])
    with pytest.raises(perunit.NetworkError, match="column load.p_mw holds datetime64"):
        perunit.runpp(net)
    net.load["p_mw"] = pd.Categorical([1.0])
    with pytest.raises(perunit.NetworkError, match="column load.p_mw holds category"):
        perunit.runpp(net)

    net = feeder()
    for value in ("no", "", 1, None, ["pandapower"]):
        with pytest.raises(TypeError, match='enforce_q_lims has to be True, False or "pandapower"'):
            perunit.runpp(net, enforce_q_lims=value)
    with pytest.raises(TypeError, match="max_iteration has to be an integer"):
        perunit.runpp(net, max_iteration=True)
    assert "res_bus" not in net or net.res_bus.empty

    nothing = {}
    with pytest.raises(perunit.NetworkError):
        perunit.runpp(nothing)
    assert nothing == {}


def three_winding_station():
    """110/20/10 kV with loads and a line behind both lower voltages, and a
    second way to 20 kV."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 10.0, 20.0, 10.0)]
    pp.create_ext_grid(net, b[0], s_sc_max_mva=3000.0, rx_max=0.1, s_sc_min_mva=2000.0, rx_min=0.1)
    pp.create_transformer3w(net, b[0], b[1], b[2], "63/25/38 MVA 110/20/10 kV")
    pp.create_transformer(net, b[0], b[1], "25 MVA 110/20 kV")
    net.trafo["shift_degree"] = 0.0
    for start, end in ((b[1], b[3]), (b[2], b[4])):
        pp.create_line(net, start, end, 2.0, "NA2XS2Y 1x240 RM/25 12/20 kV")
        pp.create_load(net, end, 4.0, 1.0)
    net.line["endtemp_degree"] = 80.0
    pp.create_gen(net, b[2], 1.0, vm_pu=1.0, sn_mva=5.0, vn_kv=10.5, xdss_pu=0.2, rdss_ohm=0.1, cos_phi=0.8, slack=False)
    return net


@pytest.mark.parametrize("closed", [True, False], ids=["closed", "open"])
@pytest.mark.parametrize("sides", [("hv",), ("mv",), ("lv",), ("hv", "lv"), ("mv", "lv"), ("hv", "mv", "lv")])
def test_switches_at_three_winding_transformers_as_in_pandapower(sides, closed):
    import pandapower.shortcircuit as sc

    net = three_winding_station()
    for side in sides:
        pp.create_switch(net, int(net.trafo3w[f"{side}_bus"][0]), 0, et="t3", closed=closed)
    without = three_winding_station()
    if closed:
        perunit.runpp(without)
        same = copy.deepcopy(net)
        perunit.runpp(same)
        pd.testing.assert_frame_equal(same.res_bus, without.res_bus)
    assert_same_results(net, context=f"t3 at {sides}")
    assert_same_dc_results(net, context=f"t3 at {sides}")
    # K_G is not applied to the lowest currents here, and is in pandapower
    net.gen.drop(net.gen.index, inplace=True)
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    for case in ("max", "min"):
        perunit.calc_sc(ours, case=case)
        sc.calc_sc(theirs, case=case)
        assert ours.res_bus_sc.ikss_ka.to_numpy() == pytest.approx(theirs.res_bus_sc.ikss_ka.to_numpy(), rel=1e-9, nan_ok=True)


@pytest.mark.parametrize("in_service", [True, False], ids=["in service", "out of service"])
@pytest.mark.parametrize("sides", [(), ("hv",), ("mv",), ("hv", "mv"), ("mv", "lv"), ("hv", "mv", "lv")], ids=lambda sides: "+".join(sides) or "none")
@pytest.mark.parametrize("second_way", [True, False], ids=["fed from two sides", "fed from one side"])
def test_a_three_winding_transformer_shows_no_voltage_beyond_an_open_switch(sides, in_service, second_way):
    # what is on the other side of the switch is no voltage of the winding
    net = three_winding_station()
    net.gen.drop(net.gen.index, inplace=True)
    net.trafo["in_service"], net.trafo3w["in_service"] = second_way, in_service
    for side in sides:
        pp.create_switch(net, int(net.trafo3w[f"{side}_bus"][0]), 0, et="t3", closed=False)
    perunit.runpp(net)
    # a side is supplied if the winding is; an open one of a live transformer has its own voltage
    live = in_service and ("hv" not in sides or second_way and "mv" not in sides)
    if in_service and not live:
        assert net.res_trafo3w.filter(regex="^(vm|va|i)_").isna().all(axis=None)
    assert_same_results(net)
    assert_same_dc_results(net)


def two_windings_at_one_bus(apart=False):
    """A 110/10/10 kV transformer whose two low-voltage windings feed one busbar; ``apart``: each has a bus of
    its own, and closed switches join these to the busbar."""
    net = pp.create_empty_network(sn_mva=100.0)
    grid, bar = pp.create_bus(net, 110.0), pp.create_bus(net, 10.0)
    ends = [pp.create_bus(net, 10.0) for _ in range(2)] if apart else [bar, bar]
    for end in {*ends} - {bar}:
        pp.create_switch(net, bar, end, et="b")
    pp.create_ext_grid(net, grid, s_sc_max_mva=3000.0, rx_max=0.1, s_sc_min_mva=2000.0, rx_min=0.1)
    pp.create_transformer3w_from_parameters(
        net, grid, *ends, 110.0, 10.0, 10.0, 40.0, 20.0, 20.0, 10.0, 10.0, 10.0, 0.3, 0.3, 0.3, 0.0, 0.0
    )
    pp.create_load(net, bar, 10.0, 2.0)
    return net, ends


@pytest.mark.parametrize("states", [(False,), (False, True), (True, False)], ids=str)
def test_a_switch_that_can_be_at_either_of_two_windings_is_refused(states):
    # the table names the bus, and both windings are there: with one of them open the busbar has 0.987 p.u.
    # and half the transformer behind it, with both open it is dead
    net, ends = two_windings_at_one_bus()
    for closed in states:
        pp.create_switch(net, ends[0], 0, et="t3", closed=closed)
    for calculate in (perunit.runpp, perunit.rundcpp, perunit.calc_sc, perunit.calc_fault):
        with pytest.raises(perunit.NetworkError, match=rf"^switch\[{states.index(False)}\]\.bus .* two windings .* a bus of its own"):
            calculate(copy.deepcopy(net))
    # nothing to decide where the transformer or the bus is out
    for table, row in (("trafo3w", 0), ("bus", ends[0])):
        out = copy.deepcopy(net)
        out[table].loc[row, "in_service"] = False
        perunit.runpp(out)
        assert out.converged
    # what the message proposes
    net, ends = two_windings_at_one_bus(apart=True)
    pp.create_switch(net, ends[1], 0, et="t3", closed=False)
    assert_same_results(net)
    assert_same_dc_results(net)
    perunit.runpp(net)
    assert net.res_bus.vm_pu[1] == pytest.approx(0.98709, abs=5e-6) and net.res_trafo3w.p_lv_mw[0] == 0.0


def test_switches_at_every_winding_of_a_bus_open_or_close_them_all():
    for open_ in (False, True):
        net, ends = two_windings_at_one_bus()
        same, apart = two_windings_at_one_bus(apart=True)
        for n, at in ((net, ends), (same, apart)):
            for bus in at:
                pp.create_switch(n, bus, 0, et="t3", closed=not open_)
            pp.create_ext_grid(n, 1, vm_pu=0.99)
            perunit.runpp(n)
        pd.testing.assert_frame_equal(net.res_trafo3w, same.res_trafo3w, rtol=0.0, atol=1e-9)
        pd.testing.assert_frame_equal(net.res_bus, same.res_bus.loc[net.bus.index], rtol=0.0, atol=1e-9)
        assert (net.res_trafo3w.q_hv_mvar[0] == 0.0) == open_


@pytest.mark.parametrize("out", ["hv", "mv", "lv"])
def test_the_loading_of_a_transformer_with_a_side_out_of_service_is_that_of_the_others(out):
    # pandapower has NaN there: whoever looks for overloads does not find this one
    net = pp.create_empty_network(sn_mva=100.0)
    buses = dict(zip(("hv", "mv", "lv"), (pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 10.0))))
    pp.create_transformer3w_from_parameters(
        net, *buses.values(), 110.0, 20.0, 10.0, 40.0, 20.0, 15.0, 10.0, 10.0, 10.0, 0.3, 0.3, 0.3, 0.0, 0.0
    )
    fed, loaded = (side for side in buses if side != out)
    pp.create_ext_grid(net, buses[fed])
    pp.create_load(net, buses[loaded], 24.0, 5.0)
    net.bus.loc[buses[out], "in_service"] = False
    for run in (perunit.runpp, perunit.rundcpp):
        run(net)
        t, table = net.trafo3w.loc[0], net.res_trafo3w.loc[0]
        ways = {side: 100.0 * math.sqrt(3.0) * t[f"vn_{side}_kv"] * table[f"i_{side}_ka"] / t[f"sn_{side}_mva"] for side in (fed, loaded)}
        assert np.isnan(table[f"i_{out}_ka"])
        assert table.loading_percent == pytest.approx(max(ways.values()), rel=1e-12) and table.loading_percent > 100.0


def test_the_loading_of_three_windings_is_by_their_rated_voltages():
    """121/22/10.5 kV at buses of 110, 20 and 10 kV: up to 10 % more than by the voltages of the buses."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 10.0)]
    pp.create_ext_grid(net, b[0])
    pp.create_transformer3w_from_parameters(net, *b, 121.0, 22.0, 10.5, 40.0, 20.0, 20.0, 10.0, 10.0, 10.0, 0.3, 0.3, 0.3, 20.0, 0.05)
    for loads in ((18.0, 4.0), (4.0, 18.0), (17.0, 17.0)):  # the winding that has the largest: medium, low, high voltage
        for bus, p_mw in zip(b[1:], loads):
            pp.create_load(net, bus, p_mw, 0.3 * p_mw)
        ours, _, _ = assert_same_results(net)
        t, table = net.trafo3w.loc[0], ours.res_trafo3w.loc[0]
        of = {side: 100.0 * math.sqrt(3.0) * t[f"vn_{side}_kv"] * table[f"i_{side}_ka"] / t[f"sn_{side}_mva"] for side in ("hv", "mv", "lv")}
        assert max(of, key=of.get) == {18.0: "mv", 4.0: "lv", 17.0: "hv"}[loads[0]]
        assert table.loading_percent == pytest.approx(max(of.values()), rel=1e-12)
        net.load.drop(net.load.index, inplace=True)


def test_a_reactive_limit_beyond_all_bounds_is_one():
    # 2e9 Mvar, var entered as Mvar say: more than the number that stands for no limit
    net = feeder()
    pp.create_gen(net, 0, 1.0, vm_pu=float(net.ext_grid.vm_pu[0]), min_q_mvar=2e9)
    perunit.runpp(net, enforce_q_lims=True)
    assert net.res_gen.q_mvar[0] == 2e9 and net.converged
    net.gen["min_q_mvar"], net.gen["max_q_mvar"] = np.nan, -2e9
    perunit.runpp(net, enforce_q_lims=True)
    assert net.res_gen.q_mvar[0] == -2e9


def test_a_switch_at_a_three_winding_transformer_that_belongs_to_nothing_is_an_error():
    net = three_winding_station()
    pp.create_switch(net, 0, 0, et="t3")
    net.switch.loc[0, "bus"] = 3
    with pytest.raises(perunit.NetworkError, match=r"switch\[0\]\.bus is not a bus of the"):
        perunit.runpp(net)
    net.switch.loc[0, ["bus", "element"]] = [0, 7]
    with pytest.raises(perunit.NetworkError, match=r"switch\[0\]\.element is not the index of a three-winding transformer"):
        perunit.runpp(net)
