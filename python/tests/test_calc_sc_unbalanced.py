"""perunit.calc_sc for unbalanced faults: against pandapower where it has
the quantity, against arithmetic where it does not."""

import copy
import logging
import warnings

import math

import numpy as np
import pandapower as pp
import pandapower.shortcircuit as sc
import pandas as pd
import pytest
from reading import for_pandapower

import perunit

logging.getLogger("pandapower").setLevel(logging.ERROR)


def grid(vector_group="Dyn", shift_degree=None):
    """A 110 kV feeder, a 110/20 kV transformer, 10 km of 20 kV line."""
    if shift_degree is None:  # a star against a delta turns by an odd multiple of 30 degrees
        shift_degree = 30.0 if vector_group in ("Dyn", "YNd", "Yd", "Dy", "ZNyn") else 0.0
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 20.0)]
    pp.create_ext_grid(
        net, b[0], s_sc_max_mva=5000.0, rx_max=0.1, s_sc_min_mva=3000.0, rx_min=0.15,
        x0x_max=2.0, r0x0_max=0.2, x0x_min=3.0, r0x0_min=0.3,
    )  # fmt: skip
    pp.create_transformer_from_parameters(
        net, b[0], b[1], sn_mva=25.0, vn_hv_kv=110.0, vn_lv_kv=20.0, vk_percent=12.0, vkr_percent=0.5,
        pfe_kw=0.0, i0_percent=0.0, shift_degree=shift_degree, vector_group=vector_group,
        vk0_percent=10.0, vkr0_percent=0.4, mag0_percent=100.0, mag0_rx=0.1, si0_hv_partial=0.3,
    )  # fmt: skip
    pp.create_line_from_parameters(
        net, b[1], b[2], 10.0, r_ohm_per_km=0.1, x_ohm_per_km=0.4, c_nf_per_km=300.0, max_i_ka=1.0,
        r0_ohm_per_km=0.4, x0_ohm_per_km=1.6, c0_nf_per_km=150.0, endtemp_degree=80.0,
    )  # fmt: skip
    return net


@pytest.mark.parametrize("vector_group", ["Dyn", "YNd", "Yyn", "YNy", "YNyn", "ZNd", "ZNyn"])
@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("fault", ["1ph", "2ph"])
@pytest.mark.parametrize("r_fault_ohm", [0.0, 2.0])
def test_the_currents_at_the_fault_are_pandapowers(vector_group, case, fault, r_fault_ohm):
    net = grid(vector_group)
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    options = dict(fault=fault, case=case, ip=True, ith=True)
    if r_fault_ohm:  # method C of pandapower does not scale the reactance of the fault
        options.update(r_fault_ohm=r_fault_ohm, x_fault_ohm=r_fault_ohm / 2, topology="radial")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(theirs, **options)
    perunit.calc_sc(ours, **options)
    a, b = ours.res_bus_sc, theirs.res_bus_sc
    # pandapower's columns first and in its order, then perunit's own
    assert list(a.columns[: len(b.columns)]) == list(b.columns)
    own = ["ikss_a_ka", "ikss_b_ka", "ikss_c_ka", "ikss_e_ka"] + ["zero_path"] * (fault != "2ph")
    assert list(a.columns[len(b.columns) :]) == own
    assert list(a.index) == list(b.index)
    for column in b.columns:
        x, y = a[column].to_numpy(), b[column].to_numpy()
        if fault == "1ph" and column in ("ip_ka", "ith_ka"):
            # pandapower leaves them out for this fault
            assert np.isnan(y).all() and np.isfinite(x).all()
            continue
        assert np.allclose(x, y, rtol=1e-9, atol=0.0), f"{column}: {x} against {y}"


def test_a_delta_star_transformer_spreads_the_fault_over_the_lines_before_it():
    net = grid("Dyn")
    perunit.calc_sc(net, 2, fault="1ph", branch_results=True, ip=True, ith=True)
    ikss = net.res_bus_sc.ikss_ka[2]
    trafo, line = net.res_trafo_sc.loc[0], net.res_line_sc.loc[0]
    assert line.ikss_a_to_ka == pytest.approx(ikss, rel=1e-12)
    assert line.ikss_e_to_ka == pytest.approx(ikss, rel=1e-12)
    assert line.ip_ka > line.ith_ka > 0
    # no zero-sequence current in the delta; two lines carry 1/sqrt(3) each by the ratio
    assert trafo.ikss_e_hv_ka == 0.0
    hv = np.sort(trafo[["ikss_a_hv_ka", "ikss_b_hv_ka", "ikss_c_hv_ka"]].to_numpy(dtype=float))
    third = trafo.ikss_1_lv_ka * 20.0 / 110.0
    assert hv[0] == pytest.approx(0.0, abs=1e-12)
    assert hv[1:] == pytest.approx(np.sqrt(3.0) * third, rel=1e-12)
    # the neutral of the star carries what goes into earth at the fault
    # and what the capacitance of the line takes
    assert trafo.ikss_e_lv_ka == pytest.approx(line.ikss_e_from_ka, rel=1e-12)
    assert net.res_trafo3w_sc.empty and "ikss_e_mv_ka" in net.res_trafo3w_sc
    assert list(net.res_earthing_sc.columns) == ["ikss_e_ka", "ikss_e_degree", "vm_n_kv"]
    # the voltages: none in the faulted line at the fault, more towards the source
    v = net.res_bus_v_sc
    assert list(v.index) == [0, 1, 2] and v.vm_a_pu[2] == pytest.approx(0.0, abs=1e-12)
    assert 0 < v.vm_a_pu[1] < v.vm_1_pu[1] < v.vm_1_pu[0] < 1.1
    assert v.vm_0_pu[2] > v.vm_0_pu[1] > 0 and v.vm_0_pu[0] == 0.0
    # the current lags the source voltage, and leaves the line at the fault
    assert -90 < line.ikss_a_from_degree < 0
    assert abs(abs(line.ikss_a_to_degree - line.ikss_a_from_degree) - 180) < 1.0

    perunit.calc_sc(net, 2, fault="2ph", branch_results=True)
    trafo = net.res_trafo_sc.loc[0]
    hv = np.sort(trafo[["ikss_a_hv_ka", "ikss_b_hv_ka", "ikss_c_hv_ka"]].to_numpy(dtype=float))
    unit = net.res_bus_sc.ikss_ka[2] * 20.0 / 110.0 / np.sqrt(3.0)
    # the line charges nothing in this fault: the currents are those of the fault
    assert hv == pytest.approx([unit, unit, 2 * unit], rel=1e-9)
    assert "ip_ka" not in net.res_line_sc.columns


def isolated(closed):
    """The 20 kV side with an isolated neutral, and an earthing transformer
    of 8 ohm with a 20 ohm resistor at its busbar."""
    net = grid("YNd")
    net["earthing"] = pd.DataFrame(
        {
            "name": ["ET"], "element_type": ["bus"], "element": [1], "r0_ohm": [0.0], "x0_ohm": [8.0],
            "rn_ohm": [20.0], "xn_ohm": [0.0], "closed": [closed], "in_service": [True],
        },
        index=[4],
    )  # fmt: skip
    return net


def test_an_earthing_transformer_carries_the_earth_fault_current():
    net = isolated(True)
    perunit.calc_sc(net, 2, fault="1ph", branch_results=True)
    bus = net.res_bus_sc.loc[2]
    assert bus.zero_path == 2
    # close to c Un / sqrt(3) over the resistor: 1.1 * 20 / sqrt(3) / 20 ohm
    assert 0.5 < bus.ikss_ka < 0.64
    earthing = net.res_earthing_sc
    assert list(earthing.index) == [4]
    assert earthing.ikss_e_ka[4] == pytest.approx(net.res_line_sc.ikss_e_from_ka[0], rel=1e-12)
    assert earthing.vm_n_kv[4] == pytest.approx(20.0 * earthing.ikss_e_ka[4], rel=1e-12)
    # the transformer has a delta here: nothing in its neutral
    assert net.res_trafo_sc.ikss_e_lv_ka[0] == 0.0


@pytest.mark.parametrize(("case", "c"), [("max", 1.1), ("min", 1.0)])
def test_an_isolated_network_upstream_as_a_line_to_an_empty_bus(case, c):
    """How the report has it: 60 A of earth-fault current at 35 kV, given as
    the capacitance of one line."""
    net = pp.create_empty_network(sn_mva=1.0)
    bus, stub = pp.create_bus(net, 35.0), pp.create_bus(net, 35.0)
    pp.create_ext_grid(net, bus, s_sc_max_mva=1000.0, rx_max=0.1, s_sc_min_mva=800.0, rx_min=0.1)
    for column in ("max", "min"):
        net.ext_grid[f"x0x_{column}"], net.ext_grid[f"r0x0_{column}"] = np.inf, 0.1
    c0 = 60.0 / (np.sqrt(3) * 2 * np.pi * 50.0 * 35e3) * 1e9
    pp.create_line_from_parameters(
        net, bus, stub, 1.0, r_ohm_per_km=0.01, x_ohm_per_km=0.01, c_nf_per_km=0.0, max_i_ka=1.0, r0_ohm_per_km=0.01,
        x0_ohm_per_km=0.01, c0_nf_per_km=c0, endtemp_degree=20.0,
    )
    perunit.calc_sc(net, fault="1ph", case=case)
    assert net.res_bus_sc.ikss_ka[bus] * 1000.0 == pytest.approx(c * 60.0, rel=5e-3)
    assert net.res_bus_sc.zero_path[bus] == 1


def test_a_line_to_line_fault_sends_nothing_through_the_connections_to_earth():
    # zero, which is known, and not NaN, which is not: a row that is not in effect has that
    net = substation()
    for side, vk0 in (("hv", 9.0), ("mv", 6.0), ("lv", 15.0)):
        net.trafo3w[f"vk0_{side}_percent"], net.trafo3w[f"vkr0_{side}_percent"] = vk0, 0.3
    net.impedance["rft0_pu"], net.impedance["xft0_pu"], net.impedance["rtf0_pu"], net.impedance["xtf0_pu"] = 0.001, 0.06, 0.001, 0.06
    shared = dict(x0_ohm=6.0, rn_ohm=50.0)
    perunit.create_earthing(net, 1, **shared)
    perunit.create_earthing(net, 1, closed=False, **shared)
    perunit.create_earthing(net, 0, "trafo3w", side="hv", rn_ohm=5.0)
    # at a bus out of service, and at one that nothing supplies
    for in_service in (False, True):
        perunit.create_earthing(net, pp.create_bus(net, float(net.bus.vn_kv[1]), in_service=in_service), **shared)
    for solve, table in ((perunit.calc_sc, "res_earthing_sc"), (perunit.calc_fault, "res_earthing_fault")):
        earthed = {}
        for fault in ("1ph", "2ph-g", "2ph"):
            solve(net, bus=1, fault=fault, branch_results=True)
            earthed[fault] = net[table].copy()
            assert earthed[fault].isna().all(axis=1).tolist() == [False, True, False, True, True], (table, fault)
        assert (earthed["2ph"].loc[[0, 2]] == 0.0).all(axis=None)
        assert (earthed["1ph"].ikss_e_ka[[0, 2]] > 0.0).all() and earthed["1ph"].vm_n_kv[0] > 1.0
        # nor is a neutral of a transformer that is out of service one
        without = copy.deepcopy(net)
        without.trafo3w["in_service"] = False
        solve(without, bus=0, fault="2ph", branch_results=True)
        assert without[table].isna().all(axis=1)[2], table


@pytest.mark.parametrize("fault", ["1ph", "2ph", "2ph-g", "3ph"])
def test_the_angles_do_not_depend_on_the_order_of_the_buses(fault):
    # neither in the part of the fault nor in one that no branch joins to it: 0 and -150 degrees there, or 150 and 0
    grid_data = dict(s_sc_max_mva=2000.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    net = pp.create_empty_network(sn_mva=100.0)
    for vn_kv in (10.0, 110.0, 10.0, 110.0, 10.0, 10.0):
        pp.create_bus(net, vn_kv)
    for grid, high, low, end in ((0, None, 0, 2), (1, 1, 4, 5)):
        pp.create_ext_grid(net, grid, **grid_data)
        if high is not None:
            pp.create_transformer_from_parameters(
                net, high, low, 25.0, 110.0, 10.0, 0.4, 11.0, 0.0, 0.0, shift_degree=150.0, vector_group="Dyn5",
                vk0_percent=11.0, vkr0_percent=0.4, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.9,
            )  # fmt: skip
        pp.create_line_from_parameters(net, low, end, 2.0, 0.1, 0.3, 10.0, 0.5, r0_ohm_per_km=0.3, x0_ohm_per_km=1.0, c0_nf_per_km=5.0)
    net.bus = net.bus.drop(3)
    tables = {}
    for order in ([0, 1, 2, 4, 5], [5, 4, 2, 1, 0], [2, 4, 0, 5, 1]):
        turned = copy.deepcopy(net)
        turned.bus = turned.bus.loc[order]
        # the fault at the end of either part
        for bus in (2, 5):
            perunit.calc_sc(turned, bus=bus, fault=fault, branch_results=True)
            found = [turned[name].sort_index() for name in ("res_line_sc", "res_trafo_sc")]
            if fault != "3ph":
                found.append(turned.res_bus_v_sc.sort_index())
                angles = found[-1].va_1_degree
                # a fault turns the voltages behind a transformer by some degrees more
                assert angles[4] - angles[1] == pytest.approx(-150.0, abs=5.0 if bus == 5 else 1e-9)
                # where no branch joins a part to the fault the highest voltage there has the angle 0
                beside = {2: {1: 0.0, 4: -150.0}, 5: {0: 0.0, 2: 0.0}}[bus]
                assert angles[list(beside)].to_list() == pytest.approx(list(beside.values()), abs=1e-9)
            for table, first in zip(found, tables.setdefault(bus, found)):
                same = [column for column in table if not column.endswith("_degree")]
                pd.testing.assert_frame_equal(table[same], first[same], rtol=1e-9, atol=1e-9)
                for column in table.columns.difference(same):
                    apart = np.exp(1j * np.radians(table[column])) - np.exp(1j * np.radians(first[column]))
                    assert np.allclose(np.abs(apart), 0.0, atol=1e-6, equal_nan=True), (bus, column)


def test_transformers_written_as_impedance_elements_change_nothing():
    """Random networks, elements in either direction and some beside a transformer: the currents and voltages of the three
    lines, magnitudes and angles."""
    from random_sequence_networks import random_net, with_impedance_elements

    elements = beside = 0
    for seed in range(20):
        net, options = random_net(seed)
        net, other = with_impedance_elements(net, seed)
        ends = [set(map(tuple, np.sort(table[columns].to_numpy(dtype=int)).tolist())) for table, columns in (
            (other.trafo, ["hv_bus", "lv_bus"]), (other.impedance, ["from_bus", "to_bus"]),
        )]  # fmt: skip
        elements, beside = elements + len(other.impedance), beside + len(ends[0] & ends[1])
        options = dict(options, case="min", bus=int(np.random.default_rng(seed).choice(net.bus.index)), branch_results=True)
        for fault in ("3ph", "2ph"):
            for n in (net, other):
                perunit.calc_sc(n, **dict(options, fault=fault))
            for name in ("res_bus_sc", "res_line_sc", "res_trafo_sc") + ("res_bus_v_sc",) * (fault == "2ph"):
                ours = other[name]
                theirs = net[name].loc[ours.index]
                for column in ours.columns.drop("zero_path", errors="ignore"):
                    a, b = ours[column].to_numpy(dtype=float), theirs[column].to_numpy(dtype=float)
                    if column.endswith("_degree"):  # what is zero has no angle
                        size = theirs[column.replace("_degree", "_ka" if "ikss" in column else "_pu").replace("va_", "vm_")]
                        a, b = (np.where(size < 1e-6, 0.0, np.exp(1j * np.radians(angle))) for angle in (a, b))
                    assert np.allclose(a, b, rtol=1e-9, atol=1e-9, equal_nan=True), (seed, fault, name, column)
    assert elements > 25 and beside > 10


def test_an_isolated_neutral_leaves_the_capacitive_current():
    net = isolated(False)
    perunit.calc_sc(net, fault="1ph")
    table = net.res_bus_sc
    # nothing joins the 110 kV side to earth but the feeder; the 20 kV side has its line
    assert list(table.zero_path) == [2, 1, 1]
    # sqrt(3) c Un omega C0: 1.1 * 20 kV, 10 km of 150 nF/km
    capacitive = np.sqrt(3.0) * 1.1 * 20.0 * 2 * np.pi * 50.0 * 150e-9 * 10.0
    assert table.ikss_ka[2] == pytest.approx(capacitive, rel=0.01)
    assert table.xk0_ohm[2] < 0
    # two lines and earth: the current of two lines, and the little that returns through earth
    both, two = copy.deepcopy(net), copy.deepcopy(net)
    perunit.calc_sc(both, fault="2ph-g")
    perunit.calc_sc(two, fault="2ph")
    assert both.res_bus_sc.ikss_ka[2] == pytest.approx(two.res_bus_sc.ikss_ka[2], rel=1e-3)
    assert 0 < both.res_bus_sc.ikss_e_ka[2] < 0.01
    # with the neutral displaced by the whole voltage the sound lines carry sqrt(3) of it
    perunit.calc_sc(net, 2, fault="1ph", branch_results=True)
    v = net.res_bus_v_sc
    assert v.vm_0_pu[2] == pytest.approx(1.1, rel=1e-2)
    assert v.loc[2, ["vm_b_pu", "vm_c_pu"]].to_numpy(dtype=float) == pytest.approx(1.1 * np.sqrt(3.0), rel=1e-2)
    # also where a transformer is off its nominal ratio
    net.trafo["vn_hv_kv"] = 115.0
    perunit.calc_sc(net, 2, fault="1ph", branch_results=True)
    assert net.res_bus_v_sc.vm_0_pu[2] == pytest.approx(1.1, rel=1e-2)
    assert net.res_bus_v_sc.vm_1_pu[0] == pytest.approx(1.1 * 115.0 / 110.0, rel=1e-2)
    assert two.res_bus_sc.ikss_e_ka[2] == 0.0


@pytest.mark.parametrize("solve, table, c", [(perunit.calc_sc, "res_bus_sc", 1.1), (perunit.calc_fault, "res_bus_fault", 1.0)])
def test_a_short_overhead_line_is_a_way_back_too(solve, table, c):
    """300 m with 5 nF/km in a 10 kV network with an isolated neutral: 9 mA, and a voltage at the neutral that depends
    on them. They are less than a millionth of what the line would carry."""
    net = pp.create_empty_network(sn_mva=1.0)
    start, end = pp.create_bus(net, 10.0), pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, start, s_sc_max_mva=200.0, rx_max=0.1, x0x_max=np.inf, r0x0_max=0.1)
    pp.create_line_from_parameters(
        net, start, end, 0.3, r_ohm_per_km=0.3, x_ohm_per_km=0.35, c_nf_per_km=0.0, max_i_ka=0.3, r0_ohm_per_km=0.45,
        x0_ohm_per_km=1.4, c0_nf_per_km=5.0, endtemp_degree=80.0,
    )  # fmt: skip
    solve(net, end, fault="1ph")
    row = net[table].loc[end]
    assert row.zero_path == 1
    assert row.ikss_ka == pytest.approx(np.sqrt(3.0) * c * 10.0 * 2 * np.pi * 50.0 * 5e-9 * 0.3, rel=1e-5)


def test_the_loss_of_a_cable_in_the_zero_sequence_counts():
    """10 km of 150 nF/km and 50 uS/km behind a delta winding: the only way
    back is the pi section of the cable, Z0 = 1 / (Y/2 + 1 / (Z + 2/Y)) at its
    end. pandapower leaves the conductance out (difference 11 of the report)."""
    net = grid("YNd")
    without = copy.deepcopy(net)
    net.line["g0_us_per_km"] = 50.0
    seen = []
    for each, siemens in ((net, 50e-6), (without, 0.0)):
        perunit.calc_sc(each, bus=2, fault="1ph")
        table = each.res_bus_sc.loc[2]
        z, half = 10.0 * complex(0.4, 1.6), complex(siemens, 2.0 * np.pi * 50.0 * 150e-9) * 10.0 / 2.0
        z0 = 1.0 / (half + 1.0 / (z + 1.0 / half))
        assert complex(table.rk0_ohm, table.xk0_ohm) == pytest.approx(z0, rel=1e-9)
        z1 = complex(table.rk_ohm, table.xk_ohm)
        assert table.ikss_ka == pytest.approx(np.sqrt(3.0) * 1.1 * 20.0 / abs(2.0 * z1 + z0), rel=1e-9)
        seen.append(table.ikss_ka)
    assert seen[0] > 1.4 * seen[1]
    sc.calc_sc(net, bus=2, fault="1ph")
    assert net.res_bus_sc.ikss_ka[2] == pytest.approx(seen[1], rel=1e-6)


def test_where_no_zero_sequence_current_returns_there_is_none():
    net = grid("Yy")
    net.line["c0_nf_per_km"] = 0.0
    perunit.calc_sc(net, fault="1ph")
    table = net.res_bus_sc
    assert list(table.zero_path) == [2, 0, 0]
    assert table.ikss_ka[0] > 0 and list(table.ikss_ka[1:]) == [0.0, 0.0]
    assert np.isinf(table.xk0_ohm[1:]).all()


def test_what_is_missing_for_the_zero_sequence_is_named():
    net = grid()
    net.line["c0_nf_per_km"] = -1.0
    with pytest.raises(perunit.NetworkError, match="c0_nf_per_km"):
        perunit.calc_sc(net, fault="1ph")
    net = grid()
    net.trafo["vector_group"] = None
    with pytest.raises(perunit.NetworkError, match="vector_group"):
        perunit.calc_sc(net, fault="1ph")
    net = grid()
    net.line["r0_ohm_per_km"] = np.nan
    with pytest.raises(perunit.NetworkError, match="r0_ohm_per_km"):
        perunit.calc_sc(net, fault="2ph-g")
    # and no table of the call before stays
    assert net.res_bus_sc.empty
    # a three-phase fault needs none of it
    perunit.calc_sc(net)
    with pytest.raises(NotImplementedError, match="one bus"):
        perunit.calc_sc(net, fault="1ph", branch_results=True)


def test_a_star_delta_transformer_needs_no_zero_sequence_data_for_a_fault_at_its_delta_side():
    """40 MVA, 110/20 kV, YNd: nothing of the zero sequence of the 20 kV side
    passes it, so that ``vk0_percent`` and its like have no say in a
    line-to-earth fault there. The way back is an earthing transformer with
    Z0 = 2 + j30 ohm: I"k = sqrt(3) c Un / |2 Z1 + Z0|."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0)]
    pp.create_ext_grid(net, b[0], s_sc_max_mva=2000.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    pp.create_transformer_from_parameters(net, *b, 40.0, 110.0, 20.0, 0.4, 12.0, 0.0, 0.0, vector_group="YNd", shift_degree=30.0)
    perunit.create_earthing(net, b[1], "bus", r0_ohm=2.0, x0_ohm=30.0)
    assert "vk0_percent" not in net.trafo or net.trafo.vk0_percent.isna().all()
    x_q = 1.1 * 20.0**2 / 2000.0 / np.hypot(1.0, 0.1)
    r_t, z_t = 0.004 * 20.0**2 / 40.0, 0.12 * 20.0**2 / 40.0
    x_t = np.sqrt(z_t**2 - r_t**2)
    k_t = 0.95 * 1.1 / (1.0 + 0.6 * x_t / (20.0**2 / 40.0))
    z1 = complex(0.1, 1.0) * x_q + k_t * complex(r_t, x_t)
    expected = np.sqrt(3.0) * 1.1 * 20.0 / abs(2.0 * z1 + complex(2.0, 30.0))
    assert expected == pytest.approx(1.160158, abs=1e-6)
    perunit.calc_sc(net, bus=b[1], fault="1ph")
    assert net.res_bus_sc.ikss_ka[b[1]] == pytest.approx(expected, rel=1e-12)
    # at the star side they do: that neutral is earthed
    with pytest.raises(perunit.NetworkError, match=r"trafo\[0\]\.vk0_percent"):
        perunit.calc_sc(net, bus=b[0], fault="1ph")


def test_a_line_to_line_fault_needs_no_zero_sequence_data():
    net = grid()
    full = copy.deepcopy(net)
    perunit.calc_sc(full, 2, fault="2ph", branch_results=True)
    net.line.drop(columns=["r0_ohm_per_km", "x0_ohm_per_km", "c0_nf_per_km"], inplace=True)
    net.trafo.drop(columns=["vector_group", "vk0_percent", "vkr0_percent", "mag0_percent"], inplace=True)
    net.ext_grid.drop(columns=["x0x_max", "r0x0_max"], inplace=True)
    perunit.calc_sc(net, 2, fault="2ph", branch_results=True)
    for table in ("res_bus_sc", "res_line_sc", "res_trafo_sc", "res_bus_v_sc"):
        assert net[table].equals(full[table]), table
    assert "zero_path" not in net.res_bus_sc
    # the voltages of the lines are written although nothing is known of the neutral
    assert net.res_bus_v_sc.vm_a_pu.notna().all() and (net.res_bus_v_sc.vm_0_pu == 0).all()
    with pytest.raises(perunit.NetworkError, match="r0_ohm_per_km|vector_group"):
        perunit.calc_sc(net, fault="1ph")


def test_a_phase_shift_that_contradicts_the_vector_group_is_refused():
    # the currents of the lines behind a transformer follow shift_degree; pandapower's default is 0
    for group, shift in (("Dyn5", 0.0), ("Dyn11", 150.0), ("Dyn", 0.0), ("YNyn", 150.0)):
        net = grid(group, shift)
        for fault in ("1ph", "2ph", "2ph-g"):
            with pytest.raises(perunit.NetworkError, match="shift_degree"):
                perunit.calc_sc(net, fault=fault)
        perunit.calc_sc(net)  # a three-phase fault has the same current in every line
    perunit.calc_sc(grid("Dyn5", 150.0), fault="1ph")
    # the usual slip: 30 degrees for eleven hours
    with pytest.raises(perunit.NetworkError, match=r"trafo\[0\]\.shift_degree contradicts the clock number.*330, or -30, for 11"):
        perunit.calc_sc(grid("Dyn11", 30.0), fault="1ph")
    for shift in (330.0, -30.0):
        perunit.calc_sc(grid("Dyn11", shift), fault="1ph")


def two_earthed_stars(hours):
    """5000 MVA at 110 kV and a transformer of 25 MVA with both neutrals earthed."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, kv) for kv in (110.0, 20.0)]
    pp.create_ext_grid(net, b[0], s_sc_max_mva=5000.0, rx_max=0.1, x0x_max=2.0, r0x0_max=0.1)
    pp.create_transformer_from_parameters(
        net, *b, 25.0, 110.0, 20.0, 0.5, 12.0, 0.0, 0.0, vector_group=f"YNyn{hours}", shift_degree=30.0 * hours,
        vk0_percent=10.0, vkr0_percent=0.4, mag0_percent=100.0, mag0_rx=0.1, si0_hv_partial=0.5,
    )  # fmt: skip
    return net, b[1]


def test_two_earthed_stars_may_stand_at_any_even_hour():
    """Four and eight hours are none with the lines of one side renamed in a
    circle; two, six and ten are those with the coils of one side the other way
    round. No impedance changes by it, but the line before the transformer
    whose limb the faulted one is on, and which way its current goes."""
    lines = {0: ("a", 1), 2: ("c", -1), 4: ("b", 1), 6: ("a", -1), 8: ("c", 1), 10: ("b", -1)}
    # by coils on three limbs, without symmetrical components: the currents
    # of a line-to-earth fault at 20 kV before the transformer
    alone, other, neutral = 1.1449, 0.1631, 0.8190
    for hours, (line, sign) in lines.items():
        net, bus = two_earthed_stars(hours)
        perunit.calc_sc(net, bus, fault="1ph", branch_results=True)
        assert net.res_bus_sc.ikss_ka[bus] == pytest.approx(7.1932, abs=1e-4)
        row = net.res_trafo_sc.loc[0]
        for each in "abc":
            assert row[f"ikss_{each}_hv_ka"] == pytest.approx(alone if each == line else other, abs=1e-4), hours
        assert row.ikss_e_hv_ka == pytest.approx(neutral, abs=1e-4)
    for fault in ("1ph", "2ph", "2ph-g"):
        rows = {}
        for hours in lines:
            net, bus = two_earthed_stars(hours)
            perunit.calc_sc(net, bus, fault=fault, branch_results=True)
            row = net.res_trafo_sc.loc[0]
            of = lambda each: row[f"ikss_{each}_hv_ka"] * np.exp(1j * np.radians(row[f"ikss_{each}_hv_degree"]))  # noqa: B023
            rows[hours] = [of(each) for each in "abce"]
            assert row.filter(like="_lv_").to_numpy() == pytest.approx(net.res_trafo_sc.loc[0].filter(like="_lv_").to_numpy())
        for hours, (line, sign) in lines.items():
            by = "abc".index(line)
            expected = [sign * rows[0][(k - by) % 3] for k in range(3)] + [sign * rows[0][3]]
            assert rows[hours] == pytest.approx(expected, abs=1e-9), (fault, hours)


@pytest.mark.parametrize("what", ["vector groups that do not add up", "no phase shift", "a contradiction"])
def test_the_vector_groups_of_a_network_beside_the_fault_do_not_stand_in_its_way(what):
    def station(net, *hours):
        b = [pp.create_bus(net, kv) for kv in (110.0, 20.0)]
        pp.create_ext_grid(net, b[0], s_sc_max_mva=5000.0, rx_max=0.1, x0x_max=2.0, r0x0_max=0.1)
        for h in hours:
            pp.create_transformer_from_parameters(
                net, *b, 25.0, 110.0, 20.0, 0.5, 12.0, 0.0, 0.0, vector_group=f"Dyn{h}", shift_degree=30.0 * h,
                vk0_percent=10.0, vkr0_percent=0.4, mag0_percent=100.0, mag0_rx=0.1, si0_hv_partial=0.5,
            )  # fmt: skip
        return b

    alone, beside = pp.create_empty_network(sn_mva=100.0), pp.create_empty_network(sn_mva=100.0)
    b = station(alone, 5)
    assert station(beside, 5) == b
    others = station(beside, 5, 11 if what == "vector groups that do not add up" else 5)
    if what == "no phase shift":
        beside.trafo.loc[2, "shift_degree"] = np.nan
    if what == "a contradiction":
        beside.trafo.loc[2, "vector_group"] = "Dyn11"
    # by hand, at 20 kV: the feeder and the transformer with K_T, whose delta takes the zero sequence
    x_t = math.sqrt(0.12**2 - 0.005**2)
    k_t = 0.95 * 1.1 / (1.0 + 0.6 * x_t) * 20.0**2 / 25.0
    x_feeder = 1.1 * 20.0**2 / 5000.0 / math.hypot(1.0, 0.1)
    z1 = complex(0.1 * x_feeder, x_feeder) + k_t * complex(0.005, x_t)
    z0 = k_t * complex(0.004, math.sqrt(0.1**2 - 0.004**2))
    a = np.exp(2j * np.pi / 3)
    two_lines = 1.1 * 20.0 * abs(z0 - a * z1) / abs(z1 * (z1 + 2 * z0)), 1.1 * 20.0 * abs(z0 - a.conjugate() * z1) / abs(z1 * (z1 + 2 * z0))
    by_hand = {"1ph": math.sqrt(3) * 1.1 * 20.0 / abs(2 * z1 + z0), "2ph": 1.1 * 20.0 / abs(2 * z1), "2ph-g": max(two_lines)}
    for fault, ikss_ka in by_hand.items():
        for net in (alone, beside):
            perunit.calc_sc(net, b[1], fault=fault, branch_results=True)
            assert net.res_bus_sc.ikss_ka[b[1]] == pytest.approx(ikss_ka, rel=1e-9)
        assert beside.res_trafo_sc.loc[0].to_numpy() == pytest.approx(alone.res_trafo_sc.loc[0].to_numpy(), abs=1e-9)
        assert (beside.res_trafo_sc.loc[[1, 2]] == 0.0).all(axis=None)
        there = beside.res_bus_v_sc.loc[others]
        assert (there[["vm_0_pu", "vm_2_pu"]] == 0.0).all(axis=None)
        # what the lines have before the fault is not known where their angles are not
        known = what == "a contradiction"
        assert there[["vm_a_pu", "vm_1_pu"]].notna().all(axis=None) == known
        with pytest.raises(perunit.NetworkError, match="trafo|phase shift"):
            perunit.calc_sc(beside, others[1], fault=fault)
        with pytest.raises(perunit.NetworkError, match="trafo|phase shift"):
            perunit.calc_sc(beside, fault=fault)


def test_converters_count_for_the_highest_currents_only():
    net = grid()
    without = copy.deepcopy(net)
    pp.create_sgen(net, 2, p_mw=5.0, sn_mva=6.0, k=1.2)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        for fault in ("1ph", "2ph", "2ph-g"):
            for table in (net, without):
                perunit.calc_sc(table, fault=fault)
            assert (net.res_bus_sc.ikss_ka > without.res_bus_sc.ikss_ka).all()
            for table in (net, without):
                perunit.calc_sc(table, fault=fault, case="min")
            assert net.res_bus_sc.equals(without.res_bus_sc)


# --- random networks ------------------------------------------------------------


def difference(net, options):
    """The largest relative difference between perunit's and pandapower's
    ``res_bus_sc`` over the columns pandapower has, and where it is."""
    ours, theirs = copy.deepcopy(net), for_pandapower(net, options)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(theirs, **options)
        perunit.calc_sc(ours, **options)
    a, b = ours.res_bus_sc, theirs.res_bus_sc
    assert list(a.columns[: len(b.columns)]) == list(b.columns) and list(a.index) == list(b.index)
    worst = (0.0, None)
    pairs = [("rk_ohm", "xk_ohm")] + ([("rk0_ohm", "xk0_ohm")] if "rk0_ohm" in b else [])
    values = {}
    for r, x in pairs:  # impedances as complex numbers: a small part beside a large one is no finding
        values[r] = tuple(np.array([complex(*z) for z in zip(t[r], t[x])]) for t in (a, b))
    for column in b.columns:
        if options["fault"] == "1ph" and column in ("ip_ka", "ith_ka"):
            continue  # pandapower leaves them out
        if column not in [name for pair in pairs for name in pair]:
            values[column] = (a[column].to_numpy(dtype=float), b[column].to_numpy(dtype=float))
    for column, (x, y) in values.items():
        # infinite in both where zero-sequence current has no way back; NaN in both where no bus is
        same = (np.isinf(x) & np.isinf(y)) | (np.isnan(x) & np.isnan(y))
        with np.errstate(invalid="ignore"):
            d = np.where(same, 0.0, np.abs(x - y) / np.maximum(np.abs(y), 1e-6))
        d = np.where(np.isnan(d), np.inf, d)
        if d.max(initial=0.0) > worst[0]:
            worst = (float(d.max()), f"{column} at bus {a.index[int(d.argmax())]}")
    return worst


@pytest.mark.parametrize("seeds", [range(0, 50), range(50, 100), range(100, 150)])
def test_random_networks_give_pandapowers_currents(seeds):
    from random_sequence_networks import random_net

    faults = set()
    for seed in seeds:
        net, options = random_net(seed)
        size, where = difference(net, options)
        assert size < 1e-8, f"seed {seed} {options}: {where} differs by {size:.2e}"
        faults.add((options["fault"], options["case"]))
    assert len(faults) == 4


def test_two_lines_and_earth_follow_from_the_impedances_of_the_other_faults():
    # pandapower has no such fault. The impedances it agrees on, and the
    # source voltage that its line-to-line current gives, put into the
    # formulas of symmetrical components here, apart from perunit's code.
    from random_sequence_networks import random_net

    a = np.exp(2j * np.pi / 3)
    compared = 0
    for seed in range(60):
        net, options = random_net(seed)
        options.update(ip=False, ith=False)
        tables = {}
        for fault in ("1ph", "2ph", "2ph-g"):
            copy_ = copy.deepcopy(net)
            perunit.calc_sc(copy_, **dict(options, fault=fault))
            tables[fault] = copy_.res_bus_sc
        one, two, both = tables["1ph"], tables["2ph"], tables["2ph-g"]
        for bus in both.index[both.ikss_ka.notna()]:
            z1 = complex(one.rk_ohm[bus], one.xk_ohm[bus])
            e = two.ikss_ka[bus] * 2 * abs(z1) / np.sqrt(3.0)  # c Un / sqrt(3), in kV
            if np.isinf(one.xk0_ohm[bus]):
                assert both.ikss_ka[bus] == pytest.approx(two.ikss_ka[bus], rel=1e-12)
                assert both.ikss_e_ka[bus] == 0.0
                continue
            z0 = complex(one.rk0_ohm[bus], one.xk0_ohm[bus])
            i1 = e / (z1 + z1 * z0 / (z1 + z0))
            i2, i0 = -i1 * z0 / (z1 + z0), -i1 * z1 / (z1 + z0)
            lines = np.abs([i0 + i1 + i2, i0 + a * a * i1 + a * i2, i0 + a * i1 + a * a * i2])
            found = both.loc[bus, ["ikss_a_ka", "ikss_b_ka", "ikss_c_ka"]].to_numpy(dtype=float)
            assert np.allclose(found, lines, rtol=1e-9, atol=1e-9 * lines.max()), f"seed {seed}, bus {bus}"
            assert both.ikss_ka[bus] == pytest.approx(lines[1:].max(), rel=1e-9)
            # the current into earth as IEC 60909-0 writes it for Z2 = Z1: sqrt(3) c Un / |Z1 + 2 Z0|
            assert both.ikss_e_ka[bus] == pytest.approx(3 * e / abs(z1 + 2 * z0), rel=1e-9)
            compared += 1
    assert compared > 300


@pytest.mark.parametrize("case", ["max", "min"])
def test_an_earthing_transformer_is_a_star_delta_transformer_that_feeds_nothing(case):
    # pandapower has no earthing transformer, but a transformer in YNd to a
    # bus with nothing on it is one: open in the positive sequence, its
    # zero-sequence short-circuit impedance and three times its neutral
    # impedance to earth in the zero sequence.
    from random_sequence_networks import random_net

    compared = 0
    for seed in range(40):
        net, options = random_net(seed)
        options.update(fault="1ph", case=case, ip=False, ith=False)
        options.pop("bus", None)
        rng = np.random.default_rng(seed + 10**6)
        at = int(rng.choice(net.bus.index[(net.bus.vn_kv == 20.0)]))
        sn, vk0, vkr0 = 2.0, float(rng.uniform(4, 10)), float(rng.uniform(0.2, 1))
        rn, xn = float(rng.uniform(0, 30)), float(rng.uniform(0, 10))
        theirs = for_pandapower(net, options)
        end = pp.create_bus(theirs, 10.0)
        pp.create_transformer_from_parameters(
            theirs, at, end, sn_mva=sn, vn_hv_kv=20.0, vn_lv_kv=10.0, vk_percent=6.0, vkr_percent=1.0, pfe_kw=0.0,
            i0_percent=0.0, shift_degree=150.0, vector_group="YNd", vk0_percent=vk0, vkr0_percent=vkr0,
            mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.5, rn_ohm=rn, xn_ohm=xn,
        )  # fmt: skip
        # the correction factor of a network transformer, which the row of net.earthing does not get
        x = np.sqrt(0.06**2 - 0.01**2)
        k = 0.95 * 1.1 / (1 + 0.6 * x) if case == "max" else 1.0
        ours = copy.deepcopy(net)
        ours["earthing"] = pd.DataFrame(
            {
                "element_type": ["bus"], "element": [at], "r0_ohm": [k * vkr0 / 100 * 20.0**2 / sn],
                "x0_ohm": [k * np.sqrt(vk0**2 - vkr0**2) / 100 * 20.0**2 / sn], "rn_ohm": [rn], "xn_ohm": [xn],
            }
        )  # fmt: skip
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            sc.calc_sc(theirs, **options)
        perunit.calc_sc(ours, **options)
        a, b = ours.res_bus_sc, theirs.res_bus_sc.loc[ours.res_bus_sc.index]
        for column in ("ikss_ka", "rk_ohm", "xk_ohm"):
            assert np.allclose(a[column], b[column], rtol=1e-8, atol=1e-12, equal_nan=True), f"seed {seed}: {column}"
        z = [np.array([complex(*z) for z in zip(t.rk0_ohm, t.xk0_ohm)]) for t in (a, b)]
        same = np.isinf(z[0]) & np.isinf(z[1]) | np.isnan(z[0]) & np.isnan(z[1])
        with np.errstate(invalid="ignore"):
            close = np.abs(z[0] - z[1]) <= 1e-8 * np.abs(z[1])
        assert (same | close).all(), f"seed {seed}: zero-sequence impedance"
        # the bus may be one behind an open switch, with no fault to calculate
        assert np.isnan(a.zero_path[at]) or a.zero_path[at] == 2
        compared += int(a.zero_path[at] == 2)
    assert compared >= 30


def test_pandapowers_branch_currents_are_the_positive_sequence_scaled():
    # What pandapower writes per end of a branch for an unbalanced fault is
    # the positive-sequence current times 3 (line to earth) or sqrt(3) (two
    # lines): how the zero sequence spreads is not in it. It checks the
    # positive-sequence currents here; the currents of the lines are checked
    # by hand in tests/sequence_results.rs.
    from random_sequence_networks import random_net

    compared = 0
    for seed in range(60):
        net, options = random_net(seed)
        options.update(ip=False, ith=False, branch_results=True)
        options["bus"] = int(np.random.default_rng(seed + 5).choice(net.bus.index))
        ours, theirs = copy.deepcopy(net), for_pandapower(net, options)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                sc.calc_sc(theirs, **options)
            except Exception:  # pandapower's branch results fail on some networks
                continue
        perunit.calc_sc(ours, **options)
        factor = 3.0 if options["fault"] == "1ph" else np.sqrt(3.0)
        for table, ends in (("res_line_sc", ("from", "to")), ("res_trafo_sc", ("hv", "lv"))):
            for end in ends:
                x = factor * ours[table][f"ikss_1_{end}_ka"].to_numpy(dtype=float)
                y = theirs[table][f"ikss_{end}_ka"].to_numpy(dtype=float)
                both = ~np.isnan(x) & ~np.isnan(y)
                assert np.allclose(x[both], y[both], rtol=1e-8, atol=1e-10), f"seed {seed}: {table}, {end}"
                compared += int(both.sum())
    assert compared > 500


def test_where_perunit_differs_from_pandapower_on_purpose():
    from random_sequence_networks import random_net

    # the neutral impedance of YNyn at the high-voltage neutral; an earthed
    # zigzag referred with the ratio of its own side
    for what in ("neutral of YNyn", "zigzag off its ratio"):
        sizes = [difference(*random_net(seed, (what,)))[0] for seed in range(30)]
        assert max(sizes) > 1e-2 and np.median(sizes) < 1e-8, what
    # a feeder with an isolated neutral: pandapower has no value for it
    net, options = random_net(1, ("isolated feeder",))
    options.update(fault="1ph")
    options.pop("bus", None)
    with pytest.raises(ValueError, match="nan"), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(copy.deepcopy(net), **options)
    perunit.calc_sc(net, **options)
    assert net.res_bus_sc.ikss_ka.notna().any()


def substation(shift_lv_degree=330.0, vector_group="YNynd"):
    """110/35/10 kV with three windings behind 5 km of 110 kV line, a feeder
    of 2 km at 10 kV and a reactor behind it."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 110.0, 35.0, 10.0, 10.0, 10.0)]
    pp.create_ext_grid(
        net, b[0], s_sc_max_mva=3000.0, rx_max=0.1, s_sc_min_mva=2000.0, rx_min=0.1,
        x0x_max=1.0, r0x0_max=0.1, x0x_min=1.0, r0x0_min=0.1,
    )  # fmt: skip
    pp.create_transformer3w_from_parameters(
        net, b[1], b[2], b[3], vn_hv_kv=110.0, vn_mv_kv=35.0, vn_lv_kv=10.0, sn_hv_mva=63.0, sn_mv_mva=63.0,
        sn_lv_mva=31.5, vk_hv_percent=10.5, vk_mv_percent=6.5, vk_lv_percent=17.5, vkr_hv_percent=0.3,
        vkr_mv_percent=0.3, vkr_lv_percent=0.3, pfe_kw=0.0, i0_percent=0.0, shift_mv_degree=0.0,
        shift_lv_degree=shift_lv_degree, vector_group=vector_group,
    )  # fmt: skip
    for start, end, length in ((b[0], b[1], 5.0), (b[3], b[4], 2.0)):
        pp.create_line_from_parameters(
            net, start, end, length, r_ohm_per_km=0.16, x_ohm_per_km=0.11, c_nf_per_km=300.0, max_i_ka=1.0,
            r0_ohm_per_km=0.5, x0_ohm_per_km=0.35, c0_nf_per_km=280.0, endtemp_degree=80.0,
        )  # fmt: skip
    pp.create_impedance(net, b[4], b[5], rft_pu=0.001, xft_pu=0.06, sn_mva=20.0)
    return net


@pytest.mark.parametrize("case", ["max", "min"])
def test_three_windings_and_a_reactor_do_not_stand_in_the_way_of_a_line_to_line_fault(case):
    net = substation()
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    perunit.calc_sc(ours, fault="3ph", case=case)
    three_phase = ours.res_bus_sc.ikss_ka.to_numpy()
    perunit.calc_sc(ours, fault="2ph", case=case)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(theirs, fault="2ph", case=case)
    assert ours.res_bus_sc.ikss_ka.to_numpy() == pytest.approx(np.sqrt(3.0) / 2 * three_phase, rel=1e-12)
    assert ours.res_bus_sc.ikss_ka.to_numpy() == pytest.approx(theirs.res_bus_sc.ikss_ka.to_numpy(), rel=1e-9)


def test_three_windings_turn_the_currents_of_a_line_to_line_fault():
    # a delta behind a star: 1 : 1 : 2 in the lines before it; a star behind a star: 1 : 1 : 0
    net = substation()
    perunit.calc_sc(net, 5, fault="2ph", branch_results=True)
    unit = net.res_bus_sc.ikss_ka[5] * 10.0 / 110.0 / np.sqrt(3.0)
    lines = net.res_line_sc.loc[0, ["ikss_a_from_ka", "ikss_b_from_ka", "ikss_c_from_ka"]].to_numpy(dtype=float)
    assert np.sort(lines) == pytest.approx([unit, unit, 2 * unit], rel=1e-9)
    perunit.calc_sc(net, 2, fault="2ph", branch_results=True)
    unit = net.res_bus_sc.ikss_ka[2] * 35.0 / 110.0
    lines = net.res_line_sc.loc[0, ["ikss_a_from_ka", "ikss_b_from_ka", "ikss_c_from_ka"]].to_numpy(dtype=float)
    assert lines == pytest.approx([0.0, unit, unit], rel=1e-9, abs=1e-9)
    for refused, column in (
        (substation(shift_lv_degree=0.0), "shift_lv_degree"),  # what pandapower fills in
        (substation(shift_lv_degree=30.0, vector_group="YN0yn0d11"), "shift_lv_degree"),
        (substation(vector_group="YNdyn"), "shift_mv_degree"),
    ):
        with pytest.raises(perunit.NetworkError, match=rf"trafo3w\[0\]\.{column}"):
            perunit.calc_sc(refused, 5, fault="2ph")


@pytest.mark.parametrize("fault", ["1ph", "2ph-g"])
def test_what_an_earth_fault_does_not_reach_does_not_stand_in_its_way(fault):
    # an island beside the substation: neither three windings nor the reactor are in it
    net = substation()
    c, d = pp.create_bus(net, 10.0), pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, c, s_sc_max_mva=100.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    pp.create_line_from_parameters(
        net, c, d, 2.0, r_ohm_per_km=0.16, x_ohm_per_km=0.11, c_nf_per_km=300.0, max_i_ka=1.0,
        r0_ohm_per_km=0.5, x0_ohm_per_km=0.35, c0_nf_per_km=280.0,
    )  # fmt: skip
    alone = copy.deepcopy(net)
    alone.trafo3w["in_service"] = alone.impedance["in_service"] = False
    perunit.calc_sc(net, [c, d], fault=fault)
    perunit.calc_sc(alone, [c, d], fault=fault)
    pd.testing.assert_frame_equal(net.res_bus_sc, alone.res_bus_sc)
    assert (net.res_bus_sc.ikss_ka > 3.0).all()
    # a fault that reaches them asks for their data
    for bus in (0, 3, 5):
        with pytest.raises(perunit.NetworkError, match=r"(trafo3w\[0\]\.vk0_hv_percent|impedance\[0\]\.rft0_pu) "):
            perunit.calc_sc(net, bus, fault=fault)

    # an earthed zigzag at a low-voltage side is not modelled either: it is
    # reached at its own side, but not through its star at 20 kV
    net = grid("Dyn")
    low = pp.create_bus(net, 0.4)
    alone = copy.deepcopy(net)
    pp.create_transformer_from_parameters(
        net, 2, low, sn_mva=0.4, vn_hv_kv=20.0, vn_lv_kv=0.4, vk_percent=4.0, vkr_percent=1.0, pfe_kw=0.0,
        i0_percent=0.0, shift_degree=330.0, vector_group="Yzn11", vk0_percent=4.0, vkr0_percent=1.0,
        mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.5,
    )  # fmt: skip
    perunit.calc_sc(net, [0, 1, 2], fault=fault)
    perunit.calc_sc(alone, [0, 1, 2], fault=fault)
    pd.testing.assert_frame_equal(net.res_bus_sc, alone.res_bus_sc)
    with pytest.raises(perunit.NetworkError, match=r"trafo\[1\].*zigzag"):
        perunit.calc_sc(net, low, fault=fault)


def test_the_displacement_of_the_neutral_whatever_the_ratio_of_the_transformer():
    # 35/10.5 kV on buses of 35 and 10 kV: the same transformer on buses of
    # its rated voltages gives the same voltages per unit
    def station(vn_kv):
        net = pp.create_empty_network(sn_mva=100.0)
        b = [pp.create_bus(net, kv) for kv in (35.0, vn_kv, vn_kv)]
        pp.create_ext_grid(net, b[0], s_sc_max_mva=500.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
        pp.create_transformer_from_parameters(
            net, b[0], b[1], sn_mva=10.0, vn_hv_kv=35.0, vn_lv_kv=10.5, vk_percent=7.5, vkr_percent=0.6,
            pfe_kw=0.0, i0_percent=0.0, shift_degree=330.0, vector_group="Yd11", vk0_percent=7.5,
            vkr0_percent=0.6, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.5,
        )  # fmt: skip
        pp.create_line_from_parameters(
            net, b[1], b[2], 5.0, r_ohm_per_km=0.16, x_ohm_per_km=0.11, c_nf_per_km=300.0, max_i_ka=1.0,
            r0_ohm_per_km=0.5, x0_ohm_per_km=0.35, c0_nf_per_km=280.0,
        )  # fmt: skip
        return net

    net, same = station(10.0), station(10.5)
    for each in (net, same):
        perunit.calc_sc(each, 2, fault="1ph", branch_results=True)
    ours, theirs = net.res_bus_v_sc, same.res_bus_v_sc
    assert ours.vm_0_pu[2] == pytest.approx(1.1015, abs=1e-4)
    assert ours.loc[1:].to_numpy() == pytest.approx(theirs.loc[1:].to_numpy(), rel=1e-9, abs=1e-9)
    # at 35 kV everything is by 10.5/10 less, as the source voltage c Un is
    sizes = [column for column in ours if column.startswith("vm_")]
    assert 1.05 * ours.loc[0, sizes].to_numpy() == pytest.approx(theirs.loc[0, sizes].to_numpy(), rel=1e-9, abs=1e-9)

    # unlike transformers in parallel drive a current without any fault: what
    # the voltages on the other side of them were before it is not known, what
    # the fault does to them is
    pp.create_transformer_from_parameters(
        net, 0, 1, sn_mva=10.0, vn_hv_kv=35.0, vn_lv_kv=10.0, vk_percent=7.5, vkr_percent=0.6,
        pfe_kw=0.0, i0_percent=0.0, shift_degree=330.0, vector_group="Yd11", vk0_percent=7.5,
        vkr0_percent=0.6, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.5,
    )  # fmt: skip
    perunit.calc_sc(net, 2, fault="1ph", branch_results=True)
    v = net.res_bus_v_sc
    assert v.vm_0_pu[2] == pytest.approx(1.1, abs=2e-3) and v.vm_2_pu.notna().all()
    of_all = v[["vm_a_pu", "vm_b_pu", "vm_c_pu", "vm_1_pu"]]
    assert of_all.loc[0].isna().all() and of_all.loc[1:].notna().all().all()
    # at 10 kV they are what they were with one of the two, but for what this
    # one takes from the short-circuit impedance: next to nothing at a neutral
    # that nothing earths
    assert of_all.loc[1:].to_numpy() == pytest.approx(ours.loc[1:, of_all.columns].to_numpy(), abs=2e-3)
