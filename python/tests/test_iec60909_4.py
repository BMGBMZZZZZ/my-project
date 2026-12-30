"""The network of IEC TR 60909-4, whole and in parts, against values that do not come from pandapower's code.

Networks and expected values are taken from pandapower's test suite, under
the BSD 3-Clause License in ``LICENSE-pandapower.txt`` beside this file:

- ``pandapower/test/shortcircuit/test_iec60909_4.py`` at commit
  fe517927858f8ffb8ef28db5a15f1a175f57dbbd (pandapower 3.5.6; SHA-256 of the
  file b3d84b681b14824942b13ed36ab0be3586f1b6566d85676a45c03a0c0ee14c48),
  Copyright (c) 2016-2026 by University of Kassel and Fraunhofer Institute
  for Energy Economics and Energy System Technology (IEE), Kassel;
- the same file in the source distribution of pandapower 2.14.11 on PyPI
  (SHA-256 e752f136b6ed65832cf72478a53ebbb6d45d3fb55c3ecb74d73fc7db6cb6ef3e),
  Copyright (c) 2016-2017 by University of Kassel and Fraunhofer Institute for
  Wind Energy and Energy System Technology (IWES), Kassel;
- ``test_1ph.py`` beside it in that distribution (SHA-256
  076427ad480f7293a65b2b5ee69ce4824779e94134d0273c1802211ee9975543),
  Copyright (c) 2016-2024 by University of Kassel and Fraunhofer Institute for
  Energy Economics and Energy System Technology (IEE), Kassel.

Ported, not copied line by line.

The network is the high-voltage test network of IEC TR 60909-4: two feeders,
two power station units, a generator, four three-winding transformers, seven
lines and three motors. Upstream names most of the expected values
(``ikss_pf``, ``ip_pf``, ...) as those of PowerFactory. They are a check that is
independent of pandapower's short-circuit code; they are not the figures of the
technical report itself, which was not at hand.

What that suite does not check with its own program, or not as it stands:

- the breaking currents, which pandapower does not calculate. The numbers of
  pole pairs of the motors, which only these currents depend on, are not in the
  suite: one pair for the motor of 5 MW and two for those of 2 MW are what the
  values need;
- the earth faults with a power station unit in the meshed network. Upstream
  skips them as "still under develop". Its transformer has the vector group Yd
  there, and the values are those of one whose star point is earthed: with YNd
  all twelve are met;
- a second row of peak currents, "for kappa B". Method B multiplies by 1.15, and
  those values are without that factor: they are not used, except for the two
  buses at generators, where they are those of method C;
- the lowest currents, which have the correction factors in them that perunit
  applies to the highest ones only.
"""

import numpy as np
import pandapower as pp
import pytest
from test_three_windings import high_voltage_network

import perunit

ROOT3 = np.sqrt(3.0)

# the power station units: generator, transformer
UNIT_1 = (
    {"p_mw": 0.85 * 150, "vn_kv": 21.0, "sn_mva": 150, "xdss_pu": 0.14, "rdss_ohm": 0.002, "cos_phi": 0.85, "pg_percent": 0},
    {"sn_mva": 150, "vn_hv_kv": 115.0, "vn_lv_kv": 21.0, "vk_percent": 16, "vkr_percent": 0.5, "oltc": True, "pt_percent": 12},
)
UNIT_2 = (
    {"p_mw": 90, "vn_kv": 10.5, "sn_mva": 100, "xdss_pu": 0.16, "rdss_ohm": 0.005, "cos_phi": 0.9, "pg_percent": 7.5, "slack": True},
    {"sn_mva": 100, "vn_hv_kv": 120.0, "vn_lv_kv": 10.5, "vk_percent": 12, "vkr_percent": 0.5, "oltc": False},
)


def add_unit(net, network, busbar, unit, **more):
    """A generator at ``busbar`` with its transformer to ``network``, named as a power station unit."""
    generator, transformer = unit
    trafo = pp.create_transformer_from_parameters(
        net, network, busbar, pfe_kw=0, i0_percent=0, power_station_unit=True, **transformer, **more
    )
    pp.create_gen(net, busbar, power_station_trafo=trafo, **generator)


def add_lines(net, *lines):
    for a, b, km, r, x in lines:
        pp.create_line_from_parameters(
            net, a, b, length_km=km, r_ohm_per_km=r, x_ohm_per_km=x, c_nf_per_km=0, max_i_ka=1, endtemp_degree=80
        )


def add_tie(net, b1, b2, low):
    """A three-winding transformer between the networks of 380 kV and of 110 kV."""
    pp.create_transformer3w_from_parameters(
        net, hv_bus=b1, mv_bus=b2, lv_bus=low, vn_hv_kv=400, vn_mv_kv=120, vn_lv_kv=30,
        sn_hv_mva=350, sn_mv_mva=350, sn_lv_mva=50, pfe_kw=0, i0_percent=0,
        vk_hv_percent=21, vkr_hv_percent=0.26, vk_mv_percent=7, vkr_mv_percent=0.16, vk_lv_percent=10.0, vkr_lv_percent=0.16,
    )  # fmt: skip


def the_whole_network():
    """The faulted buses first: F1 to F8, then the generators' of the two units."""
    net = pp.create_empty_network(sn_mva=34)
    b1, b2, b3, b4, b5, b6, b7, b8, hg1, hg2 = (
        pp.create_bus(net, kv) for kv in (380.0, 110.0, 110.0, 110.0, 110.0, 10.0, 10.0, 30.0, 20.0, 10.0)
    )
    t5, t6, h = (pp.create_bus(net, kv) for kv in (10.0, 10.0, 30.0))
    pp.create_ext_grid(net, b1, s_sc_max_mva=38 * 380 * ROOT3, rx_max=0.1)
    pp.create_ext_grid(net, b5, s_sc_max_mva=16 * 110 * ROOT3, rx_max=0.1)
    add_unit(net, b4, hg1, UNIT_1)
    add_unit(net, b3, hg2, UNIT_2)
    pp.create_gen(net, b6, p_mw=0, vn_kv=10.5, xdss_pu=0.1, rdss_ohm=0.018, cos_phi=0.8, sn_mva=10, pg_percent=0)
    add_tie(net, b1, b2, h)
    add_tie(net, b1, b2, b8)
    for low in (t5, t6):
        pp.create_transformer3w_from_parameters(
            net, hv_bus=b5, mv_bus=b6, lv_bus=low, vn_hv_kv=115.0, vn_mv_kv=10.5, vn_lv_kv=10.5,
            sn_hv_mva=31.5, sn_mv_mva=31.5, sn_lv_mva=31.5, pfe_kw=0, i0_percent=0,
            vk_hv_percent=12, vkr_hv_percent=0.5, vk_mv_percent=12, vkr_mv_percent=0.5, vk_lv_percent=12, vkr_lv_percent=0.5,
        )  # fmt: skip
    pp.create_motor(net, b7, pn_mech_mw=5.0, cos_phi=0.88, cos_phi_n=0.88, efficiency_n_percent=97.5, vn_kv=10, rx=0.1, lrc_pu=5)
    for _ in range(2):
        pp.create_motor(net, b7, pn_mech_mw=2.0, cos_phi=0.89, cos_phi_n=0.89, efficiency_n_percent=96.8, vn_kv=10, rx=0.1, lrc_pu=5.2)
    net.motor["pole_pairs"] = [1, 2, 2]
    add_lines(
        net, (b2, b3, 20, 0.12, 0.39), (b3, b4, 10, 0.12, 0.39), (b2, b5, 5, 0.12, 0.39), (b2, b5, 5, 0.12, 0.39),
        (b5, b3, 10, 0.096, 0.388), (b5, b4, 15, 0.12, 0.386), (b6, b7, 1, 0.082, 0.086),
    )  # fmt: skip
    return net


def the_high_voltage_part(unit=True):
    """Two feeders, the ties and one of the units, at whose generator the last of the buses is."""
    net = pp.create_empty_network(sn_mva=6)
    b1, b2, b3, b5 = (pp.create_bus(net, kv) for kv in (380.0, 110.0, 110.0, 110.0))
    b8, h, hg2 = (pp.create_bus(net, kv) for kv in (30.0, 30.0, 10.0))
    pp.create_ext_grid(net, b1, s_sc_max_mva=38 * 380 * ROOT3, rx_max=0.1)
    pp.create_ext_grid(net, b5, s_sc_max_mva=16 * 110 * ROOT3, rx_max=0.1)
    add_unit(net, b3, hg2, UNIT_2, shift_degree=5)
    net.gen["in_service"] = unit
    add_tie(net, b1, b2, h)
    add_tie(net, b1, b2, b8)
    add_lines(net, (b2, b3, 20, 0.12, 0.39), (b2, b5, 5, 0.12, 0.39), (b2, b5, 5, 0.12, 0.39), (b5, b3, 10, 0.096, 0.388))
    return net


def one_unit_alone():
    """At the 110 kV side of its transformer and at the generator."""
    net = pp.create_empty_network(sn_mva=56)
    network, busbar = pp.create_bus(net, 110.0), pp.create_bus(net, 10.0)
    add_unit(net, network, busbar, UNIT_2)
    return net


def two_units():
    """At the 110 kV sides of unit 2 and of unit 1, then at the generators of unit 1 and of unit 2."""
    net = pp.create_empty_network(sn_mva=12)
    b3, b4, hg1, hg2 = (pp.create_bus(net, kv) for kv in (110.0, 110.0, 20.0, 10.0))
    add_unit(net, b4, hg1, UNIT_1)
    add_unit(net, b3, hg2, UNIT_2)
    add_lines(net, (b3, b4, 10, 0.12, 0.39))
    return net


def results(net, **options):
    perunit.calc_sc(net, **options)
    return net.res_bus_sc


def test_initial_and_peak_currents_at_the_five_buses_of_the_high_voltage_part():
    # without the generator: its transformer is a branch to a bus nothing feeds
    found = results(the_high_voltage_part(unit=False), ip=True)
    ikss_ka = [40.3390, 28.4130, 14.2095, 28.7195, 13.4191]
    ip_ka = [99.7374, 72.6580, 32.1954, 72.1443, 36.5036]
    # given to four decimals; upstream compares with an absolute tolerance of 1e-3
    assert found.ikss_ka.to_numpy()[:5] == pytest.approx(ikss_ka, abs=1.5e-4)
    assert found.ip_ka.to_numpy()[:5] == pytest.approx(ip_ka, abs=1.5e-4)


# --------------------------------------------------- with power station units


def test_the_whole_network_three_phase_faults():
    found = results(the_whole_network(), ip=True, ib=True, tmin_s=0.1)
    ikss_ka = [40.6447, 31.7831, 19.6730, 16.2277, 33.1894, 37.5629, 25.5895, 13.5778, 52.4438, 80.5720]
    skss_mva = [26751.51, 6055.49, 3748.20, 3091.78, 6323.43, 650.61, 443.22, 705.52, 1816.71, 1395.55]
    ip_ka = [100.5677, 80.6079, 45.8111, 36.8427, 83.4033, 98.1434, 51.6899, 36.9227, 136.2801, 210.3159]
    ib_ka = [40.645, 31.570, 19.388, 16.017, 32.795, 34.028, 23.212, 13.578, 42.3867, 68.4172]
    assert found.ikss_ka.to_numpy()[:10] == pytest.approx(ikss_ka, abs=1.5e-4)
    assert found.skss_mw.to_numpy()[:10] == pytest.approx(skss_mva, abs=1.5e-2)
    assert found.ip_ka.to_numpy()[:10] == pytest.approx(ip_ka, abs=2e-4)
    # up to a fifth of the initial current has decayed
    assert found.ib_ka.to_numpy()[:10] == pytest.approx(ib_ka, rel=1e-4)


def test_the_whole_network_without_motors():
    net = the_whole_network()
    net.motor["in_service"] = False
    found = results(net, ip=True)
    ikss_ka = [40.6347, 31.6635, 19.6231, 16.1956, 32.9971, 34.3559, 22.2762, 13.5726]
    ip_ka = [100.5427, 80.3509, 45.7157, 36.7855, 82.9406, 90.6143, 43.3826, 36.9103]
    assert found.ikss_ka.to_numpy()[:8] == pytest.approx(ikss_ka, abs=1.5e-4)
    assert found.ip_ka.to_numpy()[:8] == pytest.approx(ip_ka, abs=2e-4)


def test_the_whole_network_line_to_line_faults():
    found = results(the_whole_network(), fault="2ph", ip=True)
    ikss_ka = [35.1994, 27.5249, 17.0373, 14.0536, 28.7429, 32.5304, 22.1611, 11.7586, 45.4177, 69.7774]
    ip_ka = [87.0941, 69.8085, 39.6736, 31.9067, 72.2294, 84.9946, 44.7648, 31.9760, 118.0221, 182.1389]
    skss_mva = [7722.50, 1748.07, 1082.01, 892.52, 1825.42, 187.81, 127.95, 203.67, 524.44, 402.86]
    assert found.ikss_ka.to_numpy()[:10] == pytest.approx(ikss_ka, abs=1.5e-4)
    assert found.ip_ka.to_numpy()[:10] == pytest.approx(ip_ka, abs=2.5e-4)
    # the three-phase power by the current of two lines, halved: upstream compares with a tolerance of 0.1
    assert found.skss_mw.to_numpy()[:10] == pytest.approx(skss_mva, abs=1.5e-2)


def test_lowest_currents_that_have_the_correction_factors_in_them():
    """The suite has a row of lowest currents too, the feeders with a tenth of their power. Whoever calculated them applied
    every correction factor, with ``c_max``. In perunit the lowest currents have none, which moves them by -3.4 to +1.1 %.

    With the factors of generators and units worked into the data, by hand, and ``kt_at_min`` for the other transformers the
    row is met at all ten buses, at the generators with the factors for a fault there.
    """
    listed = [5.0501, 12.2915, 10.3292, 9.4708, 11.8604, 28.3052, 18.6148, 10.9005, 44.5098, 67.9578]
    net = the_whole_network()
    net.ext_grid["s_sc_min_mva"], net.ext_grid["rx_min"] = net.ext_grid.s_sc_max_mva / 10.0, net.ext_grid.rx_max
    own = [1.0 + x * np.sqrt(1.0 - cos_phi**2) for x, cos_phi in ((0.14, 0.85), (0.16, 0.9), (0.1, 0.8))]
    x_t = np.sqrt(0.16**2 - 0.005**2)
    elsewhere = [
        (110.0 / 115.0) ** 2 * 1.1 / (1.0 + abs(0.14 - x_t) * np.sqrt(1.0 - 0.85**2)),  # K_S of unit 1
        110.0 / (10.5 * 1.075) * 10.5 / 120.0 * 1.1 / own[1],  # K_SO of unit 2, no range of taps given
    ]
    there = [1.1 / own[0], 1.1 / 1.075 / own[1]]  # K_G,S and K_G,SO
    k_g = 10.0 / 10.5 * 1.1 / own[2]
    met = {}
    for unit, buses in ((None, range(8)), (0, [8]), (1, [9])):  # the unit with the fault at its generator
        case = the_whole_network()
        case.ext_grid = net.ext_grid.copy()
        of_generators = [there[k] if k == unit else elsewhere[k] for k in (0, 1)] + [k_g]
        of_transformers = [1.0 if k == unit else elsewhere[k] for k in (0, 1)]
        case.gen[["xdss_pu", "rdss_ohm"]] = case.gen[["xdss_pu", "rdss_ohm"]].mul(of_generators, axis=0)
        case.trafo[["vk_percent", "vkr_percent"]] = case.trafo[["vk_percent", "vkr_percent"]].mul(of_transformers, axis=0)
        found = results(case, case="min", kt_at_min=True)
        met.update({bus: found.ikss_ka[bus] for bus in buses})
    assert [met[bus] for bus in range(10)] == pytest.approx(listed, abs=1e-4)
    change = results(net, case="min").ikss_ka.to_numpy()[:10] / listed - 1.0
    assert (change.min(), change.max()) == pytest.approx((-0.034, 0.011), abs=1e-3)


def test_the_high_voltage_part_with_a_unit():
    found = results(the_high_voltage_part(), ip=True, ib=True, tmin_s=0.1)
    assert found.ikss_ka.to_numpy()[:4] == pytest.approx([40.4754, 29.8334, 16.1684, 30.3573], abs=1.5e-4)
    assert found.ip_ka.to_numpy()[:4] == pytest.approx([100.1164, 76.1134, 37.3576, 76.2689], abs=2e-4)
    assert found.ib_ka.to_numpy()[:4] == pytest.approx([40.4754, 29.7337, 15.9593, 30.2245], rel=1e-4)
    kappa = (found.ip_ka / found.ikss_ka / np.sqrt(2.0)).to_numpy()
    assert kappa[:4] == pytest.approx([1.7490, 1.8040, 1.6338, 1.7765], abs=1e-4)


def test_one_unit_alone():
    found = results(one_unit_alone(), ip=True, ib=True, tmin_s=0.1)
    assert found.ikss_ka.to_numpy() == pytest.approx([1.9755, 39.5042], abs=1e-4)
    assert found.ip_ka.to_numpy() == pytest.approx([5.2316, 104.1085], abs=1.5e-4)
    assert found.ib_ka.to_numpy() == pytest.approx([1.6071, 27.3470], abs=1e-4)


def test_two_units():
    found = results(two_units(), ip=True, ib=True, tmin_s=0.1)
    assert found.ikss_ka.to_numpy() == pytest.approx([4.2821, 4.4280, 39.1090, 57.8129], abs=1e-4)
    assert found.ib_ka.to_numpy() == pytest.approx([3.6605, 3.7571, 28.3801, 45.3742], abs=1e-4)
    # upstream compares these with a tolerance of 0.1
    assert found.ip_ka.to_numpy() == pytest.approx([11.1157, 11.6306, 102.7821, 151.5569], abs=1e-1)


def test_two_transformers_and_generators_that_are_no_units():
    # the first generator is out: at its busbar the fault is fed through both transformers, which have K_T
    net = two_units()
    net.gen["power_station_trafo"], net.trafo["power_station_unit"] = np.nan, False
    net.gen.loc[0, "in_service"] = False
    found = results(net)
    assert found.ikss_ka.to_numpy() == pytest.approx([1.8460, 1.6715, 6.8953, 39.5042], abs=1e-4)


# ------------------------------------------------------------- faults to earth

# the transformers of the units in the zero sequence: their star points are earthed
EARTHED = {"vector_group": "YNd", "shift_degree": 150.0, "mag0_percent": 100, "mag0_rx": 0, "si0_hv_partial": 0.5}


def test_an_earth_fault_at_one_unit_alone():
    """The star point of the transformer is earthed through 22 ohm, which K_S leaves as they are: the zero-sequence
    reactance at the fault is 0.99597 * 13.394 + 3 * 22 = 79.340 ohm."""
    net = pp.create_empty_network(sn_mva=26)
    network, busbar = pp.create_bus(net, 110.0), pp.create_bus(net, 20.0)
    add_unit(net, network, busbar, UNIT_1, vk0_percent=15.2, vkr0_percent=0.5, xn_ohm=22, **EARTHED)
    found = results(net, fault="1ph").loc[network]
    assert found.ikss_ka == pytest.approx(1.587457, abs=1e-6)
    assert found[["rk0_ohm", "xk0_ohm", "rk_ohm", "xk_ohm"]].tolist() == pytest.approx([0.439059, 79.340169, 0.498795, 26.336676], abs=1e-6)


def test_an_earth_fault_at_a_unit_and_a_network():
    # upstream: the example of IEC 60909-4:2021, 4.4.2
    net = pp.create_empty_network(sn_mva=12)
    network, busbar = pp.create_bus(net, 110.0), pp.create_bus(net, 21.0)
    x0x, r0r = 3.47927, 3.03361
    pp.create_ext_grid(net, network, s_sc_max_mva=13.61213 * 110 * ROOT3, rx_max=0.20328, x0x_max=x0x, r0x0_max=r0r * 0.20328 / x0x)
    generator, transformer = UNIT_1
    zero = dict(EARTHED, vk0_percent=np.hypot(0.95 * 15.99219, 0.5), vkr0_percent=0.5, xn_ohm=22)
    # the range of the regulation is not in K_S
    add_unit(net, network, busbar, (dict(generator, pg_percent=5), transformer), **zero)
    found = results(net, fault="1ph").loc[network]
    assert found[["ikss_ka", "rk0_ohm", "xk0_ohm"]].tolist() == pytest.approx([9.04979, 2.09392, 14.3989], abs=1e-5)


@pytest.mark.parametrize(
    ("unit", "ikss_ka"),
    [
        ("named", [24.6109, 17.4363, 12.7497, 18.6883]),
        ("not named", [24.60896, 17.2703, 12.3771, 18.4723]),
        ("without its generator", [24.57717, 16.96235, 11.6109, 18.07836]),
    ],
)
def test_earth_faults_in_the_high_voltage_part(unit, ikss_ka):
    net = high_voltage_network(("YYNd", "YNYd"))
    add_unit(net, 2, pp.create_bus(net, 10.0), UNIT_2, vk0_percent=12, vkr0_percent=0.5, **EARTHED)
    if unit != "named":
        net.gen["power_station_trafo"], net.trafo["power_station_unit"] = np.nan, False
        net.gen["in_service"] = unit == "not named"
    found = results(net, bus=[0, 1, 2, 3], fault="1ph")
    assert found.ikss_ka.to_numpy() == pytest.approx(ikss_ka, abs=7e-5)
