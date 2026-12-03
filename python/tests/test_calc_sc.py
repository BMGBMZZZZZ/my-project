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
    and their order, row labels, where NaN and infinity stand, values. The
    parts of an impedance are compared as the one complex number they are:
    the resistance of a large capacitive zero-sequence impedance is the
    difference of large numbers, which no two solvers give to 1e-9."""
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    sc.calc_sc(theirs, **options)
    perunit.calc_sc(ours, **options)
    a, b = ours.res_bus_sc, theirs.res_bus_sc
    assert list(a.columns) == list(b.columns) and list(a.index) == list(b.index), options
    assert len(b) > 0
    for r, x in (("rk_ohm", "xk_ohm"), ("rk0_ohm", "xk0_ohm")):
        if r in b.columns:
            z_ours = a[r].to_numpy(dtype=float) + 1j * a[x].to_numpy(dtype=float)
            z_theirs = b[r].to_numpy(dtype=float) + 1j * b[x].to_numpy(dtype=float)
            assert np.array_equal(np.isinf(z_ours), np.isinf(z_theirs)), f"{r}, {x}: {z_ours} against {z_theirs}"
            finite = np.isfinite(z_theirs)
            if finite.any():
                difference = np.max(np.abs(z_ours[finite] - z_theirs[finite]) / np.maximum(np.abs(z_theirs[finite]), 1.0))
                assert difference < tolerance, f"{options} {r} + j {x} differs by {difference:.2e}:\n{z_ours}\n{z_theirs}"
    for column in b.columns:
        if column in ("rk_ohm", "xk_ohm", "rk0_ohm", "xk0_ohm"):
            continue
        x, y = a[column].to_numpy(dtype=float), b[column].to_numpy(dtype=float)
        assert np.array_equal(np.isnan(x), np.isnan(y)), f"{column}: {x} against {y}"
        assert np.array_equal(np.isinf(x), np.isinf(y)), f"{column}: {x} against {y}"
        finite = np.isfinite(y)
        if finite.any():
            difference = np.max(np.abs(x[finite] - y[finite]) / np.maximum(np.abs(y[finite]), 1.0))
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
    "two converters": lambda net: (converter(net), converter(net, 3, k=1.0, sn_mva=1.0)),
    "a converter with a given angle": lambda net: (converter(net), net.sgen.__setitem__("current_angle_degree", -70.0)),
    "a converter at low voltage": lambda net: converter(net, 5, sn_mva=0.2),
    "a static generator that is no current source": lambda net: converter(net, current_source=False),
    "an asynchronous generator": lambda net: converter(net, generator_type="async", lrc_pu=5.0, rx=0.3, current_source=False),
    "a doubly-fed generator": lambda net: converter(net, generator_type="async_doubly_fed", kappa=1.7, max_ik_ka=0.6, rx=0.1, current_source=False),
    "a converter, a generator and a motor": lambda net: (converter(net), gen(net), motor(net)),
    "a second feeder": lambda net: pp.create_ext_grid(net, 6, s_sc_max_mva=300.0, rx_max=0.3, s_sc_min_mva=200.0, rx_min=0.4),
    "a three-winding transformer": three_winding,
    "a generator behind a three-winding transformer": lambda net: gen(net, three_winding(net), vn_kv=10.5),
    "a tap position at a three-winding transformer": lambda net: (three_winding(net), net.trafo3w.__setitem__("tap_pos", 3)),
    "an impedance": lambda net: pp.create_impedance(net, 2, 4, 0.02, 0.1, 40.0),
    "an impedance with parts to earth": lambda net: pp.create_impedance(net, 2, 4, 0.02, 0.1, 40.0, gf_pu=0.01, bf_pu=0.05, gt_pu=0.02, bt_pu=-0.03),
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


def branch_difference(net, options):
    """None if perunit's tables of a fault equal pandapower's, else what differs."""
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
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
        # pandapower writes 1e10 for the lowest of no current
        b = b.where(~(b.abs() >= 1e9), 0.0)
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


def test_voltages_and_powers_only_where_every_ratio_is_nominal():
    net = grid()
    net.trafo.loc[0, "vn_hv_kv"] = 115.0
    assert branch_difference(net, dict(bus=4, branch_results=True)) is None
    perunit.calc_sc(net, bus=4, branch_results=True)
    assert net.res_line_sc.ikss_ka.notna().all() and net.res_line_sc.vm_from_pu.isna().all()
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
    refused(lambda net: gen(net, power_station_trafo=0), r"gen\[0\] uses a power station unit")
    refused(lambda net: net.trafo.__setitem__("power_station_unit", True), r"trafo\[0\] uses a power station unit")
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
    with pytest.raises(perunit.NetworkError, match="nothing feeds a fault"):
        perunit.calc_sc(net)


def test_options_that_are_not_offered():
    net = grid()
    for options, error, message in [
        ({"fault": "2phg"}, ValueError, 'fault has to be "3ph", "2ph" or "1ph"'),
        ({"fault": "2ph", "bus": 4, "branch_results": True}, NotImplementedError, "three-phase faults only"),
        ({"case": "mean"}, ValueError, 'case has to be "max" or "min"'),
        ({"lv_tol_percent": 5}, ValueError, "lv_tol_percent has to be 6 or 10"),
        ({"topology": "ring"}, ValueError, "topology has to be"),
        ({"kappa_method": "A"}, ValueError, "kappa_method has to be"),
        ({"kappa_method": "B", "ip": True}, NotImplementedError, "searches the paths"),
        ({"ip": "yes"}, TypeError, "ip has to be True or False"),
        ({"tk_s": 0.0, "ith": True}, ValueError, "tk_s has to be positive"),
        ({"r_fault_ohm": -1.0}, ValueError, "r_fault_ohm has to be zero or positive"),
        ({"bus": 99}, ValueError, "bus 99 is not in net.bus"),
    ]:
        with pytest.raises(error, match=message):
            perunit.calc_sc(net, **options)
    with pytest.raises(TypeError):
        perunit.calc_sc(net, use_pre_fault_voltage=True)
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
        assert_same_currents(plain, ip=True)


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


# --- unbalanced faults (S2, ADR-0009) -----------------------------------------------


def earthed_grid(groups=("YNd", "Dyn"), *, neutral=(0.0, 0.0), c0=True):
    """grid() with zero-sequence data; ``groups`` for the 110/20 kV and the 20/0.4 kV transformer."""
    net = grid()
    net.ext_grid["x0x_max"], net.ext_grid["r0x0_max"] = 1.5, 0.2
    net.ext_grid["x0x_min"], net.ext_grid["r0x0_min"] = 2.0, 0.3
    net.line["r0_ohm_per_km"] = net.line.r_ohm_per_km * 3.0
    net.line["x0_ohm_per_km"] = net.line.x_ohm_per_km * 3.5
    net.line["c0_nf_per_km"] = net.line.c_nf_per_km * 0.8 if c0 else 0.0
    net.trafo["vector_group"] = list(groups)
    net.trafo["vk0_percent"] = net.trafo.vk_percent * 0.9
    net.trafo["vkr0_percent"] = net.trafo.vkr_percent
    net.trafo["mag0_percent"] = 100.0
    net.trafo["mag0_rx"] = 0.1
    net.trafo["si0_hv_partial"] = 0.8
    net.trafo["xn_ohm"], net.trafo["rn_ohm"] = neutral
    return net


@pytest.mark.parametrize("fault", ["1ph", "2ph"])
@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("groups", [("YNd", "Dyn"), ("YNyn", "Yyn"), ("YNy", "YNyn"), ("ZNd", "Dyn"), ("Yd", "Dy")])
def test_unbalanced_faults_by_vector_group(fault, case, groups):
    for neutral in [(0.0, 0.0), (3.0, 12.0)]:
        net = earthed_grid(groups, neutral=neutral)
        assert_same_currents(net, fault=fault, case=case, ip=True, ith=True)
        # rated voltages off the nominal ones, transformers in parallel
        net.trafo["vn_hv_kv"] *= 1.04
        net.trafo["vn_lv_kv"] *= 0.97
        net.trafo["parallel"] = 2
        assert_same_currents(net, fault=fault, case=case)


@pytest.mark.parametrize("fault", ["1ph", "2ph"])
def test_unbalanced_faults_with_every_source(fault):
    net = earthed_grid()
    gen(net)
    motor(net)
    converter(net)
    converter(net, bus=5, sn_mva=0.2)
    for options in [{}, {"ip": True, "ith": True}, {"r_fault_ohm": 0.3, "x_fault_ohm": 0.4, "ip": True}, {"lv_tol_percent": 6}]:
        assert_same_currents(net, fault=fault, **options)
        assert_same_currents(net, fault=fault, case="min", **options)


def test_a_fault_to_earth_by_hand():
    """A feeder and a Dyn transformer: Ik1 = sqrt(3) c Un / |2 Z1 + Z0| at the low-voltage side."""
    net = pp.create_empty_network(sn_mva=10.0)
    hv, lv = pp.create_bus(net, 110.0), pp.create_bus(net, 20.0)
    pp.create_ext_grid(net, hv, s_sc_max_mva=2000.0, rx_max=0.1, x0x_max=1.5, r0x0_max=0.2)
    pp.create_transformer_from_parameters(net, hv, lv, 40.0, 110.0, 20.0, 0.5, 12.0, 30.0, 0.1, vector_group="Dyn",
                                          vk0_percent=11.0, vkr0_percent=0.6, mag0_percent=100.0, mag0_rx=0.0,
                                          si0_hv_partial=0.9, xn_ohm=5.0, rn_ohm=20.0)
    perunit.calc_sc(net, fault="1ph", bus=lv)
    # the feeder seen from 20 kV, the transformer with K_T on both sequences
    zq = 1.1 * 20.0**2 / 2000.0 / np.hypot(1.0, 0.1) * complex(0.1, 1.0)
    k_t = 0.95 * 1.1 / (1.0 + 0.6 * np.sqrt(0.12**2 - 0.005**2))
    zt = k_t * complex(0.005, np.sqrt(0.12**2 - 0.005**2)) * 20.0**2 / 40.0
    z0 = k_t * complex(0.006, np.sqrt(0.11**2 - 0.006**2)) * 20.0**2 / 40.0 + 3.0 * complex(20.0, 5.0)
    row = net.res_bus_sc.loc[lv]
    assert row.ikss_ka == pytest.approx(np.sqrt(3) * 1.1 * 20.0 / abs(2.0 * (zq + zt) + z0), rel=1e-12)
    assert complex(row.rk0_ohm, row.xk0_ohm) == pytest.approx(z0, rel=1e-12)
    assert complex(row.rk_ohm, row.xk_ohm) == pytest.approx(zq + zt, rel=1e-12)
    # line to line: c Un / |2 Z1|
    perunit.calc_sc(net, fault="2ph", bus=lv)
    assert net.res_bus_sc.ikss_ka[lv] == pytest.approx(1.1 * 20.0 / abs(2.0 * (zq + zt)), rel=1e-12)


def test_where_the_zero_sequence_has_no_path_to_earth():
    """Behind a Yd transformer without capacitances the voltage source drives no current
    to earth; a converter still adds its own, as in pandapower."""
    net = earthed_grid(("Yd", "Dyn"), c0=False)
    assert_same_currents(net, fault="1ph")
    perunit.calc_sc(net, fault="1ph", bus=[3, 5])
    assert np.isinf(net.res_bus_sc.rk0_ohm[3]) and np.isinf(net.res_bus_sc.xk0_ohm[3])
    assert net.res_bus_sc.ikss_ka[3] == 0.0
    assert np.isfinite(net.res_bus_sc.xk0_ohm[5])  # earthed by the Dyn transformer
    converter(net, bus=3, sn_mva=2.0, k=1.2)
    assert_same_currents(net, fault="1ph")
    perunit.calc_sc(net, fault="1ph", bus=3)
    assert net.res_bus_sc.ikss_ka[3] == pytest.approx(2.0 * 1.2 / (np.sqrt(3) * 20.0), rel=1e-12)
    # an external grid with no zero-sequence path: x0x infinite, which pandapower does not accept
    net = earthed_grid(("YNd", "Dyn"), c0=False)
    net.ext_grid["x0x_max"] = np.inf
    perunit.calc_sc(net, fault="1ph", bus=0)
    assert net.res_bus_sc.xk0_ohm[0] > 0  # earthed by the YNd transformer alone
    net.trafo.loc[0, "vector_group"] = "Yd"
    perunit.calc_sc(net, fault="1ph", bus=0)
    assert np.isinf(net.res_bus_sc.xk0_ohm[0])
    # the capacitance of the 110 kV line to earth is a path too
    net.line["c0_nf_per_km"] = 10.0
    perunit.calc_sc(net, fault="1ph", bus=0)
    assert net.res_bus_sc.xk0_ohm[0] < 0


def test_random_networks_give_pandapowers_unbalanced_currents():
    from random_sc_networks import random_net, with_zero_sequence

    for seed in range(40):
        for fault in ("1ph", "2ph"):
            net, options = random_net(seed)
            with_zero_sequence(net, seed, earth=fault == "1ph")
            assert_same_currents(net, fault=fault, **options)


def test_what_a_fault_to_earth_needs_is_named():
    def refused(change, message, **options):
        net = earthed_grid()
        change(net)
        with pytest.raises(perunit.NetworkError, match=message):
            perunit.calc_sc(net, fault="1ph", **options)

    refused(lambda net: net.ext_grid.__setitem__("x0x_max", np.nan), r"ext_grid\[0\]\.x0x_max has no usable value")
    refused(lambda net: net.ext_grid.__setitem__("r0x0_min", np.nan), r"ext_grid\[0\]\.r0x0_min has no usable value", case="min")
    refused(lambda net: net.ext_grid.__setitem__("x0x_max", 0.0), r"ext_grid\[0\]\.x0x_max has to be positive, or infinite")
    refused(lambda net: net.line.__setitem__("c0_nf_per_km", np.nan), r"line\[0\]\.c0_nf_per_km has no usable value")
    refused(lambda net: net.line.__setitem__("r0_ohm_per_km", np.nan), r"line\[0\]\.r0_ohm_per_km has no usable value")
    refused(lambda net: net.trafo.__setitem__("vector_group", None), r"trafo\[0\]\.vector_group has no usable value")
    refused(lambda net: net.trafo.__setitem__("vector_group", "Dyn11"), r"trafo\[0\]\.vector_group has to be one of")
    refused(lambda net: net.trafo.__setitem__("vector_group", "Yzn"), r"trafo\[0\] uses the vector group Yzn")
    refused(lambda net: net.trafo.__setitem__("vk0_percent", np.nan), r"trafo\[0\]\.vk0_percent has no usable value")
    refused(lambda net: net.trafo.__setitem__("vkr0_percent", 50.0), r"trafo\[0\]\.vkr0_percent exceeds vk0_percent")
    refused(lambda net: (net.trafo.__setitem__("vector_group", "YNyn"), net.trafo.__setitem__("si0_hv_partial", np.nan)),
            r"trafo\[0\]\.si0_hv_partial has no usable value")
    refused(lambda net: (net.trafo.__setitem__("vector_group", "Yyn"), net.trafo.__setitem__("mag0_percent", np.nan)),
            r"trafo\[0\]\.mag0_percent has no usable value")
    refused(three_winding, r"trafo3w\[0\] uses a three-winding transformer in a fault to earth")
    refused(lambda net: pp.create_impedance(net, 3, 6, 0.01, 0.02, 10.0), r"impedance\[0\] uses an impedance element in a fault to earth")
    # what a group does not use is not asked for, and a line-to-line fault asks for nothing of it
    net = earthed_grid()
    net.trafo["mag0_percent"] = np.nan
    net.trafo["si0_hv_partial"] = np.nan
    perunit.calc_sc(net, fault="1ph")
    net = grid()
    three_winding(net)
    perunit.calc_sc(net, fault="2ph")
