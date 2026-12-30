"""Power station units in ``perunit.calc_sc``: a generator and its transformer, corrected together for the highest currents.

IEC 60909-0:2016, 6.7, 7.2.2 and 7.2.3. The factors are worked by hand here; whole stations are held against dense matrices
(``decaying_faults.py``), which know nothing of the code, and against pandapower. The network of IEC TR 60909-4 with its two
units is in ``test_iec60909_4.py``.
"""

import copy
import math
import re
import warnings

import numpy as np
import pandapower as pp
import pandapower.shortcircuit as sc
import pandas as pd
import pytest
from decaying_faults import ByHand, unit_at
from test_sc_breaking import SOLVED, feeder, generator, line, motor

import perunit

SQRT3 = math.sqrt(3.0)
ZERO = {"x0x_max": 1.4, "r0x0_max": 0.1, "x0x_min": 1.4, "r0x0_min": 0.1}
# pandas, on what pandapower fills in where a transformer has no value for the columns of a unit
pytestmark = pytest.mark.filterwarnings("ignore::FutureWarning")


def table(net, name="res_bus_sc", **options):
    net = copy.deepcopy(net)
    perunit.calc_sc(net, **options)
    return net[name]


def quiet(net, name="res_bus_sc", **options):
    """The same without the warnings, which tests of their own are about."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        return table(net, name, **options)


def with_transformer(net, high, low, sn_mva=120.0, vn_hv_kv=121.0, vn_lv_kv=10.5, vk=12.0, vkr=0.3, **values):
    data = dict(
        vector_group="YNd", shift_degree=330.0, vk0_percent=0.9 * vk, vkr0_percent=vkr, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.5
    )
    return pp.create_transformer_from_parameters(
        net, high, low, sn_mva=sn_mva, vn_hv_kv=vn_hv_kv, vn_lv_kv=vn_lv_kv, vk_percent=vk, vkr_percent=vkr, pfe_kw=0.0, i0_percent=0.0, **{**data, **values}
    )


def station(oltc=False, pt_percent=None, pg_percent=None, **values):
    """A feeder at 110 kV (bus 0), a unit of 100 MVA with its generator at 10 kV (bus 1), its auxiliaries at 6 kV (bus 2)."""
    net = pp.create_empty_network(sn_mva=10.0)
    high, busbar, own = pp.create_bus(net, 110.0), pp.create_bus(net, 10.0), pp.create_bus(net, 6.0)
    feeder(5000.0)(net, high)
    net.ext_grid[list(ZERO)] = list(ZERO.values())
    trafo = with_transformer(net, high, busbar, oltc=oltc, pt_percent=math.nan if pt_percent is None else pt_percent)
    more = {} if pg_percent is None else {"pg_percent": pg_percent}
    generator(100.0, 0.16, 0.003, 10.5, power_station_trafo=trafo, **more, **values)(net, busbar)
    with_transformer(net, busbar, own, 8.0, 10.5, 6.3, 8.0, 0.6, vector_group="Dyn")
    return net


# --- the factors -----------------------------------------------------------------


@pytest.mark.parametrize("oltc", [True, False])
def test_the_factors_by_hand(oltc):
    """x"d = 0.16 and cos phi = 0.8 of 100 MVA at 10.5 kV, xT = sqrt(12^2 - 0.3^2) % = 0.119962 of 120 MVA, 121/10.5 kV, at a
    network of 110 kV: UnQ/UrG = 10.47619, UrTLV/UrTHV = 0.0867769.

    With an on-load tap changer K_S = 10.47619^2 * 0.0867769^2 * 1.1 / (1 + |0.16 - 0.119962| * 0.6) = 0.887765 and
    K_G,S = 1.1 / (1 + 0.16 * 0.6) = 1.003650. Without, for a voltage that is regulated within 5 % and a tap at 2.5 % in
    permanent use, K_SO = 10.47619 / 1.05 * 0.0867769 * 0.975 * 1.1 / 1.096 = 0.847237 and K_G,SO = 1.003650 / 1.05 = 0.955857.
    """
    net = station(oltc, pt_percent=2.5, pg_percent=5.0)
    x_t = math.sqrt(0.12**2 - 0.003**2)
    turns = 110.0 / 10.5 * 10.5 / 121.0
    if oltc:
        whole, alone = turns**2 * 1.1 / (1.0 + abs(0.16 - x_t) * 0.6), 1.1 / 1.096
        assert (whole, alone) == pytest.approx((0.887765, 1.003650), abs=1e-6)
    else:
        whole, alone = turns / 1.05 * 0.975 * 1.1 / 1.096, 1.1 / 1.096 / 1.05
        assert (whole, alone) == pytest.approx((0.847237, 0.955857), abs=1e-6)
    z_g = complex(0.003, 0.16 * 10.5**2 / 100.0)
    z_t = complex(0.003, x_t) * 10.5**2 / 120.0  # at 10.5 kV
    x_q = 1.1 * 110.0**2 / 5000.0 / math.hypot(1.0, 0.1)
    z_q = complex(0.1 * x_q, x_q)  # at 110 kV
    ratio = 121.0 / 10.5
    k_own = 0.95 * 1.1 / (1.0 + 0.6 * math.sqrt(0.08**2 - 0.006**2))
    z_own = k_own * complex(0.006, math.sqrt(0.08**2 - 0.006**2)) * 6.3**2 / 8.0  # at 6.3 kV
    parallel = lambda a, b: a * b / (a + b)  # noqa: E731
    seen = {
        0: parallel(z_q, whole * (z_g + z_t) * ratio**2),
        1: parallel(alone * z_g, z_t + z_q / ratio**2),
        2: z_own + parallel(whole * z_g, whole * z_t + z_q / ratio**2) * (6.3 / 10.5) ** 2,
    }
    volt = {0: 110.0, 1: 10.5, 2: 6.0}  # at the generator its rated voltage
    got = table(net)
    for bus, z in seen.items():
        assert got.ikss_ka[bus] == pytest.approx(1.1 * volt[bus] / SQRT3 / abs(z), rel=1e-12), bus
        assert complex(got.rk_ohm[bus], got.xk_ohm[bus]) == pytest.approx(z, rel=1e-12), bus
    # the power is that of the nominal voltage, as everywhere
    assert got.skss_mw.tolist() == pytest.approx((SQRT3 * net.bus.vn_kv * got.ikss_ka).tolist(), rel=1e-14)


def test_what_is_not_given_is_no_range():
    for oltc in (False, True):
        given = table(station(oltc, pt_percent=0.0, pg_percent=0.0))
        assert table(station(oltc)).equals(given)
        without = station(oltc)
        without.trafo = without.trafo.drop(columns=["pt_percent"] + ([] if oltc else ["oltc"]), errors="ignore")
        without.gen = without.gen.drop(columns=["pg_percent"], errors="ignore")
        assert table(without).equals(given)
    # the ranges are those of a unit without an on-load tap changer; at the generator p_G counts, p_T does not
    both = [table(station(True, pt_percent=pt, pg_percent=pg)) for pt, pg in ((0.0, 0.0), (5.0, 7.5))]
    assert both[0].equals(both[1])
    plain, taps, voltage = (table(station(False, pt_percent=pt, pg_percent=pg)).ikss_ka for pt, pg in ((0.0, 0.0), (5.0, 0.0), (0.0, 7.5)))
    assert taps[0] > plain[0] and taps[1] == pytest.approx(plain[1], rel=1e-14) and voltage[0] > plain[0] and voltage[1] > plain[1]


def test_the_name_is_enough_and_the_mark_changes_nothing():
    net = station()
    marked = copy.deepcopy(net)
    marked.trafo["power_station_unit"] = [True, False]
    assert table(marked).equals(table(net))
    # pandapower goes by the mark for K_T, and has K_T and K_SO both for a transformer that is named and not marked
    for case in (net, marked):
        sc.calc_sc(case, case="max")
    assert marked.res_bus_sc.ikss_ka.to_numpy() == pytest.approx(table(net).ikss_ka.to_numpy(), rel=1e-12)
    assert abs(net.res_bus_sc.ikss_ka[1] / marked.res_bus_sc.ikss_ka[1] - 1.0) > 1e-3


@pytest.mark.parametrize("dtype", ["Int64", "float64", "object"])
def test_the_name_in_every_type_pandas_has_for_it(dtype):
    net = station(True)
    generator(5.0, vn_kv=6.3)(net, 2)  # one that names no transformer
    net.gen["power_station_trafo"] = pd.array([0, pd.NA], dtype="Int64") if dtype == "Int64" else pd.Series([0, None], dtype=dtype)
    assert net.gen.power_station_trafo.isna().tolist() == [False, True]
    got = quiet(net).ikss_ka.to_numpy()
    assert got == pytest.approx([ByHand.at(net, bus).fault(bus, 0.1)["ikss"] for bus in range(3)], rel=1e-12)


# --- whole stations ----------------------------------------------------------------


def power_station(seed, cable=False):
    """Up to three buses at high voltage with a feeder; one to three units with one generator or two equal ones, some with
    auxiliaries and motors. With ``cable`` the generators are at the end of one, at a bus of their own."""
    rng = np.random.default_rng(seed)
    pick = lambda *values: values[int(rng.integers(len(values)))]  # noqa: E731
    between = lambda low, high: float(rng.uniform(low, high))  # noqa: E731
    net = pp.create_empty_network(sn_mva=pick(1.0, 10.0, 100.0))
    kv = pick(35.0, 110.0, 220.0)
    high = [pp.create_bus(net, kv) for _ in range(pick(1, 2, 3))]
    feeder(between(1000, 12000), between(0.05, 0.3))(net, high[0])
    net.ext_grid[list(ZERO)] = list(ZERO.values())
    ends = [(pick(*high[:k]), high[k]) for k in range(1, len(high))]
    if len(high) == 3 and rng.random() < 0.5:
        ends.append((high[0], high[2]))
    for a, b in ends:
        line(net, a, b, between(1, 30), between(0.05, 0.2), between(0.3, 0.42))
    for _ in range(pick(1, 2, 3)):
        level = pick(6.0, 10.0, 15.0, 20.0)
        busbar = pp.create_bus(net, level)
        machines, sn, rated = pick(1, 1, 1, 2), between(6, 300), level * pick(1.0, 1.05, 1.1)
        trafo = with_transformer(
            net, pick(*high), busbar, machines * sn * between(0.95, 1.3), kv * pick(1.0, 1.05, 1.1), level * pick(0.95, 1.0, 1.05),
            between(8, 17), between(0.2, 0.6), oltc=pick(True, False), pt_percent=pick(0.0, 2.5, 5.0), power_station_unit=True,
            xn_ohm=pick(0.0, 22.0),
        )  # fmt: skip
        at = busbar
        if cable:
            at = pp.create_bus(net, level)
            line(net, busbar, at, between(0.02, 0.3), 0.05, 0.09)
        xdss_pu, rdss_ohm, cos_phi, regulation = between(0.1, 0.25), between(0.001, 0.02) * rated**2 / sn, pick(0.8, 0.85, 0.9), pick(0.0, 5.0, 7.5)
        for _ in range(machines):
            generator(sn, xdss_pu, rdss_ohm, rated, cos_phi=cos_phi, pg_percent=regulation, power_station_trafo=trafo)(net, at)
        if rng.random() < 0.6:
            own_kv, supply = pick(6.0, 0.4), between(0.05, 0.12) * sn * machines
            own = pp.create_bus(net, own_kv)
            with_transformer(net, busbar, own, supply, level, own_kv * 1.05, between(6, 10), between(0.4, 1.0), vector_group="Dyn")
            for _ in range(pick(0, 1, 2)):
                motor(between(0.1, 0.4) * supply, between(4.5, 6.5), own_kv, pick(1, 2, 3))(net, own)
    return net


@pytest.mark.parametrize("cable", [False, True], ids=["at the transformer", "behind a cable"])
@pytest.mark.parametrize("seed", range(8))
def test_random_stations_against_dense_matrices(seed, cable):
    net = power_station(seed, cable)
    tmin_s = [0.02, 0.05, 0.10, 0.25][seed % 4]
    want = [ByHand.at(net, bus).fault(bus, tmin_s) for bus in net.bus.index]
    first = math.sqrt(2.0) * np.array([fault["ikss"] for fault in want])
    for topology in ("auto", "radial", "meshed"):
        got = quiet(net, ib=True, tmin_s=tmin_s, topology=topology)
        assert got.ikss_ka.to_numpy() == pytest.approx([fault["ikss"] for fault in want], rel=1e-9)
        assert got.ib_ka.to_numpy() == pytest.approx([fault["ib"][topology] for fault in want], rel=1e-9), topology
        missed = got.idc_ka.to_numpy() - [fault["idc"][topology] for fault in want]
        assert (np.abs(missed) < SOLVED * first).all(), topology
    units = [bus for bus in net.bus.index if unit_at(net, bus) is not None]
    for bus in (units[0], units[-1], int(np.random.default_rng(seed).choice(net.bus.index))):
        # one bus alone, with what every source gives
        solved = copy.deepcopy(net)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            perunit.calc_sc(solved, bus=bus, ip=True, ith=True, tk_s=0.5, ib=True, tmin_s=tmin_s, branch_results=True)
        alone = solved.res_bus_sc.loc[bus, ["ikss_ka", "ib_ka", "idc_ka"]].tolist()
        assert alone == pytest.approx(quiet(net, ib=True, tmin_s=tmin_s).loc[bus, ["ikss_ka", "ib_ka", "idc_ka"]].tolist(), rel=1e-9)
        peaks = ByHand.at(net, bus).peaks(bus, 0.5)[1]
        for source, fault in want[bus]["sources"].items():
            row, (factor, ith) = solved[f"res_{source[0]}_sc"].loc[source[1]], peaks[source]
            assert row.ib_ka == pytest.approx(fault["ib"], rel=1e-9), (bus, source)
            in_kv = net.bus.vn_kv[net[source[0]].bus[source[1]]] / net.bus.vn_kv[bus]  # the first peak at the level of the source
            assert row.idc_ka == pytest.approx(fault["idc"], abs=3.0 * SOLVED * max(1.0, 1.0 / in_kv) * first[bus]), (bus, source)
            assert (row.ip_ka, row.ith_ka) == pytest.approx((math.sqrt(2.0) * factor * row.ikss_ka, ith), rel=1e-6), (bus, source)


def test_the_random_stations_have_what_they_are_for():
    nets = [power_station(seed) for seed in range(8)]
    of_units = [net.trafo[net.trafo.index.isin(net.gen.power_station_trafo)] for net in nets]
    assert {bool(value) for units in of_units for value in units.oltc} == {True, False}
    assert max(int(net.gen.power_station_trafo.value_counts().max()) for net in nets) == 2
    assert max(len(units) for units in of_units) == 3 and sum(len(net.motor) for net in nets) >= 5


@pytest.mark.parametrize("fault", ["3ph", "2ph", "1ph"])
@pytest.mark.parametrize("seed", range(20, 28))
def test_random_stations_give_pandapowers_currents(seed, fault):
    net = power_station(seed)
    ways = [dict(ip=True, ith=True), dict(ip=True, topology="radial"), dict(ip=True, topology="meshed", kappa_method="B")]
    compared = 0
    for options in ways[:1] if fault == "1ph" else ways:
        got, solved = quiet(net, fault=fault, **options), copy.deepcopy(net)
        sc.calc_sc(solved, fault=fault, **options)
        buses = list(net.bus.index)
        if fault == "1ph":
            # at an unearthed generator pandapower has the impedance of the network for faults elsewhere, and no current either
            unearthed = [bus for bus in buses if unit_at(net, bus) is not None]
            assert got.ikss_ka[unearthed].eq(0.0).all() and solved.res_bus_sc.ikss_ka[unearthed].max() < 1e-3
            buses = [bus for bus in buses if bus not in unearthed and math.isfinite(got.rk0_ohm[bus])]
            # for a fault to earth pandapower has neither of the two
            solved.res_bus_sc = solved.res_bus_sc.drop(columns=["ip_ka", "ith_ka"])
        for column in solved.res_bus_sc.columns:
            assert got.loc[buses, column].to_numpy() == pytest.approx(solved.res_bus_sc.loc[buses, column].to_numpy(), rel=1e-9), (options, column)
            compared += len(buses)
    assert compared > 0


@pytest.mark.parametrize("fault", ["3ph", "2ph"])
def test_the_branches_carry_what_pandapower_says(fault):
    # for faults inside of a unit pandapower 3.5.6 stops with an internal error when it is asked for them
    for seed in (30, 31):
        net = power_station(seed)
        for bus in (bus for bus in net.bus.index if unit_at(net, bus) is None):
            ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                perunit.calc_sc(ours, bus=int(bus), fault=fault, branch_results=True)
            sc.calc_sc(theirs, bus=int(bus), fault=fault, branch_results=True)
            # for a line-to-line fault pandapower has the lines alone
            transformers = [("res_trafo_sc", "ikss_hv_ka"), ("res_trafo_sc", "ikss_lv_ka")] if fault == "3ph" else []
            for name, column in (*transformers, ("res_line_sc", "ikss_ka")):
                want = theirs[name][column].to_numpy()
                assert ours[name][column].to_numpy() == pytest.approx(want, rel=1e-9, abs=1e-9), (seed, bus, column)


# --- at the voltage of the generator --------------------------------------------------


def test_the_currents_meet_at_the_generator():
    """Kirchhoff's law at the fault: generator, transformer and auxiliaries bring together what it carries, the transformer
    without a factor what the network gives on its own."""
    net = station(True)
    motor(1.0, vn_kv=6.0)(net, 2)
    perunit.calc_sc(net, bus=1, branch_results=True)
    machine, unit = net.res_gen_sc.loc[0], net.res_trafo_sc.loc[0]
    phasor = lambda ka, degree: ka * np.exp(1j * math.radians(degree))  # noqa: E731
    into = phasor(machine.ikss_ka, machine.ikss_degree) - phasor(unit.ikss_lv_ka, unit.ikss_lv_degree)
    into -= phasor(net.res_trafo_sc.ikss_hv_ka[1], net.res_trafo_sc.ikss_hv_degree[1])
    assert abs(into) == pytest.approx(net.res_bus_sc.ikss_ka[1], rel=1e-9)
    k_gs, z_g = 1.1 / 1.096, complex(0.003, 0.16 * 10.5**2 / 100.0)
    assert machine.ikss_ka == pytest.approx(1.1 * 10.5 / SQRT3 / abs(k_gs * z_g), rel=1e-12)
    alone = copy.deepcopy(net)
    alone.gen["in_service"], alone.motor["in_service"] = False, False
    # the transformer of the unit has no factor either when its generator is out
    assert unit.ikss_lv_ka == pytest.approx(quiet(alone).ikss_ka[1] * 10.5 / 10.0, rel=1e-9)


def test_unbalanced_faults_at_the_generator():
    """The star point of the generator is earthed through 2 ohm, its own zero-sequence reactance is 0.06 ohm. The transformer is a
    delta on this side, so that nothing else is in the zero sequence: Z0 = K_G,SO j 0.06 + 3 * 2 ohm."""
    net = station(pg_percent=5.0)
    perunit.create_earthing(net, 0, "gen", x0_ohm=0.06, rn_ohm=2.0)
    z1 = complex(*table(net).loc[1, ["rk_ohm", "xk_ohm"]])
    z0 = 1.1 / 1.096 / 1.05 * 0.06j + 6.0
    volt = 1.1 * 10.5
    to_earth = table(net, fault="1ph").loc[1]
    assert complex(to_earth.rk0_ohm, to_earth.xk0_ohm) == pytest.approx(z0, rel=1e-12)
    assert complex(to_earth.rk_ohm, to_earth.xk_ohm) == pytest.approx(z1, rel=1e-12)
    assert to_earth.ikss_ka == pytest.approx(SQRT3 * volt / abs(2.0 * z1 + z0), rel=1e-12)
    assert table(net, fault="2ph").ikss_ka[1] == pytest.approx(volt / abs(2.0 * z1), rel=1e-12)
    assert table(net, fault="2ph-g").ikss_e_ka[1] == pytest.approx(SQRT3 * volt / abs(z1 + 2.0 * z0), rel=1e-12)
    # at 110 kV the earthed star point of the transformer: K_SO for its own impedance and nothing for what is in the neutral
    net.trafo.loc[0, "xn_ohm"] = 22.0
    whole = 110.0 / (10.5 * 1.05) * 10.5 / 121.0 * 1.1 / 1.096
    x_q = 1.1 * 110.0**2 / 5000.0 / math.hypot(1.0, 0.1)
    grid = complex(0.1 * 1.4 * x_q, 1.4 * x_q)
    unit = whole * complex(0.003, math.sqrt(0.108**2 - 0.003**2)) * 121.0**2 / 120.0 + 66.0j
    high = table(net, fault="1ph").loc[0]
    assert complex(high.rk0_ohm, high.xk0_ohm) == pytest.approx(grid * unit / (grid + unit), rel=1e-12)


# --- what is a unit -----------------------------------------------------------------------


def without_unit(net):
    """The same data without the names, and with it K_G and K_T."""
    net = copy.deepcopy(net)
    net.gen["power_station_trafo"], net.trafo["power_station_unit"] = np.nan, False
    return net


def test_equal_generators_on_one_transformer_are_one_unit():
    # two of 50 MVA are as one of 100 MVA; one of them is out: the other is a unit with the transformer still
    net, pair = station(True), station(True)
    pair.gen.loc[0, ["sn_mva", "rdss_ohm"]] = 50.0, 0.006
    generator(50.0, 0.16, 0.006, 10.5, power_station_trafo=0)(pair, 1)
    assert table(pair).ikss_ka.to_numpy() == pytest.approx(table(net).ikss_ka.to_numpy(), rel=1e-12)
    shares = table(pair, "res_gen_sc", bus=1, branch_results=True).ikss_ka
    assert shares.tolist() == pytest.approx([0.5 * table(net, "res_gen_sc", bus=1, branch_results=True).ikss_ka[0]] * 2, rel=1e-12)
    pair.gen.loc[1, "in_service"] = False
    alone = station(True)
    alone.gen.loc[0, ["sn_mva", "rdss_ohm"]] = 50.0, 0.006
    assert table(pair).ikss_ka.to_numpy() == pytest.approx(table(alone).ikss_ka.to_numpy(), rel=1e-12)


@pytest.mark.parametrize("how", ["generator breaker", "isolator at the generator", "low-voltage side", "transformer out"])
def test_a_generator_parted_from_its_transformer_is_one_on_its_own(how):
    """Then it has K_G, and the source at its busbar the nominal voltage. What the transformer still joins to the network has
    no factor for it all the same."""
    net = station(True)
    if how == "generator breaker":
        terminal = pp.create_bus(net, 10.0)
        net.gen.loc[0, "bus"] = terminal
        pp.create_switch(net, terminal, 1, "b", closed=False)
    elif how == "isolator at the generator":
        terminal = pp.create_bus(net, 10.0)
        net.gen.loc[0, "bus"] = terminal
        cable = line(net, terminal, 1, 0.1)
        pp.create_switch(net, terminal, cable, "l", closed=False)
    elif how == "transformer out":
        net.trafo.loc[0, "in_service"] = False
    else:
        pp.create_switch(net, 1, 0, "t", closed=False)
    got = table(net)
    at = net.gen.bus[0]
    z_g = 10.0 / 10.5 * 1.1 / 1.096 * complex(0.003, 0.16 * 10.5**2 / 100.0)
    assert complex(got.rk_ohm[at], got.xk_ohm[at]) == pytest.approx(z_g, rel=1e-12)
    assert got.ikss_ka[at] == pytest.approx(1.1 * 10.0 / SQRT3 / abs(z_g), rel=1e-12)
    assert got.ikss_ka[0] == pytest.approx(5000.0 / SQRT3 / 110.0, rel=1e-12)
    if at != 1:
        # the busbar is fed through the transformer alone
        x_q = 1.1 * 110.0**2 / 5000.0 / math.hypot(1.0, 0.1)
        z = complex(0.003, math.sqrt(0.12**2 - 0.003**2)) * 10.5**2 / 120.0 + complex(0.1 * x_q, x_q) * (10.5 / 121.0) ** 2
        assert got.ikss_ka[1] == pytest.approx(1.1 * 10.0 / SQRT3 / abs(z), rel=1e-12)


@pytest.mark.parametrize("how", ["breaker", "busbar out"])
def test_a_transformer_that_is_open_at_the_network_leaves_the_unit_what_it_is(how):
    """The generator runs on its own auxiliaries, at its rated voltage as before. PowerFactory has it so too
    (``test_against_powerfactory.py``)."""
    net = station(True)
    net.ext_grid["s_sc_min_mva"], net.ext_grid["rx_min"] = 3000.0, 0.1
    if how == "breaker":
        pp.create_switch(net, 0, 0, "t", closed=False)
    else:
        net.bus.loc[0, "in_service"] = False
    z_g, volt = complex(0.003, 0.16 * 10.5**2 / 100.0), 10.5 / SQRT3
    for case, factor, c in (("max", 1.1 / 1.096, 1.1), ("min", 1.0, 1.0)):
        got = table(net, case=case)
        assert complex(got.rk_ohm[1], got.xk_ohm[1]) == pytest.approx(factor * z_g, rel=1e-12)
        assert got.ikss_ka[1] == pytest.approx(c * volt / abs(factor * z_g), rel=1e-12)
    # behind the transformer for the auxiliaries the factor for faults elsewhere, as with the breaker closed
    whole = (110.0 / 121.0) ** 2 * 1.1 / (1.0 + abs(0.16 - math.sqrt(0.12**2 - 0.003**2)) * 0.6)
    x_own = math.sqrt(0.08**2 - 0.006**2)
    z_own = 0.95 * 1.1 / (1.0 + 0.6 * x_own) * complex(0.006, x_own) * 6.3**2 / 8.0
    got = table(net)
    assert complex(got.rk_ohm[2], got.xk_ohm[2]) == pytest.approx(z_own + whole * z_g * (6.3 / 10.5) ** 2, rel=1e-12)


def test_the_whole_voltage_level_of_the_generator_is_inside():
    # generator, reactor, cable, breaker and transformer: every bus of 10 kV has the network of a fault at the generator
    net = station(True)
    terminal, behind, far = (pp.create_bus(net, 10.0) for _ in range(3))
    net.gen.loc[0, "bus"] = terminal
    pp.create_impedance(net, terminal, behind, rft_pu=0.0002, xft_pu=0.003, sn_mva=10.0)
    pp.create_switch(net, behind, far, "b", closed=True)
    line(net, far, 1, 0.2)
    got = table(net)
    k_gs, z_g = 1.1 / 1.096, complex(0.003, 0.16 * 10.5**2 / 100.0)
    x_q = 1.1 * 110.0**2 / 5000.0 / math.hypot(1.0, 0.1)
    network = complex(0.003, math.sqrt(0.12**2 - 0.003**2)) * 10.5**2 / 120.0 + complex(0.1 * x_q, x_q) * (10.5 / 121.0) ** 2
    reactor, cable = complex(0.0002, 0.003) * 10.0, 0.2 * complex(0.12, 0.1)
    for bus, of_generator, of_network in ((terminal, 0.0, reactor + cable), (behind, reactor, cable), (far, reactor, cable), (1, reactor + cable, 0.0)):
        a, b = k_gs * z_g + of_generator, network + of_network
        assert got.ikss_ka[bus] == pytest.approx(1.1 * 10.5 / SQRT3 / abs(a * b / (a + b)), rel=1e-12), bus


def refused(change, message, **options):
    net = station(True)
    change(net)
    with pytest.raises(perunit.NetworkError, match=message):
        perunit.calc_sc(net, **options)


@pytest.mark.parametrize("case", ["max", "min"])
def test_generators_and_transformers_that_do_not_belong_together_are_refused(case):
    def name(value):
        return lambda net: net.gen.__setitem__("power_station_trafo", value)

    options = dict(case=case)
    minimum = lambda net: net.ext_grid.__setitem__(["s_sc_min_mva", "rx_min"], [3000.0, 0.1])  # noqa: E731

    def check(change, message):
        def both(net):
            minimum(net)
            change(net)

        refused(both, message, **options)

    check(name(7), r"gen\[0\]\.power_station_trafo is not the index of a transformer")
    check(name(0.5), r"gen\[0\]\.power_station_trafo is not the index of a transformer")
    # that for the auxiliaries has its high-voltage side at the generator
    check(name(1), r"gen\[0\]\.power_station_trafo names a transformer whose low-voltage side is not at the voltage of the generator")
    # another generator at the busbar: one that names none, one that names the same
    another = lambda *data, **values: lambda net: generator(*data, **values)(net, 1)  # noqa: E731
    check(another(20.0), r"gen\[1\]\.power_station_trafo does not name the transformer that another generator on the same busbar names")
    if case == "max":
        check(another(20.0, 0.2, power_station_trafo=0), r"gen\[1\]\.power_station_trafo .*other ratings")
    check(another(20.0, vn_kv=10.0, power_station_trafo=0), r"gen\[1\]\.power_station_trafo .*other ratings")

    def two_transformers(net):
        with_transformer(net, 0, 1)
        generator(100.0, 0.16, 0.003, 10.5, power_station_trafo=2)(net, 1)

    check(two_transformers, r"gen\[\d\]\.power_station_trafo .*a busbar with several transformers is one of the network")


def test_values_that_make_no_factor_are_refused():
    def without_changer(column, value, at="trafo"):
        def change(net):
            net.trafo["oltc"] = False
            net[at].loc[0, column] = value
        return change

    for value in (100.0, -100.0, 250.0, math.inf):
        refused(without_changer("pt_percent", value), r"trafo\[0\]\.pt_percent has to be the range of an off-load tap changer")
    refused(without_changer("pg_percent", -100.0, "gen"), r"gen\[0\]\.pg_percent")
    refused(without_changer("cos_phi", 1.2, "gen"), r"gen\[0\]\.cos_phi")
    refused(without_changer("cos_phi", math.nan, "gen"), r"gen\[0\]\.cos_phi")
    refused(without_changer("xdss_pu", math.nan, "gen"), r"gen\[0\]\.xdss_pu")
    # a range that no factor reads
    net = station(True)
    net.trafo["pt_percent"] = 250.0
    perunit.calc_sc(net)


# --- the warnings ----------------------------------------------------------------------------


def said(net, **options):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        perunit.calc_sc(copy.deepcopy(net), **options)
    return " | ".join(str(warning.message) for warning in caught if issubclass(warning.category, UserWarning))


def test_what_is_said_about_units():
    net = station(True)
    assert said(net) == ""
    # not named
    assert re.search(r"gen\[0\] with trafo\[0\]: nothing but the transformer .* Name the transformer in power_station_trafo", said(without_unit(net)))
    # another way to the network: a feeder at the busbar, a second transformer, one of three windings
    for other in (
        lambda net: feeder(200.0)(net, 1),
        lambda net: with_transformer(net, 0, 1),
        lambda net: pp.create_transformer3w_from_parameters(
            net, 0, pp.create_bus(net, 35.0), 1, 110.0, 35.0, 10.5, 60, 60, 60, 11.0, 11.0, 7.0, 0.3, 0.3, 0.3, 0.0, 0.0
        ),
    ):
        more = copy.deepcopy(net)
        other(more)
        assert re.search(r"gen\[0\] with trafo\[0\]: corrected as a power station unit .* another transformer to a higher voltage", said(more)), more
    # a transformer that is marked, beside a generator that does not name it
    marked = without_unit(net)
    marked.trafo["power_station_unit"] = [True, False]
    assert re.fullmatch(r"trafo\[0\]: power_station_unit is set, and the generator at the low-voltage side does not name [^|]*", said(marked))
    # nothing of it for the lowest currents, which have no factors
    for case in (net, more, marked):
        case.ext_grid["s_sc_min_mva"], case.ext_grid["rx_min"] = 3000.0, 0.1
        assert "power" not in said(case, case="min")
    # and only where a fault is asked for that it concerns
    island = pp.create_bus(marked, 10.0)
    feeder(100.0)(marked, island)
    assert said(marked, bus=island) == "" and said(marked, bus=2) != ""


def test_the_mark_alone_is_for_units_of_another_kind():
    """The transformer of a wind turbine or of photovoltaics: said to have no K_T, and no synchronous generator is there to name
    it. With the mark it is as it is, and nothing is said."""
    net = station()
    net.gen["in_service"], net.gen["power_station_trafo"] = False, np.nan
    pp.create_sgen(net, 1, 0.0, sn_mva=80.0, k=1.2, kappa=1.4)
    x_t = math.sqrt(0.12**2 - 0.003**2)
    x_q = 1.1 * 110.0**2 / 5000.0 / math.hypot(1.0, 0.1)
    z_q, z_t = complex(0.1 * x_q, x_q) * (10.5 / 121.0) ** 2, complex(0.003, x_t) * 10.5**2 / 120.0
    for mark, factor in ((False, 0.95 * 1.1 / (1.0 + 0.6 * x_t)), (True, 1.0)):
        net.trafo["power_station_unit"] = [mark, False]
        got = table(net).loc[1]
        assert complex(got.rk_ohm, got.xk_ohm) == pytest.approx(z_q + factor * z_t, rel=1e-12)
        assert got.ikss_ka == pytest.approx(1.1 * 10.0 / SQRT3 / abs(z_q + factor * z_t) + 1.2 * 80.0 / (SQRT3 * 10.0), rel=1e-12)
        assert said(net) == ""


def test_a_warning_about_buses_is_one_for_all_of_them():
    """The faults at the generator are those of a network of their own; what is said about them and the others is said once."""
    net = power_station(8)
    assert [unit_at(net, bus) is not None for bus in (0, 5)] == [False, True]
    assert re.fullmatch(r"at buses 0 and 5 the factor of the peak current .* method C", said(net, ip=True, topology="radial"))


# --- the lowest currents ---------------------------------------------------------------


@pytest.mark.parametrize("seed", range(4))
def test_the_lowest_currents_have_no_factors(seed):
    """All factors are 1. The equivalent voltage source at the generator is c_min times its rated voltage all the same."""
    net = power_station(seed)
    net.ext_grid["s_sc_min_mva"], net.ext_grid["rx_min"] = 0.5 * net.ext_grid.s_sc_max_mva, 0.12
    got = quiet(net, case="min", ip=True)
    plain = copy.deepcopy(net)
    plain.gen["power_station_trafo"], plain.trafo["power_station_unit"] = np.nan, False
    want = quiet(plain, case="min", ip=True)
    for bus in net.bus.index:
        k = unit_at(net, bus)
        rated = 1.0 if k is None else net.gen.vn_kv[net.gen.power_station_trafo == k].iloc[0] / net.bus.vn_kv[bus]
        assert got.loc[bus, ["ikss_ka", "ip_ka", "skss_mw"]].tolist() == pytest.approx((rated * want.loc[bus, ["ikss_ka", "ip_ka", "skss_mw"]]).tolist(), rel=1e-12)
        assert got.loc[bus, ["rk_ohm", "xk_ohm"]].tolist() == want.loc[bus, ["rk_ohm", "xk_ohm"]].tolist()


def test_the_correction_of_network_transformers_at_minimum_is_not_for_those_of_units():
    net = station()
    net.ext_grid["s_sc_min_mva"], net.ext_grid["rx_min"] = 3000.0, 0.1
    with_k_t, without = (table(net, case="min", kt_at_min=kt).ikss_ka for kt in (True, False))
    # behind the transformer for the auxiliaries it counts, at both sides of that of the unit it does not
    assert with_k_t[[0, 1]].tolist() == without[[0, 1]].tolist() and with_k_t[2] > 1.001 * without[2]


# --- c of the two voltages ----------------------------------------------------------------


def test_a_low_voltage_generator_with_a_tolerance_of_6_percent():
    """A diesel set of 2.5 MVA at 0.4 kV behind 0.4/10.5 kV. ``c_max`` is 1.05 at the generator and 1.1 at 10 kV: K_SO is meant for
    faults at 10 kV and takes the latter, so that c cancels there, K_G,SO the former. pandapower takes 1.05 for both, which
    raises the current at 10 kV by 1.1/1.05."""
    net = pp.create_empty_network(sn_mva=1.0)
    high, busbar = pp.create_bus(net, 10.0), pp.create_bus(net, 0.4)
    trafo = with_transformer(net, high, busbar, 2.5, 10.5, 0.4, 6.0, 0.8, vector_group="Dyn", power_station_unit=True, oltc=False, pt_percent=0.0)
    generator(2.5, 0.12, 0.0006, 0.4, power_station_trafo=trafo, pg_percent=0.0)(net, busbar)
    got = table(net, lv_tol_percent=6)
    z_g, own = complex(0.0006, 0.12 * 0.4**2 / 2.5), 1.0 + 0.12 * 0.6
    z_t = complex(0.008, math.sqrt(0.06**2 - 0.008**2)) * 0.4**2 / 2.5
    k_so = 10.0 / 0.4 * 0.4 / 10.5 * 1.1 / own
    assert got.ikss_ka[high] == pytest.approx(1.1 * 10.0 / SQRT3 / abs(k_so * (z_g + z_t) * (10.5 / 0.4) ** 2), rel=1e-12)
    assert got.ikss_ka[busbar] == pytest.approx(1.05 * 0.4 / SQRT3 / abs(1.05 / own * z_g), rel=1e-12)
    sc.calc_sc(net, lv_tol_percent=6)
    assert net.res_bus_sc.ikss_ka[high] == pytest.approx(got.ikss_ka[high] * 1.1 / 1.05, rel=1e-9)
    assert net.res_bus_sc.ikss_ka[busbar] == pytest.approx(got.ikss_ka[busbar], rel=1e-9)
