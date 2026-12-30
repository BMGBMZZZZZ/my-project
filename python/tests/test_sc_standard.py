"""perunit.calc_sc against IEC 60909-0:2016 worked by hand, where pandapower is no reference.

pandapower 3.5.6 is what perunit's short-circuit currents are compared
with in general (``test_calc_sc.py``). In the places tested here the two
differ on purpose, so every expected number is worked from the formulas in
the test itself. ``docs/reports/M2S.md`` and ``docs/reports/S.md`` list the
differences, and what each follows from.
"""

import copy
import math
import warnings

import numpy as np
import pandapower as pp
import pandapower.shortcircuit as sc
import pandas as pd
import pytest
from pi_section import pi_section, rounded

import perunit

SQRT2, SQRT3 = math.sqrt(2.0), math.sqrt(3.0)


def kappa(rx):
    """The factor of the peak current from R/X (8.1)."""
    return 1.02 + 0.98 * math.exp(-3.0 * rx)


def split(z, rx):
    """The magnitude ``z`` with the ratio ``rx`` of resistance to reactance."""
    x = z / math.hypot(1.0, rx)
    return complex(rx * x, x)


def station(vn_kv=10.0, s_sc_mva=200.0, rx=0.2, sn_mva=100.0, **zero_sequence):
    """A bus with a network feeder: the same data for the highest and the lowest currents."""
    net = pp.create_empty_network(sn_mva=sn_mva)
    bus = pp.create_bus(net, vn_kv)
    pp.create_ext_grid(net, bus, s_sc_max_mva=s_sc_mva, rx_max=rx, s_sc_min_mva=s_sc_mva, rx_min=rx, **zero_sequence)
    return net


def line(net, a, b, r, x, length_km=1.0, **values):
    data = dict(r0_ohm_per_km=r, x0_ohm_per_km=x, c0_nf_per_km=0.0, endtemp_degree=20.0)
    data.update(values)
    return pp.create_line_from_parameters(net, a, b, length_km, r, x, 0.0, 1.0, **data)


def results(net, table="res_bus_sc", **options):
    net = copy.deepcopy(net)
    perunit.calc_sc(net, **options)
    return net[table]


# --- the impedance of the fault itself ------------------------------------------


@pytest.mark.parametrize("fault", ["3ph", "1ph", "2ph", "2ph-g"])
def test_method_c_scales_the_reactance_of_the_fault_too(fault):
    """0.4 kV, 8 MVA with R/X = 0.3, a fault through 0.02 ohm of reactance.

    Z_Q = 1.1 * 0.4^2 / 8 = 22 mohm: 6.321 + j21.072 mohm. With the fault
    X = 41.072 mohm, R/X = 0.15391, kappa = 1.02 + 0.98 exp(-3 R/X) =
    1.63758. There is one path, so method C has to give the same. With the
    reactance of the fault left at 50 Hz it would give 1.77048.
    """
    net = station(0.4, 8.0, 0.3, x0x_max=1.0, r0x0_max=0.3)
    z = split(1.1 * 0.4**2 / 8.0, 0.3) + 0.02j
    left_at_50_hz = z.real / (0.4 * (z.imag - 0.02) + 0.02) * 0.4
    assert (kappa(z.real / z.imag), kappa(left_at_50_hz)) == pytest.approx((1.63758, 1.77048), abs=5e-6)
    for options in ({"topology": "radial"}, {}):
        table = results(net, fault=fault, ip=True, x_fault_ohm=0.02, **options)
        assert table.ip_ka[0] / (SQRT2 * table.ikss_ka[0]) == pytest.approx(kappa(z.real / z.imag), rel=1e-12)


def test_method_c_scales_both_reactances_of_an_impedance_that_differs_by_direction():
    """A feeder of 1000 MVA at 110 kV and an impedance element behind it, a
    fault at its far end.

    ``i_from = (v_from - v_to) / z_ft`` and ``i_to = (v_to - v_from) / z_tf``,
    so the fault sees ``z_tf (1 + z_Q / z_ft)``: with no current into the bus
    between them, ``v_from / z_Q = (v_to - v_from) / z_ft``. Method C needs
    that at 0.4 of the frequency, with both reactances scaled. pandapower
    scales the one from ``from`` to ``to`` (difference 5).
    """
    net = station(110.0, 1000.0, 0.1)
    far = pp.create_bus(net, 110.0)
    pp.create_impedance(net, 0, far, 0.02, 0.1, 100.0, rtf_pu=0.03, xtf_pu=0.2)

    def seen(ft, tf):
        """In p.u. of 100 MVA, the frequency being ``ft`` and ``tf`` of the rated one in the two directions."""
        q = split(1.1 * 100.0 / 1000.0, 0.1)
        q, z_ft, z_tf = complex(q.real, ft * q.imag), complex(0.02, ft * 0.1), complex(0.03, tf * 0.2)
        return z_tf * (1.0 + q / z_ft)

    ikss = 1.1 / abs(seen(1.0, 1.0)) * 100.0 / (SQRT3 * 110.0)
    both, one = (kappa(z.real / z.imag * 0.4) for z in (seen(0.4, 0.4), seen(0.4, 1.0)))
    assert (ikss, both) == pytest.approx((1.375044, 1.742342), abs=5e-7)
    table = results(net, ip=True).loc[far]
    assert table.ikss_ka == pytest.approx(ikss, rel=1e-12)
    assert table.ip_ka == pytest.approx(both * SQRT2 * ikss, rel=1e-12)
    theirs = copy.deepcopy(net)
    sc.calc_sc(theirs, ip=True, kappa_method="C", topology="meshed")
    assert theirs.res_bus_sc.ikss_ka[far] == pytest.approx(ikss, rel=1e-9)
    assert theirs.res_bus_sc.ip_ka[far] == pytest.approx(3.670456, abs=1e-6) and one != pytest.approx(both, rel=0.01)


# --- several converters ---------------------------------------------------------


def test_the_shares_of_converters_add_by_magnitude_whatever_their_places():
    """Two converters at two buses; the sum of the standard has the magnitudes of the impedances.

    10 kV, 200 MVA with R/X = 0.2, a line of 0.4 + j0.2 ohm; 3 MVA with
    k = 1.2 at the feeder's bus and 2 MVA with k = 1.0 behind the line, where
    the fault is. I = c Un / (sqrt(3) |Z_BB|) + (|Z_BA| I_A + |Z_BB| I_B) / |Z_BB|.
    """
    net = station()
    a, b = 0, pp.create_bus(net, 10.0)
    line(net, a, b, 0.4, 0.2)
    z_q = split(1.1 * 10.0**2 / 200.0, 0.2)
    z_bb = z_q + (0.4 + 0.2j)
    pp.create_sgen(net, a, 0.0, sn_mva=3.0, k=1.2)
    pp.create_sgen(net, b, 0.0, sn_mva=2.0, k=1.0)
    i_a, i_b = 1.2 * 3.0 / (SQRT3 * 10.0), 2.0 / (SQRT3 * 10.0)
    source = 1.1 * 10.0 / (SQRT3 * abs(z_bb))
    added = abs(z_q) / abs(z_bb) * i_a + i_b
    for angles in (None, [-20.0, -80.0]):  # the angles matter to the branches, not to the sum
        if angles:
            net.sgen["current_angle_degree"] = angles
        table = results(net, ip=True)
        assert table.ikss_ka[b] == pytest.approx(source + added, rel=1e-12)
        # they add to the peak current without the factor kappa
        assert table.ip_ka[b] == pytest.approx(SQRT2 * (kappa(z_bb.real / z_bb.imag) * source + added), rel=1e-12)


def test_what_several_converters_add_is_the_sum_of_what_each_adds_alone():
    from random_sc_networks import random_net

    tried = 0
    for seed in range(12):
        net, _ = random_net(seed)
        rng = np.random.default_rng(seed)
        net.sgen = net.sgen.iloc[:0]
        rows = [dict(sn_mva=float(rng.uniform(0.1, 5)), k=float(rng.uniform(1.0, 1.5))) for _ in range(3)]
        where = [int(b) for b in rng.choice(net.bus.index, 3, replace=False)]

        def currents(which):
            one = copy.deepcopy(net)
            for i in which:
                pp.create_sgen(one, where[i], 0.0, **rows[i])
            return results(one).ikss_ka

        none, together = currents(()), currents(range(3))
        alone = sum(currents((i,)) - none for i in range(3))
        assert np.allclose(together - none, alone, rtol=1e-9, atol=1e-12, equal_nan=True), seed
        tried += int((alone > 1e-3).any())
    assert tried > 8


# --- the thermal equivalent current ---------------------------------------------


def heat_factor(peak_factor, duration, f_hz=50.0):
    """m from the time constant that stands behind kappa: T/Tk (1 - exp(-2 Tk/T))."""
    if peak_factor >= 2.0:
        return 2.0
    constant = -1.0 / (2.0 * f_hz * math.log(peak_factor - 1.0))
    return constant / duration * (1.0 - math.exp(-2.0 * duration / constant))


@pytest.mark.parametrize("fault", ["3ph", "1ph"])
@pytest.mark.parametrize("duration", [0.1, 1.0, 3.0])
def test_the_heat_of_the_decaying_component_does_not_vanish_at_low_resistance(duration, fault):
    """Ith = Ik'' sqrt(m + 1), m from kappa; the less resistance the more heat.

    pandapower sets m = 0 where kappa is above 1.99, that is below
    R/X = 0.0034: the current of a feeder without resistance is then 42 %
    too low. Without resistance the d.c. component stays, and Ith is
    sqrt(3) Ik''.
    """
    heats = []
    for rx in (0.0, 0.001, 0.0034, 0.0035, 0.01, 0.1, 1.0):
        net = station(110.0, 5000.0, rx, x0x_max=1.0, r0x0_max=0.1)
        table = results(net, fault=fault, ith=True, tk_s=duration)
        ratio = table.ith_ka[0] / table.ikss_ka[0]
        assert ratio == pytest.approx(math.sqrt(1.0 + heat_factor(kappa(rx), duration)), rel=1e-6)
        heats.append(ratio)
    assert heats[0] == pytest.approx(SQRT3, rel=1e-12)
    assert all(a > b for a, b in zip(heats, heats[1:]))


def test_the_margin_of_method_b_is_on_the_peak_and_not_on_the_heat():
    """Method B multiplies kappa by 1.15 for branches of another R/X than the whole.

    That is a margin on the peak. As a time constant it would be absurd:
    limited to 2.0 it says that the d.c. component never decays. Ith goes by
    method C. One path of R/X = 0.046: 1.15 kappa = 2.155, limited to 2.0,
    and Ith of 1 s is that of kappa = 1.8737, 3.5 % above Ik'', not 73 %.
    """
    net = station(20.0, 500.0, 0.046)
    peak = results(net, ip=True, ith=True, topology="meshed", kappa_method="B")
    by_c = results(net, ip=True, ith=True)
    assert peak.ip_ka[0] == pytest.approx(2.0 * SQRT2 * peak.ikss_ka[0], rel=1e-12)
    assert peak.ith_ka[0] == pytest.approx(by_c.ith_ka[0], rel=1e-12)
    m = heat_factor(kappa(0.046), 1.0)
    assert by_c.ith_ka[0] / by_c.ikss_ka[0] == pytest.approx(math.sqrt(1.0 + m), rel=1e-12)


def test_method_b_has_the_limit_of_low_voltage_up_to_and_including_one_kilovolt():
    for vn_kv, highest in ((0.4, 1.8), (1.0, 1.8), (1.05, 2.0), (20.0, 2.0)):
        table = results(station(vn_kv, 20.0, 0.05), ip=True, topology="meshed", kappa_method="B")
        assert table.ip_ka[0] == pytest.approx(highest * SQRT2 * table.ikss_ka[0], rel=1e-12), vn_kv


# --- doubly-fed asynchronous generators -----------------------------------------


def doubly_fed(net, bus, highest_ka=0.2, kappa_wd=1.4, rx=0.1):
    """A unit with the highest instantaneous current ``highest_ka`` at the high-voltage side."""
    return pp.create_sgen(
        net, bus, 0.0, sn_mva=2.5, generator_type="async_doubly_fed", current_source=False,
        kappa=kappa_wd, max_ik_ka=highest_ka, rx=rx,
    )  # fmt: skip


def test_a_doubly_fed_generator_adds_to_the_peak_current_of_what_else_feeds_the_fault():
    """35 kV, 1000 MVA with R/X = 0.05, one unit at the busbar.

    Z_WD = sqrt(2) kappa_WD Un / (sqrt(3) i_WDmax) beside Z_Q; the peak
    factor is that of the impedance at the fault. kappa_WD is in Z_WD and
    nowhere else: used for the whole fault, as pandapower does it, a unit of
    2.5 MVA would take 35 % off the peak current of the feeder.
    """
    net = station(35.0, 1000.0, 0.05)
    alone = results(net, ip=True)
    doubly_fed(net, 0, highest_ka=0.2, kappa_wd=1.2, rx=0.1)
    table = results(net, ip=True, topology="radial")
    z_q = split(1.1 * 35.0**2 / 1000.0, 0.05)
    z_wd = split(SQRT2 * 1.2 * 35.0 / (SQRT3 * 0.2), 0.1)
    z = z_q * z_wd / (z_q + z_wd)
    ikss = 1.1 * 35.0 / (SQRT3 * abs(z))
    assert table.ikss_ka[0] == pytest.approx(ikss, rel=1e-12)
    assert table.ip_ka[0] == pytest.approx(kappa(z.real / z.imag) * SQRT2 * ikss, rel=1e-12)
    assert results(net, ip=True).ip_ka[0] > alone.ip_ka[0]


def test_doubly_fed_generators_at_one_bus_do_not_depend_on_their_order():
    tables = []
    for units in ([(1.2, 0.2), (1.9, 0.6)], [(1.9, 0.6), (1.2, 0.2)]):
        net = station(35.0, 1000.0, 0.05)
        for kappa_wd, highest_ka in units:
            doubly_fed(net, 0, highest_ka, kappa_wd)
        tables.append(results(net, ip=True, ith=True))
    np.testing.assert_allclose(tables[0], tables[1], rtol=1e-12)


# --- what the lowest currents leave out -----------------------------------------


def generator(net, bus, rn_ohm=None, x0_ohm=3.2, **values):
    """2.5 MVA, 10.5 kV, x"d = 0.18, R = 0.05 X"d; with ``rn_ohm`` its neutral is earthed through that."""
    import pandas as pd

    data = dict(vn_kv=10.5, sn_mva=2.5, xdss_pu=0.18, rdss_ohm=0.05 * 0.18 * 10.5**2 / 2.5, cos_phi=0.8)
    data.update(values)
    index = pp.create_gen(net, bus, 0.0, 1.0, slack=True, **data)
    if rn_ohm is not None:
        net["earthing"] = pd.DataFrame(
            dict(element_type=["gen"], element=[index], r0_ohm=[0.0], x0_ohm=[x0_ohm], rn_ohm=[rn_ohm])
        )
    return index


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("rn_ohm", [0.0, 10.0])
def test_the_correction_factor_of_a_generator_is_for_the_highest_currents(case, rn_ohm):
    """One generator at a 10 kV bus, its neutral earthed.

    Z_G = (0.05 + j) 7.938 ohm. Lowest: c = 1.0 and no factor, I"k =
    10 / (sqrt(3) * 7.948) = 0.7264 kA. With K_G = 10/10.5 * 1.1 / (1 + 0.18 * 0.6)
    = 0.94551, as pandapower has it, it would be 5.8 % more, which is not the
    safe side of a lowest current. Line to earth: sqrt(3) c Un / |2 Z1 + Z0 + 3 ZN|,
    with the factor on Z1 and Z0 for the highest currents and never on 3 ZN.
    """
    net = pp.create_empty_network(sn_mva=100.0)
    bus = pp.create_bus(net, 10.0)
    generator(net, bus, rn_ohm)
    z = complex(0.05, 1.0) * 0.18 * 10.5**2 / 2.5
    c, k = (1.1, 10.0 / 10.5 * 1.1 / (1.0 + 0.18 * 0.6)) if case == "max" else (1.0, 1.0)
    three = c * 10.0 / (SQRT3 * abs(k * z))
    one = SQRT3 * c * 10.0 / abs(k * (2 * z + 3.2j) + 3 * rn_ohm)
    if case == "min":
        assert three == pytest.approx(0.7264, abs=5e-5)
    assert results(net, case=case).ikss_ka[bus] == pytest.approx(three, rel=1e-12)
    assert results(net, case=case, fault="1ph").ikss_ka[bus] == pytest.approx(one, rel=1e-12)


def test_generators_at_buses_joined_by_a_switch_have_a_correction_factor_each():
    """10 kV, a feeder of 300 MVA, generators of 10 MVA (10.5 kV, x"d 0.15,
    cos phi 0.8) and 5 MVA (10 kV, 0.2, 0.9) at two busbars whose coupler is
    closed: the currents of all three add up, each with the factor of its own.
    pandapower takes one generator's factor for both where they share a row
    (difference 1, and by its second sentence 12).
    """

    def switchgear(busbars):
        net = station(10.0, 300.0, 0.1)
        second = pp.create_bus(net, 10.0) if busbars == 2 else 0
        if busbars == 2:
            pp.create_switch(net, 0, second, "b")
        for bus, values in ((0, dict(vn_kv=10.5, sn_mva=10.0, xdss_pu=0.15, rdss_ohm=0.1, cos_phi=0.8)),
                            (second, dict(vn_kv=10.0, sn_mva=5.0, xdss_pu=0.2, rdss_ohm=0.2, cos_phi=0.9))):
            pp.create_gen(net, bus, 1.0, **values)
        return net

    admittance = 1.0 / split(1.1 * 10.0**2 / 300.0, 0.1)
    for vn, sn, x, r, cos_phi in ((10.5, 10.0, 0.15, 0.1, 0.8), (10.0, 5.0, 0.2, 0.2, 0.9)):
        k_g = 10.0 / vn * 1.1 / (1.0 + x * math.sqrt(1.0 - cos_phi**2))
        admittance += 1.0 / (k_g * complex(r, x * vn**2 / sn))
    expected = 1.1 * 10.0 / SQRT3 * abs(admittance)
    assert expected == pytest.approx(22.872292, abs=1e-6)
    for busbars in (1, 2):
        net = switchgear(busbars)
        assert results(net).ikss_ka.to_numpy() == pytest.approx(expected, rel=1e-12)
        sc.calc_sc(net)
        assert net.res_bus_sc.ikss_ka.to_numpy() == pytest.approx(22.672622, abs=1e-6)


@pytest.mark.parametrize("fault", ["3ph", "1ph", "2ph", "2ph-g"])
def test_asynchronous_generators_feed_the_highest_currents_only(fault):
    """As motors: a wind farm that may stand still is not counted on for the lowest current.

    Nor are its data asked for there.
    """
    units = {
        "async": dict(generator_type="async", lrc_pu=6.0, rx=0.2),
        "async_doubly_fed": dict(generator_type="async_doubly_fed", kappa=1.7, max_ik_ka=0.2, rx=0.1),
    }
    for kind, data in units.items():
        for given in (data, {"generator_type": kind}):
            net = station(35.0, 1000.0, 0.1, x0x_max=1.0, r0x0_max=0.1, x0x_min=1.0, r0x0_min=0.1)
            lowest = results(net, case="min", fault=fault, ip=True, ith=True)
            highest = results(net, fault=fault)
            pp.create_sgen(net, 0, 0.0, sn_mva=2.5, current_source=False, **given)
            assert results(net, case="min", fault=fault, ip=True, ith=True).equals(lowest), kind
            if given is data:
                assert results(net, fault=fault).ikss_ka[0] > 1.002 * highest.ikss_ka[0]
            else:
                with pytest.raises(perunit.NetworkError, match=r"sgen\[0\]\.\w+ has no usable value"):
                    results(net, fault=fault)


# --- converters in unbalanced faults --------------------------------------------


def with_converters():
    """10 kV, 200 MVA, a line to bus 1, converters at both buses; and the impedances at bus 1 in ohm."""
    net = station(x0x_max=3.0, r0x0_max=0.3)
    far = pp.create_bus(net, 10.0)
    line(net, 0, far, 0.4, 0.2, r0_ohm_per_km=1.2, x0_ohm_per_km=0.6)
    pp.create_sgen(net, 0, 0.0, sn_mva=12.0, k=1.2)
    pp.create_sgen(net, far, 0.0, sn_mva=8.0, k=1.0)
    z_q = split(1.1 * 10.0**2 / 200.0, 0.2)
    x0 = 3.0 * z_q.imag
    return net, z_q, z_q + (0.4 + 0.2j), complex(0.3 * x0, x0) + (1.2 + 0.6j)


A = np.exp(2j * np.pi / 3)


def line_currents(fault, e, z1, z0):
    """The currents of the three lines and 3 I0 for the source voltage ``e``, with Z2 = Z1."""
    if fault == "3ph":
        i0, i1, i2 = 0.0, e / z1, 0.0
    elif fault == "1ph":
        i0 = i1 = i2 = e / (2 * z1 + z0)
    elif fault == "2ph":
        i0, i1, i2 = 0.0, e / (2 * z1), -e / (2 * z1)
    else:
        i1 = e / (z1 + z1 * z0 / (z1 + z0))
        i2, i0 = -i1 * z0 / (z1 + z0), -i1 * z1 / (z1 + z0)
    return np.abs([i0 + i1 + i2, i0 + A * A * i1 + A * i2, i0 + A * i1 + A * A * i2, 3 * i0])


@pytest.mark.parametrize("fault", ["3ph", "1ph", "2ph", "2ph-g"])
def test_converters_feed_the_positive_sequence_of_every_fault(fault):
    """A converter is a source of positive-sequence current and open in the two other sequences.

    By superposition the converters raise the voltage at the fault from
    c Un / sqrt(3) by the sum of |Z1_kj| I_j, and what flows into the fault
    grows in proportion. pandapower adds the full current sum |Z1_kj| I_j / |Z1_kk|
    to every kind of fault, as if the converters fed one line to earth with
    their three-phase current.
    """
    net, z_q, z1, z0 = with_converters()
    e = 1.1 * 10.0 / SQRT3
    raised = abs(z_q) * 1.2 * 12.0 / (SQRT3 * 10.0) + abs(z1) * 8.0 / (SQRT3 * 10.0)
    source, every = line_currents(fault, e, z1, z0), line_currents(fault, e + raised, z1, z0)
    table = results(net, fault=fault, ip=True, ith=True, tk_s=0.5)
    faulted = [0] if fault in ("3ph", "1ph") else [1, 2]
    ikss, first = every[faulted].max(), source[faulted].max()
    assert ikss > 1.05 * first
    assert table.ikss_ka[1] == pytest.approx(ikss, rel=1e-12)
    if fault != "3ph":
        found = table.loc[1, ["ikss_a_ka", "ikss_b_ka", "ikss_c_ka", "ikss_e_ka"]].to_numpy(dtype=float)
        assert np.allclose(found, every, rtol=1e-12, atol=1e-12)
    # the converters' share has no peak factor
    factor = kappa(z1.real / z1.imag)
    assert table.ip_ka[1] == pytest.approx(SQRT2 * (factor * first + ikss - first), rel=1e-12)
    assert table.ith_ka[1] == pytest.approx(ikss * math.sqrt(1.0 + heat_factor(factor, 0.5)), rel=1e-12)


@pytest.mark.parametrize("fault", ["1ph", "2ph", "2ph-g"])
def test_the_branches_carry_what_converters_add_to_an_unbalanced_fault(fault):
    """At the faulted bus the line and the converter there bring the current of the fault, sequence by sequence."""
    net, z_q, z1, z0 = with_converters()
    net.sgen = net.sgen.drop(index=0)
    bus = results(net, fault=fault, bus=1, ip=True)
    lines = results(net, "res_line_sc", fault=fault, bus=1, branch_results=True, ip=True).loc[0]

    def phasor(sequence):
        return lines[f"ikss_{sequence}_to_ka"] * np.exp(1j * np.deg2rad(lines[f"ikss_{sequence}_to_degree"]))

    # by default the current of a converter has the angle of the network's impedance at its bus
    converter = 8.0 / (SQRT3 * 10.0) * np.exp(-1j * np.angle(z1))
    i1, i2, i0 = converter - phasor("1"), -phasor("2"), -phasor("e") / 3.0
    assert abs(i0 + i1 + i2) == pytest.approx(bus.ikss_a_ka[1], abs=1e-9)
    assert abs(i0 + A * A * i1 + A * i2) == pytest.approx(bus.ikss_b_ka[1], abs=1e-9)
    assert abs(i0 + A * i1 + A * A * i2) == pytest.approx(bus.ikss_c_ka[1], abs=1e-9)
    # the peak current of the line: its part from the feeder with kappa, that of the converter without
    assert lines.ip_ka > SQRT2 * lines.ikss_ka
    e, raised = 1.1 * 10.0 / SQRT3, abs(z1) * 8.0 / (SQRT3 * 10.0)
    if fault == "1ph":
        first = e / (2 * z1 + z0)  # in every sequence; the converter adds to the fault and feeds the line back
        added = first * raised / e
        peak = abs(3 * (kappa(z1.real / z1.imag) * first + added) - converter)
        assert lines.ip_ka == pytest.approx(SQRT2 * peak, rel=1e-9)


@pytest.mark.parametrize("fault", ["3ph", "1ph", "2ph", "2ph-g"])
def test_a_fault_changes_nothing_in_a_network_it_is_not_connected_with(fault):
    """The converters of another network feed their loads there and not this fault."""
    net = station(x0x_max=1.0, r0x0_max=0.1)
    other, far = pp.create_bus(net, 10.0), pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, other, s_sc_max_mva=100.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    line(net, other, far, 0.5, 0.4, r0_ohm_per_km=1.0, x0_ohm_per_km=1.0)
    line(net, 0, pp.create_bus(net, 10.0), 0.5, 0.4, r0_ohm_per_km=1.0, x0_ohm_per_km=1.0)
    pp.create_sgen(net, far, 0.0, sn_mva=3.0, k=1.0)
    options = dict(bus=0, fault=fault, ip=True, ith=True, branch_results=True)
    lines = results(net, "res_line_sc", **options)
    for column in lines:
        if "_ka" in column or column.endswith(("_mw", "_mvar")):
            assert lines[column][0] == 0.0, column
        elif column.startswith("vm_"):
            assert lines[column][0] == pytest.approx(1.1, rel=1e-12)
    if fault != "3ph":
        voltages = results(net, "res_bus_v_sc", **options).loc[[other, far]]
        assert voltages.vm_1_pu.tolist() == pytest.approx([1.1, 1.1], rel=1e-12)
        assert voltages.vm_2_pu.tolist() == [0.0, 0.0]


def test_a_line_to_line_fault_is_the_three_phase_one_times_half_the_root_of_three():
    # with Z2 = Z1, whatever feeds the fault: also with converters anywhere
    from random_sc_networks import random_net

    tried = 0
    for seed in range(30):
        net, options = random_net(seed)
        rng = np.random.default_rng(seed + 1)
        for bus in rng.choice(net.bus.index, 2, replace=False):
            pp.create_sgen(net, int(bus), 0.0, sn_mva=float(rng.uniform(1, 5)), k=1.2)
        net.trafo["shift_degree"], net.trafo["vector_group"] = 0.0, None
        if len(net.trafo3w):
            continue
        three, two = results(net, **options), results(net, fault="2ph", **options)
        for column in set(three.columns) & {"ikss_ka", "ip_ka", "ith_ka"}:
            assert np.allclose(two[column], SQRT3 / 2.0 * three[column], rtol=1e-12, equal_nan=True), (seed, column)
            tried += 1
    assert tried > 20


# --- what a result does not say by itself ----------------------------------------


def said(net, **options):
    """What calc_sc warns of, in one string; empty if of nothing."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        results(net, **options)
    assert all(warning.category is UserWarning for warning in caught)
    # it points at the caller, not at perunit
    assert all(warning.filename == __file__ for warning in caught)
    return " | ".join(str(warning.message) for warning in caught)


@pytest.mark.parametrize("fault", ["3ph", "1ph", "2ph", "2ph-g"])
def test_sources_that_the_highest_currents_leave_out_are_named(fault):
    net = station(x0x_max=1.0, r0x0_max=0.1, x0x_min=1.0, r0x0_min=0.1)
    assert said(net, fault=fault) == ""
    pp.create_storage(net, 0, p_mw=5.0, max_e_mwh=10.0, sn_mva=6.0)
    pp.create_xward(net, 0, 0.0, 0.0, 0.0, 0.0, 0.1, 1.0, 1.0)
    pp.create_sgen(net, 0, 5.0, sn_mva=6.0, k=1.2, current_source=False)
    pp.create_sgen(net, 0, 5.0, sn_mva=6.0, k=1.2)
    text = said(net, fault=fault)
    assert text.startswith("left out, though able to feed a fault: storage[0], xward[0] and sgen[0]. ")
    assert "|" not in text and "sn_mva, k and current_source" in text
    # the lowest currents count none of them, nor does an element out of service
    assert said(net, fault=fault, case="min") == ""
    net.storage["in_service"] = net.xward["in_service"] = False
    net.sgen.loc[0, "in_service"] = False
    assert said(net, fault=fault) == ""


def test_only_what_concerns_the_buses_asked_for_is_said():
    net = station()
    other = pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, other, s_sc_max_mva=100.0, rx_max=0.1)
    pp.create_storage(net, other, p_mw=5.0, max_e_mwh=10.0)
    assert said(net, bus=0) == ""
    assert "storage[0]" in said(net, bus=other)
    assert "storage[0]" in said(net)


def test_a_part_that_only_converters_supply_is_named():
    """NaN is no current that is zero: the method has no source it can calculate with there."""
    net = station()
    a, b, c = (pp.create_bus(net, 0.4) for _ in range(3))
    line(net, a, b, 0.05, 0.08, 0.1)
    pp.create_sgen(net, a, 0.0, sn_mva=1.25, k=1.1)
    pp.create_storage(net, b, p_mw=0.0, max_e_mwh=1.0)
    for case in ("max", "min"):
        text = said(net, case=case)
        assert text.startswith("at buses 1 and 2 the results are NaN") and "only storage[0] and sgen[0]" in text
        assert "|" not in text  # nothing at all is at bus 3, and nothing to say about it
        assert said(net, bus=[0, c], case=case) == ""
    with pytest.warns(UserWarning):
        assert results(net).ikss_ka.isna().tolist() == [False, True, True, True]


def test_a_part_that_only_a_motor_supplies_is_named_for_the_lowest_currents_too():
    """A motor does not count for them, and what is left there is not zero but unknown."""
    net = station()
    alone = pp.create_bus(net, 10.0)
    pp.create_motor(net, alone, 0.5, 0.9, 95.0, 100.0, lrc_pu=6.0, rx=0.1, vn_kv=10.0, efficiency_n_percent=95.0, cos_phi_n=0.9)
    for case in ("max", "min"):
        text = said(net, case=case)
        assert text.startswith(f"at bus {alone} the results are NaN") and "only motor[0]" in text
        assert said(net, bus=0, case=case) == ""


def test_converters_that_drive_an_earth_fault_through_a_resistor_are_said_to():
    """35 kV with 50 ohm at the neutral: the fault leaves the voltage where it was, and a converter
    that sees its voltage does not feed k In. The method counts it all the same."""
    net = station(35.0, 500.0, x0x_max=math.inf, r0x0_max=0.1, x0x_min=math.inf, r0x0_min=0.1)
    perunit.create_earthing(net, 0, r0_ohm=1.5, x0_ohm=40.0, rn_ohm=50.0)
    pp.create_sgen(net, 0, 0.0, sn_mva=100.0, k=1.2)
    e, z1, z0 = 1.1 * 35.0 / SQRT3, split(1.1 * 35.0**2 / 500.0, 0.2), 151.5 + 40j
    raised = abs(z1) * 1.2 * 100.0 / (SQRT3 * 35.0)
    assert raised / e == pytest.approx(0.24, abs=1e-3)
    current = (e + raised) / (2 * z1 + z0)  # in every sequence
    assert abs(e + raised - z1 * current) > 1.2 * e  # the positive-sequence voltage during the fault
    assert results(net, fault="1ph").ikss_ka[0] == pytest.approx(3 * abs(current), rel=1e-12)
    text = said(net, fault="1ph")
    assert text.startswith("at bus 0 ") and "by up to 24 %" in text and "|" not in text
    assert "with what they feed in the positive-sequence voltage there is no lower than before the fault" in text
    # two of half the size, whatever their angles are: the table adds them by magnitude
    halves = copy.deepcopy(net)
    halves.sgen["sn_mva"] = 50.0
    pp.create_sgen(halves, 0, 0.0, sn_mva=50.0, k=1.2)
    for angles in ([math.nan, math.nan], [0.0, -180.0], [-20.0, -140.0]):
        halves.sgen["current_angle_degree"] = angles
        assert "by up to 24 %" in said(halves, fault="1ph"), angles
        assert results(halves, fault="1ph").ikss_ka[0] == pytest.approx(3 * abs(current), rel=1e-12)
    # faults that take the voltage down, and currents without converters
    assert said(net, fault="2ph-g") == said(net, fault="2ph") == said(net, fault="3ph") == ""
    assert said(net, fault="1ph", case="min") == ""
    small = copy.deepcopy(net)
    small.sgen["sn_mva"] = 20.0  # 4.8 %
    assert said(small, fault="1ph") == ""
    # a neutral earthed without a resistor
    solid = copy.deepcopy(net)
    solid.earthing["rn_ohm"], solid.earthing["x0_ohm"] = 0.0, 3.0
    assert said(solid, fault="1ph") == ""
    # but the resistance of the fault itself leaves the voltage where it was too
    text = said(solid, fault="1ph", r_fault_ohm=50.0)
    assert text.startswith("at bus 0 converters raise the voltage that drives the fault by up to 24 %"), text
    # no way back to earth, no current, nothing to say but of the voltages
    isolated = copy.deepcopy(net)
    isolated.earthing["closed"] = False
    assert results(isolated, fault="1ph").ikss_ka[0] == 0.0 and said(isolated, fault="1ph") == ""
    text = said(isolated, bus=0, fault="1ph", branch_results=True)
    assert text.startswith("at bus 0 converters raise the voltage that drives the fault by up to 24 %"), text
    voltages = results(isolated, table="res_bus_v_sc", bus=0, fault="1ph", branch_results=True)
    assert voltages.vm_b_pu[0] == pytest.approx(SQRT3 * 1.1 * (1.0 + raised / e), rel=1e-9)


def board(net, bus, p_mw):
    """A distribution board at 0.4 kV with a load, behind transformers of 5 MVA."""
    for _ in range(math.ceil(p_mw / 5.0)):
        low = pp.create_bus(net, 0.4)
        pp.create_transformer_from_parameters(net, bus, low, 5.0, 10.5, 0.4, 1.0, 6.0, 0.0, 0.0)
        pp.create_load(net, low, p_mw / math.ceil(p_mw / 5.0))


def second_way(net, bus, sn_mva):
    """Another way from a busbar to a network, through two transformers."""
    between, other = pp.create_bus(net, 0.4), pp.create_bus(net, 20.0)
    pp.create_transformer_from_parameters(net, bus, between, sn_mva, 10.5, 0.4, 1.0, 6.0, 0.0, 0.0)
    pp.create_transformer_from_parameters(net, other, between, sn_mva, 20.0, 0.4, 1.0, 6.0, 0.0, 0.0)
    pp.create_ext_grid(net, other, s_sc_max_mva=300.0, rx_max=0.1, s_sc_min_mva=300.0, rx_min=0.1)


@pytest.mark.parametrize("auxiliaries", [False, True])
def test_a_generator_with_a_transformer_of_its_own_is_named(auxiliaries):
    net = pp.create_empty_network(sn_mva=100.0)
    high, low = pp.create_bus(net, 110.0), pp.create_bus(net, 10.5)
    pp.create_ext_grid(net, high, s_sc_max_mva=1000.0, rx_max=0.1, s_sc_min_mva=800.0, rx_min=0.1)
    pp.create_transformer_from_parameters(net, high, low, 125.0, 115.0, 10.5, 0.3, 12.0, 0.0, 0.0)
    generator(net, low, sn_mva=100.0, vn_kv=10.5)
    if auxiliaries:
        own = pp.create_bus(net, 0.4)
        pp.create_transformer_from_parameters(net, low, own, 1.6, 10.5, 0.4, 1.0, 6.0, 0.0, 0.0)
    text = said(net)
    assert "gen[0]" in text and "trafo[0]" in text and "power station unit" in text
    assert said(net, case="min") == ""  # the factors are 1 there
    # what can be the unit's own needs, up to a tenth of its rating; motors are among them
    motor = dict(cos_phi=0.88, efficiency_percent=96.0, lrc_pu=5.0, rx=0.1, vn_kv=10.0, efficiency_n_percent=96.0, cos_phi_n=0.88)
    for own in (
        lambda net: pp.create_load(net, low, 8.0, 5.0),
        lambda net: pp.create_load(net, low, 16.0, 10.0, scaling=0.5),
        lambda net: pp.create_motor(net, low, 8.0, **motor),
    ):
        unit = copy.deepcopy(net)
        own(unit)
        assert said(unit) == text
    # a busbar that feeds more than that, or has another source, or other lines: a generator like any other
    for add in (
        lambda net: pp.create_load(net, low, 15.0, 5.0),
        lambda net: pp.create_load(net, low, 8.0, 5.0, scaling=2.0),
        lambda net: pp.create_motor(net, low, 9.0, **motor),  # at the shaft; it takes 10.7 MVA
        lambda net: pp.create_sgen(net, low, 0.0, sn_mva=5.0, k=1.2),
        lambda net: line(net, low, pp.create_bus(net, 10.5), 0.1, 0.1),
        lambda net: pp.create_ward(net, low, 15.0, 5.0, 0.0, 0.0),
        lambda net: board(net, low, 15.0),
        lambda net: second_way(net, low, 125.0),
        # a transformer that is open joins nothing
        lambda net: pp.create_switch(net, high, 0, "t", closed=False),
    ):
        busbar = copy.deepcopy(net)
        add(busbar)
        assert said(busbar) == ""
    # its own needs behind the transformer they come through
    behind = copy.deepcopy(net)
    board(behind, low, 5.0)
    assert said(behind) == text


@pytest.mark.parametrize("f_hz", [50.0, 60.0])
def test_the_radial_method_with_several_sources_is_said_to_be_too_low(f_hz):
    """Two sources with different R/X: kappa from R/X at the fault misses the slower d.c. component."""
    net = station(s_sc_mva=300.0, rx=0.1)
    net.f_hz = f_hz
    far = pp.create_bus(net, 10.0)
    line(net, 0, far, 0.2, 0.1, 5.0)
    generator(net, far, sn_mva=10.0, vn_kv=10.5, xdss_pu=0.15)
    text = said(net, topology="radial", ip=True)
    assert text.startswith("at buses 0 and 1 ") and "below that of method C" in text
    # nothing to say without a peak current, for one path from one source, or by method C
    assert said(net, topology="radial") == ""
    assert said(net, ip=True, ith=True) == ""
    alone = copy.deepcopy(net)
    alone.gen["in_service"] = False
    assert said(alone, topology="radial", ip=True, ith=True) == ""
    # nor for half a percent, which is the difference at the bus of the feeder with a generator of 4 MVA
    net.gen["sn_mva"] = 4.0
    by_radial, by_method_c = (results(net, ip=True, topology=topology).ip_ka[0] for topology in ("radial", "auto"))
    assert 0.002 < 1.0 - by_radial / by_method_c < 0.008
    assert said(net, bus=0, topology="radial", ip=True) == ""


def test_the_cap_of_method_b_is_no_word_worth():
    """At 0.4 kV method B gives no more than 1.8, and method C 1.943 for R/X = 0.02."""
    net = station(0.4, 20.0, 0.02)
    table = results(net, ip=True, topology="meshed", kappa_method="B")
    assert table.ip_ka[0] == pytest.approx(1.8 * SQRT2 * table.ikss_ka[0], rel=1e-12)
    assert said(net, ip=True, topology="meshed", kappa_method="B") == ""


def test_an_impedance_at_the_neutral_of_transformers_in_parallel_is_said_to_be_one():
    net = pp.create_empty_network(sn_mva=100.0)
    high, low = pp.create_bus(net, 110.0), pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, high, s_sc_max_mva=1000.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    pp.create_transformer_from_parameters(
        net, high, low, 40.0, 110.0, 10.0, 0.3, 12.0, 0.0, 0.0, shift_degree=330.0, vector_group="Dyn11", vk0_percent=12.0,
        vkr0_percent=0.3, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.5, parallel=2, xn_ohm=0.0, rn_ohm=10.0,
    )
    for fault in ("1ph", "2ph-g"):
        assert "trafo[0]" in said(net, fault=fault) and "one impedance" in said(net, fault=fault)
    for fault in ("2ph", "3ph"):
        assert said(net, fault=fault) == ""
    net.trafo["rn_ohm"] = 0.0
    assert said(net, fault="1ph") == ""


def test_the_neutral_of_a_zigzag_winding_is_no_matter_of_the_other_side():
    """The zero-sequence currents of a zigzag winding balance on every limb: what lies at its neutral is in the
    path of a fault at its own side only."""
    net = pp.create_empty_network(sn_mva=100.0)
    high, low = pp.create_bus(net, 10.0), pp.create_bus(net, 0.4)
    pp.create_ext_grid(net, high, s_sc_max_mva=300.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    pp.create_transformer_from_parameters(
        net, high, low, 1.0, 10.0, 0.4, 1.0, 6.0, 0.0, 0.0, shift_degree=330.0, vector_group="ZNyn11", vk0_percent=6.0,
        vkr0_percent=1.0, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.5, parallel=2, xn_ohm=0.0, rn_ohm=0.05,
    )
    direct = copy.deepcopy(net)
    direct.trafo["rn_ohm"] = 0.0
    assert results(net, fault="1ph").ikss_ka[low] == results(direct, fault="1ph").ikss_ka[low]
    assert said(net, fault="1ph", bus=low) == ""
    assert "one impedance" in said(net, fault="1ph", bus=high)


def test_a_transformer_connected_the_wrong_way_round():
    net = pp.create_empty_network(sn_mva=1.0)
    hv, mv, lv = (pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 10.0))
    pp.create_ext_grid(net, hv, s_sc_max_mva=1000.0, rx_max=0.1)
    pp.create_transformer(net, hv, mv, "25 MVA 110/20 kV")
    pp.create_transformer3w(net, hv, mv, lv, "63/25/38 MVA 110/20/10 kV")
    assert "exchanged" not in said(net)
    for table, buses in (("trafo", ["hv_bus", "lv_bus"]), ("trafo3w", ["mv_bus", "lv_bus"])):
        turned = copy.deepcopy(net)
        turned[table][buses] = turned[table][buses[::-1]].to_numpy()
        expected = f"{table}[0]: the rated voltages of the windings fit vn_kv of the buses better with two of the buses exchanged"
        assert expected in said(turned)


def test_a_line_across_a_step_of_the_nominal_voltage():
    net = station()
    far = pp.create_bus(net, 10.5)
    line(net, 0, far, 0.1, 0.1)
    assert "line[0]" in said(net) and "nominal voltage" in said(net)
    with pytest.warns(UserWarning, match=r"line\[0\].*nominal voltage"):
        perunit.runpp(net)
    net.bus.loc[far, "vn_kv"] = 0.4
    for run in (perunit.calc_sc, perunit.runpp, perunit.rundcpp):
        with pytest.raises(perunit.NetworkError, match=r"line\[0\]\.to_bus .*nominal voltage"):
            run(net)
    # a closed switch with an impedance is a short line
    net.line = net.line.drop(index=0)
    pp.create_switch(net, 0, far, "b", z_ohm=0.1)
    for run in (perunit.calc_sc, perunit.runpp, perunit.rundcpp):
        with pytest.raises(perunit.NetworkError, match=r"switch\[0\]\.element .*nominal voltage"):
            run(net)
    net.bus.loc[far, "vn_kv"] = 10.5
    assert "switch[0]" in said(net) and "nominal voltage" in said(net)
    # an impedance element is in per unit and may join two levels
    net.switch = net.switch.drop(index=0)
    net.bus.loc[far, "vn_kv"] = 0.4
    pp.create_impedance(net, 0, far, 0.01, 0.1, 10.0)
    assert said(net) == ""


def test_a_negative_resistance_has_no_peak_current_and_that_is_said():
    """A negative resistance is an equivalent of something; the initial current is right, the peak factor is not defined."""
    net = station()
    far = pp.create_bus(net, 10.0)
    line(net, 0, far, -0.2, 0.4)
    # the resistance at the far bus is that of the feeder less 0.2 ohm
    z = split(1.1 * 10.0**2 / 200.0, 0.2) + (-0.2 + 0.4j)
    assert z.real < 0.0
    with pytest.warns(UserWarning, match="at bus 1 .* negative resistance"):
        table = results(net, ip=True, ith=True)
    assert table.ikss_ka[1] == pytest.approx(1.1 * 10.0 / (SQRT3 * abs(z)), rel=1e-12)
    assert table[["ip_ka", "ith_ka"]].isna().to_numpy().tolist() == [[False, False], [True, True]]
    assert said(net) == ""


@pytest.mark.parametrize("fault", ["3ph", "1ph", "2ph", "2ph-g"])
def test_a_peak_that_is_not_defined_is_not_zero_in_the_lines_either(fault):
    net = station(x0x_max=1.0, r0x0_max=0.2)
    far = pp.create_bus(net, 10.0)
    line(net, 0, far, -0.2, 0.4, r0_ohm_per_km=0.3, x0_ohm_per_km=1.2)
    line(net, 0, pp.create_bus(net, 10.0), 0.1, 0.4, r0_ohm_per_km=0.3, x0_ohm_per_km=1.2)  # carries nothing
    for method in ({"topology": "radial"}, {"kappa_method": "B", "topology": "meshed"}, {"kappa_method": "C"}):
        with pytest.warns(UserWarning, match="negative resistance"):
            lines = results(net, "res_line_sc", bus=far, fault=fault, ip=True, ith=True, branch_results=True, **method)
        assert lines.ikss_ka[0] > 1.0 and lines.ikss_ka[1] == 0.0
        assert lines[["ip_ka", "ith_ka"]].isna().all(axis=None), method


def test_the_peak_factor_that_is_not_defined_is_the_one_of_the_column():
    """Two paths in parallel, one with a negative resistance: R of the whole is negative at one of the two
    frequencies only. The peak current of method B goes by 50 Hz, the thermal equivalent one by 20 Hz."""
    feeder = 1.1 * 10.0**2 / 500.0

    def parallel(a, b, share):
        a, b = complex(a.real, a.imag * share), complex(b.real, b.imag * share)
        return 1j * feeder * share + a * b / (a + b)

    options = dict(kappa_method="B", topology="meshed")
    for paths, defined in (((0.2 + 0.5j, -0.5 + 0.2j), "ith_ka"), ((1.0 + 0.5j, -0.5 + 1.0j), "ip_ka")):
        z50, z20 = parallel(*paths, 1.0), parallel(*paths, 0.4)
        assert (z50.real < 0.0 < z20.real) if defined == "ith_ka" else (z20.real < 0.0 < z50.real)
        net = station(s_sc_mva=500.0, rx=0.0)
        far = pp.create_bus(net, 10.0)
        for z in paths:
            line(net, 0, far, z.real, z.imag)
        other = {"ith_ka": "ip_ka", "ip_ka": "ith_ka"}[defined]
        current = 1.1 * 10.0 / (SQRT3 * abs(z50))
        if defined == "ip_ka":
            expected = min(1.15 * kappa(z50.real / z50.imag), 2.0) * math.sqrt(2.0) * current
        else:
            expected = current * math.sqrt(1.0 + heat_factor(kappa(z20.real / z20.imag * 0.4), 1.0))
        with pytest.warns(UserWarning, match=f"can grow: .* {other} is NaN"):
            row = results(net, bus=far, ip=True, ith=True, **options).loc[far]
        assert row[defined] == pytest.approx(expected, rel=1e-12) and np.isnan(row[other])
        # nothing is said of a column nobody asked for, and of one that has a value that it is not the whole of it
        alone = said(net, bus=far, **{defined[:-3]: True}, **options)
        assert f"{defined} of the fault is by the factors of the standard" in alone and other not in alone
        assert f"{other} is NaN" in said(net, bus=far, **{other[:-3]: True}, **options)


def test_what_goes_by_method_c_is_refused_at_other_frequencies():
    net = station()
    net.f_hz = 16.7
    far = pp.create_bus(net, 10.0)
    line(net, 0, far, 0.4, 0.1)
    line(net, 0, far, 0.1, 0.4)
    meshed_b = dict(kappa_method="B", topology="meshed")
    for refused in (dict(ip=True), dict(ith=True), dict(ith=True, **meshed_b), dict(ip=True, ith=True, **meshed_b)):
        with pytest.raises(ValueError, match="50 and 60 Hz"):
            results(net, **refused)
    # the peak current by method B takes R/X at the frequency of the network
    assert results(net, ip=True, **meshed_b).ip_ka.notna().all()
    # and nobody is sent to a method that is refused here
    assert said(net, ip=True, ith=True, topology="radial") == ""
    net.f_hz = 50.0
    assert "use method C" in said(net, ip=True, ith=True, topology="radial")


def test_a_line_of_negative_length_is_refused():
    net = station()
    line(net, 0, pp.create_bus(net, 10.0), 0.1, 0.1, -1.0)
    for run in (perunit.calc_sc, perunit.runpp, perunit.rundcpp):
        with pytest.raises(perunit.NetworkError, match=r"line\[0\]\.length_km"):
            run(net)


# --- the impedances of transformers, lines and impedance elements -----------------


def transformer(sn_mva=63.0, vn=(110.0, 21.0), vk=14.0, vkr=0.5, buses=(110.0, 20.0), s_sc_mva=2500.0, **values):
    net = pp.create_empty_network(sn_mva=100.0)
    high, low = (pp.create_bus(net, vn_kv) for vn_kv in buses)
    pp.create_ext_grid(net, high, s_sc_max_mva=s_sc_mva, rx_max=0.1, s_sc_min_mva=0.6 * s_sc_mva, rx_min=0.1)
    pp.create_transformer_from_parameters(net, high, low, sn_mva, *vn, vkr, vk, 0.0, 0.0, **values)
    return net


def test_a_fault_does_not_depend_on_the_tap_position():
    """The impedance is that of the principal tap, which K_T is made for, also with a table of impedances per tap.

    63 MVA, 110/21 kV, 14 %: Z_T = 0.14 * 21^2 / 63 = 0.98 ohm, K_T = 0.95 * 1.1 / (1 + 0.6 x_T).
    pandapower takes the short-circuit voltage of the table's row for tap_pos, but the ratio of the
    principal tap: neither the standard's impedance nor that of the state the transformer is in.
    """
    from reading import for_pandapower

    x_t = math.sqrt(0.14**2 - 0.005**2)
    k_t = 0.95 * 1.1 / (1.0 + 0.6 * x_t)
    z_q = split(1.1 * 110.0**2 / 2500.0, 0.1) * (21.0 / 110.0) ** 2
    by_hand = 1.1 * 20.0 / (SQRT3 * abs(z_q + k_t * (0.005 + 1j * x_t) * 21.0**2 / 63.0))
    tap = dict(tap_side="hv", tap_neutral=0, tap_min=-8, tap_max=8, tap_step_percent=1.25, tap_changer_type="Tabular")
    steps = np.arange(-8, 9)
    plain = {case: results(transformer(), case=case) for case in ("max", "min")}
    assert plain["max"].ikss_ka[1] == pytest.approx(by_hand, rel=1e-12)
    for position in (-8, 0, 8, 20):  # no row of the table is needed for the position
        net = transformer(tap_pos=position, **tap)
        net.trafo["tap_dependency_table"], net.trafo["id_characteristic_table"] = True, 0
        net["trafo_characteristic_table"] = pd.DataFrame({
            "id_characteristic": 0, "step": steps, "voltage_ratio": 1 + 0.0125 * steps, "angle_deg": 0.0,
            "vk_percent": 14.0 + 0.25 * steps, "vkr_percent": 0.5,
        })
        for case in ("max", "min"):
            pd.testing.assert_frame_equal(results(net, case=case), plain[case])
            other = for_pandapower(net, {"case": case})
            sc.calc_sc(other, case=case)
            assert np.allclose(other.res_bus_sc.ikss_ka, plain[case].ikss_ka, rtol=1e-9)


def three_windings(vn, sn_mva, vk, vkr, s_sc_mva, **values):
    net = pp.create_empty_network(sn_mva=100.0)
    buses = [pp.create_bus(net, vn_kv) for vn_kv in vn]
    pp.create_ext_grid(net, buses[0], s_sc_max_mva=s_sc_mva, rx_max=0.1, s_sc_min_mva=0.6 * s_sc_mva, rx_min=0.1)
    pp.create_transformer3w_from_parameters(net, *buses, *vn, *sn_mva, *vk, *vkr, 0.0, 0.0, **values)
    return net


def test_a_fault_does_not_depend_on_the_tap_position_of_three_windings_either():
    data = ((110.0, 35.0, 10.0), (50.0, 50.0, 50.0), (10.5, 6.5, 17.5), (0.35, 0.3, 0.4), 2500.0)
    steps = np.arange(-8, 9)
    for position in (-8, 8):
        net = three_windings(*data, tap_side="hv", tap_neutral=0, tap_step_percent=1.25, tap_pos=position, tap_changer_type="Tabular")
        net.trafo3w["tap_dependency_table"], net.trafo3w["id_characteristic_table"] = True, 0
        net["trafo_characteristic_table"] = pd.DataFrame({
            "id_characteristic": 0, "step": steps, "voltage_ratio": 1 + 0.0125 * steps, "angle_deg": 0.0,
            "vk_hv_percent": 10.5 * (1 + 0.02 * steps), "vkr_hv_percent": 0.35, "vk_mv_percent": 6.5, "vkr_mv_percent": 0.3,
            "vk_lv_percent": 17.5 * (1 + 0.02 * steps), "vkr_lv_percent": 0.4,
        })
        for case in ("max", "min"):
            pd.testing.assert_frame_equal(results(net, case=case), results(three_windings(*data), case=case))


def test_k_t_of_three_windings_takes_the_voltage_factor_of_the_lower_voltage_of_each_pair():
    """10/0.4/0.4 kV: with a tolerance of 6 % c_max is 1.05 at 0.4 kV, as for a transformer of two windings."""
    split_winding = three_windings((10.0, 0.4, 0.4), (4.0, 2.0, 2.0), (7.0, 12.0, 7.0), (0.8, 1.0, 0.8), 400.0)
    two = transformer(2.0, (10.0, 0.4), 7.0, 0.8, (10.0, 0.4), 400.0)
    for tolerance in (6, 10):
        a, b = (results(net, lv_tol_percent=tolerance).ikss_ka[1] for net in (split_winding, two))
        assert a == pytest.approx(b, rel=1e-12)
    # pandapower has 1.1 for every pair: the same at 10 percent only
    for tolerance, same in ((10, True), (6, False)):
        other = copy.deepcopy(split_winding)
        sc.calc_sc(other, lv_tol_percent=tolerance)
        ours = results(split_winding, lv_tol_percent=tolerance).ikss_ka
        assert np.allclose(other.res_bus_sc.ikss_ka, ours, rtol=1e-9) == same


def test_the_charging_of_a_cable_is_left_out_also_if_it_is_an_impedance_element():
    """110 kV, 500 MVA, 40 km of 0.04 + j0.12 ohm/km and 200 nF/km: the same cable as a line and as an impedance."""
    def cable(as_line):
        net = station(110.0, 500.0, 0.1)
        far = pp.create_bus(net, 110.0)
        if as_line:
            pp.create_line_from_parameters(net, 0, far, 40.0, 0.04, 0.12, 200.0, 1.0, endtemp_degree=20.0)
        else:
            z_base = 110.0**2 / 100.0
            half = 2 * math.pi * 50.0 * 200e-9 * 40.0 * z_base / 2
            pp.create_impedance(net, 0, far, 1.6 / z_base, 4.8 / z_base, 100.0, bf_pu=half, bt_pu=half, gf_pu=0.0, gt_pu=0.0)
        return net

    by_hand = 1.1 * 110.0 / (SQRT3 * abs(split(1.1 * 110.0**2 / 500.0, 0.1) + (1.6 + 4.8j)))
    for as_line in (True, False):
        assert results(cable(as_line)).ikss_ka[1] == pytest.approx(by_hand, rel=1e-12)


LEGS = {
    "two reactors": (0.0, -0.05, 0.0, -0.03),
    "one reactor": (0.0, 0.0, 0.0, -0.05),
    "a cable with a reactor": (0.0, 0.04, 0.0, -0.01),
    "losses": (0.01, 0.05, 0.02, -0.03),
}


@pytest.mark.parametrize("legs", list(LEGS))
def test_what_an_impedance_element_has_to_earth_is_left_out(legs):
    """Reactors and capacitances are no part of a fault, neither as net.shunt nor as legs of an element."""
    for resistance in (0.02, 1e-6, 1e-9, 3e-10, 0.0):
        net = station()
        far = pp.create_bus(net, 10.0)
        pp.create_impedance(net, 0, far, resistance, 0.1, 20.0)
        g_from, b_from, g_to, b_to = LEGS[legs]
        other = copy.deepcopy(net)
        other.impedance[["gf_pu", "bf_pu", "gt_pu", "bt_pu"]] = g_from, b_from, g_to, b_to
        if resistance == 0.0 and b_from * b_to < 0.0:
            continue  # without resistance that is what a transformer looks like, see below
        for case in ("max", "min"):
            options = dict(case=case, ip=True, ith=True)
            assert np.allclose(results(other, **options), results(net, **options), rtol=1e-12, equal_nan=True)


@pytest.mark.parametrize(
    "r, x, charging, ratio, shift",
    [
        (0.004, 0.12, 0.0, 1.05, 0.0), (0.004, 0.12, 0.0, 0.95, 0.0), (0.002, 0.05, 0.1, 1.05, 0.0), (0.002, 0.05, 0.5, 0.95, 0.0),
        (0.02, 0.1, 0.0, 1.0, 30.0), (0.02, 0.1, 0.3, 1.05, -30.0), (0.005, 0.1, 0.0, 1.0, 5.0), (0.0, 0.1, 0.0, 0.9, 0.0),
        (0.0, 0.1, 0.1, 1.1, 0.0), (0.0, 0.1, 0.0, 1.0, 150.0), (0.01, 0.08, 0.2, 0.98, 180.0),
    ],
)  # fmt: skip
def test_a_pi_section_that_stands_for_a_transformer_is_one(r, x, charging, ratio, shift):
    """Its ratio stays, its charging goes, its angle is that of a vector group. For the lowest currents, where the
    transformer has no K_T, everything is that of the transformer: also the peak current by method C, at another
    frequency, and the currents of the three lines before it in a line-to-line fault."""
    net = pp.create_empty_network(sn_mva=100.0)
    grid, high, low = (pp.create_bus(net, vn_kv) for vn_kv in (110.0, 110.0, 20.0))
    pp.create_ext_grid(net, grid, s_sc_min_mva=1500.0, rx_min=0.1, s_sc_max_mva=2500.0, rx_max=0.1)
    line(net, grid, high, 0.1, 0.4, 10.0)
    line(net, low, pp.create_bus(net, 20.0), 0.2, 0.3)
    other = copy.deepcopy(net)
    z = 100.0 * abs(complex(r, x))
    pp.create_transformer_from_parameters(net, high, low, 40.0, 110.0 * ratio, 20.0, 100.0 * r, z, 0.0, 0.0, shift_degree=shift)
    pi_section(other, high, low, r, x, charging, ratio, shift, 40.0)
    for fault in ("3ph", "2ph"):
        options = dict(fault=fault, case="min", ip=True, ith=True)
        assert np.allclose(results(other, **options), results(net, **options), rtol=1e-9, equal_nan=True)
        for bus in (low, high):
            lines, expected = (results(n, "res_line_sc", bus=bus, branch_results=True, **options) for n in (other, net))
            assert expected.ikss_ka[0] > 0.1
            for column in expected:
                if column.endswith("_degree"):  # a current that is zero has none
                    continue
                assert np.allclose(lines[column], expected[column], rtol=1e-9, atol=1e-9, equal_nan=True), (fault, bus, column)


FEW_DIGITS = {"10 digits": 1e-8, "9 digits": 1e-7, "float32": 1e-6, "7 digits": 1e-5, "6 digits": 1e-4, "5 digits": 1e-3, "4 digits": 1e-2}


@pytest.mark.parametrize("how", [*FEW_DIGITS, "5 decimals"])
@pytest.mark.parametrize("ratio, shift, expected", [(1.0, 150.0, 6.1417), (1.0, 30.0, 6.1417), (1.05, 0.0, 6.1824), (0.95, 0.0, 6.0951)])
def test_a_transformer_written_as_an_impedance_element_is_one_with_few_digits_too(ratio, shift, expected, how):
    """110/20 kV, 25 MVA, z = 0.005 + j0.12, behind 3000 MVA with R/X = 0.1, written as an impedance element.

    On 100 MVA the fault at 20 kV sees 1.1 * 100/3000 at the angle of R/X = 0.1 over the square of the ratio, and
    4 * (0.005 + j0.12). The values of the element are the ones of a table: a digit less moves the result by about as
    much. When ratio and angle were read from values that agree to nine digits only, nine digits gave 7.053 kA with 150
    degrees, 6.185 with 30, 5.869 with a ratio of 1.05 and 6.441 with one of 0.95.
    """
    net = station(110.0, 3000.0, 0.1)
    low = pp.create_bus(net, 20.0)
    pi_section(net, 0, low, 0.005, 0.12, 0.0, ratio, shift, 25.0)
    by_hand = 1.1 * 100.0 / (SQRT3 * 20.0) / abs(split(1.1 * 100.0 / 3000.0, 0.1) / ratio**2 + 4.0 * (0.005 + 0.12j))
    assert by_hand == pytest.approx(expected, abs=5e-5)
    net = rounded(net, how)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert results(net).ikss_ka[low] == pytest.approx(by_hand, rel=FEW_DIGITS.get(how, 1e-3))
        assert results(net, fault="2ph").ikss_ka[low] == pytest.approx(SQRT3 / 2.0 * by_hand, rel=FEW_DIGITS.get(how, 1e-3))


@pytest.mark.parametrize("how", ["9 digits", "float32", "6 digits", "5 digits"])
@pytest.mark.parametrize("shift", [30.0, 150.0, 330.0])
def test_a_transformer_and_an_impedance_element_with_few_digits_turn_alike(shift, how):
    """The two ways of the next test, 2.18767 kA: the angles agree as far as the digits of the element go. With the
    ratio and the angle lost, six digits gave 2.2141 kA for 30 degrees and 1.8732 for 150, and a warning that the
    phase shifts of the two do not add up; a line-to-line fault was refused."""
    net = station(110.0, 500.0, 0.1)
    far = pp.create_bus(net, 110.0)
    line(net, far, pp.create_bus(net, 110.0), 0.1, 0.4)
    z = 0.002 + 0.08j
    pp.create_transformer_from_parameters(net, 0, far, 100.0, 110.0, 110.0, 0.2, 100.0 * abs(z), 0.0, 0.0, shift_degree=shift)
    pi_section(net, 0, far, z.real, z.imag, 0.0, 1.0, shift, 100.0)
    net = rounded(net, how)
    options = dict(case="min", ip=True, branch_results=True, bus=far)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert results(net, **options).ikss_ka[far] == pytest.approx(2.18767, rel=max(FEW_DIGITS[how], 3e-6))
        assert results(net, fault="2ph", **options).ikss_ka[far] == pytest.approx(SQRT3 / 2.0 * 2.18767, rel=max(FEW_DIGITS[how], 3e-6))
        # the voltages without load are known: no current worth a word flows in the loop
        assert results(net, "res_trafo_sc", **options).vm_hv_pu.notna().all()


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "of_transformer, of_element, expected",
    [
        (0.0, 0.0, 2.18767), (30.0, 30.0, 2.18767), (330.0, -30.0, 2.18767), (150.0, 150.0, 2.18767),
        (0.0, 8.0, 2.24073), (30.0, 22.0, 2.24073), (0.0, 30.0, 2.91864), (150.0, 120.0, 2.91864),
    ],
)  # fmt: skip
def test_an_impedance_element_and_a_transformer_beside_it_turn_alike(of_transformer, of_element, expected, reverse):
    """110 kV, 500 MVA with R/X = 0.1, two ways of z = 0.002 + j0.08 on 100 MVA in parallel; lowest currents.

    Where both turn the voltage by the same angle, its size makes no difference: the fault sees Z_Q + z/2, 1/2.18767 of
    the 0.52486 kA of 100 MVA. Where they do not, the element is a phase shifter in a loop, and the fault sees more or
    less than that. The other way round an element is one of the opposite angle.

    A fault leaves the vector groups out. With the angle of the element left in, a pair that turns by 30 degrees gave
    2.91864 kA, as if one of the two turned alone, and a line-to-line fault was refused.
    """
    z, z_q = 0.002 + 0.08j, split(100.0 / 500.0, 0.1)
    net = station(110.0, 500.0, 0.1)
    far = pp.create_bus(net, 110.0)
    line(net, far, pp.create_bus(net, 110.0), 0.1, 0.4)
    pp.create_transformer_from_parameters(net, 0, far, 100.0, 110.0, 110.0, 0.2, 100.0 * abs(z), 0.0, 0.0, shift_degree=of_transformer)
    if reverse:
        pi_section(net, far, 0, z.real, z.imag, 0.0, 1.0, -of_element, 100.0)
    else:
        pi_section(net, 0, far, z.real, z.imag, 0.0, 1.0, of_element, 100.0)
    # two ways that turn by d against each other: nodal equations of the two buses
    turn = np.exp(1j * np.deg2rad(of_element - of_transformer))
    nodal = np.array([[1 / z_q + 2 / z, -(1 + turn) / z], [-(1 + 1 / turn) / z, 2 / z]])
    by_hand = 100.0 / (SQRT3 * 110.0) / abs(np.linalg.inv(nodal)[1, 1])
    assert by_hand == pytest.approx(expected, abs=5e-6)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert results(net, case="min").ikss_ka[far] == pytest.approx(by_hand, rel=1e-12)
        two_lines = results(net, case="min", fault="2ph").ikss_ka[far]
    # the negative sequence is turned the other way, which changes its impedance as little or as much
    assert two_lines == pytest.approx(SQRT3 / 2.0 * by_hand, rel=1e-12)


def test_impedance_elements_beside_a_transformer_of_three_windings():
    """110/20/10 kV, with an element or a transformer from the high side to either of the others."""
    net = pp.create_empty_network(sn_mva=100.0)
    high, medium, low = (pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 10.0))
    pp.create_ext_grid(net, high, s_sc_min_mva=1500.0, rx_min=0.1)
    for bus, vn_kv in ((medium, 20.0), (low, 10.0)):
        line(net, bus, pp.create_bus(net, vn_kv), 0.2, 0.3)
    pp.create_transformer3w_from_parameters(
        net, high, medium, low, 110.0, 20.0, 10.0, 40.0, 40.0, 25.0, 10.0, 11.0, 6.0, 0.3, 0.3, 0.3, 0.0, 0.0,
        shift_mv_degree=150.0, shift_lv_degree=330.0,
    )  # fmt: skip
    other = copy.deepcopy(net)
    r, x = 0.004, 0.12
    for bus, vn_kv, shift in ((medium, 20.0, 150.0), (low, 10.0, -30.0)):
        pp.create_transformer_from_parameters(net, high, bus, 40.0, 110.0, vn_kv, 100.0 * r, 100.0 * abs(complex(r, x)), 0.0, 0.0, shift_degree=shift)
        pi_section(other, high, bus, r, x, 0.0, 1.0, shift, 40.0)
    for fault in ("3ph", "2ph"):
        options = dict(fault=fault, case="min", ip=True, ith=True)
        assert np.allclose(results(other, **options), results(net, **options), rtol=1e-10, equal_nan=True)
        for bus in (medium, low):
            for table in ("res_line_sc", "res_trafo3w_sc"):
                a, b = (results(n, table, bus=bus, branch_results=True, **options) for n in (other, net))
                flowing = [column for column in b if column.endswith("_ka")]
                assert np.allclose(a[flowing], b[flowing], rtol=1e-9, atol=1e-9, equal_nan=True), (fault, bus, table)


def test_vector_groups_in_parallel_that_do_not_agree_are_said():
    """A three-phase fault leaves them out, whatever they are; an unbalanced one is refused."""
    net = station(110.0, 500.0, 0.1)
    far = pp.create_bus(net, 20.0)
    for shift in (30.0, 330.0):
        pp.create_transformer_from_parameters(net, 0, far, 40.0, 110.0, 20.0, 0.4, 12.0, 0.0, 0.0, shift_degree=shift)
    apart = pp.create_bus(net, 110.0)
    pp.create_ext_grid(net, apart, s_sc_max_mva=500.0, rx_max=0.1)
    around = r"trafo\[0\](,| and) trafo\[1\]: the phase shifts around the loop these are in do not add up"
    with pytest.warns(UserWarning, match=around + r"\. A three-phase fault leaves them out"):
        ikss_ka = results(net, ip=True).ikss_ka
    with pytest.raises(ValueError, match=around):
        results(net, fault="2ph")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        results(net, bus=apart)  # not where they are
        net.trafo["shift_degree"] = 30.0, -330.0
        assert (results(net, ip=True).ikss_ka == ikss_ka).all()


def test_what_can_be_a_line_or_a_transformer_is_said_where_it_matters():
    """A charging of 0.86 p.u. makes both legs capacitive in spite of the ratio of 0.98. Without resistance a line with
    such legs has the same four admittances; with one the two are told apart, and the ratio counts."""

    def network(r):
        net = station(110.0, 5000.0, 0.1)
        pi_section(net, 0, pp.create_bus(net, 110.0), r, 0.05, 0.86, 0.98, 0.0, 100.0)
        return net

    net = network(0.0)
    assert net.impedance.bf_pu[0] > 0.0 and net.impedance.bt_pu[0] > 0.0
    for calculate in (perunit.calc_sc, perunit.rundcpp):
        with pytest.warns(UserWarning, match=r"impedance\[0\]: can be a line .* or a transformer .* taken for a line"):
            calculate(net)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        # the four admittances are all that a power flow needs
        perunit.runpp(net)
        net = network(0.002)
        perunit.rundcpp(net)
        ikss_ka = results(net).ikss_ka[1]
    seen = split(1.1 * 100.0 / 5000.0, 0.1) / 0.98**2 + complex(0.002, 0.05)
    # the voltage of the source is that of the faulted bus, 1.1 p.u.
    assert ikss_ka == pytest.approx(1.1 / abs(seen) * 100.0 / SQRT3 / 110.0, rel=1e-9)


# --- data that a fault does not read ---------------------------------------------


def everything():
    """A network with a row in every table a fault can meet, and data for faults."""
    net = pp.create_empty_network(sn_mva=100.0)
    a, b, c, d, e = (pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 20.0, 10.0, 0.4))
    pp.create_ext_grid(net, a, s_sc_max_mva=2500.0, rx_max=0.1, s_sc_min_mva=1500.0, rx_min=0.1)
    pp.create_transformer3w_from_parameters(
        net, a, b, d, 110.0, 20.0, 10.0, 40.0, 40.0, 25.0, 10.0, 11.0, 6.0, 0.3, 0.3, 0.3, 20.0, 0.05, shift_mv_degree=0.0, shift_lv_degree=330.0
    )
    pp.create_line_from_parameters(net, b, c, 5.0, 0.2, 0.12, 250.0, 0.4, endtemp_degree=80.0, g_us_per_km=0.1)
    pp.create_transformer_from_parameters(net, d, e, 1.6, 10.0, 0.4, 1.0, 6.0, 2.0, 0.1, shift_degree=330.0, vector_group="Dyn11")
    pp.create_impedance(net, b, c, 0.01, 0.1, 10.0)
    pp.create_load(net, c, 1.0, 0.2)
    pp.create_shunt(net, d, -1.0)
    pp.create_ward(net, c, 0.1, 0.1, 0.1, 0.1)
    pp.create_xward(net, c, 0.1, 0.1, 0.1, 0.1, 0.1, 0.5, 1.0)
    pp.create_motor(net, e, 0.1, 0.85, 95.0, 100.0, lrc_pu=6.0, rx=0.4, vn_kv=0.4, efficiency_n_percent=95.0, cos_phi_n=0.85)
    pp.create_sgen(net, c, 1.0, sn_mva=1.0, k=1.2)
    pp.create_gen(net, d, 5.0, vm_pu=1.0, sn_mva=6.0, vn_kv=10.5, xdss_pu=0.15, rdss_ohm=0.05, cos_phi=0.8)
    pp.create_asymmetric_load(net, e, 0.01, 0.02, 0.03)
    net["user_pf_options"] = {"init": "flat"}
    return net


@pytest.mark.parametrize(
    "table, columns",
    [
        ("line", ["c_nf_per_km", "g_us_per_km", "max_i_ka", "df"]),
        ("trafo", ["pfe_kw", "i0_percent", "shift_degree", "df", "tap_pos", "tap_step_percent"]),
        ("trafo3w", ["pfe_kw", "i0_percent", "shift_mv_degree", "shift_lv_degree", "tap_pos"]),
        ("load", ["p_mw", "q_mvar", "scaling", "const_z_p_percent"]),
        ("shunt", ["p_mw", "q_mvar", "vn_kv"]),
        ("ward", ["ps_mw", "qz_mvar"]),
        ("xward", ["ps_mw", "qz_mvar", "r_ohm", "x_ohm", "vm_pu"]),
        ("motor", ["cos_phi", "efficiency_percent", "loading_percent"]),
        ("sgen", ["p_mw", "q_mvar"]),
        ("gen", ["p_mw", "vm_pu"]),
        ("ext_grid", ["vm_pu", "va_degree"]),
    ],
)
def test_what_a_fault_does_not_read_may_be_missing(table, columns):
    net = everything()
    complete = {case: results(net, case=case, ip=True) for case in ("max", "min")}
    for column in columns:
        assert column in net[table]
        for incomplete in ("empty", "absent"):
            other = copy.deepcopy(net)
            if incomplete == "empty":
                other[table][column] = np.nan
            else:
                del other[table][column]
            for case, expected in complete.items():
                pd.testing.assert_frame_equal(results(other, case=case, ip=True), expected)


def test_the_share_of_the_leakage_at_either_winding_is_not_read():
    net = everything()
    for column in ("leakage_resistance_ratio_hv", "leakage_reactance_ratio_hv"):
        expected = results(net, ip=True)
        net.trafo[column] = np.nan
        pd.testing.assert_frame_equal(results(net, ip=True), expected)


def test_the_power_factor_of_a_generator_is_for_the_highest_currents():
    net = everything()
    expected = results(net, case="min")
    net.gen["cos_phi"] = np.nan
    pd.testing.assert_frame_equal(results(net, case="min"), expected)  # K_G is 1 there
    with pytest.raises(perunit.NetworkError, match=r"gen\[0\]\.cos_phi"):
        results(net)


def test_k_t_takes_the_voltage_factor_of_the_lower_voltage_whichever_side_it_is_entered_at():
    """With a tolerance of 6 % c_max is 1.05 at low voltage and 1.10 above."""
    net = transformer(1.0, (10.0, 0.4), 6.0, 1.0, buses=(10.0, 0.4), s_sc_mva=300.0)
    other = copy.deepcopy(net)
    for a, b in (("hv_bus", "lv_bus"), ("vn_hv_kv", "vn_lv_kv")):
        other.trafo[a], other.trafo[b] = net.trafo[b], net.trafo[a]
    x = math.sqrt(0.06**2 - 0.01**2)
    z = split(1.1 * 0.4**2 / 300.0, 0.1) + 0.95 * 1.05 / (1.0 + 0.6 * x) * 0.4**2 * complex(0.01, x)
    for n in (net, other):
        assert results(n, lv_tol_percent=6).ikss_ka[1] == pytest.approx(1.05 * 0.4 / (SQRT3 * abs(z)), rel=1e-12)


def test_method_b_that_is_not_needed_is_not_refused():
    net = station()
    # the search of paths that perunit does not do is for the peak factor only
    assert results(net, kappa_method="B").equals(results(net))
    with pytest.raises(NotImplementedError):
        results(net, kappa_method="B", ip=True)


def test_a_network_with_asymmetric_loads_equals_pandapower():
    import pandapower.networks as nw

    net = nw.ieee_european_lv_asymmetric()
    net.line["endtemp_degree"] = 80.0
    assert len(net.asymmetric_load) == 55
    for case in ("max", "min"):
        other = copy.deepcopy(net)
        sc.calc_sc(other, case=case)
        table = results(net, case=case)
        assert np.allclose(table.ikss_ka, other.res_bus_sc.ikss_ka, rtol=1e-9)
    # one that feeds in is still refused: it would be missing from the highest currents
    pp.create_asymmetric_sgen(net, net.bus.index[-1], 0.001, 0.0, 0.0)
    with pytest.raises(perunit.NetworkError, match="asymmetric_sgen"):
        perunit.calc_sc(net)
