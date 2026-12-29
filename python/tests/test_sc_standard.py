"""perunit.calc_sc against IEC 60909-0:2016 worked by hand, where pandapower is no reference.

pandapower 3.5.6 is what perunit's short-circuit currents are compared
with in general (``test_calc_sc.py``). In the places tested here the two
differ on purpose, so every expected number is worked from the formulas in
the test itself. ``docs/reports/M2S.md`` and ``docs/reports/S.md`` list the
differences, and what each follows from.
"""

import copy
import math

import numpy as np
import pandapower as pp
import pytest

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
    for seed in range(40):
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
    assert tried > 30
