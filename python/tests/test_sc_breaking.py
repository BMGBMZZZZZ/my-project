"""The breaking current of a fault and its d.c. component: ``perunit.calc_sc(net, ib=True, tmin_s=...)``.

pandapower 3.5.6 has neither. Everything is worked by hand: the factors in the tests themselves, whole networks on
dense matrices (``decaying_faults.py``), the d.c. component against the exact transient of the network.
"""

import copy
import math
import warnings

import numpy as np
import pandapower as pp
import pytest
from decaying_faults import ByHand, mu, q, split

import perunit

SQRT2, SQRT3 = math.sqrt(2.0), math.sqrt(3.0)
DELAYS = [0.02, 0.05, 0.10, 0.25]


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
        data = dict(vn_kv=vn_kv, efficiency_n_percent=96.0, cos_phi_n=0.88, lrc_pu=lrc_pu, rx=0.12, **values)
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
            assert got.idc_ka[bus] == pytest.approx(hand["idc"][topology], rel=1e-9)


def test_the_impedance_of_the_fault_is_a_way_that_all_sources_have_in_common():
    # two sources at one bus: on their own through a bolted fault, by a common way through one with an arc
    net = bus_with(feeder(), generator())
    one = bus_with(generator())
    for z in (0j, 0.3 + 0j, 0.1 + 0.2j):
        hand, of_one = ByHand(net).fault(0, 0.05, z), ByHand(one).fault(0, 0.05, z)
        assert (hand["chosen"], of_one["chosen"]) == ("meshed" if z else "radial", "radial")
        for case, want in ((net, hand), (one, of_one)):
            got = table(case, tmin_s=0.05, r_fault_ohm=z.real, x_fault_ohm=z.imag)
            assert (got.ib_ka[0], got.idc_ka[0]) == pytest.approx((want["ib"]["auto"], want["idc"]["auto"]), rel=1e-9)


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


@pytest.mark.parametrize("seed", range(12))
def test_random_networks_against_dense_matrices(seed):
    net = random_station(seed)
    tmin_s = [*DELAYS, 0.07, 0.6][seed % 6]
    hand = ByHand(net)
    want = [hand.fault(bus, tmin_s) for bus in range(len(net.bus))]
    for topology in ("auto", "radial", "meshed"):
        got = table(net, tmin_s=tmin_s, topology=topology)
        for current in ("ib", "idc"):
            expected = np.array([fault[current][topology] for fault in want])
            assert got[f"{current}_ka"].to_numpy() == pytest.approx(expected, rel=1e-9, abs=1e-15), (topology, current)
    assert got.ikss_ka.to_numpy() == pytest.approx(np.array([fault["ikss"] for fault in want]), rel=1e-9)
    bus = int(np.random.default_rng(seed).integers(len(net.bus)))
    solved = copy.deepcopy(net)
    perunit.calc_sc(solved, bus=bus, ib=True, tmin_s=tmin_s, branch_results=True)
    for (element, index), ib in want[bus]["sources"].items():
        assert solved[f"res_{element}_sc"].ib_ka[index] == pytest.approx(ib, rel=1e-9), (element, index)
    # one bus asked for or all of them, with or without the flows
    assert solved.res_bus_sc.ib_ka[bus] == pytest.approx(want[bus]["ib"]["auto"], rel=1e-9)


def test_the_random_networks_have_faults_of_both_kinds():
    kinds = [ByHand(net).meshed(bus) for net in map(random_station, range(12)) for bus in net.bus.index]
    assert 10 < sum(kinds) < len(kinds) - 10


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


def test_unlike_transformers_in_parallel_leave_the_formula_for_meshed_networks():
    """Two ratios lead from the generator to the fault, so that there is no telling what its current is there. The other
    formula does without."""
    net = bus_with(generator(vn_kv=6.3, sn_mva=20.0, rdss_ohm=0.01), vn_kv=6.0)
    hv = pp.create_bus(net, 35.0)
    for hv_kv in (38.5, 35.0):
        pp.create_transformer_from_parameters(net, hv, 0, 25.0, hv_kv, 6.3, 0.4, 8.0, 0.0, 0.0)
    feeder(500.0)(net, hv)
    want = table(net, topology="meshed").loc[hv]
    assert want.ib_ka < want.ikss_ka
    for topology in ("auto", "radial"):
        got = table(net, topology=topology).loc[hv]
        assert (got.ib_ka, got.idc_ka) == (want.ib_ka, want.idc_ka)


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
            want = SQRT2 * tables[0].ikss_ka[bus] * math.exp(-2.0 * math.pi * f_hz * tmin_s * seen.real / seen.imag)
            assert [got.idc_ka[bus] for got in tables] == pytest.approx([want] * 3, rel=1e-9)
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


def test_the_dc_component_against_the_exact_transient():
    """The exact decay is a sum of exponentials, one for every time constant of the network. Where every source has a way
    of its own to the fault the sum of theirs is within a percent of the first peak; method C, which takes one
    exponential for all, misses it by more, mostly to the safe side."""
    missed = {"radial": [], "meshed": []}
    for seed in range(20):
        net = random_station(seed)
        hand = ByHand(net)
        for tmin_s in (0.05, 0.1):
            got = table(net, tmin_s=tmin_s)
            for bus in range(len(net.bus)):
                by = "meshed" if hand.meshed(bus) else "radial"
                missed[by].append((got.idc_ka[bus] - hand.exact_dc(bus, tmin_s)) / (SQRT2 * got.ikss_ka[bus]))
    assert -0.01 < min(missed["radial"]) and max(missed["radial"]) < 0.01
    assert -0.05 < min(missed["meshed"]) < -0.005 and 0.1 < max(missed["meshed"]) < 0.5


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
    sources = table(net, "res_gen_sc", fault=fault, bus=2, branch_results=True)
    assert sources.ib_ka.tolist() == sources.ikss_ka.tolist() and sources.ib_ka.min() > 0.0


# --- the options and the tables -------------------------------------------------------


def test_the_columns_are_there_when_they_are_asked_for():
    net = bus_with(feeder(), generator())
    columns = ["ikss_ka", "skss_mw", "ip_ka", "ith_ka", "ib_ka", "idc_ka", "rk_ohm", "xk_ohm"]
    assert list(table(net, ip=True, ith=True).columns) == columns
    assert list(table(net, "res_gen_sc", ip=True, ith=True, bus=0, branch_results=True).columns) == ["ikss_ka", "ikss_degree", "ip_ka", "ith_ka", "ib_ka"]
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
        got = table(bus_with(feeder()))
    assert got.idc_ka[0] < SQRT2 * got.ib_ka[0]


def test_a_negative_resistance_leaves_no_dc_component():
    net = bus_with(feeder(rx=0.0))
    far = pp.create_bus(net, 10.0)
    line(net, 0, far, 1.0, -0.05, 0.4)
    with pytest.warns(UserWarning, match="at bus 1 .*negative resistance.*d.c. component.*idc_ka is NaN"):
        got = table(net)
    assert math.isnan(got.idc_ka[far]) and got.ib_ka[far] == got.ikss_ka[far] and got.idc_ka[0] > 0.0


@pytest.mark.parametrize(
    "options, error, match",
    [
        (dict(ib=True), ValueError, "tmin_s"),
        (dict(tmin_s=0.1), ValueError, "ib=True"),
        (dict(ib=True, tmin_s=0.01), ValueError, "0.02"),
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
