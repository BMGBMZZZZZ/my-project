"""perunit.calc_sc against pandapower.shortcircuit.calc_sc."""

import copy
import logging
import warnings

import numpy as np
import pandapower as pp
import pandapower.shortcircuit as sc
import pytest

import perunit

warnings.filterwarnings("ignore")
logging.getLogger("pandapower").setLevel(logging.ERROR)

CABLE = "NA2XS2Y 1x240 RM/25 12/20 kV"


def grid():
    """A 110 kV feeder, a 110/20 kV transformer, a 20 kV ring and a 20/0.4 kV transformer."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 110.0, 20.0, 20.0, 20.0, 0.4, 20.0)]
    pp.create_ext_grid(net, b[0], vm_pu=1.02, s_sc_max_mva=5000.0, rx_max=0.1, s_sc_min_mva=3000.0, rx_min=0.15)
    pp.create_line(net, b[0], b[1], 10.0, "149-AL1/24-ST1A 110.0")
    pp.create_transformer(net, b[1], b[2], "25 MVA 110/20 kV")
    pp.create_line(net, b[2], b[3], 2.0, CABLE)
    pp.create_line(net, b[3], b[4], 3.0, CABLE)
    pp.create_line(net, b[2], b[6], 4.0, CABLE)
    pp.create_line(net, b[6], b[4], 1.5, CABLE)
    pp.create_transformer(net, b[4], b[5], "0.63 MVA 20/0.4 kV")
    pp.create_load(net, b[4], 1.0, 0.2)
    pp.create_load(net, b[5], 0.2, 0.05)
    net.line["endtemp_degree"] = 80.0
    return net


def assert_same_currents(net, *, tolerance=1e-9, **options):
    """Runs both on copies of ``net`` and compares ``res_bus_sc``: columns
    and their order, row labels, where NaN stands, values."""
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    sc.calc_sc(theirs, **options)
    perunit.calc_sc(ours, **options)
    a, b = ours.res_bus_sc, theirs.res_bus_sc
    assert list(a.columns) == list(b.columns) and list(a.index) == list(b.index), options
    assert len(b) > 0
    for column in b.columns:
        x, y = a[column].to_numpy(dtype=float), b[column].to_numpy(dtype=float)
        assert np.array_equal(np.isnan(x), np.isnan(y)), f"{column}: {x} against {y}"
        if np.isfinite(y).any():
            difference = np.nanmax(np.abs(x - y) / np.maximum(np.abs(y), 1.0))
            assert difference < tolerance, f"{options} {column} differs by {difference:.2e}:\n{x}\n{y}"
    return ours


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize(
    "options",
    [
        {},
        {"ip": True, "ith": True},
        {"ip": True, "topology": "radial"},
        {"ip": True, "ith": True, "kappa_method": "B", "topology": "meshed"},
        {"r_fault_ohm": 0.1, "x_fault_ohm": 0.2, "ip": True, "ith": True},
        {"bus": [3, 5], "ith": True, "tk_s": 0.3},
        {"bus": 4, "ip": True},
        {"lv_tol_percent": 6, "ip": True},
    ],
)
def test_a_feeder_lines_and_transformers(case, options):
    assert_same_currents(grid(), case=case, **options)


def test_the_feeder_alone_gives_its_short_circuit_power():
    net = grid()
    perunit.calc_sc(net, bus=0)
    assert net.res_bus_sc.skss_mw[0] == pytest.approx(5000.0, rel=1e-12)
    # c Un / (sqrt(3) Zk) with c = 1.1
    assert net.res_bus_sc.ikss_ka[0] == pytest.approx(5000.0 / (np.sqrt(3) * 110.0), rel=1e-12)
    perunit.calc_sc(net, bus=0, case="min")
    assert net.res_bus_sc.skss_mw[0] == pytest.approx(3000.0, rel=1e-12)
