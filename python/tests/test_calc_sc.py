"""perunit.calc_sc against pandapower.shortcircuit.calc_sc."""

import copy
import logging
import math
import warnings

import networkx as nx
import numpy as np
import pandapower as pp
import pandapower.shortcircuit as sc
import pandas as pd
import pytest
from pandapower.topology import create_nxgraph
from pi_section import pi_section
from reading import for_pandapower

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
    and their order, row labels, where NaN stands, values. What pandapower
    gets is ``net`` as perunit reads it."""
    ours, theirs = copy.deepcopy(net), for_pandapower(net, options)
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
        {"ip": True, "kappa_method": "B", "topology": "meshed"},
        {"r_fault_ohm": 0.1, "x_fault_ohm": 0.2},
        {"r_fault_ohm": 0.1, "x_fault_ohm": 0.2, "ip": True, "ith": True, "topology": "radial"},
        {"r_fault_ohm": 0.1, "ip": True, "ith": True},
        {"bus": [3, 5], "ith": True, "tk_s": 0.3},
        {"bus": 4, "ip": True},
        {"lv_tol_percent": 6, "ip": True},
    ],
)
def test_a_feeder_lines_and_transformers(case, options):
    assert_same_currents(grid(), case=case, **options)


def test_earthing_and_zero_sequence_data_change_no_three_phase_current_and_no_power_flow():
    """ADR-0010: a table of perunit's own must not change what is checked against pandapower."""
    import pandas as pd

    net = grid()
    net["earthing"] = pd.DataFrame(
        {
            "name": ["ZIG_I", "ZIG_II"],
            "element_type": ["bus", "bus"],
            "element": [2, 4],
            "r0_ohm": [0.5, 0.5],
            "x0_ohm": [6.0, 6.0],
            "rn_ohm": [50.5, 50.5],
            "closed": [True, False],
        }
    )
    net.line["r0_ohm_per_km"] = 4 * net.line.r_ohm_per_km
    net.line["x0_ohm_per_km"] = 4 * net.line.x_ohm_per_km
    net.line["c0_nf_per_km"] = 0.6 * net.line.c_nf_per_km
    net.trafo["rn_ohm"] = 5.0
    net.ext_grid["x0x_max"] = 1.0
    net.ext_grid["r0x0_max"] = 0.1
    assert "earthing" in perunit._native.schema()
    for case in ("max", "min"):
        assert_same_currents(net, case=case, ip=True, ith=True)
    plain, earthed = grid(), copy.deepcopy(net)
    perunit.runpp(plain)
    perunit.runpp(earthed)
    np.testing.assert_array_equal(plain.res_bus.to_numpy(), earthed.res_bus.to_numpy())
    np.testing.assert_array_equal(plain.res_line.to_numpy(), earthed.res_line.to_numpy())


def test_the_feeder_alone_gives_its_short_circuit_power():
    net = grid()
    perunit.calc_sc(net, bus=0)
    assert net.res_bus_sc.skss_mw[0] == pytest.approx(5000.0, rel=1e-12)
    # c Un / (sqrt(3) Zk) with c = 1.1
    assert net.res_bus_sc.ikss_ka[0] == pytest.approx(5000.0 / (np.sqrt(3) * 110.0), rel=1e-12)
    perunit.calc_sc(net, bus=0, case="min")
    assert net.res_bus_sc.skss_mw[0] == pytest.approx(3000.0, rel=1e-12)


# --- what feeds a fault ---------------------------------------------------------


def gen(net, bus=3, **values):
    data = dict(vn_kv=21.0, sn_mva=10.0, xdss_pu=0.2, rdss_ohm=0.05, cos_phi=0.85)
    data.update(values)
    return pp.create_gen(net, bus, p_mw=5.0, vm_pu=1.0, **data)


def motor(net, bus=4, **values):
    data = dict(pn_mech_mw=0.5, cos_phi=0.9, cos_phi_n=0.88, efficiency_n_percent=95.0, lrc_pu=5.5, rx=0.42, vn_kv=20.0)
    data.update(values)
    return pp.create_motor(net, bus, **data)


def converter(net, bus=6, **values):
    data = dict(p_mw=2.0, sn_mva=2.5, k=1.2)
    data.update(values)
    return pp.create_sgen(net, bus, **data)


def three_winding(net):
    bus = pp.create_bus(net, 10.0)
    pp.create_transformer3w(net, 1, 2, bus, "63/25/38 MVA 110/20/10 kV")
    return bus


def island(net, source):
    a, b = pp.create_bus(net, 20.0), pp.create_bus(net, 20.0)
    pp.create_line(net, a, b, 1.0, CABLE)
    net.line["endtemp_degree"] = 80.0
    source(net, a)


def characteristic(net):
    import pandas as pd

    net.trafo["tap_dependency_table"] = [True, False]
    net.trafo["id_characteristic_table"] = [0, np.nan]
    net.trafo["tap_pos"] = [1, 0]
    net["trafo_characteristic_table"] = pd.DataFrame(
        {"id_characteristic": [0, 0], "step": [0, 1], "voltage_ratio": [1.0, 1.02], "angle_deg": [0.0, 0.0],
         "vk_percent": [12.0, 13.0], "vkr_percent": [0.4, 0.5]}  # fmt: skip
    )


SITUATIONS = {
    "a generator": lambda net: gen(net),
    "a low-voltage generator": lambda net: gen(net, 5, vn_kv=0.4, sn_mva=0.3, rdss_ohm=0.001),
    "a large generator with a regulation range": lambda net: gen(net, 1, vn_kv=110.0, sn_mva=150.0, rdss_ohm=0.5, pg_percent=5.0),
    "a generator out of service": lambda net: gen(net, in_service=False),
    "a motor": lambda net: motor(net),
    "a low-voltage motor": lambda net: motor(net, 5, vn_kv=0.4, pn_mech_mw=0.05),
    "a converter": lambda net: converter(net),
    "two converters at one bus": lambda net: (converter(net), converter(net, k=1.0, sn_mva=1.0)),
    "a converter with a given angle": lambda net: (converter(net), net.sgen.__setitem__("current_angle_degree", -70.0)),
    "a converter at low voltage": lambda net: converter(net, 5, sn_mva=0.2),
    "a static generator that is no current source": lambda net: converter(net, current_source=False),
    "an asynchronous generator": lambda net: converter(net, generator_type="async", lrc_pu=5.0, rx=0.3, current_source=False),
    "a converter, a generator and a motor": lambda net: (converter(net), gen(net), motor(net)),
    "a second feeder": lambda net: pp.create_ext_grid(net, 6, s_sc_max_mva=300.0, rx_max=0.3, s_sc_min_mva=200.0, rx_min=0.4),
    "a three-winding transformer": three_winding,
    "a generator behind a three-winding transformer": lambda net: gen(net, three_winding(net), vn_kv=10.5),
    "a tap position at a three-winding transformer": lambda net: (three_winding(net), net.trafo3w.__setitem__("tap_pos", 3)),
    "an impedance": lambda net: pp.create_impedance(net, 2, 4, 0.02, 0.1, 40.0),
    "an open switch at a line": lambda net: pp.create_switch(net, 3, 1, "l", closed=False),
    "an open switch at a transformer": lambda net: pp.create_switch(net, 4, 1, "t", closed=False),
    "buses joined by a switch": lambda net: (pp.create_bus(net, 20.0), pp.create_switch(net, 4, 7, "b", closed=True)),
    "a switch with an impedance": lambda net: (pp.create_bus(net, 20.0), pp.create_switch(net, 4, 7, "b", closed=True, z_ohm=0.3)),
    "a line out of service": lambda net: net.line.__setitem__("in_service", [True, True, False, True, True]),
    "a bus out of service": lambda net: net.bus.__setitem__("in_service", [True] * 6 + [False]),
    "an island with a generator": lambda net: island(net, gen),
    "an island with a motor only": lambda net: island(net, motor),
    "parallel lines and transformers": lambda net: (net.line.__setitem__("parallel", 2), net.trafo.__setitem__("parallel", 2)),
    "tap positions, which do not count": lambda net: net.trafo.__setitem__("tap_pos", [3, -1]),
    "rated voltages that are not the buses'": lambda net: net.trafo.__setitem__("vn_hv_kv", [115.0, 21.0]),
    "iron losses, which do not count": lambda net: (net.trafo.__setitem__("pfe_kw", 50.0), net.trafo.__setitem__("i0_percent", 2.0)),
    "a characteristic of the short-circuit voltage": characteristic,
    "a shunt and a storage, which do not count": lambda net: (pp.create_shunt(net, 3, 5.0), pp.create_storage(net, 3, 1.0, 5.0)),
    "another base power": lambda net: net.__setitem__("sn_mva", 1.0),
}


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("situation", list(SITUATIONS))
def test_what_feeds_a_fault_and_what_carries_it(situation, case):
    for options in ({"ip": True, "ith": True}, {"ip": True, "topology": "radial"}, {"r_fault_ohm": 0.05, "bus": [2, 4, 5]}):
        net = grid()
        SITUATIONS[situation](net)
        assert_same_currents(net, case=case, **options)


# --- where perunit differs from pandapower, on purpose --------------------------


def currents(net, **options):
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    perunit.calc_sc(ours, **options)
    sc.calc_sc(theirs, **options)
    return ours.res_bus_sc, theirs.res_bus_sc


def test_two_generators_at_one_bus_each_have_their_own_correction_factor():
    # pandapower applies the factor K_G of the last generator of a bus to all of them
    net = grid()
    gen(net)
    gen(net, xdss_pu=0.15, sn_mva=5.0)
    ours, theirs = currents(net, bus=3)
    assert abs(ours.ikss_ka[3] / theirs.ikss_ka[3] - 1) > 1e-3
    # each generator alone is pandapower's, and for a fault at their bus the
    # currents of sources in parallel add up
    alone = []
    for values in ({}, {"xdss_pu": 0.15, "sn_mva": 5.0}):
        one = grid()
        gen(one, **values)
        alone.append(assert_same_currents(one, bus=3).res_bus_sc)
    without = grid()
    perunit.calc_sc(without, bus=3)

    def current(table):
        z = complex(table.rk_ohm[3], table.xk_ohm[3])
        return 1.1 * 20.0 / np.sqrt(3) / z

    expected = current(alone[0]) + current(alone[1]) - current(without.res_bus_sc)
    assert abs(current(ours)) == pytest.approx(abs(expected), rel=1e-12)


def test_method_c_scales_every_source_by_itself():
    # At a bus with a generator pandapower's method C keeps the generator
    # only (with its fictitious resistance) and drops what else is there.
    net = grid()
    gen(net, 0, vn_kv=110.0, sn_mva=50.0, rdss_ohm=0.5)
    ours, theirs = currents(net, ip=True)
    for column in ("ikss_ka", "rk_ohm", "xk_ohm"):
        assert np.allclose(ours[column], theirs[column], rtol=1e-12)
    assert abs(ours.ip_ka[1] / theirs.ip_ka[1] - 1) > 0.05
    # radial, where no second matrix is involved, they agree
    assert_same_currents(net, ip=True, topology="radial")


def test_ward_equivalents_are_left_out_like_other_shunts():
    net = grid()
    pp.create_ward(net, 3, 1.0, 0.5, 2.0, 1.0)
    pp.create_xward(net, 3, 1.0, 0.5, 2.0, 1.0, 0.1, 0.5, 1.0)
    plain = grid()
    perunit.calc_sc(net, ip=True)
    perunit.calc_sc(plain, ip=True)
    assert np.allclose(net.res_bus_sc, plain.res_bus_sc, rtol=1e-12, atol=0.0)
    theirs = copy.deepcopy(net)
    sc.calc_sc(theirs, ip=True)
    assert abs(theirs.res_bus_sc.rk_ohm[3] / net.res_bus_sc.rk_ohm[3] - 1) > 0.01


@pytest.mark.parametrize("case", ["max", "min"])
def test_what_an_impedance_has_to_earth_is_left_out(case):
    # pandapower keeps it, though it leaves out shunts and the charging of lines
    net = grid()
    pp.create_impedance(net, 2, 4, 0.02, 0.1, 40.0, gf_pu=0.01, bf_pu=0.05, gt_pu=0.02, bt_pu=-0.03)
    ours, theirs = currents(net, case=case, ip=True, ith=True)
    assert 1e-3 < abs(ours.ikss_ka / theirs.ikss_ka - 1).max() < 0.01
    net.impedance[["gf_pu", "bf_pu", "gt_pu", "bt_pu"]] = 0.0
    alone = assert_same_currents(net, case=case, ip=True, ith=True).res_bus_sc
    assert np.allclose(ours, alone, rtol=1e-12)


def test_the_reactance_of_a_pi_section_that_stands_for_a_ratio_is_scaled_as_a_whole():
    # the pi section of a transformer: pandapower's method C scales what is in its
    # middle and leaves its legs, so that it is no transformer any more at the equivalent frequency
    net = grid()
    pi_section(net, 2, 4, 0.02, 0.1, 0.0, 1.05, 0.0, 40.0)
    assert_same_currents(net)
    assert_same_currents(net, ip=True, ith=True, topology="radial")
    ours, theirs = currents(net, ip=True, ith=True)
    assert 1e-4 < abs(ours.ip_ka / theirs.ip_ka - 1).max() < 0.02


def test_the_thermal_current_follows_the_frequency():
    # pandapower's factor m is that of 50 Hz whatever the network's frequency
    net = grid()
    net.f_hz = 60.0
    ours, theirs = currents(net, ith=True, ip=True)
    assert np.allclose(ours.ip_ka, theirs.ip_ka, rtol=1e-12)
    assert (ours.ith_ka < theirs.ith_ka).all()
    fifty = grid()
    assert_same_currents(fifty, ith=True, tk_s=0.2)


# --- branches during a fault ----------------------------------------------------

BRANCH_TABLES = ("res_line_sc", "res_trafo_sc", "res_trafo3w_sc")


def joined_to(net, bus):
    """The buses that branches and switches join to ``bus``."""
    graph = create_nxgraph(net, include_out_of_service=False)
    return nx.node_connected_component(graph, bus) if bus in graph else set()


def with_the_dc_component_of_the_rest(theirs, options):
    """pandapower's table of the lines, but where what converters feed in is against the rest, which flows without them, with
    the peak of the higher half-wave and the whole heat of the d.c. component: that is one of the rest alone."""
    rest = copy.deepcopy(theirs)
    machines = rest.sgen["generator_type"].isin(["async", "async_doubly_fed"]) if "generator_type" in rest.sgen else False
    rest.sgen["in_service"] &= machines
    sc.calc_sc(rest, **options)
    with_, without = theirs.res_line_sc, rest.res_line_sc
    ends = [
        [t[f"ikss_{end}_ka"] * np.exp(1j * np.deg2rad(t[f"ikss_{end}_degree"])) for t in (with_, without)]
        for end in ("from", "to")
    ]
    table = with_.copy()
    if "ip_ka" in table:
        factor = (without.ip_ka / (math.sqrt(2.0) * without.ikss_ka)).max()
        half_waves = [abs(whole + sign * (factor - 1.0) * driven) for whole, driven in ends for sign in (1.0, -1.0)]
        table["ip_ka"] = np.maximum(table.ip_ka, math.sqrt(2.0) * np.max(half_waves, axis=0))
    if "ith_ka" in table:
        m = ((without.ith_ka / without.ikss_ka) ** 2 - 1.0).max()
        with_heat = [np.sqrt(abs(whole) ** 2 + m * abs(driven) ** 2) for whole, driven in ends]
        table["ith_ka"] = np.maximum(table.ith_ka, np.max(with_heat, axis=0))
    return table


def branch_difference(net, options):
    """None if perunit's tables of a fault equal pandapower's, else what differs.

    pandapower writes no voltages and powers as soon as one transformer is
    off its nominal ratio, perunit does. In another part of the network than
    that of the fault pandapower writes what the converters feed into it;
    perunit writes that the fault draws nothing there. And what converters
    take away from the current of a line pandapower takes away from its d.c.
    component too.
    """
    here = joined_to(net, options["bus"])
    ours, theirs = copy.deepcopy(net), for_pandapower(net, options)
    try:
        sc.calc_sc(theirs, **options)
    except Exception as error:  # pandapower's branch results fail on some networks
        return f"pandapower fails: {type(error).__name__}"
    perunit.calc_sc(ours, **options)
    for table in ("res_bus_sc", *BRANCH_TABLES):
        b = theirs[table]
        if len(b) == 0:
            continue  # pandapower's empty tables have no columns
        a = ours[table]
        if list(a.columns) != list(b.columns) or list(a.index) != list(b.index):
            return f"{table}: other columns or rows"
        if table == "res_line_sc" and len(net.sgen) and options.get("case", "max") == "max":
            b = with_the_dc_component_of_the_rest(theirs, options)
        # pandapower writes 1e10 for the lowest of no current
        b = b.where(~(b.abs() >= 1e9), 0.0)
        if table != "res_bus_sc":
            elements = net[table.split("_")[1]]
            ends = elements[[column for column in elements if column in ("from_bus", "to_bus", "hv_bus", "mv_bus", "lv_bus")]]
            concerned = ends.isin(here).any(axis=1).to_numpy()
            a, b = a[concerned], b[concerned]
        for column in b.columns:
            x, y = a[column].to_numpy(dtype=float), b[column].to_numpy(dtype=float)
            if "degree" in column:
                # the angle of nothing is anything, and 180 is -180
                size = column.replace("_degree", "_ka") if "ikss" in column else column.replace("va_", "vm_").replace("_degree", "_pu")
                turn = np.abs(np.angle(np.exp(1j * np.deg2rad(x - y))))
                turn[(np.isnan(x) & np.isnan(y)) | (np.nan_to_num(b[size].to_numpy(dtype=float)) < 1e-9)] = 0.0
                if np.isnan(turn).any() or turn.max(initial=0.0) > 1e-7:
                    return f"{table}.{column}: angles differ"
                continue
            if column.startswith(("p_", "q_", "vm_")) and np.isnan(y).all():
                continue
            if not np.array_equal(np.isnan(x), np.isnan(y)):
                return f"{table}.{column}: NaN in other rows"
            if np.isfinite(y).any() and np.nanmax(np.abs(x - y) / np.maximum(np.abs(y), 1.0)) > 1e-8:
                return f"{table}.{column}: {x} against {y}"
    return None


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("bus", [0, 2, 4, 5])
def test_branches_during_a_fault(case, bus):
    net = grid()
    three_winding(net)
    converter(net)
    gen(net)
    net.line.loc[4, "in_service"] = False
    assert branch_difference(net, dict(bus=bus, case=case, branch_results=True, ip=True, ith=True)) is None


def losses_of_branches(net):
    """The largest difference between the power that goes into a line or a
    transformer at both ends, and three times the square of the current
    times the impedance, relative to it: Ohm's law with the voltages of
    both ends."""
    worst = 0.0
    line, a = net.line, net.res_line_sc
    z = (line.r_ohm_per_km + 1j * line.x_ohm_per_km) * line.length_km / line.parallel
    pairs = [(a.p_from_mw + a.p_to_mw + 1j * (a.q_from_mvar + a.q_to_mvar), 3 * a.ikss_from_ka**2 * z)]
    trafo, b = net.trafo, net.res_trafo_sc
    square = trafo.vn_hv_kv**2 / trafo.sn_mva / 100.0 / trafo.parallel
    z = trafo.vkr_percent + 1j * np.sqrt(trafo.vk_percent**2 - trafo.vkr_percent**2)
    # K_T of the highest currents: c_max of the low-voltage side
    c = np.where(net.bus.vn_kv.loc[trafo.lv_bus].to_numpy() > 1.0, 1.1, net.get("c_low", 1.1))
    z = z * square * 0.95 * c / (1 + 0.6 * z.to_numpy().imag / 100.0)
    pairs.append((b.p_hv_mw + b.p_lv_mw + 1j * (b.q_hv_mvar + b.q_lv_mvar), 3 * b.ikss_hv_ka**2 * z))
    for into, lost in pairs:
        both = ((into.abs() > 1e-6) | (lost.abs() > 1e-6)).to_numpy()
        difference = ((into - lost).abs() / lost.abs())[both]
        worst = max(worst, difference.max() if len(difference) else 0.0)
    return worst


def test_voltages_and_powers_where_a_ratio_is_not_nominal():
    # 35/10.5 kV on buses of 35 and 10 kV, as most of them are, and 5 km of cable
    def station(vn_lv_kv, bus_kv=10.0):
        net = pp.create_empty_network(sn_mva=100.0)
        b = [pp.create_bus(net, vn_kv) for vn_kv in (35.0, bus_kv, bus_kv)]
        pp.create_ext_grid(net, b[0], s_sc_max_mva=500.0, rx_max=0.1)
        pp.create_transformer_from_parameters(
            net, b[0], b[1], sn_mva=10.0, vn_hv_kv=35.0, vn_lv_kv=vn_lv_kv, vk_percent=7.5, vkr_percent=0.6,
            pfe_kw=0.0, i0_percent=0.0, shift_degree=330.0,
        )  # fmt: skip
        pp.create_line_from_parameters(net, b[1], b[2], 5.0, 0.16, 0.11, 0.0, 1.0)
        return net

    net, same = station(10.5), station(10.5, bus_kv=10.5)
    assert branch_difference(net, dict(bus=2, branch_results=True)) is None
    assert branch_difference(same, dict(bus=2, branch_results=True)) is None
    for each in (net, same):
        perunit.calc_sc(each, bus=2, branch_results=True)
        # the fault at the end of the line: all of the voltage at its head is across it
        line = each.res_line_sc.loc[0]
        across = np.sqrt(3.0) * line.ikss_ka * np.hypot(0.16, 0.11) * 5.0
        assert line.vm_from_pu * each.bus.vn_kv[1] == pytest.approx(across, rel=1e-12)
        assert line.vm_to_pu == 0.0
        assert losses_of_branches(each) < 1e-10
    # the same transformer on buses of its rated voltages: the source
    # voltage c Un is 10.5/10 higher there, and with it everything
    for table in ("res_line_sc", "res_trafo_sc"):
        for column in net[table]:
            power = 2 if column[:2] in ("p_", "q_") else 1
            if column.startswith("vm_") and column != "vm_hv_pu":
                power = 0  # per unit of the nominal voltage of the bus
            if "degree" in column:
                power = 0
            assert net[table][column][0] * 1.05**power == pytest.approx(same[table][column][0], rel=1e-9, abs=1e-9), column
    # before the fault 35 kV has 1.1 times 10 kV by the ratio of the transformer
    perunit.calc_sc(net, bus=1, branch_results=True)
    drop = np.sqrt(3.0) * net.res_trafo_sc.ikss_hv_ka[0] * 1.1 * 35.0**2 / 500.0 / 35.0  # across the feeder
    assert net.res_trafo_sc.vm_hv_pu[0] == pytest.approx(1.1 * 10.0 / 10.5 - drop, abs=2e-3)

    # a transformer in another part of the network has no say
    with_another = copy.deepcopy(same)
    b = [pp.create_bus(with_another, vn_kv) for vn_kv in (35.0, 10.0)]
    pp.create_ext_grid(with_another, b[0], s_sc_max_mva=500.0, rx_max=0.1)
    pp.create_transformer_from_parameters(
        with_another, *b, sn_mva=10.0, vn_hv_kv=35.0, vn_lv_kv=10.5, vk_percent=7.5, vkr_percent=0.6,
        pfe_kw=0.0, i0_percent=0.0,
    )  # fmt: skip
    perunit.calc_sc(with_another, bus=2, branch_results=True)
    pd.testing.assert_series_equal(with_another.res_line_sc.loc[0], same.res_line_sc.loc[0])
    pd.testing.assert_series_equal(with_another.res_trafo_sc.loc[0], same.res_trafo_sc.loc[0])
    # and has no voltages itself: nothing says what it had before the fault
    assert np.isnan(with_another.res_trafo_sc.vm_lv_pu[1]) and with_another.res_trafo_sc.ikss_lv_ka[1] == 0.0

    # unlike transformers in parallel: a current flows without any fault,
    # and what their voltages were before it is not known on the other side
    # of them; on this side the cable carries none of it
    unlike = copy.deepcopy(net)
    pp.create_transformer_from_parameters(
        unlike, 0, 1, sn_mva=10.0, vn_hv_kv=35.0, vn_lv_kv=10.0, vk_percent=7.5, vkr_percent=0.6,
        pfe_kw=0.0, i0_percent=0.0, shift_degree=330.0,
    )  # fmt: skip
    perunit.calc_sc(unlike, bus=2, branch_results=True)
    line, trafos = unlike.res_line_sc.loc[0], unlike.res_trafo_sc
    across = np.sqrt(3.0) * line.ikss_ka * np.hypot(0.16, 0.11) * 5.0
    assert line.vm_to_pu == 0.0 and line.vm_from_pu * 10.0 == pytest.approx(across, rel=1e-12)
    assert trafos.vm_lv_pu.tolist() == pytest.approx([line.vm_from_pu] * 2, rel=1e-12) and trafos.vm_hv_pu.isna().all()
    assert trafos.ikss_hv_ka.notna().all() and trafos.p_hv_mw.isna().all() and trafos.p_lv_mw.notna().all()
    # however little unlike: 0.5 % drive 26 A at 20 kV around two units of 40 MVA
    little = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(little, vn_kv) for vn_kv in (110.0, 20.0)]
    pp.create_ext_grid(little, b[0], s_sc_max_mva=2000.0, rx_max=0.1)
    for vn_hv_kv in (110.0, 110.55):
        pp.create_transformer_from_parameters(little, *b, 40.0, vn_hv_kv, 20.0, 0.4, 12.0, 0.0, 0.0)
    around = 1.1 * 20.0 / np.sqrt(3.0) * (1.0 - 1.0 / 1.005) / (2.0 * 0.12 * 20.0**2 / 40.0)
    assert around == pytest.approx(0.026, abs=5e-4)
    perunit.calc_sc(little, bus=b[0], branch_results=True)
    trafos = little.res_trafo_sc
    assert trafos.vm_hv_pu.tolist() == [0.0, 0.0] and trafos.vm_lv_pu.isna().all() and trafos.ikss_lv_ka.notna().all()


def test_an_impedance_that_stands_for_a_ratio_carries_the_voltages_like_a_transformer():
    # the pi section of a transformer of ratio t, as the MATPOWER reader writes it
    def station(section):
        net = pp.create_empty_network(sn_mva=100.0)
        b = [pp.create_bus(net, 10.0) for _ in range(3)]
        pp.create_ext_grid(net, b[0], s_sc_max_mva=500.0, rx_max=0.1)
        pp.create_line_from_parameters(net, b[1], b[2], 2.0, 0.16, 0.11, 0.0, 1.0)
        t, x = 1.05, 0.1
        if section:
            pp.create_impedance(
                net, b[0], b[1], rft_pu=0.0, xft_pu=t * x, sn_mva=100.0,
                bf_pu=-(1 / t - 1) / (t * x), bt_pu=-(t - 1) / (t * x),
            )  # fmt: skip
        else:
            pp.create_transformer_from_parameters(
                net, b[0], b[1], sn_mva=100.0, vn_hv_kv=10.5, vn_lv_kv=10.0, vk_percent=10.0, vkr_percent=0.0,
                pfe_kw=0.0, i0_percent=0.0,
            )  # fmt: skip
        return net

    # for the lowest currents, without K_T
    options = dict(bus=2, case="min", branch_results=True)
    tables = []
    for section in (True, False):
        net = station(section)
        net.ext_grid["s_sc_min_mva"], net.ext_grid["rx_min"] = 400.0, 0.1
        net.line["endtemp_degree"] = 80.0
        perunit.calc_sc(net, **options)
        tables.append(net.res_line_sc)
    pd.testing.assert_frame_equal(*tables, rtol=1e-12)
    assert tables[0].vm_from_pu.notna().all()


def test_ohms_law_holds_between_the_voltages_whatever_the_ratios():
    from random_sc_networks import random_net

    compared = 0
    for seed in range(120):
        net, _ = random_net(seed)
        net.trafo["vn_lv_kv"] *= 1.05
        if len(net.trafo3w):
            net.trafo3w["in_service"] = False
        net["c_low"] = 1.1
        options = dict(case="max", lv_tol_percent=10, branch_results=True)
        options["bus"] = int(np.random.default_rng(seed).choice(net.bus.index[net.bus.in_service]))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            perunit.calc_sc(net, **options)
        if net.res_line_sc.vm_from_pu.notna().any():
            assert losses_of_branches(net) < 1e-7, f"seed {seed}"
            compared += int(net.res_trafo_sc.vm_hv_pu.notna().sum())
    assert compared > 60


def test_voltages_and_powers_at_the_fault():
    # at the fault the voltage is zero, and what flows towards it adds up to the fault current
    net = grid()
    perunit.calc_sc(net, bus=4, branch_results=True)
    assert net.res_line_sc.vm_to_pu[2] == 0.0 and net.res_line_sc.vm_to_pu[4] == 0.0
    into = net.res_line_sc.ikss_to_ka[2] * np.exp(1j * np.deg2rad(net.res_line_sc.ikss_to_degree[2]))
    into += net.res_line_sc.ikss_to_ka[4] * np.exp(1j * np.deg2rad(net.res_line_sc.ikss_to_degree[4]))
    assert abs(into) == pytest.approx(net.res_bus_sc.ikss_ka[4], rel=1e-9)


def test_branch_results_are_for_one_fault():
    net = grid()
    with pytest.raises(NotImplementedError, match="branch results are written for a fault at one bus"):
        perunit.calc_sc(net, branch_results=True)
    perunit.calc_sc(net, bus=4, branch_results=True)
    assert "res_line_sc" in net
    perunit.calc_sc(net)  # those of the fault at bus 4 do not stay
    assert net.res_line_sc.empty and net.res_trafo_sc.empty


# --- random networks ------------------------------------------------------------


def test_random_networks_give_pandapowers_currents():
    from random_sc_networks import random_net

    for seed in range(60):
        net, options = random_net(seed)
        assert_same_currents(net, **options)


def test_random_networks_give_pandapowers_branch_results():
    from random_sc_networks import random_net

    compared = 0
    for seed in range(60):
        net, options = random_net(seed)
        fault_at = int(np.random.default_rng(seed + 10**6).choice(net.bus.index))
        difference = branch_difference(net, dict(options, bus=fault_at, branch_results=True))
        if difference is not None and difference.startswith("pandapower fails"):
            continue
        assert difference is None, f"seed {seed}: {difference}"
        compared += 1
    assert compared >= 40


# --- what is refused ------------------------------------------------------------


def test_what_is_missing_or_not_modelled_is_named():
    def refused(change, message, **options):
        net = grid()
        change(net)
        with pytest.raises(perunit.NetworkError, match=message):
            perunit.calc_sc(net, **options)

    refused(lambda net: net.ext_grid.__setitem__("s_sc_max_mva", np.nan), r"ext_grid\[0\]\.s_sc_max_mva has no usable value")
    refused(lambda net: net.ext_grid.__setitem__("rx_min", np.nan), r"ext_grid\[0\]\.rx_min has no usable value", case="min")
    refused(lambda net: net.ext_grid.__setitem__("s_sc_max_mva", -1.0), r"ext_grid\[0\]\.s_sc_max_mva has to be positive")
    refused(lambda net: net.line.__setitem__("endtemp_degree", np.nan), r"line\[0\]\.endtemp_degree has no usable value", case="min")
    refused(lambda net: pp.create_gen(net, 3, 1.0), r"gen\[0\]\.vn_kv has no usable value")
    refused(lambda net: gen(net, cos_phi=1.2), r"gen\[0\]\.cos_phi has to be between 0 and 1")
    refused(lambda net: pp.create_motor(net, 3, 0.5, 0.9), r"motor\[0\]\.vn_kv has no usable value")
    refused(lambda net: pp.create_sgen(net, 3, 1.0), r"sgen\[0\]\.sn_mva has no usable value")
    refused(lambda net: pp.create_sgen(net, 3, 1.0, sn_mva=2.0), r"sgen\[0\]\.k has no usable value")
    refused(lambda net: (converter(net), net.sgen.__setitem__("generator_type", "synchronous")), r"sgen\[0\]\.generator_type has to be")
    refused(lambda net: gen(net, power_station_trafo=1), r"gen\[0\]\.power_station_trafo names a transformer whose low-voltage side is not at")
    refused(lambda net: pp.create_dcline(net, 3, 6, 1.0, 1.0, 0.1, 1.0, 1.0), r"dcline\[0\] uses a DC line")
    # what is not needed is not asked for: no minimum data for the highest currents, no motor data for the lowest
    net = grid()
    net.ext_grid["s_sc_min_mva"] = np.nan
    del net.line["endtemp_degree"]
    perunit.calc_sc(net)
    net = grid()
    pp.create_motor(net, 3, 0.5, 0.9)
    perunit.calc_sc(net, case="min")
    # a network nothing feeds
    net = grid()
    net.ext_grid["in_service"] = False
    with pytest.raises(perunit.NetworkError, match="nothing feeds a fault: no external grid and no generator is in service$"):
        perunit.calc_sc(net)
    # machines run on for a moment, and nothing but they is there
    alone = r"^no external grid and no generator is in service, only "
    pp.create_motor(net, 3, 0.5, 0.9)
    with pytest.raises(perunit.NetworkError, match=alone + r"motor\[0\]\. Machines that nothing supplies .* tables of the sources"):
        perunit.calc_sc(net)
    # with converters the method has no voltage either, and the other function has one
    converter(net)
    with pytest.raises(perunit.NetworkError, match=alone + r"sgen\[0\] and motor\[0\], and the .* nothing to calculate .*calc_fault"):
        perunit.calc_sc(net)
    net.sgen["generator_type"] = "async"
    with pytest.raises(perunit.NetworkError, match=alone + r"sgen\[0\] and motor\[0\]\. Machines that nothing supplies"):
        perunit.calc_sc(net)
    # which does not model an extended ward
    pp.create_xward(net, 3, 1.0, 0.0, 0.0, 0.0, 0.1, 1.0, 1.0)
    net.motor["in_service"] = net.sgen["in_service"] = False
    instead = r"calc_fault has, with a grid-forming converter \(net\.converter\) in place of xward\[0\], which it does not model$"
    with pytest.raises(perunit.NetworkError, match=alone + r"xward\[0\], and the .* nothing to calculate with there\. " + instead):
        perunit.calc_sc(net)


@pytest.mark.parametrize("kind, said", [("motor", r"\. Machines that nothing supplies run on"), ("sgen", ", and the equivalent voltage")])
def test_a_part_that_only_a_motor_or_a_converter_feeds_is_said_to_have_a_current(kind, said):
    net = grid()
    apart = pp.create_bus(net, 10.0)
    if kind == "motor":
        pp.create_motor(net, apart, 0.5, 0.9)
    else:
        pp.create_sgen(net, apart, 1.0, sn_mva=2.0, k=1.2, generator_type="current_source")
    of_it = rf"^at bus {apart} the results are NaN, which does not mean that no current flows: .* only {kind}\[0\]{said}"
    with pytest.warns(UserWarning, match=of_it) as warned:
        perunit.calc_sc(net)
    assert len(warned) == 1 and np.isnan(net.res_bus_sc.ikss_ka[apart])


@pytest.mark.parametrize("element", ["ext_grid", "gen"])
def test_a_converter_entered_as_a_voltage_source_is_sent_to_calc_fault(element):
    """An island needs a slack for its power flow, so that its converter is an
    external grid or a generator, with a row in net.converter and without the
    data of a feeder or a machine. calc_sc has a converter as a source of
    current only."""
    net = pp.create_empty_network()
    bus = pp.create_bus(net, 10.0)
    if element == "ext_grid":
        pp.create_ext_grid(net, bus)
    else:
        pp.create_gen(net, bus, 0.0, sn_mva=5.0, slack=True)
    perunit.create_converter(net, 0, element, control="grid_forming", k=1.2, sn_mva=5.0, x1_pu=0.1)
    perunit.calc_fault(net)
    for case in ("max", "min"):
        with pytest.raises(perunit.NetworkError, match=rf"{element}\[0\] is a converter.*static generator.*calc_fault"):
            perunit.calc_sc(net, case=case)
    # a row that does not count says nothing
    net.converter["in_service"] = False
    with pytest.raises(perunit.NetworkError, match=rf"{element}\[0\]\.\w+ has no usable value"):
        perunit.calc_sc(net)


def test_options_that_are_not_offered():
    net = grid()
    for options, error, message in [
        ({"fault": "3ph-g"}, ValueError, "fault has to be"),
        ({"case": "mean"}, ValueError, 'case has to be "max" or "min"'),
        ({"lv_tol_percent": 5}, ValueError, "lv_tol_percent has to be 6 or 10"),
        ({"topology": "ring"}, ValueError, "topology has to be"),
        ({"kappa_method": "A"}, ValueError, "kappa_method has to be"),
        ({"kappa_method": "B", "ip": True}, NotImplementedError, "searches the paths"),
        ({"ip": "yes"}, TypeError, "ip has to be True or False"),
        ({"tk_s": 0.0, "ith": True}, ValueError, "tk_s has to be positive"),
        ({"r_fault_ohm": -1.0}, ValueError, "r_fault_ohm has to be zero or positive"),
        ({"bus": 99}, ValueError, "bus 99 is not in net.bus"),
        ({"bus": "MV 1"}, TypeError, "bus has to be a row label of net.bus or several, not 'MV 1'"),
        ({"bus": [2, 3.5]}, TypeError, r"bus has to be a row label of net.bus or several, not \[2, 3.5\]"),
        ({"bus": {2, 3}}, TypeError, r"bus has to be a row label of net.bus or several, not \{2, 3\}"),
        ({"use_pre_fault_voltage": True}, ValueError, "the nominal one with the voltage factor c"),
        ({"use_prefault_voltage": False}, TypeError, "unexpected keyword argument"),
    ]:
        with pytest.raises(error, match=message):
            perunit.calc_sc(net, **options)
    assert "res_bus_sc" not in net or net.res_bus_sc.empty


# --- found by the review of M2S -------------------------------------------------


def test_no_table_of_an_earlier_call_stays():
    net = grid()
    dead = pp.create_bus(net, 20.0)
    perunit.calc_sc(net, bus=4, branch_results=True)
    assert net.res_line_sc.ikss_ka.notna().all()
    # a fault at a bus without voltage: nothing flows that could be written
    perunit.calc_sc(net, bus=dead, branch_results=True)
    assert net.res_bus_sc.isna().all().all() and list(net.res_bus_sc.index) == [dead]
    assert len(net.res_line_sc) == 5 and net.res_line_sc.isna().all().all()
    assert net.res_trafo_sc.isna().all().all()
    # a call that fails leaves the tables empty, not those of the call before
    perunit.calc_sc(net, bus=4, branch_results=True)
    net.ext_grid["s_sc_max_mva"] = np.nan
    with pytest.raises(perunit.NetworkError):
        perunit.calc_sc(net)
    assert net.res_bus_sc.empty and net.res_line_sc.empty
    # and the tables pandapower keeps in a network are not taken away
    net = grid()
    perunit.calc_sc(net)
    assert net.res_line_sc.empty and net.res_trafo3w_sc.empty
    # the one that only pandapower fills holds nothing of its last call
    pp.create_switch(net, 4, pp.create_bus(net, 20.0), "b", z_ohm=0.1)
    sc.calc_sc(net, bus=4, branch_results=True)
    assert net.res_switch_sc.ikss_ka.notna().all() and len(net.res_ext_grid_sc) == 1
    perunit.calc_sc(net, bus=4)
    assert len(net.res_switch_sc) == len(net.res_ext_grid_sc) == 0 and list(net.res_bus_sc.index) == [4]


def test_a_three_winding_transformer_with_a_side_out_of_service():
    net = grid()
    low = three_winding(net)
    net.bus.loc[low, "in_service"] = False
    assert branch_difference(net, dict(bus=4, branch_results=True)) is None
    perunit.calc_sc(net, bus=4, branch_results=True)
    assert np.isnan(net.res_trafo3w_sc.ikss_lv_ka[0]) and net.res_trafo3w_sc.ikss_hv_ka[0] > 0


def test_what_is_not_read_for_a_fault_is_not_refused_for_it():
    # tap changers take no part; what the power flow refuses about them does not matter here
    net = grid()
    three_winding(net)
    net.trafo3w["tap_at_star_point"] = True
    net.trafo3w["tap_pos"] = 2
    net.trafo["tap_changer_type"] = "Ideal"
    net.trafo["tap_step_percent"] = 1.0
    net.trafo["tap_step_degree"] = 2.0
    net.trafo["tap_pos"] = 1
    assert_same_currents(net, ip=True)


def test_values_that_give_no_usable_source_are_named():
    def refused(change, message, **options):
        net = grid()
        change(net)
        with pytest.raises((perunit.NetworkError, TypeError), match=message):
            perunit.calc_sc(net, **options)

    refused(lambda net: (gen(net), net.gen.__setitem__("pg_percent", -100.0)), r"gen\[0\]\.pg_percent has to be a range")
    refused(lambda net: (gen(net), net.gen.__setitem__("sn_mva", 1e308)), r"gen\[0\]\.bus has a source whose short-circuit data give no usable impedance")
    refused(lambda net: net.ext_grid.__setitem__("s_sc_max_mva", 1e300), r"ext_grid\[0\]\.bus has a source whose")
    refused(lambda net: converter(net, k=1e308), r"sgen\[0\]\.k gives a current that is not usable")
    refused(lambda net: converter(net, generator_type="async_doubly_fed", kappa=0.9, max_ik_ka=0.6, rx=0.1), r"sgen\[0\]\.kappa has to be a factor of the peak current")
    refused(lambda net: net.line.__setitem__("endtemp_degree", -300.0), r"line\[0\]\.endtemp_degree is not a temperature", case="min")
    refused(lambda net: (converter(net), net.sgen.__setitem__("current_source", np.nan)), r"sgen\[0\]\.current_source has no value")
    refused(lambda net: None, "bus has to be a row label", bus=True)
    # a ratio R/X beyond what its square can hold is a resistance, not nothing
    net = grid()
    net.ext_grid["rx_max"] = 1e160
    perunit.calc_sc(net, bus=0)
    assert net.res_bus_sc.xk_ohm[0] < 1e-10 and net.res_bus_sc.rk_ohm[0] == pytest.approx(1.1 * 110.0**2 / 5000.0)


def test_low_voltage_is_up_to_and_including_one_kilovolt():
    # IEC 60909-0, table 1; pandapower takes 1 kV for high voltage
    net = pp.create_empty_network(sn_mva=10.0)
    bus = pp.create_bus(net, 1.0)
    pp.create_ext_grid(net, bus, s_sc_max_mva=50.0, rx_max=0.2, s_sc_min_mva=30.0, rx_min=0.3)
    # the feeder's impedance has the factor in it too, so its power comes back whatever the factor
    for options, c in (({"lv_tol_percent": 6}, 1.05), ({"lv_tol_percent": 10}, 1.1), ({"case": "min", "lv_tol_percent": 6}, 0.95), ({"case": "min"}, 0.9)):
        perunit.calc_sc(net, **options)
        power = 30.0 if options.get("case") == "min" else 50.0
        assert net.res_bus_sc.skss_mw[bus] == pytest.approx(power, rel=1e-12)
        z = np.hypot(net.res_bus_sc.rk_ohm[bus], net.res_bus_sc.xk_ohm[bus])
        assert z == pytest.approx(c * 1.0**2 / power, rel=1e-12)


def test_an_asynchronous_machine_feeds_through_its_impedance_and_nothing_else():
    # pandapower's default current_source=True makes it count such a machine twice
    for values in (dict(generator_type="async", lrc_pu=5.0, rx=0.3), dict(generator_type="async_doubly_fed", kappa=1.7, max_ik_ka=0.6, rx=0.1)):
        flagged, plain = grid(), grid()
        converter(flagged, **values)  # current_source=True, k given
        converter(plain, current_source=False, **values)
        perunit.calc_sc(flagged, ip=True)
        perunit.calc_sc(plain, ip=True)
        assert flagged.res_bus_sc.equals(plain.res_bus_sc)
        # pandapower's peak factor at a doubly-fed generator is another: see test_sc_standard.py
        assert_same_currents(plain, ip=values["generator_type"] == "async")


def test_method_c_on_a_chain_is_the_radial_factor_also_without_resistance():
    # where the feeder has no resistance pandapower's method C does not scale its reactance
    net = grid()
    net.ext_grid["rx_max"] = 0.0
    net.line.loc[[3, 4], "in_service"] = False  # a chain: feeder, line, transformer, lines
    by_c, radial = copy.deepcopy(net), copy.deepcopy(net)
    perunit.calc_sc(by_c, ip=True)
    perunit.calc_sc(radial, ip=True, topology="radial")
    assert np.allclose(by_c.res_bus_sc.ip_ka, radial.res_bus_sc.ip_ka, rtol=1e-12, equal_nan=True)
    theirs = copy.deepcopy(net)
    sc.calc_sc(theirs, ip=True)
    assert abs(theirs.res_bus_sc.ip_ka[1] / by_c.res_bus_sc.ip_ka[1] - 1) > 0.05


# --- the correction factor of transformers for the lowest currents --------------


def test_the_transformer_correction_for_the_lowest_currents_is_a_choice():
    net = grid()
    # off, the default, is pandapower's; for the highest currents the option changes nothing
    assert_same_currents(net, case="min")
    default, on, highest, highest_on = (copy.deepcopy(net) for _ in range(4))
    perunit.calc_sc(default, case="min")
    perunit.calc_sc(on, case="min", kt_at_min=True)
    perunit.calc_sc(highest)
    perunit.calc_sc(highest_on, kt_at_min=True)
    assert highest.res_bus_sc.equals(highest_on.res_bus_sc)
    # before the first transformer nothing changes
    assert np.allclose(default.res_bus_sc.ikss_ka[:2], on.res_bus_sc.ikss_ka[:2], rtol=1e-12)
    # behind the 25 MVA transformer K_T = 0.95 * 1.1 / (1 + 0.6 x_T) is below 1: more current
    x = np.sqrt(12.0**2 - 0.41**2) / 100
    k = 0.95 * 1.1 / (1 + 0.6 * x)
    assert k < 1 and on.res_bus_sc.ikss_ka[2] > default.res_bus_sc.ikss_ka[2]
    # the impedance at the 20 kV busbar: feeder and line as they were, the transformer times K_T
    without = grid()
    without.trafo.loc[0, ["vk_percent", "vkr_percent"]] *= k
    perunit.calc_sc(without, case="min", bus=2)
    assert on.res_bus_sc.xk_ohm[2] == pytest.approx(without.res_bus_sc.xk_ohm[2], rel=1e-12)
    assert on.res_bus_sc.rk_ohm[2] == pytest.approx(without.res_bus_sc.rk_ohm[2], rel=1e-12)
    with pytest.raises(TypeError, match="kt_at_min has to be True or False"):
        perunit.calc_sc(net, kt_at_min="yes")
