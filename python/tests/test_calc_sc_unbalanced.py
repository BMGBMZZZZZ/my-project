"""perunit.calc_sc for unbalanced faults: against pandapower where it has
the quantity, against arithmetic where it does not."""

import copy
import logging
import warnings

import numpy as np
import pandapower as pp
import pandapower.shortcircuit as sc
import pandas as pd
import pytest

import perunit

logging.getLogger("pandapower").setLevel(logging.ERROR)


def grid(vector_group="Dyn", shift_degree=30.0):
    """A 110 kV feeder, a 110/20 kV transformer, 10 km of 20 kV line."""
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
    options = dict(fault=fault, case=case, ip=True, ith=True, r_fault_ohm=r_fault_ohm, x_fault_ohm=r_fault_ohm / 2)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(theirs, **options)
    perunit.calc_sc(ours, **options)
    a, b = ours.res_bus_sc, theirs.res_bus_sc
    # pandapower's columns first and in its order, then perunit's own
    assert list(a.columns[: len(b.columns)]) == list(b.columns)
    assert list(a.columns[len(b.columns) :]) == ["ikss_a_ka", "ikss_b_ka", "ikss_c_ka", "ikss_e_ka", "zero_path"]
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
    assert net.res_trafo3w_sc.empty and list(net.res_earthing_sc.columns) == ["ikss_e_ka", "vm_n_kv"]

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
    assert two.res_bus_sc.ikss_e_ka[2] == 0.0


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


def test_converters_are_left_out_of_unbalanced_faults_and_it_is_said():
    net = grid()
    without = copy.deepcopy(net)
    pp.create_sgen(net, 2, p_mw=5.0, sn_mva=6.0, k=1.2)
    with pytest.warns(UserWarning, match="converters"):
        perunit.calc_sc(net, fault="1ph")
    perunit.calc_sc(without, fault="1ph")
    assert net.res_bus_sc.equals(without.res_bus_sc)
    # for the lowest currents they are not sources in any fault: nothing to say
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.calc_sc(net, fault="1ph", case="min")
