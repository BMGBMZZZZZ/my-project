"""The breaking current of a fault and its d.c. component: ``perunit.calc_sc(net, ib=True, tmin_s=...)``.

pandapower 3.5.6 has neither. Everything is worked by hand: the factors in the tests themselves, whole networks on
dense matrices and the exact transient of the network, which the d.c. component is (``decaying_faults.py``).
"""

import copy
import math
import re
import warnings

import numpy as np
import pandapower as pp
import pytest
from decaying_faults import ByHand, dc_left, factors, highest_peak, kappa, mu, q, split, transient
from pi_section import pi_section

import perunit

SQRT2, SQRT3 = math.sqrt(2.0), math.sqrt(3.0)
DELAYS = [0.02, 0.05, 0.10, 0.25]
# The exponential that the decay is solved with is one to 2.4e-8, for any share of the first peak.
SOLVED = 3e-8


def table(net, name="res_bus_sc", tmin_s=0.1, **options):
    net = copy.deepcopy(net)
    perunit.calc_sc(net, ib=True, tmin_s=tmin_s, **options)
    return net[name]


def bus_with(*sources, vn_kv=10.0):
    """One bus with ``sources``, each a function of the network and the bus."""
    net = pp.create_empty_network(sn_mva=10.0)
    bus = pp.create_bus(net, vn_kv)
    for source in sources:
        source(net, bus)
    return net


def feeder(s_sc_mva=300.0, rx=0.1):
    zero = dict(x0x_max=1.0, r0x0_max=0.1, x0x_min=1.0, r0x0_min=0.1)
    return lambda net, bus: pp.create_ext_grid(net, bus, s_sc_max_mva=s_sc_mva, rx_max=rx, s_sc_min_mva=s_sc_mva / 2.0, rx_min=rx, **zero)


def generator(sn_mva=12.0, xdss_pu=0.16, rdss_ohm=0.06, vn_kv=10.5, **values):
    data = dict(vn_kv=vn_kv, sn_mva=sn_mva, xdss_pu=xdss_pu, rdss_ohm=rdss_ohm, cos_phi=0.8)
    return lambda net, bus: pp.create_gen(net, bus, sn_mva / 2.0, **{**data, **values})


def motor(pn_mech_mw=2.0, lrc_pu=5.5, vn_kv=10.0, pole_pairs=None, **values):
    def create(net, bus):
        data = dict(vn_kv=vn_kv, efficiency_n_percent=96.0, cos_phi_n=0.88, lrc_pu=lrc_pu, rx=0.12)
        data.update(values)
        index = pp.create_motor(net, bus, pn_mech_mw, 0.88, **data)
        if pole_pairs is not None:
            net.motor.loc[index, "pole_pairs"] = pole_pairs
    return create


def line(net, a, b, km=1.0, r=0.12, x=0.1, **values):
    data = dict(r0_ohm_per_km=3.0 * r, x0_ohm_per_km=3.0 * x, c0_nf_per_km=0.0, endtemp_degree=80.0)
    return pp.create_line_from_parameters(net, a, b, km, r, x, 0.0, 1.0, **{**data, **values})


# --- the factors ----------------------------------------------------------------


@pytest.mark.parametrize("tmin_s", [*DELAYS, 0.03, 0.07, 0.18, 0.4, 3.0])
def test_the_decay_of_a_generator_by_hand(tmin_s):
    """A generator of 12 MVA, 10.5 kV with X"d = 0.16 on 10 kV, a fault at its terminals and one behind a cable.

    K_G = 10 / 10.5 * 1.1 / (1 + 0.16 * 0.6) = 0.95586, Z_GK = K_G (0.06 + j1.47) ohm, I"k = 4.5161 kA, 6.844 times
    the rated current of 0.6598 kA. After 0.1 s mu = 0.62 + 0.72 exp(-0.32 * 6.844) = 0.70057. Between the delays for
    which the standard has a curve the factor is linear, and from 0.25 s on it is that of the last.
    """
    net = bus_with(generator())
    far = pp.create_bus(net, 10.0)
    line(net, 0, far, 4.0)
    k_g = 10.0 / 10.5 * 1.1 / (1.0 + 0.16 * 0.6)
    z = k_g * complex(0.06, 0.16 * 10.5**2 / 12.0)
    rated = 12.0 / (SQRT3 * 10.5)
    got = table(net, tmin_s=tmin_s)
    for bus, seen in ((0, z), (far, z + 4.0 * complex(0.12, 0.1))):
        ikss = 1.1 * 10.0 / SQRT3 / abs(seen)
        ratio = ikss / rated
        assert ratio > 2.0
        a, b, c = {0.02: (0.84, 0.26, 0.26), 0.05: (0.71, 0.51, 0.30), 0.10: (0.62, 0.72, 0.32)}.get(tmin_s, (0.56, 0.94, 0.38))
        factor = mu(ratio, tmin_s) if tmin_s in (0.03, 0.07, 0.18) else a + b * math.exp(-c * ratio)
        assert got.ikss_ka[bus] == pytest.approx(ikss, rel=1e-12)
        assert got.ib_ka[bus] == pytest.approx(factor * ikss, rel=1e-12)
    if tmin_s == 0.1:
        assert got.loc[0, ["ikss_ka", "ib_ka"]].tolist() == pytest.approx([4.5161, 3.1638], abs=5e-5)
    if tmin_s == 0.07:  # 2/5 of the way from 0.05 s to 0.1 s
        near, late = (table(net, tmin_s=t).ib_ka[0] for t in (0.05, 0.10))
        assert got.ib_ka[0] == pytest.approx(0.6 * near + 0.4 * late, rel=1e-12)


def test_a_fault_far_from_a_generator_has_no_decay():
    # twice the rated current or less, and what a network feeder gives, whatever the delay
    net = bus_with(generator())
    far = pp.create_bus(net, 10.0)
    line(net, 0, far, 40.0)
    rated = 12.0 / (SQRT3 * 10.5)
    got = table(net, tmin_s=0.25)
    assert got.ikss_ka[far] < 2.0 * rated and got.ib_ka[far] == pytest.approx(got.ikss_ka[far], rel=1e-14)
    net = bus_with(feeder())
    assert table(net, tmin_s=0.25).ib_ka[0] == pytest.approx(table(net).ikss_ka[0], rel=1e-14)


@pytest.mark.parametrize("tmin_s", [*DELAYS, 0.07, 1.0])
@pytest.mark.parametrize("mw, pairs", [(2.0, 2), (5.0, 1), (0.16, 2), (0.05, 4)])
def test_the_decay_of_a_motor_by_hand(tmin_s, mw, pairs):
    """q by the rated active power per pair of poles; a column of perunit's own, ``net.motor.pole_pairs``, has these."""
    net = bus_with(feeder(), motor(mw, pole_pairs=pairs))
    got, by_grid = table(net, tmin_s=tmin_s), table(bus_with(feeder()), tmin_s=tmin_s)
    rated = mw / (0.96 * 0.88) / (SQRT3 * 10.0)
    ikss = 1.1 * 5.5 * rated  # the voltage factor and the locked-rotor current
    factor = mu(1.1 * 5.5, tmin_s) * q(mw / pairs, tmin_s)
    # q = 0.26 + 0.10 ln(0.0125) is below zero after 0.25 s: nothing is left of the current of a small motor
    assert 0.0 <= factor < 1.0 and (factor == 0.0) == (mw == 0.05 and tmin_s >= 0.25)
    # at one bus every source feeds the fault on its own: the magnitudes add
    assert got.ib_ka[0] == pytest.approx(by_grid.ikss_ka[0] + factor * ikss, rel=1e-12)
    assert table(net, "res_motor_sc", tmin_s, bus=0, branch_results=True).ib_ka[0] == pytest.approx(factor * ikss, rel=1e-12)


def test_a_motor_in_a_network_of_another_voltage_than_its_own():
    """A 6 kV motor at 6.3 kV: how far its current is above the rated one, by which it decays, goes by the rated voltage."""
    net = bus_with(feeder(), motor(2.0, vn_kv=6.0, pole_pairs=2), vn_kv=6.3)
    rated = 2.0 / (0.96 * 0.88) / (SQRT3 * 6.0)
    ratio = 1.1 * 6.3 / 6.0 * 5.5
    row = table(net, "res_motor_sc", bus=0, branch_results=True).loc[0]
    assert row.ikss_ka == pytest.approx(ratio * rated, rel=1e-12)
    assert row.ib_ka == pytest.approx(mu(ratio, 0.1) * q(1.0, 0.1) * ratio * rated, rel=1e-12)


@pytest.mark.parametrize("rounded", [np.float32(0.02), 0.12 - 0.1, 0.3 - 0.28], ids=["single precision", "0.12 - 0.1", "0.3 - 0.28"])
def test_a_delay_of_two_hundredths_of_a_second_may_be_rounded(rounded):
    """The first delay with factors. What arithmetic leaves a little below it is neither refused nor without a decay."""
    net = bus_with(feeder(), generator(), motor(pole_pairs=4))
    want = table(net, tmin_s=0.02).loc[0]
    assert float(rounded) < 0.02 and want.ib_ka < 0.98 * want.ikss_ka
    assert table(net, tmin_s=rounded).loc[0].tolist() == want.tolist()


def test_a_motor_whose_poles_are_not_given_has_one_pair():
    # the slowest decay: the breaking current cannot be too low for it
    ib = {pairs: table(bus_with(feeder(), motor(pole_pairs=pairs))).ib_ka[0] for pairs in (None, 1, 2, math.nan)}
    assert ib[None] == ib[1] == ib[math.nan] > ib[2]
    # one of two without the number
    net = bus_with(feeder(), motor(pole_pairs=2), motor())
    both = bus_with(feeder(), motor(pole_pairs=2), motor(pole_pairs=1))
    assert table(net).ib_ka[0] == table(both).ib_ka[0]


@pytest.mark.parametrize("pairs", [0, 0.5, -1, math.inf])
def test_a_number_of_poles_that_is_none_is_refused(pairs):
    net = bus_with(feeder(), motor(pole_pairs=pairs))
    with pytest.raises(perunit.NetworkError, match=r"motor\[0\].*pole_pairs.*1 or more"):
        table(net)
    perunit.calc_sc(net)  # not read for the other currents


def test_an_asynchronous_generator_decays_as_a_motor_and_a_doubly_fed_one_does_not():
    machine = dict(generator_type="async", lrc_pu=5.0, rx=0.2, current_source=False)
    net = bus_with(feeder(), lambda net, bus: pp.create_sgen(net, bus, 1.0, sn_mva=1.6, **machine))
    doubly_fed = dict(generator_type="async_doubly_fed", max_ik_ka=0.9, kappa=1.7, rx=0.1, current_source=False)
    pp.create_sgen(net, 0, 1.0, sn_mva=2.0, **doubly_fed)
    sources = table(net, "res_sgen_sc", bus=0, branch_results=True)
    # its rated power is known as an apparent one only, which is not less
    factor = mu(1.1 * 5.0, 0.1) * q(1.6, 0.1)
    assert sources.ib_ka[0] == pytest.approx(factor * sources.ikss_ka[0], rel=1e-12)
    assert sources.ikss_ka[0] / (1.6 / (SQRT3 * 10.0)) == pytest.approx(1.1 * 5.0, rel=1e-12)
    assert sources.ib_ka[1] == pytest.approx(sources.ikss_ka[1], rel=1e-12)


def test_converters_keep_their_current():
    # added by magnitude to what the machines have left, as to the initial current
    sources = (feeder(), generator())
    converter = 1.2 * 3.0 / (SQRT3 * 10.0)
    with_one = bus_with(*sources, lambda net, bus: pp.create_sgen(net, bus, 1.0, sn_mva=3.0, k=1.2))
    got, without = table(with_one), table(bus_with(*sources))
    assert got.ikss_ka[0] - without.ikss_ka[0] == pytest.approx(converter, rel=1e-9)
    assert got.ib_ka[0] - without.ib_ka[0] == pytest.approx(converter, rel=1e-9)
    # and they add nothing to the d.c. component
    assert got.idc_ka[0] == pytest.approx(without.idc_ka[0], rel=1e-12)
    assert table(with_one, "res_sgen_sc", bus=0, branch_results=True).ib_ka[0] == pytest.approx(converter, rel=1e-12)


@pytest.mark.parametrize("tmin_s", DELAYS)
def test_what_converters_drive_through_a_motor_does_not_decay(tmin_s):
    """A motor beside a feeder of 50 MVA and converters of 20 MVA at one busbar of 10 kV, a fault behind 0.6 km of line.

    All impedances have ``R/X`` = 0.1, so that all currents have one angle. The voltage at the fault drives 0.7478 kA
    through the motor, 5.471 times its rated current, and the converters 0.0295 kA the other way: 0.7183 kA. After
    0.25 s mu q = 0.17616 of the first is left and all of the second: 0.1022 kA, and not the 0.1284 kA that would be
    left of 0.7183 kA in a network without converters.
    """
    net = bus_with(feeder(50.0), motor(pole_pairs=2, rx=0.1), lambda net, bus: pp.create_sgen(net, bus, 1.0, sn_mva=20.0, k=1.2))
    line(net, 0, pp.create_bus(net, 10.0), km=0.6, r=0.03, x=0.3)
    rated_mva = 2.0 / (0.96 * 0.88)
    z_feeder, z_motor, z_line = 1.1 * 100.0 / 50.0, 100.0 / (5.5 * rated_mva), 0.6 * math.hypot(0.03, 0.3)
    behind = 1.0 / (1.0 / z_feeder + 1.0 / z_motor)
    by_the_voltage = 11.0 / SQRT3 / (behind + z_line) * behind / z_motor
    by_converters = 1.2 * 20.0 / (SQRT3 * 10.0) / (1.0 / behind + 1.0 / z_line) / z_motor
    left = mu(by_the_voltage / (rated_mva / (SQRT3 * 10.0)), tmin_s) * q(1.0, tmin_s)
    got = table(net, "res_motor_sc", tmin_s, bus=1, branch_results=True, ith=False)
    assert got.ikss_ka[0] == pytest.approx(by_the_voltage - by_converters, rel=1e-9)
    assert got.ib_ka[0] == pytest.approx(left * by_the_voltage - by_converters, rel=1e-9)


# --- one fault, several sources ---------------------------------------------------


def test_sources_with_their_own_way_to_the_fault_and_a_common_one():
    """Two generators. Each behind a cable of its own: the breaking currents add. Both behind one cable: what one gives less
    the other gives more, and the formula for meshed networks has the voltages across the reactances of the machines."""
    own = bus_with(generator())
    middle, other = pp.create_bus(own, 10.0), pp.create_bus(own, 10.0)
    generator(sn_mva=20.0, rdss_ohm=0.03)(own, other)
    line(own, 0, middle, 1.0)
    line(own, other, middle, 0.5)
    common = bus_with(generator(), generator(sn_mva=20.0, rdss_ohm=0.03))
    end = pp.create_bus(common, 10.0)
    line(common, 0, end, 1.0)
    for net, bus, by in ((own, middle, "radial"), (common, end, "meshed"), (common, 0, "radial"), (own, 0, "radial")):
        hand = ByHand(net).fault(bus, 0.1)
        assert hand["chosen"] == by
        assert abs(hand["ib"]["radial"] / hand["ib"]["meshed"] - 1.0) > 1e-4 and hand["ib"]["meshed"] < 0.99 * hand["ikss"]
        for topology in ("auto", "radial", "meshed"):
            got = table(net, topology=topology)
            assert got.ib_ka[bus] == pytest.approx(hand["ib"][topology], rel=1e-9)
            assert got.idc_ka[bus] == pytest.approx(hand["idc"][topology], abs=SOLVED * SQRT2 * hand["ikss"])


def test_the_impedance_of_the_fault_is_a_way_that_all_sources_have_in_common():
    # two sources at one bus: on their own through a bolted fault, by a common way through one with an arc
    net = bus_with(feeder(), generator())
    one = bus_with(generator())
    for z in (0j, 0.3 + 0j, 0.1 + 0.2j):
        hand, of_one = ByHand(net).fault(0, 0.05, z), ByHand(one).fault(0, 0.05, z)
        assert (hand["chosen"], of_one["chosen"]) == ("meshed" if z else "radial", "radial")
        for case, want in ((net, hand), (one, of_one)):
            got = table(case, tmin_s=0.05, r_fault_ohm=z.real, x_fault_ohm=z.imag)
            assert got.ib_ka[0] == pytest.approx(want["ib"]["auto"], rel=1e-9)
            assert got.idc_ka[0] == pytest.approx(want["idc"]["auto"], abs=SOLVED * SQRT2 * want["ikss"])


def test_neither_sum_is_more_than_the_initial_current():
    """The magnitudes of currents of unlike angles add to more than the current of the fault if little has decayed. And
    where a line of much resistance leads to a machine, the formula for common ways turns what it takes away so far that
    it adds to the current of the fault. By hand; ``ib_ka`` is ``ikss_ka`` then."""
    # a feeder of 100 MVA with R/X = 1 and a generator of 12 MVA at one busbar, after 0.02 s
    net = bus_with(feeder(100.0, rx=1.0), generator())
    k_g = 10.0 / 10.5 * 1.1 / (1.0 + 0.16 * 0.6)
    of_grid, of_generator = (1.1 * 10.0 / SQRT3 / z for z in (split(1.1, 1.0), k_g * complex(0.06, 0.16 * 10.5**2 / 12.0)))
    ikss = abs(of_grid + of_generator)
    added = abs(of_grid) + mu(abs(of_generator) / (12.0 / (SQRT3 * 10.5)), 0.02) * abs(of_generator)
    assert (ikss, added) == pytest.approx((9.5956, 9.7651), abs=5e-5)
    for topology in ("auto", "radial"):
        assert table(net, tmin_s=0.02, topology=topology).ib_ka[0] == pytest.approx(ikss, rel=1e-12)
    assert table(net, tmin_s=0.02, topology="meshed").ib_ka[0] < 0.96 * ikss
    # a feeder of 1.2 MVA and two motors of 100 kW, one pair of poles each, behind 340 m of 0.64 + j0.08 ohm/km, after 0.1 s
    net = bus_with(feeder(1.2, rx=0.15), vn_kv=0.4)
    far, power, u = pp.create_bus(net, 0.4), 0.1 / (0.95 * 0.85), 1.1 * 0.4 / SQRT3
    line(net, 0, far, 0.34, 0.64, 0.08)
    for _ in range(2):
        motor(0.1, 6.0, vn_kv=0.4, efficiency_n_percent=95.0, cos_phi_n=0.85, rx=0.42)(net, far)
    z = split(0.4**2 / (6.0 * power), 0.42)
    of_motor = u / (z / 2.0 + 0.34 * complex(0.64, 0.08)) / 2.0
    whole = u / split(1.1 * 0.4**2 / 1.2, 0.15) + 2.0 * of_motor
    keeps = mu(abs(of_motor) / (power / (SQRT3 * 0.4)), 0.1) * q(0.1, 0.1)
    formula = whole - 2.0 * (1j * z.imag * of_motor / u) * (1.0 - keeps) * of_motor
    assert (abs(whole), abs(formula)) == pytest.approx((2.3462, 2.3992), abs=5e-5)
    for topology in ("auto", "meshed"):
        assert table(net, topology=topology).ib_ka[0] == pytest.approx(abs(whole), rel=1e-12)
    assert table(net, topology="radial").ib_ka[0] < 0.9 * abs(whole)


def test_sources_in_another_part_of_the_network_have_no_say():
    net = bus_with(feeder(), generator())
    alone = {topology: table(net, topology=topology).loc[0].tolist() for topology in ("auto", "radial", "meshed")}
    other = pp.create_bus(net, 10.0)
    for source in (feeder(900.0, rx=0.7), generator(sn_mva=40.0, rdss_ohm=0.003), motor(pole_pairs=2)):
        source(net, other)
    for topology, want in alone.items():
        assert table(net, topology=topology).loc[0].tolist() == pytest.approx(want, rel=1e-12), topology
    generators = table(net, "res_gen_sc", bus=0, branch_results=True)
    assert generators.loc[1, ["ikss_ka", "ib_ka", "idc_ka"]].tolist() == [0.0, 0.0, 0.0] and generators.idc_ka[0] > 0.0


def random_station(seed):
    """A network feeder at 110 kV, a transformer, a 10 kV network with some loops, generators and motors."""
    rng = np.random.default_rng(seed)
    net = pp.create_empty_network(sn_mva=float(rng.choice([1.0, 10.0, 100.0])))
    hv = pp.create_bus(net, 110.0)
    mv = [pp.create_bus(net, 10.0) for _ in range(int(rng.integers(3, 8)))]
    pp.create_ext_grid(net, hv, s_sc_max_mva=float(rng.uniform(800, 6000)), rx_max=float(rng.uniform(0.05, 0.3)))
    pp.create_transformer_from_parameters(
        net, hv, mv[0], sn_mva=float(rng.uniform(16, 63)), vn_hv_kv=float(rng.choice([110.0, 115.0])), vn_lv_kv=float(rng.choice([10.0, 10.5])),
        vk_percent=float(rng.uniform(8, 16)), vkr_percent=float(rng.uniform(0.3, 0.8)), pfe_kw=0.0, i0_percent=0.0,
    )
    ends = [(mv[int(rng.integers(0, k))], mv[k]) for k in range(1, len(mv))]
    ends += [tuple(int(b) for b in rng.choice(mv, 2, replace=False)) for _ in range(int(rng.integers(0, 3)))]
    for a, b in ends:
        line(net, a, b, float(rng.uniform(0.1, 3)), float(rng.uniform(0.06, 0.3)), float(rng.uniform(0.08, 0.12)))
    for _ in range(int(rng.integers(1, 4))):
        rating = float(rng.uniform(3, 30))
        generator(rating, float(rng.uniform(0.1, 0.25)), 0.02 * 10.5**2 / rating * float(rng.uniform(0.2, 1.0)))(net, int(rng.choice(mv)))
    for _ in range(int(rng.integers(0, 5))):
        pairs = [None, 1, 2, 4][int(rng.integers(0, 4))]
        motor(float(rng.uniform(0.3, 6)), float(rng.uniform(4, 6.5)), pole_pairs=pairs)(net, int(rng.choice(mv)))
    return net


@pytest.mark.parametrize("seed", [*range(12), 140])  # 140: a hundredth of the largest way beside another in a loop
def test_random_networks_against_dense_matrices(seed):
    net = random_station(seed)
    tmin_s = [*DELAYS, 0.07, 0.6][seed % 6]
    hand = ByHand(net)
    want = [hand.fault(bus, tmin_s) for bus in range(len(net.bus))]
    peak = SQRT2 * np.array([fault["ikss"] for fault in want])
    for topology in ("auto", "radial", "meshed"):
        got = table(net, tmin_s=tmin_s, topology=topology)
        of = lambda current: np.array([fault[current][topology] for fault in want])  # noqa: B023, E731
        assert got.ib_ka.to_numpy() == pytest.approx(of("ib"), rel=1e-9), topology
        assert (np.abs(got.idc_ka.to_numpy() - of("idc")) < SOLVED * peak).all(), topology
    assert got.ikss_ka.to_numpy() == pytest.approx(peak / SQRT2, rel=1e-9)
    bus = int(np.random.default_rng(seed).integers(len(net.bus)))
    solved = copy.deepcopy(net)
    perunit.calc_sc(solved, bus=bus, ib=True, tmin_s=tmin_s, branch_results=True)
    for (element, index), fault in want[bus]["sources"].items():
        row = solved[f"res_{element}_sc"].loc[index]
        assert row.ib_ka == pytest.approx(fault["ib"], rel=1e-9), (element, index)
        # where others feed in on its way its share can be large at first in one loop of the network and small as a whole
        assert row.idc_ka == pytest.approx(fault["idc"], abs=3.0 * SOLVED * peak[bus]), (element, index)
    # one bus asked for or all of them, with or without the flows
    assert solved.res_bus_sc.ib_ka[bus] == pytest.approx(want[bus]["ib"]["auto"], rel=1e-9)
    assert solved.res_bus_sc.idc_ka[bus] == pytest.approx(table(net, tmin_s=tmin_s).idc_ka[bus], rel=1e-9, abs=1e-12 * peak[bus])


def test_the_random_networks_have_faults_of_both_kinds():
    kinds = [ByHand(net).fault(bus, 0.1)["chosen"] for net in map(random_station, range(12)) for bus in net.bus.index]
    assert 10 < kinds.count("meshed") < len(kinds) - 10


@pytest.mark.filterwarnings("ignore:.*power station unit")
def test_a_transformer_off_its_nominal_ratio_between_source_and_fault():
    """The current of a source at the fault is that of the voltage level there, whatever the ratio on the way."""
    net = bus_with(generator(vn_kv=6.3, sn_mva=20.0, rdss_ohm=0.01), vn_kv=6.0)
    hv = pp.create_bus(net, 35.0)
    pp.create_transformer_from_parameters(net, hv, 0, 25.0, 38.5, 6.3, 0.4, 8.0, 0.0, 0.0)
    feeder(500.0)(net, hv)
    hand = ByHand(net).fault(hv, 0.1)
    assert hand["chosen"] == "radial"
    got = table(net)
    assert got.ib_ka[hv] == pytest.approx(hand["ib"]["radial"], rel=1e-9)
    # by the ratio of 38.5/6.3: the generator behind the transformer, seen from 35 kV
    sources = {name: table(net, f"res_{name}_sc", bus=hv, branch_results=True).ib_ka[0] for name in ("ext_grid", "gen")}
    assert got.ib_ka[hv] == pytest.approx(sources["ext_grid"] + sources["gen"] * 6.3 / 38.5, rel=1e-9)


@pytest.mark.parametrize("cable_km", [0.0, 2.0])
def test_a_source_behind_unlike_transformers_in_parallel(cable_km):
    """Two ratios lead from the generator to the fault, so that neither tells what its current is there. But what the
    feeder does not give is the generator's. Before the fault a current flows around the two, which the method leaves out."""
    net = bus_with(generator(vn_kv=6.3, sn_mva=20.0, rdss_ohm=0.01), vn_kv=6.0)
    hv = pp.create_bus(net, 35.0)
    for hv_kv in (38.5, 35.0):
        pp.create_transformer_from_parameters(net, hv, 0, 25.0, hv_kv, 6.3, 0.4, 8.0, 0.0, 0.0)
    at = hv
    if cable_km:
        at = pp.create_bus(net, 35.0)
        line(net, at, hv, cable_km)
    feeder(500.0)(net, at)
    # at 35 kV: two impedances side by side, each corrected; the generator is behind them
    seen = split(1.1 * 35.0**2 / 500.0, 0.1) + cable_km * complex(0.12, 0.1)
    current = 1.1 * 35.0 / SQRT3 / seen
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        found = {topology: table(net, topology=topology).loc[hv] for topology in ("auto", "radial", "meshed")}
        sources = {name: table(net, f"res_{name}_sc", bus=hv, branch_results=True).loc[0] for name in ("gen", "ext_grid")}
    whole = 1.1 * 35.0 / SQRT3 / complex(found["auto"].rk_ohm, found["auto"].xk_ohm)
    keeps = sources["gen"].ib_ka / sources["gen"].ikss_ka
    assert 0.6 < keeps < 0.9 and sources["ext_grid"].ikss_ka == pytest.approx(abs(current), rel=1e-9)
    want = abs(current) + keeps * abs(whole - current)
    for topology in ("auto", "radial"):
        assert found[topology].ib_ka == pytest.approx(want, rel=1e-9)
    assert found["meshed"].ib_ka != pytest.approx(want, rel=1e-3)


@pytest.mark.filterwarnings("ignore")
def test_the_nominal_voltage_of_a_bus_on_the_way_is_only_a_name():
    """Behind the same two transformers are a generator and, at low voltage, motors, of which less is left. How their
    currents at the fault compare is known, whichever of the two ratios it is, and no matter what the bus of the motors
    is said to have: its nominal voltage is in no impedance."""
    found = {}
    for vn_kv in (0.36, 0.38, 0.4, 0.42):
        net = bus_with(generator(vn_kv=6.3, sn_mva=20.0, rdss_ohm=0.01), vn_kv=6.0)
        hv, low = pp.create_bus(net, 35.0), pp.create_bus(net, vn_kv)
        for hv_kv in (38.5, 35.0):
            pp.create_transformer_from_parameters(net, hv, 0, 25.0, hv_kv, 6.3, 0.4, 8.0, 0.0, 0.0)
        pp.create_transformer_from_parameters(net, 0, low, 8.0, 6.3, 0.4, 0.8, 6.0, 0.0, 0.0)
        motor(6.0, vn_kv=0.38, pole_pairs=2)(net, low)
        feeder(500.0)(net, hv)
        found[vn_kv] = table(net, topology="radial").loc[hv, ["ikss_ka", "ib_ka"]].tolist()
        assert 0.7 < found[vn_kv][1] / found[vn_kv][0] < 0.95
    for vn_kv in found:
        assert found[vn_kv] == pytest.approx(found[0.38], rel=1e-12), vn_kv


# --- the d.c. component -----------------------------------------------------------


@pytest.mark.parametrize("tmin_s", [0.02, 0.04, 0.1, 0.25, 0.5])
def test_the_dc_component_of_one_source_by_hand(tmin_s):
    """One way to the fault: ``sqrt(2) I"k exp(-2 pi f t R/X)``, with the resistance of the armature of the generator and not
    the fictitious one of the peak current, 0.07 of its reactance."""
    net = bus_with(generator())
    far = pp.create_bus(net, 10.0)
    line(net, 0, far, 2.0)
    k_g = 10.0 / 10.5 * 1.1 / (1.0 + 0.16 * 0.6)
    z = k_g * complex(0.06, 0.16 * 10.5**2 / 12.0)
    for f_hz in (50, 60):
        net.f_hz = f_hz
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            tables = [table(net, tmin_s=tmin_s, ip=True, topology=topology) for topology in ("auto", "radial", "meshed")]
        for bus, seen in ((0, z), (far, z + 2.0 * complex(0.12, 0.1))):
            first = SQRT2 * tables[0].ikss_ka[bus]
            want = first * math.exp(-2.0 * math.pi * f_hz * tmin_s * seen.real / seen.imag)
            assert [got.idc_ka[bus] for got in tables] == pytest.approx([want] * 3, abs=SOLVED * first)
            assert tables[2].idc_ka[bus] == pytest.approx(want, rel=1e-9)
        # the peak current has the other resistance beside it
        assert tables[0].ip_ka[0] == pytest.approx(SQRT2 * tables[0].ikss_ka[0] * (1.02 + 0.98 * math.exp(-3.0 * 0.07)), rel=1e-9)


@pytest.mark.parametrize("f_hz", [50, 60])
@pytest.mark.parametrize("cycles, frequency", [(1.2, 0.15), (2.4, 0.15), (2.5, 0.092), (4.9, 0.092), (5.0, 0.055), (12.4, 0.055), (40.0, 0.055)])
def test_the_equivalent_frequency_of_the_dc_component(f_hz, cycles, frequency):
    """Two sources that differ in R/X, taken as a meshed network: method C at the frequency the standard gives for ``f t``,
    not at that of the peak current. At an edge of two bands the lower frequency, which the longer decay goes with."""
    net = bus_with(feeder(rx=0.05), feeder(200.0, rx=2.0))
    net.f_hz = f_hz
    tmin_s = cycles / f_hz
    admittance = lambda ratio: sum(1.0 / complex(z.real, ratio * z.imag) for z in (split(1.1 * 100.0 / 300.0, 0.05), split(1.1 * 100.0 / 200.0, 2.0)))  # noqa: E731
    z = 1.0 / admittance(frequency)
    got = table(net, tmin_s=tmin_s, topology="meshed")
    want = SQRT2 * 1.1 * 10.0 / SQRT3 * abs(admittance(1.0)) * math.exp(-2.0 * math.pi * cycles * z.real / z.imag * frequency)
    assert got.idc_ka[0] == pytest.approx(want, rel=1e-9)


def test_method_c_against_the_exact_transient():
    """The decay is a sum of exponentials, one for every time constant of the network. Method C, which takes one for all,
    misses the exact d.c. component by up to a third of the first peak, mostly to the safe side."""
    missed = []
    for seed in range(20):
        net = random_station(seed)
        hand = ByHand(net)
        for tmin_s in (0.05, 0.1):
            got = table(net, tmin_s=tmin_s, topology="meshed")
            missed += [(got.idc_ka[bus] - hand.dc(bus, tmin_s)[0]) / (SQRT2 * got.ikss_ka[bus]) for bus in range(len(net.bus))]
    assert -0.05 < min(missed) < -0.005 and 0.1 < max(missed) < 0.35


def test_a_reactor_with_a_cable_beside_it():
    """The only source, but no single time constant: after 0.1 s what is left is the d.c. component of the reactor, which the
    ratio R/X of both together, 0.40, would have gone within 0.02 s."""
    net = bus_with(feeder(500.0, rx=0.05))
    far = pp.create_bus(net, 10.0)
    line(net, 0, far, 2.0, 0.32, 0.109)
    pp.create_impedance(net, 0, far, 0.001, 0.05, sn_mva=10.0)
    for tmin_s, left in ((0.02, 10.2846), (0.05, 7.8166), (0.1, 4.9478)):
        got = table(net, tmin_s=tmin_s).loc[far]
        assert got.idc_ka == pytest.approx(left, abs=5e-5)
    # two loops of resistances and inductances by hand: the current of the reactor and that of the cable
    ohm = [1.1 * 100.0 / 500.0 * split(1.0, 0.05), 10.0 * complex(0.001, 0.05), 2.0 * complex(0.32, 0.109)]
    r, x = (np.array([[part(ohm[0] + ohm[1]), part(ohm[0])], [part(ohm[0]), part(ohm[0] + ohm[2])]]) for part in (np.real, np.imag))
    decay = np.linalg.solve(x, -r)
    lam, w = np.linalg.eig(decay)
    steady = np.linalg.solve(r + 1j * x, np.ones(2) * 1.1 * 10.0 / SQRT3)
    left = w @ np.diag(np.exp(2.0 * math.pi * 50.0 * 0.1 * lam)) @ np.linalg.inv(w) @ steady
    assert got.idc_ka == pytest.approx(SQRT2 * abs(left.sum()), abs=SOLVED * SQRT2 * got.ikss_ka)


@pytest.mark.parametrize("tmin_s", [0.05, 0.1])
def test_what_is_next_to_nothing_changes_nothing(tmin_s):
    """A motor of 1 W, a millimetre of line and an arc of a nano-ohm made of two sources with ways of their own ones by a
    common way, and what was left of the fault jumped by per cents."""
    def station(*, short=None, small=False, more=False):
        net = bus_with(feeder(), generator())
        at = 0
        if short is not None:
            at = pp.create_bus(net, 10.0)
            line(net, 0, at, short)
        if small:
            motor(1e-6)(net, at)
        if more:
            motor(1e-6)(net, pp.create_bus(net, 10.0))
            line(net, at, len(net.bus) - 1, 1.0)
        return net, at

    plain = table(*station()[:1], tmin_s=tmin_s).loc[0]
    assert plain.ib_ka == pytest.approx(ByHand(station()[0]).fault(0, tmin_s)["ib"]["radial"], rel=1e-9)
    for case in (dict(short=1e-6), dict(small=True), dict(more=True), dict(short=1e-6, small=True, more=True)):
        net, at = station(**case)
        got = table(net, tmin_s=tmin_s).loc[at]
        assert (got.ib_ka, got.idc_ka) == pytest.approx((plain.ib_ka, plain.idc_ka), rel=1e-4), case
    got = table(station()[0], tmin_s=tmin_s, r_fault_ohm=1e-9).loc[0]
    assert (got.ib_ka, got.idc_ka) == pytest.approx((plain.ib_ka, plain.idc_ka), rel=1e-6)


def test_unlike_transformers_elsewhere_have_no_say():
    """A loop that no source has on its way to the fault. It draws a little, as the method leaves out what flows around it
    without a fault; the currents of the sources are known all the same, and they add up as without it."""
    net = bus_with(feeder(), generator())
    away = pp.create_bus(net, 35.0)
    for hv_kv in (38.5, 35.0):
        pp.create_transformer_from_parameters(net, away, 0, 25.0, hv_kv, 10.5, 0.4, 8.0, 0.0, 0.0)
    got = {topology: table(net, topology=topology).loc[0] for topology in ("auto", "radial", "meshed")}
    sources = [table(net, f"res_{name}_sc", bus=0, branch_results=True).loc[0] for name in ("ext_grid", "gen")]
    want = sum(row.ib_ka for row in sources)
    assert got["auto"].ib_ka == got["radial"].ib_ka == pytest.approx(want, rel=1e-9)
    assert abs(got["meshed"].ib_ka / want - 1.0) > 1e-3 and want < 0.95 * got["auto"].ikss_ka
    assert got["auto"].idc_ka == pytest.approx(sum(row.idc_ka for row in sources), rel=2e-2)


# --- the sources ----------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(6))
def test_the_peak_and_the_heat_of_every_source_on_dense_matrices(seed):
    net = random_station(seed)
    hand = ByHand(net)
    for bus, z_ohm in ((seed % len(net.bus), 0j), (0, 0j), (len(net.bus) - 1, complex(0.05, 0.1)), (0, 0.05j)):
        got = copy.deepcopy(net)
        perunit.calc_sc(got, bus=bus, ip=True, ith=True, tk_s=0.4, branch_results=True, r_fault_ohm=z_ohm.real, x_fault_ohm=z_ohm.imag)
        (factor, ith), of_sources = hand.peaks(bus, 0.4, z_ohm)
        row = got.res_bus_sc.loc[bus]
        assert (row.ip_ka, row.ith_ka) == pytest.approx((SQRT2 * factor * row.ikss_ka, ith), rel=1e-9)
        for (element, index), ((factor, ith), solved) in of_sources.items():
            row = got[f"res_{element}_sc"].loc[index]
            assert row.ip_ka == pytest.approx(SQRT2 * factor * row.ikss_ka, rel=solved[0]), (element, index)
            assert row.ith_ka == pytest.approx(ith, rel=solved[1]), (element, index)


def test_the_peak_and_the_heat_of_every_source_against_the_exact_transient():
    """The standard's factors for the loop that has the same peak and makes the same heat meet every source, at the fault or
    elsewhere, within two per cent at the peak; the thermal current is not too low by more than one, and too high by up to
    five after 0.1 s and little more than one from 0.5 s on, since ``m`` does not count that the d.c. component is against the
    alternating current at first. The factor of the whole fault misses single sources by a quarter, to both sides."""
    peaks, of_the_fault, heats = [], [], {0.1: [], 0.5: []}
    for seed in range(12):
        net = random_station(seed)
        hand = ByHand(net)
        bus = int(np.random.default_rng(seed).integers(len(net.bus)))
        for tk_s, errors in heats.items():
            perunit.calc_sc(net, bus=bus, ip=True, ith=True, tk_s=tk_s, branch_results=True)
            factor = net.res_bus_sc.ip_ka[bus] / net.res_bus_sc.ikss_ka[bus]
            for (element, index), (peak, heat) in hand.exact_peaks(bus, tk_s)[1].items():
                row = net[f"res_{element}_sc"].loc[index]
                peaks.append(row.ip_ka / (SQRT2 * peak * row.ikss_ka) - 1.0)
                of_the_fault.append(factor / (SQRT2 * peak) - 1.0)
                errors.append(row.ith_ka / (heat * row.ikss_ka) - 1.0)
    within = lambda errors, low, high: len(errors) >= 50 and low < min(errors) and max(errors) < high  # noqa: E731
    assert within(peaks, -0.005, 0.02)
    assert min(of_the_fault) < -0.25 and max(of_the_fault) > 0.25
    assert within(heats[0.1], -0.01, 0.05) and within(heats[0.5], -0.005, 0.015)


def two_feeders(second, tie, way, r_over_x=0.1):
    """10 kV: a feeder of 300 MVA whose ``R/X`` is 0.1 at bus 0, another one, ``second = (MVA, R/X)``, at bus 1, a line ``tie``
    between them and a line ``way`` from bus 1 to bus 2, both in ohm."""
    net = pp.create_empty_network(sn_mva=1.0)
    a, b, c = (pp.create_bus(net, 10.0) for _ in range(3))
    feeder(300.0, r_over_x)(net, a)
    feeder(*second)(net, b)
    line(net, a, b, 1.0, tie.real, tie.imag)
    line(net, b, c, 1.0, way.real, way.imag)
    return net


@pytest.mark.parametrize(
    "station, ikss, exact",
    [
        (((1000.0, 1.5), 0.02 + 0.4j, 0.02 + 0.4j), 1.7557, {0.1: 3.4850, 0.5: 2.2192}),
        (((300.0, 1.5), 0.02 + 1.5j, 0.2 + 0.4j), 1.4599, {0.1: 1.8341, 0.5: 1.5420}),
    ],
    ids=["grows at first", "is partly gone at once"],
)
def test_the_heat_of_a_source_whose_dc_component_has_two_parts(station, ikss, exact):
    """What is left of a d.c. component at one instant does not tell its heat. The feeder at bus 0 has a sixth of the fault at
    bus 2; the other one, more resistive, is nearer. In the first station the d.c. component of the first feeder grows to 1.8
    times its alternating current within the first period, in the second a part of it is soon gone. The exact values are
    from the two loops in steps of 2 us."""
    net = two_feeders(*station)
    hand = ByHand(net)
    for tk_s, ith in exact.items():
        perunit.calc_sc(net, bus=2, ith=True, tk_s=tk_s, branch_results=True)
        row = net.res_ext_grid_sc.loc[0]
        assert row.ikss_ka == pytest.approx(ikss, abs=5e-5)
        assert hand.exact_peaks(2, tk_s)[1]["ext_grid", 0][1] * ikss == pytest.approx(ith, abs=2e-4)
        assert -0.005 < row.ith_ka / ith - 1.0 < 0.02


@pytest.mark.parametrize(
    "tie, ip",
    [(4.43 + 1.0j, (0.3224, 3.6042)), (8.68 + 1.2j, (0.1467, 1.9754)), (7.6 + 0.53j, (0.2600, 2.2757))],
    ids=["70 mm2 of aluminium", "35 mm2 of aluminium", "R/X of 14"],
)
def test_the_peak_of_a_source_that_is_over_in_a_millisecond(tie, ip):
    """Two feeders of 300 MVA in a ring of cable, 10 km of it between them and 5 km to the fault. At first the inductances
    share out the current of the fault, and soon the resistances do: the feeder behind the long cable has its peak after 1.2,
    0.7 and 0.5 ms, the other one after 6. The exact values are from the two loops in steps of 1 us."""
    net = two_feeders((300.0, 0.1), tie, tie / 2.0)
    perunit.calc_sc(net, bus=2, ip=True, branch_results=True)
    rows = net.res_ext_grid_sc
    exact = ByHand(net).exact_peaks(2, 0.1)[1]
    for k in (0, 1):
        assert SQRT2 * exact["ext_grid", k][0] * rows.ikss_ka[k] == pytest.approx(ip[k], abs=1.5e-4)
        assert -0.005 < rows.ip_ka[k] / ip[k] - 1.0 < 0.02


def test_the_peaks_of_two_feeders_in_a_ring_of_any_cable():
    rng = np.random.default_rng(0)
    early, errors = 0, []
    for _ in range(60):
        cable = lambda: complex(1.0, 1.0 / 10.0 ** rng.uniform(-1.0, 1.3)) * 10.0 ** rng.uniform(-1.0, 1.0)  # noqa: E731
        net = two_feeders((10.0 ** rng.uniform(2.0, 3.0), 10.0 ** rng.uniform(-2.0, 0.0)), cable(), cable())
        hand = ByHand(net)
        perunit.calc_sc(net, bus=2, ip=True, branch_results=True)
        lam, _, parts = hand.transient(2, for_peak=True)
        for k, row in net.res_ext_grid_sc.iterrows():
            peak = highest_peak(lam, parts["ext_grid", k])
            early += highest_peak(lam, parts["ext_grid", k], turns=1 / 8) > 0.999 * peak
            errors.append(row.ip_ka / (SQRT2 * peak * row.ikss_ka) - 1.0)
    # a good part of them has its peak within the first eighth of a turn
    assert early >= 5, early
    assert -0.01 < min(errors) and max(errors) < 0.025


@pytest.mark.parametrize("what", ["an island", "a dead end", "an idle transformer"])
def test_what_carries_no_current_changes_no_source(what):
    """An element without resistance that no current of the fault flows through: what a source feeds in does not know of it."""
    net = two_feeders((1000.0, 1.0), 0.012 + 0.4j, 0.1 + 0.4j)
    more = copy.deepcopy(net)
    if what == "an island":
        feeder(5000.0, 0.0)(more, pp.create_bus(more, 110.0))
    elif what == "a dead end":
        line(more, 0, pp.create_bus(more, 10.0), 1.0, 0.0, 0.4)
    else:
        pp.create_transformer_from_parameters(more, 0, pp.create_bus(more, 0.4), 0.4, 10.0, 0.4, 0.0, 4.0, 0.0, 0.0)
    for tk_s in (0.1, 3.0):
        for case in (net, more):
            perunit.calc_sc(case, bus=2, ip=True, ith=True, tk_s=tk_s, branch_results=True)
        columns = ["ikss_ka", "ip_ka", "ith_ka"]
        assert more.res_ext_grid_sc[columns].to_numpy()[:2] == pytest.approx(net.res_ext_grid_sc[columns].to_numpy(), rel=1e-9)
    # after three seconds next to nothing of a d.c. component is in the heat
    assert net.res_ext_grid_sc.ith_ka[0] < 1.02 * net.res_ext_grid_sc.ikss_ka[0]


def test_the_peak_of_a_source_does_not_depend_on_the_duration_of_the_fault():
    net = random_station(1)
    row = lambda **options: table(net, "res_ext_grid_sc", bus=0, branch_results=True, **options).loc[0]  # noqa: E731
    peaks = {row(ip=True).ip_ka} | {row(ip=True, ith=True, tk_s=tk_s).ip_ka for tk_s in (0.05, 0.1, 1.0, 5.0)}
    assert len(peaks) == 1
    assert row(ith=True, tk_s=0.2).ith_ka == row(ip=True, ith=True, tk_s=0.2).ith_ka


@pytest.mark.parametrize("bus", [0, 1, 2])
@pytest.mark.parametrize("degree", [0.0, 30.0, -50.0])
def test_the_dc_component_of_every_source_beside_a_phase_shifter(degree, bus):
    """A feeder and a generator, a cable between them and a phase shifter beside it, a reactor behind. The angle turns what a
    source has of a fault, so that this is not the conjugate at the conjugate frequency."""
    net = pp.create_empty_network(sn_mva=10.0)
    a, b, c = (pp.create_bus(net, 20.0) for _ in range(3))
    feeder(300.0, 0.3)(net, a)
    generator(15.0, 0.2, 0.02, 20.0)(net, b)
    line(net, a, b, 2.0, 0.2, 0.12)
    pi_section(net, a, b, 0.002, 0.1, 0.0, 1.0, degree, 40.0)
    line(net, b, c, 1.0, 0.02, 0.4)
    z_grid, z_gen = split(1.1 * 400.0 / 300.0, 0.3), 1.1 / 1.12 * complex(0.02, 0.2 * 400.0 / 15.0)
    ways = [
        (a, b, 2.0 * complex(0.2, 0.12), 1.0), (a, b, 10.0 * complex(0.002, 0.1), np.exp(1j * np.deg2rad(degree))),
        (b, c, complex(0.02, 0.4), 1.0), (None, a, z_grid, 1.0), (None, b, z_gen, 1.0),
    ]  # fmt: skip
    fault = (bus, None, 0j, 1.0)
    for tmin_s in (0.02, 0.06, 0.2):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            perunit.calc_sc(net, bus=bus, ib=True, tmin_s=tmin_s, branch_results=True)
        lam, parts = transient(3, [*ways, fault])
        for row, part in ((net.res_bus_sc.loc[bus], parts[-1]), (net.res_ext_grid_sc.loc[0], parts[-3]), (net.res_gen_sc.loc[0], parts[-2])):
            assert row.ikss_ka == pytest.approx(1.1 * 20.0 / SQRT3 * abs(part.sum()), rel=1e-9)
            left = SQRT2 * row.ikss_ka * dc_left(lam, part, 2.0 * math.pi * 50.0 * tmin_s)
            assert row.idc_ka == pytest.approx(left, abs=2.0 * SOLVED * SQRT2 * net.res_bus_sc.ikss_ka[bus])
    # the peak and the heat go by the whole course of it, with the resistance that the generator has for them
    perunit.calc_sc(net, bus=bus, ip=True, ith=True, tk_s=0.2, branch_results=True)
    ways[-1] = (None, b, complex(0.07 * z_gen.imag, z_gen.imag), 1.0)
    lam, parts = transient(3, [*ways, fault])
    for row, part in ((net.res_ext_grid_sc.loc[0], parts[-3]), (net.res_gen_sc.loc[0], parts[-2])):
        factor, m = factors(lam, part, 50.0, 0.2)
        assert row.ip_ka == pytest.approx(SQRT2 * factor * row.ikss_ka, rel=5e-4)
        assert row.ith_ka == pytest.approx(math.sqrt(1.0 + m) * row.ikss_ka, rel=1e-3)


def test_a_source_at_the_fault_is_named_whether_its_current_is_written_or_not():
    """The warning about a source at the bus of the fault goes by its d.c. component also where no currents of sources are asked
    for. Beside it is a feeder that lets the fault have zeros, and between the bus and the fault an impedance."""
    named = lambda found: sorted({m for w in found for m in re.findall(r"(?:gen|ext_grid)\[0\] in a fault", str(w.message))})  # noqa: E731
    both = 0
    for x_fault_ohm in (0.0, 0.1, 0.4, 1.0):
        for tmin_s in (0.03, 0.05, 0.08):
            found = []
            for branch_results in (False, True):
                net = bus_with(feeder(400.0, 0.4), generator(40.0, 0.15, 0.004))
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    perunit.calc_sc(net, bus=0, ib=True, tmin_s=tmin_s, x_fault_ohm=x_fault_ohm, r_fault_ohm=0.02, branch_results=branch_results)
                found.append(named(caught))
                if branch_results:
                    of_generator = net.res_gen_sc.loc[0]
                    assert (of_generator.idc_ka > SQRT2 * of_generator.ib_ka) == ("gen[0] in a fault" in named(caught))
            assert found[0] == found[1], (x_fault_ohm, tmin_s)
            both += len(found[0])
    assert 3 <= both < 12


def test_a_generator_whose_breaker_finds_no_zero_while_the_fault_has_one():
    """A unit of 125 MVA, a fault at its terminals. The network behind the transformer feeds more, with less d.c. component,
    and the current of the fault has zeros after 0.05 s. The breaker of the generator carries that of the generator alone."""
    net = pp.create_empty_network(sn_mva=100.0)
    high, at = pp.create_bus(net, 110.0), pp.create_bus(net, 13.8)
    feeder(8000.0)(net, high)
    trafo = pp.create_transformer_from_parameters(
        net, high, at, 1.05 * 125.0, 121.0, 13.8, 0.25, 14.0, 0.0, 0.0, vector_group="YNd", shift_degree=330.0, oltc=False
    )
    resistance, reactance = 0.0015 * 13.8**2 / 125.0, 0.15 * 13.8**2 / 125.0
    generator(125.0, 0.15, resistance, 13.8, cos_phi=0.85, power_station_trafo=trafo)(net, at)
    with pytest.warns(UserWarning, match=r"gen\[0\] in a fault at bus 1: 0\.05 s after .*generator circuit breaker.*no zero") as found:
        table(net, tmin_s=0.05)
    assert len(found) == 1
    with pytest.warns(UserWarning, match="generator circuit breaker"):
        solved = copy.deepcopy(net)
        perunit.calc_sc(solved, bus=at, ip=True, ib=True, tmin_s=0.05, branch_results=True)
    of_fault, of_generator = solved.res_bus_sc.loc[at], solved.res_gen_sc.loc[0]
    assert of_fault.idc_ka < SQRT2 * of_fault.ib_ka
    # its own circuit: its resistance and its reactance, whatever the network does
    decay = math.exp(-2.0 * math.pi * 50.0 * 0.05 * resistance / reactance)
    assert of_generator.idc_ka == pytest.approx(SQRT2 * of_generator.ikss_ka * decay, rel=1e-6)
    assert of_generator.idc_ka > 1.1 * SQRT2 * of_generator.ib_ka
    assert of_generator.ip_ka == pytest.approx(SQRT2 * of_generator.ikss_ka * kappa(0.05), rel=1e-7)
    # the breaker of the transformer carries what the network gives, which has its zeros
    of_grid = solved.res_ext_grid_sc.loc[0]
    assert of_grid.idc_ka < SQRT2 * of_grid.ib_ka


def test_a_small_motor_whose_current_is_gone_is_not_worth_a_warning():
    # q = 0 after 0.25 s: nothing is left of its symmetrical current, and next to nothing of the d.c. component
    net = bus_with(feeder(), motor(0.05, pole_pairs=4))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        got = table(net, "res_motor_sc", tmin_s=0.25, bus=0, branch_results=True).loc[0]
    assert got.ib_ka == 0.0 and 0.0 < got.idc_ka < 1e-3 * got.ikss_ka


# --- unbalanced faults --------------------------------------------------------------


@pytest.mark.parametrize("fault", ["1ph", "2ph", "2ph-g"])
def test_an_unbalanced_fault_does_not_decay(fault):
    # the standard neglects the decay of the flux there (9.2); the d.c. component has the ratio R/X of the three-phase fault
    net = random_station(3)
    net.ext_grid["x0x_max"], net.ext_grid["r0x0_max"] = 1.0, 0.1
    net.trafo["vector_group"], net.trafo["shift_degree"] = "YNyn", 0.0
    for name, value in dict(vk0_percent=8.0, vkr0_percent=0.5, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.5).items():
        net.trafo[name] = value
    three, got = table(net), table(net, fault=fault)
    assert got.ib_ka.to_numpy() == pytest.approx(got.ikss_ka.to_numpy(), rel=1e-14)
    ratio = (three.idc_ka / three.ikss_ka).to_numpy()
    assert (got.idc_ka / got.ikss_ka).to_numpy() == pytest.approx(ratio, rel=1e-9)
    sources, balanced = (table(net, "res_gen_sc", fault=kind, bus=2, branch_results=True) for kind in (fault, "3ph"))
    assert sources.ib_ka.tolist() == sources.ikss_ka.tolist() and sources.ib_ka.min() > 0.0
    ratio = (balanced.idc_ka / balanced.ikss_ka).to_numpy()
    assert (sources.idc_ka / sources.ikss_ka).to_numpy() == pytest.approx(ratio, rel=1e-9) and ratio.min() > 0.0


# --- the options and the tables -------------------------------------------------------


def test_the_columns_are_there_when_they_are_asked_for():
    net = bus_with(feeder(), generator())
    columns = ["ikss_ka", "skss_mw", "ip_ka", "ith_ka", "ib_ka", "idc_ka", "rk_ohm", "xk_ohm"]
    assert list(table(net, ip=True, ith=True).columns) == columns
    assert list(table(net, "res_gen_sc", ip=True, ith=True, bus=0, branch_results=True).columns) == [
        "ikss_ka", "ikss_degree", "ip_ka", "ith_ka", "ib_ka", "idc_ka",
    ]  # fmt: skip
    # no other current is changed by asking for it
    plain = copy.deepcopy(net)
    perunit.calc_sc(plain, ip=True, ith=True)
    others = [name for name in columns if name not in ("ib_ka", "idc_ka")]
    assert list(plain.res_bus_sc.columns) == others
    assert table(net, ip=True, ith=True)[others].equals(plain.res_bus_sc)


def test_a_bus_without_voltage_has_no_breaking_current():
    net = bus_with(feeder())
    pp.create_bus(net, 10.0)
    got = table(net)
    assert got.ib_ka[0] > 0.0 and got.loc[1, ["ib_ka", "idc_ka"]].isna().all()


def test_the_lowest_currents():
    # no correction factor, no motors; the generator decays from its lower current
    net = bus_with(feeder(), generator(), motor())
    got = table(net, case="min")
    grid, machine = 150.0 / (SQRT3 * 10.0), 10.0 / SQRT3 / abs(complex(0.06, 0.16 * 10.5**2 / 12.0))
    assert got.ib_ka[0] == pytest.approx(grid + mu(machine / (12.0 / (SQRT3 * 10.5)), 0.1) * machine, rel=1e-12)


def test_a_current_without_zeros_is_named():
    """A generator whose resistance is small: after 0.1 s the d.c. component is still above the peak of what is left of the
    symmetrical current, so that a breaker finds no zero to break at."""
    net = bus_with(generator(sn_mva=60.0, xdss_pu=0.12, rdss_ohm=0.0015))
    with pytest.warns(UserWarning, match=r"at bus 0 .*d\.c\. component.*no zero"):
        got = table(net)
    assert got.idc_ka[0] > SQRT2 * got.ib_ka[0]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        # above the effective value of the symmetrical current, but not above its peak
        got = table(bus_with(generator(sn_mva=60.0, xdss_pu=0.12, rdss_ohm=0.0039)))
    assert 1.1 * got.ib_ka[0] < got.idc_ka[0] < 0.95 * SQRT2 * got.ib_ka[0]


@pytest.mark.parametrize("x_ohm", [1e-6, 1e-8, 1e-10, 1e-11])
def test_without_resistance_nothing_decays_beside_a_short_connection_either(x_ohm):
    """What rounding leaves of a resistance of nothing is negative every other time, and beside a
    connection of 1e-8 ohm it is more than the last digits."""
    net = pp.create_empty_network()
    buses = [pp.create_bus(net, 10.0) for _ in range(3)]
    for bus, s_sc_mva in ((buses[0], 500.0), (buses[2], 100.0)):
        feeder(s_sc_mva, rx=0.0)(net, bus)
    line(net, buses[0], buses[1], r=0.0, x=x_ohm)
    line(net, buses[1], buses[2], r=0.0, x=0.4)
    with warnings.catch_warnings():
        # that the current has no zeros is said, and nothing else
        warnings.filterwarnings("ignore", message=".*no zero")
        found = table(net, ip=True)
    assert found.idc_ka.to_numpy() == pytest.approx(SQRT2 * found.ikss_ka.to_numpy(), rel=1e-3)
    assert found.ip_ka.to_numpy() == pytest.approx(2.0 * SQRT2 * found.ikss_ka.to_numpy(), rel=1e-12)


def test_a_negative_resistance_leaves_no_dc_component():
    net = bus_with(feeder(rx=0.0))
    far = pp.create_bus(net, 10.0)
    line(net, 0, far, 1.0, -0.05, 0.4)
    with pytest.warns(UserWarning, match=r"d\.c\. component of a fault at bus 1 can grow: line\[0\] .*idc_ka is NaN"):
        got = table(net)
    assert math.isnan(got.idc_ka[far]) and got.ib_ka[far] == got.ikss_ka[far] and got.idc_ka[0] > 0.0
    # nor has the source behind that line factors of its own; one at the fault has those of its own loop
    feeder(20.0, 0.001)(net, far)
    with pytest.warns(UserWarning, match=r"d\.c\. component of a fault at bus 1 can grow: line\[0\] .*ip_ka and ith_ka are NaN"):
        perunit.calc_sc(net, bus=far, ip=True, ith=True, branch_results=True)
    assert net.res_bus_sc.loc[[far], ["ip_ka", "ith_ka"]].isna().all(axis=None)
    behind, here = (net.res_ext_grid_sc.loc[k] for k in (0, 1))
    assert behind[["ip_ka", "ith_ka"]].isna().all() and behind.ikss_ka > 0.0
    assert here.ip_ka == pytest.approx(SQRT2 * kappa(0.001) * here.ikss_ka, rel=1e-4)


@pytest.mark.parametrize(
    "options, error, match",
    [
        (dict(ib=True), ValueError, "tmin_s"),
        (dict(tmin_s=0.1), ValueError, "ib=True"),
        (dict(ib=True, tmin_s=0.01), ValueError, "0.02"),
        (dict(ib=True, tmin_s=0.01999), ValueError, "0.02"),
        (dict(ib=True, tmin_s=-0.1), ValueError, "0.02"),
        (dict(ib=True, tmin_s=math.nan), TypeError, "tmin_s"),
        (dict(ib=True, tmin_s=math.inf), TypeError, "tmin_s"),
        (dict(ib=True, tmin_s=True), TypeError, "tmin_s"),
        (dict(ib=True, tmin_s="0.1"), TypeError, "tmin_s"),
        (dict(ib="yes", tmin_s=0.1), TypeError, "ib"),
    ],
)
def test_options_that_make_no_sense_are_refused(options, error, match):
    with pytest.raises(error, match=match):
        perunit.calc_sc(bus_with(feeder()), **options)


def test_the_factors_are_for_50_and_60_hz():
    net = bus_with(feeder())
    net.f_hz = 16.7
    with pytest.raises(ValueError, match="50 and 60 Hz"):
        perunit.calc_sc(net, ib=True, tmin_s=0.1)
