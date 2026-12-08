"""Peak currents by method c of IEC 60909-0:2016, worked from the formulas, where perunit and pandapower differ.

Two small networks whose currents are written out below with nothing but
the formulas of the standard: the impedance of a feeder, of a generator
with its correction factor ``K_G`` and its fictitious resistance, of an
asynchronous motor, and the peak factor
``kappa = 1.02 + 0.98 exp(-3 R/X)`` with ``R/X = (R_c / X_c) (f_c / f)``
from the impedance at the equivalent frequency ``f_c = 20 Hz``.

In both, the reading "every reactance of the network is taken at 20 Hz"
gives perunit's number, and the reading the test names gives pandapower's.
The first network has one path, where method c has to give the ratio R/X
of that path: this decides which reading is right there. The formulas are
written from the standard as the author knows it; the text was not at
hand, and no figure of IEC TR 60909-4 is used.
"""

import math

import pandapower as pp
import pandapower.shortcircuit
import pytest

import perunit

C_MAX, UN, F, FC = 1.1, 10.0, 50.0, 20.0


def kappa(rx):
    return 1.02 + 0.98 * math.exp(-3.0 * rx)


def currents(net, program):
    program(net, case="max", ip=True, kappa_method="C")
    return net.res_bus_sc.ikss_ka.tolist(), net.res_bus_sc.ip_ka.tolist()


def test_one_path_from_a_feeder_without_resistance():
    """Feeder 500 MVA with R/X = 0, 5 km of line 0.20 + j0.35 ohm/km, fault at the end.

    Z_Q = c Un^2 / S"kQ = 0.22 ohm, all reactance. R = 1.0 ohm,
    X = 0.22 + 1.75 = 1.97 ohm, I"k = c Un / (sqrt(3) |Z|) = 2.8746 kA.
    One path: R/X = 1.0 / 1.97 = 0.50761, kappa = 1.23373, ip = 5.0155 kA.
    Method c with every reactance at 20 Hz: (1.0 / (0.4 * 1.97)) * 0.4, the
    same. With the feeder's reactance left at 50 Hz:
    (1.0 / (0.22 + 0.4 * 1.75)) * 0.4 = 0.43478, kappa = 1.28592,
    ip = 5.2277 kA, which is 4.2 % more than the path itself gives.
    """
    x_q = C_MAX * UN**2 / 500.0
    r, x = 0.20 * 5.0, x_q + 0.35 * 5.0
    ik = C_MAX * UN / (math.sqrt(3.0) * math.hypot(r, x))
    of_the_path = kappa(r / x) * math.sqrt(2.0) * ik
    feeder_left_at_50_hz = kappa(r / (x_q + 0.35 * 5.0 * FC / F) * FC / F) * math.sqrt(2.0) * ik
    assert (ik, of_the_path, feeder_left_at_50_hz) == pytest.approx((2.8746, 5.0155, 5.2277), abs=5e-5)

    net = pp.create_empty_network()
    a, b = pp.create_bus(net, UN), pp.create_bus(net, UN)
    pp.create_ext_grid(net, a, s_sc_max_mva=500.0, rx_max=0.0)
    pp.create_line_from_parameters(net, a, b, length_km=5.0, r_ohm_per_km=0.20, x_ohm_per_km=0.35, c_nf_per_km=0, max_i_ka=1)
    ikss, ip = currents(net, perunit.calc_sc)
    assert ikss[b] == pytest.approx(ik, rel=1e-9) and ip[b] == pytest.approx(of_the_path, rel=1e-9)
    ikss, ip = currents(net, pandapower.shortcircuit.calc_sc)
    assert ikss[b] == pytest.approx(ik, rel=1e-9) and ip[b] == pytest.approx(feeder_left_at_50_hz, rel=1e-9)


def test_a_generator_and_a_motor_at_one_bus():
    """Generator 33.75 MVA, 10.5 kV, x"d = 0.18, R_G = 0.0245 ohm, cos phi 0.8; motor 2.5 MW at the same 10 kV bus; 1 km of line.

    X"d = 0.18 * 10.5^2 / 33.75 = 0.588 ohm,
    K_G = (Un / U_rG) c / (1 + x"d sin phi) = 0.94550.
    Motor: S_rM = 2.5 / (0.88 * 0.95), Z_M = Un^2 / (6 S_rM) = 5.5733 ohm with R/X = 0.1.
    For the peak current the generator has R_Gf = 0.07 X"d (U_rG above 1 kV, S_rG below 100 MVA).
    Bus A (generator and motor): I"k = 12.5511 kA; the two in parallel at
    20 Hz give R/X = 0.07266 and ip = 32.0931 kA; the generator alone gives
    0.07000 and 32.2051 kA. Bus B behind 0.1 + j0.3 ohm: I"k = 7.7935 kA,
    ip = 17.7333 kA against 17.8799 kA.
    """
    x_g = 0.18 * 10.5**2 / 33.75
    k_g = UN / 10.5 * C_MAX / (1.0 + 0.18 * math.sqrt(1.0 - 0.8**2))
    z_g, z_g_c = k_g * complex(0.0245, x_g), k_g * complex(0.07 * x_g, x_g * FC / F)
    x_m = UN**2 / (6.0 * 2.5 / (0.88 * 0.95)) / math.sqrt(1.0 + 0.1**2)
    z_m, z_m_c = complex(0.1 * x_m, x_m), complex(0.1 * x_m, x_m * FC / F)
    z_l, z_l_c = complex(0.1, 0.3), complex(0.1, 0.3 * FC / F)

    def parallel(p, q):
        return p * q / (p + q)

    def peak(z, z_c):
        return kappa(z_c.real / z_c.imag * FC / F) * math.sqrt(2.0) * C_MAX * UN / (math.sqrt(3.0) * abs(z))

    both, both_c = parallel(z_g, z_m), parallel(z_g_c, z_m_c)
    ik = [C_MAX * UN / (math.sqrt(3.0) * abs(z)) for z in (both, both + z_l)]
    every_source = [peak(both, both_c), peak(both + z_l, both_c + z_l_c)]
    generator_alone = [peak(both, z_g_c), peak(both + z_l, z_g_c + z_l_c)]
    assert ik == pytest.approx([12.5511, 7.7935], abs=5e-5)
    assert every_source == pytest.approx([32.0931, 17.7333], abs=5e-5) and generator_alone == pytest.approx([32.2051, 17.8799], abs=5e-5)

    net = pp.create_empty_network()
    a, b = pp.create_bus(net, UN), pp.create_bus(net, UN)
    pp.create_gen(net, a, p_mw=0, vn_kv=10.5, sn_mva=33.75, xdss_pu=0.18, rdss_ohm=0.0245, cos_phi=0.8, slack=True)
    pp.create_line_from_parameters(net, a, b, length_km=1.0, r_ohm_per_km=0.1, x_ohm_per_km=0.3, c_nf_per_km=0, max_i_ka=1)
    pp.create_motor(net, a, pn_mech_mw=2.5, cos_phi=0.88, efficiency_percent=95.0, efficiency_n_percent=95.0, cos_phi_n=0.88, vn_kv=10.0, lrc_pu=6.0, rx=0.1)
    ikss, ip = currents(net, perunit.calc_sc)
    assert ikss == pytest.approx(ik, rel=1e-9) and ip == pytest.approx(every_source, rel=1e-9)
    ikss, ip = currents(net, pandapower.shortcircuit.calc_sc)
    assert ikss == pytest.approx(ik, rel=1e-9) and ip == pytest.approx(generator_alone, rel=1e-9)
