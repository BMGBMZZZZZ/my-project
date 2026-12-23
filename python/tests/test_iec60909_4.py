"""The test network of IEC TR 60909-4 against the values that pandapower's test file quotes for it.

The networks and the expected values below are taken from pandapower's test
suite: ``pandapower/test/shortcircuit/test_iec60909_4.py`` at commit
fe517927858f8ffb8ef28db5a15f1a175f57dbbd (pandapower 3.5.6; SHA-256 of the
file b3d84b681b14824942b13ed36ab0be3586f1b6566d85676a45c03a0c0ee14c48).
That file is Copyright (c) 2016-2026 by University of Kassel and Fraunhofer
Institute for Energy Economics and Energy System Technology (IEE), Kassel,
and is used under the BSD 3-Clause License in ``LICENSE-pandapower.txt``
beside this file. Ported, not copied line by line: the networks are typed
from the data of its functions ``iec_60909_4``, ``iec_60909_4_small``,
``iec_60909_4_small_gen_only``, ``iec_60909_4_2gen`` and ``vde_232``, the
expected values are those its tests quote.

Where the values come from, as far as the file says and the numbers show.
138 quoted values are compared here.

* 50 of them are in lists that upstream names ``ikss_pf`` and ``ip_pf``:
  those of the networks without generators, with one unit, with the unit
  alone, with two units, without units, and of the complete network without
  its motors. The file does not say what ``pf`` stands for. It names
  PowerFactory once, in a comment on the impedance of an extended ward,
  which is in none of the networks here. pandapower 3.5.6 gives 37 of the
  50 when its output is rounded to the digits quoted and 9 more when it is
  cut off after them; the four peak currents of the two units it does not
  give.
* 88 are those of the complete network, in lists without such a name and
  without a word on their source. The 68 for three-phase faults (highest
  and lowest) and line-to-line faults are pandapower's own output, 66
  rounded to the digits quoted and 2 cut off after them. That perunit
  reproduces them is therefore no evidence beyond the comparison with
  pandapower, which the tests below make directly and more closely.
* Of the 20 for line-to-earth faults, whose test is skipped upstream, the
  eight currents away from the 10 kV buses are pandapower's own, rounded.
  The two at the 10 kV buses are not: pandapower cannot express the
  reactor and gives 25.5 and 19.0 kA there. The ten peak currents are not
  pandapower 3.5.6's, which writes none for this fault.

So the quoted values are evidence from outside pandapower at most where the
list is named ``_pf``, and by that name alone. None of them is a figure
of the technical report itself, which was not at hand; nothing here says
that perunit reproduces the report.

What was added to what upstream has:

* The phase shifts. Upstream leaves ``shift_degree`` at zero on the unit
  transformers (YNd, Yd) and ``shift_lv_degree`` at zero on the
  three-winding transformers, whose third winding is a delta, and writes
  the clock number 5 into ``shift_degree`` of one of them. perunit refuses
  an unbalanced fault where a phase shift contradicts the vector group, so
  the complete network is typed here with the vector groups of clock
  number 5: 150 degrees for the unit transformers and for the delta
  windings. A three-phase fault does not read them.
* The reactor of 100 ohm at the 10 kV neutral of the three-winding
  transformer T6, which upstream mentions in a comment ("reactor is 100
  Ohm") and pandapower cannot express: a row of ``net.earthing``
  (ADR-0010, amendment 1). The line-to-earth currents at the two 10 kV
  buses, 0.0634 and 0.0633 kA, follow from it; upstream's test of them is
  skipped.
* Comparisons with pandapower on the complete network, wherever pandapower
  calculates the same.

Which of upstream's tests are here, by their names there:
``3ph_small_without_gen``, ``3ph_small_with_gen``, ``3ph_small_gen_only``,
``3ph_2gen``, ``3ph_2gen_no_ps_detection``, ``3ph_without_motor``, ``3ph``,
``3ph_min``, ``3ph_ps_trafo_flag``, ``2ph``, ``1ph`` (skipped upstream) and
``vde_232`` (which asserts nothing upstream). Left out:

* ``3ph_small_with_gen_xward``: an extended ward feeds the fault in
  pandapower; perunit leaves ward equivalents out of a fault
  (docs/reports/M2S.md), so its numbers are those of the network without it;
* the breaking currents ``ib`` that upstream lists and does not assert:
  perunit does not calculate them;
* ``detect_power_station_units``: a test of pandapower's own function that
  finds the units, which is no calculation; what it writes is read in
  ``3ph_ps_trafo_flag``;
* ``sc_on_line``: a fault on a line, which perunit does not offer, and
  upstream asserts nothing;
* the peak currents that upstream lists as "Ip for kappa B" and does not
  assert. They are not those of method B as perunit and pandapower have it
  (1.15 times the factor of R/X at the fault): at seven of the ten buses
  they are the currents of R/X at the fault without the 1.15, at the two
  generators' buses those of method C. The table is in
  ``docs/reports/G.md``, as information.
"""

import copy
import logging
import warnings

import numpy as np
import pandapower as pp
import pandapower.shortcircuit as sc
import pandas as pd
import pytest

import perunit
from thermal_current import put_right

logging.getLogger("pandapower").setLevel(logging.ERROR)

#: The options of every calculation upstream.
OPTIONS = dict(case="max", ip=True, tk_s=0.1, kappa_method="C")
#: The currents are quoted to four decimals; upstream compares them with an absolute tolerance of 1e-3 kA.
KA = 1.5e-4


def high_voltage_network():
    net = pp.create_empty_network(sn_mva=6)
    b1, b2, b3, b5 = (pp.create_bus(net, vn_kv) for vn_kv in (380.0, 110.0, 110.0, 110.0))
    b8, h, hg2 = (pp.create_bus(net, vn_kv) for vn_kv in (30.0, 30.0, 10.0))
    pp.create_ext_grid(net, b1, s_sc_max_mva=38 * 380 * np.sqrt(3), rx_max=0.1)
    pp.create_ext_grid(net, b5, s_sc_max_mva=16 * 110 * np.sqrt(3), rx_max=0.1)
    # the unit transformer, without its generator: a branch to a bus nothing feeds
    pp.create_transformer_from_parameters(
        net, b3, hg2, sn_mva=100, pfe_kw=0, i0_percent=0, vn_hv_kv=120.0, vn_lv_kv=10.5, vk_percent=12, vkr_percent=0.5, shift_degree=5
    )  # fmt: skip
    for low in (h, b8):
        pp.create_transformer3w_from_parameters(
            net, hv_bus=b1, mv_bus=b2, lv_bus=low, vn_hv_kv=400, vn_mv_kv=120, vn_lv_kv=30,
            sn_hv_mva=350, sn_mv_mva=350, sn_lv_mva=50, pfe_kw=0, i0_percent=0,
            vk_hv_percent=21, vkr_hv_percent=0.26, vk_mv_percent=7, vkr_mv_percent=0.16, vk_lv_percent=10.0, vkr_lv_percent=0.16,
        )  # fmt: skip
    for name, a, b, km, r, x in (("L1", b2, b3, 20, 0.12, 0.39), ("L3a", b2, b5, 5, 0.12, 0.39), ("L3b", b2, b5, 5, 0.12, 0.39), ("L4", b5, b3, 10, 0.096, 0.388)):
        pp.create_line_from_parameters(net, a, b, name=name, length_km=km, r_ohm_per_km=r, x_ohm_per_km=x, c_nf_per_km=0, max_i_ka=1)
    return net


def test_initial_and_peak_currents_at_the_five_buses_of_the_meshed_network():
    # upstream: test_iec_60909_4_3ph_small_without_gen
    net = high_voltage_network()
    perunit.calc_sc(net, case="max", ip=True, tk_s=0.1, kappa_method="C")
    ikss_ka = [40.3390, 28.4130, 14.2095, 28.7195, 13.4191]
    ip_ka = [99.7374, 72.6580, 32.1954, 72.1443, 36.5036]
    # given to four decimals; upstream compares with an absolute tolerance of 1e-3
    assert net.res_bus_sc.ikss_ka.to_numpy()[:5] == pytest.approx(ikss_ka, abs=1.5e-4)
    assert net.res_bus_sc.ip_ka.to_numpy()[:5] == pytest.approx(ip_ka, abs=1.5e-4)


# --- the smaller networks with power station units ----------------------------------


def pandapowers(net, **options):
    """``res_bus_sc`` of pandapower for a copy of ``net``, its thermal
    currents put right where perunit differs from them on purpose
    (thermal_current.py)."""
    theirs = copy.deepcopy(net)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(theirs, **options)
    return put_right(theirs, net, **options).res_bus_sc


def assert_pandapowers(net, skip=(), tolerance=1e-9, **options):
    """perunit's ``res_bus_sc`` is pandapower's in every column pandapower
    has, the buses in ``skip`` left out. Returns perunit's table."""
    theirs = pandapowers(net, **options)
    ours = copy.deepcopy(net)
    perunit.calc_sc(ours, **options)
    ours = ours.res_bus_sc
    assert list(ours.columns[: len(theirs.columns)]) == list(theirs.columns) and list(ours.index) == list(theirs.index)
    keep = [label not in skip for label in theirs.index]
    assert sum(keep) > 0
    pairs = [("rk_ohm", "xk_ohm")] + ([("rk0_ohm", "xk0_ohm")] if "rk0_ohm" in theirs else [])
    values = {}
    for r, x in pairs:  # impedances as complex numbers: a small part beside a large one is no finding
        values[r] = tuple(np.array([complex(*z) for z in zip(t[r], t[x])])[keep] for t in (ours, theirs))
    for column in theirs.columns:
        if options.get("fault") == "1ph" and column in ("ip_ka", "ith_ka"):
            continue  # pandapower leaves them out
        if column not in [name for pair in pairs for name in pair]:
            values[column] = (ours[column].to_numpy(dtype=float)[keep], theirs[column].to_numpy(dtype=float)[keep])
    for column, (x, y) in values.items():
        # infinite in both where zero-sequence current has no way back
        same = (np.isinf(x) & np.isinf(y)) | (np.isnan(x) & np.isnan(y))
        with np.errstate(invalid="ignore"):
            d = np.where(same, 0.0, np.abs(x - y) / np.maximum(np.abs(y), 1e-6))
        assert not np.isnan(d).any() and d.max() < tolerance, f"{options} {column}: differs by {np.nanmax(d):.2e}"
    return ours


def unit_2(net, hv_bus, lv_bus, **zero_sequence):
    """Generator G2 with its unit transformer T2, which has no tap changer."""
    trafo = pp.create_transformer_from_parameters(
        net, hv_bus, lv_bus, sn_mva=100, pfe_kw=0, i0_percent=0, vn_hv_kv=120.0, vn_lv_kv=10.5, vk_percent=12, vkr_percent=0.5,
        oltc=False, power_station_unit=True, **zero_sequence,
    )  # fmt: skip
    pp.create_gen(
        net, lv_bus, p_mw=0.9 * 100, vn_kv=10.5, xdss_pu=0.16, rdss_ohm=0.005, cos_phi=0.9, sn_mva=100, pg_percent=7.5,
        power_station_trafo=trafo,
    )  # fmt: skip


def unit_1(net, hv_bus, lv_bus, **zero_sequence):
    """Generator G1 with its unit transformer T1, which has an on-load tap changer."""
    trafo = pp.create_transformer_from_parameters(
        net, hv_bus, lv_bus, sn_mva=150, pfe_kw=0, i0_percent=0, vn_hv_kv=115.0, vn_lv_kv=21, vk_percent=16, vkr_percent=0.5,
        pt_percent=12, oltc=True, power_station_unit=True, **zero_sequence,
    )  # fmt: skip
    pp.create_gen(
        net, lv_bus, p_mw=0.85 * 150, vn_kv=21, xdss_pu=0.14, rdss_ohm=0.002, cos_phi=0.85, sn_mva=150, pg_percent=0,
        power_station_trafo=trafo,
    )  # fmt: skip


def test_the_meshed_network_with_one_power_station_unit():
    # upstream: test_iec_60909_4_3ph_small_with_gen. The transformer of
    # high_voltage_network() to the 10 kV bus is the unit transformer of G2.
    net = high_voltage_network()
    net.trafo["power_station_unit"] = True
    net.trafo["oltc"] = False
    pp.create_gen(
        net, 6, p_mw=0.9 * 100, vn_kv=10.5, xdss_pu=0.16, rdss_ohm=0.005, cos_phi=0.9, sn_mva=100, pg_percent=7.5,
        power_station_trafo=0,
    )  # fmt: skip
    ours = assert_pandapowers(net, **OPTIONS)
    assert ours.ikss_ka.to_numpy()[:4] == pytest.approx([40.4754, 29.8334, 16.1684, 30.3573], abs=KA)
    assert ours.ip_ka.to_numpy()[:4] == pytest.approx([100.1164, 76.1134, 37.3576, 76.2689], abs=KA)


def test_a_power_station_unit_alone():
    # upstream: test_iec_60909_4_3ph_small_gen_only. Nothing feeds but the
    # unit: at the 110 kV bus it has K_SO, at the generator's bus K_G,SO.
    net = pp.create_empty_network(sn_mva=56)
    b3, hg2 = pp.create_bus(net, 110.0), pp.create_bus(net, 10.0)
    unit_2(net, b3, hg2)
    ours = assert_pandapowers(net, **OPTIONS)
    assert ours.ikss_ka.to_numpy() == pytest.approx([1.9755, 39.5042], abs=KA)
    assert ours.ip_ka.to_numpy() == pytest.approx([5.2316, 104.1085], abs=KA)


def two_units():
    net = pp.create_empty_network(sn_mva=12)
    b3, b4 = pp.create_bus(net, 110.0), pp.create_bus(net, 110.0)
    hg1, hg2 = pp.create_bus(net, 20.0), pp.create_bus(net, 10.0)
    unit_1(net, b4, hg1)
    unit_2(net, b3, hg2)
    pp.create_line_from_parameters(net, b3, b4, name="L2", length_km=10, r_ohm_per_km=0.12, x_ohm_per_km=0.39, c_nf_per_km=0, max_i_ka=1)
    return net


def test_two_power_station_units_and_a_line():
    # upstream: test_iec_60909_4_3ph_2gen
    ours = assert_pandapowers(two_units(), **OPTIONS)
    assert ours.ikss_ka.to_numpy() == pytest.approx([4.2821, 4.4280, 39.1090, 57.8129], abs=KA)
    # Upstream compares the peak currents with a tolerance of 0.1 kA, under
    # a note "TODO: Check this". perunit is within 0.022 kA of them, 0.05 %:
    # more than the rounding of the quoted values, and the same as pandapower.
    assert ours.ip_ka.to_numpy() == pytest.approx([11.1157, 11.6306, 102.7821, 151.5569], abs=2.5e-2)


def test_the_same_two_transformers_and_one_generator_without_units():
    # upstream: test_iec_60909_4_3ph_2gen_no_ps_detection. No unit: K_T on
    # the transformers and K_G on the generator that is left.
    net = two_units()
    net.gen["power_station_trafo"] = np.nan
    net.trafo["power_station_unit"] = False
    net.gen.loc[0, "in_service"] = False
    ours = assert_pandapowers(net, **OPTIONS)
    assert ours.ikss_ka.to_numpy() == pytest.approx([1.8460, 1.6715, 6.8953, 39.5042], abs=KA)


def test_a_unit_whose_transformer_is_not_marked_is_refused():
    # upstream: test_vde_232, which runs the calculation and asserts
    # nothing. Its generator names a transformer that is not marked
    # power_station_unit: pandapower gives that transformer K_T and K_S at
    # once; perunit refuses the network by name. With the mark it is the
    # unit G1 with T1 behind a feeder, and the two agree for every fault
    # pandapower has, but for a line to earth at the generator's bus.
    net = pp.create_empty_network(sn_mva=13)
    pp.create_bus(net, 110.0)
    pp.create_bus(net, 21.0)
    pp.create_ext_grid(net, 0, s_sc_max_mva=13.61213 * 110 * np.sqrt(3), rx_max=0.20328, x0x_max=3.47927, r0x0_max=3.03361)
    pp.create_transformer_from_parameters(
        net, 0, 1, sn_mva=150, vn_hv_kv=115, vn_lv_kv=21, vkr_percent=0.5, vk_percent=16, pfe_kw=0, i0_percent=0,
        tap_step_percent=1, tap_changer_type="Ratio", tap_max=12, tap_min=-12, tap_neutral=0, tap_side="hv",
        vector_group="YNd", shift_degree=150.0, vk0_percent=np.sqrt(np.square(0.95 * 15.99219) + np.square(0.5)),
        vkr0_percent=0.5, mag0_percent=10000, mag0_rx=0, si0_hv_partial=0.9, pt_percent=12, oltc=True,
    )  # fmt: skip
    pp.create_gen(net, 1, 150, 1, 150, vn_kv=21, xdss_pu=0.14, rdss_ohm=0.002, cos_phi=0.85, power_station_trafo=0)
    with pytest.raises(perunit.NetworkError, match=r"gen\[0\]\.power_station_trafo names a transformer whose power_station_unit is not set"):
        perunit.calc_sc(net, **OPTIONS)
    net.trafo["power_station_unit"] = True
    assert_pandapowers(net, **OPTIONS)
    assert_pandapowers(net, fault="2ph", **OPTIONS)
    assert_pandapowers(net, fault="1ph", skip=[1], **OPTIONS)


# --- the complete network -----------------------------------------------------------

#: The buses of the complete network by the names upstream gives them, in the order of the quoted values.
B1, B2, B3, B4, B5, B6, B7, B8, HG1, HG2, T_T5, T_T6, H = range(13)
#: The three-winding transformer T6, whose 10 kV neutral has the reactor.
T6 = 3


def complete_network(reactor=False):
    """The test network of IEC TR 60909-4 as upstream's ``iec_60909_4``
    gives it: feeders at 380 and 110 kV, two power station units (G1 with
    T1 at 21 kV, with an on-load tap changer and 22 ohm at the neutral of
    the transformer; G2 with T2 at 10.5 kV, without one), a generator G3 at
    10 kV, four three-winding transformers, three motors and seven lines.

    Typed with the vector groups of clock number 5 (150 degrees), see the
    head of this file. With ``reactor``, the 100 ohm at the 10 kV neutral
    of T6 are there, as a row of ``net.earthing``; without it that neutral
    is earthed directly, which is all pandapower can say."""
    net = pp.create_empty_network(sn_mva=34)
    for vn_kv in (380.0, 110.0, 110.0, 110.0, 110.0, 10.0, 10.0, 30.0, 20.0, 10.0, 10.0, 10.0, 30.0):
        pp.create_bus(net, vn_kv)
    pp.create_ext_grid(net, B1, s_sc_max_mva=38 * 380 * np.sqrt(3), rx_max=0.1, x0x_max=3, r0x0_max=0.15)
    pp.create_ext_grid(net, B5, s_sc_max_mva=16 * 110 * np.sqrt(3), rx_max=0.1, x0x_max=3.3, r0x0_max=0.2)
    zero = dict(mag0_percent=10000, mag0_rx=0, si0_hv_partial=0.5, shift_degree=150.0)
    unit_1(net, B4, HG1, vk0_percent=15.2, vkr0_percent=0.5, xn_ohm=22, vector_group="YNd", **zero)
    unit_2(net, B3, HG2, vk0_percent=12, vkr0_percent=0.5, vector_group="Yd", **zero)
    pp.create_gen(net, B6, p_mw=0, vn_kv=10.5, xdss_pu=0.1, rdss_ohm=0.018, cos_phi=0.8, sn_mva=10, pg_percent=0)
    taps = dict(tap_changer_type="Ratio", tap_max=10, tap_min=-10, tap_pos=0, tap_neutral=0, tap_side="hv", tap_step_percent=0.1)
    for lv_bus, vector_group in ((H, "YNyd"), (B8, "Yynd")):
        pp.create_transformer3w_from_parameters(
            net, hv_bus=B1, mv_bus=B2, lv_bus=lv_bus, vn_hv_kv=400, vn_mv_kv=120, vn_lv_kv=30,
            sn_hv_mva=350, sn_mv_mva=350, sn_lv_mva=50, pfe_kw=0, i0_percent=0,
            vk_hv_percent=21, vkr_hv_percent=0.26, vk_mv_percent=7, vkr_mv_percent=0.16, vk_lv_percent=10.0, vkr_lv_percent=0.16,
            vk0_hv_percent=44.1, vkr0_hv_percent=0.26, vk0_mv_percent=6.299627, vkr0_mv_percent=0.03714286,
            vk0_lv_percent=6.299627, vkr0_lv_percent=0.03714286, vector_group=vector_group, shift_lv_degree=150.0, **taps,
        )  # fmt: skip
    for lv_bus, vector_group in ((T_T5, "Yyd"), (T_T6, "Yynd")):
        pp.create_transformer3w_from_parameters(
            net, hv_bus=B5, mv_bus=B6, lv_bus=lv_bus, vn_hv_kv=115.0, vn_mv_kv=10.5, vn_lv_kv=10.5,
            sn_hv_mva=31.5, sn_mv_mva=31.5, sn_lv_mva=31.5, pfe_kw=0, i0_percent=0,
            vk_hv_percent=12, vkr_hv_percent=0.5, vk_mv_percent=12, vkr_mv_percent=0.5, vk_lv_percent=12, vkr_lv_percent=0.5,
            vk0_hv_percent=12, vkr0_hv_percent=0.5, vk0_mv_percent=12, vkr0_mv_percent=0.5, vk0_lv_percent=12, vkr0_lv_percent=0.5,
            vector_group=vector_group, shift_lv_degree=150.0, **taps,
        )  # fmt: skip
    pp.create_motor(net, B7, pn_mech_mw=5.0, cos_phi=0.88, cos_phi_n=0.88, efficiency_n_percent=97.5, vn_kv=10, rx=0.1, lrc_pu=5)
    for _ in range(2):
        pp.create_motor(net, B7, pn_mech_mw=2.0, cos_phi=0.89, cos_phi_n=0.89, efficiency_n_percent=96.8, vn_kv=10, rx=0.1, lrc_pu=5.2)
    for name, a, b, km, r, x, r0, x0 in (
        ("L1", B2, B3, 20, 0.12, 0.39, 0.32, 1.26), ("L2", B3, B4, 10, 0.12, 0.39, 0.32, 1.26),
        ("L3a", B2, B5, 5, 0.12, 0.39, 0.52, 1.86), ("L3b", B2, B5, 5, 0.12, 0.39, 0.52, 1.86),
        ("L4", B5, B3, 10, 0.096, 0.388, 0.22, 1.1), ("L5", B5, B4, 15, 0.12, 0.386, 0.22, 1.1),
        ("L6", B6, B7, 1, 0.082, 0.086, 0.082, 0.086),
    ):  # fmt: skip
        pp.create_line_from_parameters(
            net, a, b, name=name, length_km=km, r_ohm_per_km=r, x_ohm_per_km=x, c_nf_per_km=0, max_i_ka=1,
            r0_ohm_per_km=r0, x0_ohm_per_km=x0, c0_nf_per_km=0, g0_us_per_km=0,
        )  # fmt: skip
    if reactor:
        net["earthing"] = pd.DataFrame({"element_type": ["trafo3w"], "element": [T6], "side": ["mv"], "xn_ohm": [100.0]})
    return net


def test_three_phase_faults_of_the_complete_network():
    # upstream: test_iec_60909_4_3ph. Ten buses: B1 to B8 and those of the
    # two generators, HG1 and HG2, where the unit has K_G,S and K_G,SO.
    ours = assert_pandapowers(complete_network(), **OPTIONS)
    ikss = [40.6447, 31.7831, 19.6730, 16.2277, 33.1894, 37.5629, 25.5895, 13.5778, 52.4438, 80.5720]
    ip = [100.5677, 80.6079, 45.8111, 36.8427, 83.4033, 98.1434, 51.6899, 36.9227]  # upstream: "ip_standard_kappa_c", eight buses
    skss = [26751.51, 6055.49, 3748.20, 3091.78, 6323.43, 650.61, 443.22, 705.52, 1816.71, 1395.55]
    assert ours.ikss_ka.to_numpy()[:10] == pytest.approx(ikss, abs=KA)
    assert ours.ip_ka.to_numpy()[:8] == pytest.approx(ip, abs=KA)
    # quoted to two decimals; upstream's tolerance
    assert ours.skss_mw.to_numpy()[:10] == pytest.approx(skss, abs=1e-2)
    # the reactor at a neutral changes no three-phase fault
    with_reactor = complete_network(reactor=True)
    perunit.calc_sc(with_reactor, **OPTIONS)
    pd.testing.assert_frame_equal(with_reactor.res_bus_sc, ours, check_exact=True)


def test_three_phase_faults_of_the_complete_network_without_its_motors():
    # upstream: test_iec_60909_4_3ph_without_motor
    net = complete_network()
    net.motor = net.motor.iloc[0:0]
    ours = assert_pandapowers(net, **OPTIONS)
    ikss = [40.6347, 31.6635, 19.6231, 16.1956, 32.9971, 34.3559, 22.2762, 13.5726]
    ip = [100.5427, 80.3509, 45.7157, 36.7855, 82.9406, 90.6143, 43.3826, 36.9103]
    assert ours.ikss_ka.to_numpy()[:8] == pytest.approx(ikss, abs=KA)
    assert ours.ip_ka.to_numpy()[:8] == pytest.approx(ip, abs=KA)


def test_the_lowest_three_phase_currents_of_the_complete_network():
    # upstream: test_iec_60909_4_3ph_min, with what it sets for the lowest
    # currents: the lines at 80 degrees, a tenth of the feeders' power
    net = complete_network()
    net.line["endtemp_degree"] = 80.0
    net.ext_grid["s_sc_min_mva"] = net.ext_grid["s_sc_max_mva"] / 10
    net.ext_grid["rx_min"] = net.ext_grid["rx_max"]
    ours = assert_pandapowers(net, **dict(OPTIONS, case="min"))
    ikss = [5.0257, 12.0645, 10.2108, 9.3820, 11.6761, 27.7655, 18.3930, 10.9024, 44.4310, 67.8216]
    assert ours.ikss_ka.to_numpy()[:10] == pytest.approx(ikss, abs=KA)


def test_the_units_of_the_complete_network_found_by_pandapower():
    # upstream: test_iec_60909_4_3ph_ps_trafo_flag. The transformers are
    # marked, no generator names one, and pandapower's own function finds
    # which generator belongs to which: perunit reads what it writes.
    from pandapower.shortcircuit.toolbox import detect_power_station_unit

    net = complete_network()
    net.gen["power_station_trafo"] = np.nan
    detect_power_station_unit(net, mode="trafo")
    assert net.gen.power_station_trafo.to_numpy()[:2].tolist() == [0, 1]
    ours = assert_pandapowers(net, **OPTIONS)
    ikss = [40.6447, 31.7831, 19.6730, 16.2277, 33.1894, 37.5629, 25.5895, 13.5778, 52.4438, 80.5720]
    assert ours.ikss_ka.to_numpy()[:10] == pytest.approx(ikss, abs=KA)


def test_line_to_line_faults_of_the_complete_network():
    # upstream: test_iec_60909_4_2ph
    ours = assert_pandapowers(complete_network(), fault="2ph", **OPTIONS)
    ikss = [35.1994, 27.5249, 17.0373, 14.0536, 28.7429, 32.5304, 22.1611, 11.7586, 45.4177, 69.7774]
    ip = [87.0941, 69.8085, 39.6736, 31.9067, 72.2294, 84.9946, 44.7648, 31.9760, 118.0221, 182.1389]
    skss = [7722.50, 1748.07, 1082.01, 892.52, 1825.42, 187.81, 127.95, 203.67, 524.44, 402.86]
    assert ours.ikss_ka.to_numpy()[:10] == pytest.approx(ikss, abs=KA)
    assert ours.ip_ka.to_numpy()[:10] == pytest.approx(ip, abs=KA)
    # quoted to two decimals; upstream compares with 0.1 MW
    assert ours.skss_mw.to_numpy()[:10] == pytest.approx(skss, abs=1e-2)


def test_line_to_earth_faults_of_the_complete_network():
    # upstream: test_iec_60909_4_1ph, which is skipped there ("1ph gen-close
    # sc calculation still under develop").
    ikss = [24.6526, 15.9722, 10.4106, 9.0498, 17.0452, 0.06337, 0.0633, 0, 0.0001, 0.0001]
    ip = [60.9982, 40.5086, 24.2424, 20.5464, 42.8337, 0.1656, 0.1279, 0.0, 0.00025, 0.00033]
    options = dict(OPTIONS, fault="1ph")

    # Without the reactor, which pandapower cannot express, the 10 kV
    # neutral of T6 is earthed directly and a line-to-earth fault at the
    # 10 kV buses B6 and B7 drives 25.5 and 19.0 kA, four hundred times what
    # is quoted. perunit says the same as pandapower then. Nearly: at these
    # two buses pandapower's currents are larger by a millionth, because it
    # puts an impedance of 1000 (1 + j) per unit on 1 MVA, 100 kilohm
    # (1 + j) at 10 kV, between every generator's bus and earth in the zero
    # sequence (docs/reports/S.md) and G3 is at B6. With G3 out of service
    # the two agree to rounding. The buses of the two units' generators are
    # left out: there the two differ on purpose, see below.
    net = complete_network()
    theirs = pandapowers(net, **options)
    assert theirs.ikss_ka.to_numpy()[[B6, B7]] == pytest.approx([25.4855, 19.0490], abs=KA)
    assert_pandapowers(net, skip=[B6, B7, HG1, HG2], **options)
    without_reactor = assert_pandapowers(net, skip=[HG1, HG2], tolerance=5e-6, **options)
    assert without_reactor.ikss_ka.to_numpy()[[B6, B7]] == pytest.approx(theirs.ikss_ka.to_numpy()[[B6, B7]], rel=2e-6)
    net.gen.loc[2, "in_service"] = False
    assert_pandapowers(net, skip=[HG1, HG2], **options)

    # With the 100 ohm at the neutral: the values quoted.
    net = complete_network(reactor=True)
    perunit.calc_sc(net, **options)
    ours = net.res_bus_sc
    # at 380 and 110 kV, which the reactor does not reach
    assert ours.ikss_ka.to_numpy()[:5] == pytest.approx(ikss[:5], abs=KA)
    assert ours.ikss_ka.to_numpy()[:5] == pytest.approx(without_reactor.ikss_ka.to_numpy()[:5], rel=1e-12)
    # At the 10 kV buses: 0.0634 and 0.0633 kA. Quoted as 0.06337 and
    # 0.0633; perunit gives 0.063351 and 0.063304, 0.03 % less at B6.
    # Upstream's tolerance is 1e-4 kA.
    assert ours.ikss_ka.to_numpy()[[B6, B7]] == pytest.approx([0.06337, 0.0633], abs=2.5e-5)
    assert ours.ikss_ka.to_numpy()[[B6, B7]].round(4).tolist() == [0.0634, 0.0633]
    # the reactor carries the current of the fault: nothing else is earthed at 10 kV
    assert list(ours.zero_path.to_numpy()[[B6, B7]]) == [2, 2]
    # the peak currents, which upstream lists and does not compare, and pandapower leaves out for this fault
    assert theirs.ip_ka.isna().all()
    assert ours.ip_ka.to_numpy()[:7] == pytest.approx(ip[:7], abs=1e-4)

    # Where no zero-sequence current returns: at 30 kV behind the delta of
    # the three-winding transformer, where upstream quotes 0, and at the
    # buses of the two units' generators, behind the deltas of the unit
    # transformers, where it quotes 0.0001 kA, a tenth of an ampere, and
    # peak currents of 0.00025 and 0.00033 kA. The file does not say where
    # the values come from. pandapower has 0.07 and 0.13 A there, through
    # the impedance of 1000 (1 + j) per unit on 1 MVA that it puts between
    # every generator's bus and earth, 400 and 100 kilohm (1 + j) here,
    # and they round to what is quoted. In perunit the neutral of a
    # generator is isolated unless net.earthing says otherwise, and the
    # current is zero: 0.0001 kA from what is quoted, which is upstream's
    # tolerance, and 0.00033 kA in the peak current. This is how the two
    # buses are compared: zero is asserted, and the difference is stated.
    assert list(ours.zero_path.to_numpy()[[B8, HG1, HG2]]) == [0, 0, 0]
    assert list(ours.ikss_ka.to_numpy()[[B8, HG1, HG2]]) == [0.0, 0.0, 0.0]
    assert list(ours.ip_ka.to_numpy()[[B8, HG1, HG2]]) == [0.0, 0.0, 0.0]
    assert theirs.ikss_ka.to_numpy()[[HG1, HG2]].round(4).tolist() == ikss[8:]
    assert theirs.ikss_ka.to_numpy()[[HG1, HG2]] == pytest.approx([6.7e-5, 1.35e-4], abs=1e-6)


def test_the_reactor_carries_the_line_to_earth_current_at_10_kv():
    # The current of a line-to-earth fault at B6 returns through the 100 ohm
    # alone: I"k1 = sqrt(3) c Un / |2 Z1 + Z0| with Z0 = 3 * 100j ohm and the
    # zero-sequence impedance of T6 between its 10 kV winding and its delta
    # before it, 12 % at 31.5 MVA and 10.5 kV with K_T.
    net = complete_network(reactor=True)
    perunit.calc_sc(net, B6, fault="1ph", branch_results=True)
    bus = net.res_bus_sc.loc[B6]
    x_t = np.sqrt(0.12**2 - 0.005**2)
    k_t = 0.95 * 1.1 / (1.0 + 0.6 * x_t)
    z0 = k_t * complex(0.005, x_t) * 10.5**2 / 31.5 + 300j
    assert complex(bus.rk0_ohm, bus.xk0_ohm) == pytest.approx(z0, rel=1e-9)
    z1 = complex(bus.rk_ohm, bus.xk_ohm)
    assert bus.ikss_ka == pytest.approx(np.sqrt(3) * 1.1 * 10.0 / abs(2 * z1 + z0), rel=1e-12)
    earthing = net.res_earthing_sc.loc[0]
    assert earthing.ikss_e_ka == pytest.approx(bus.ikss_ka, rel=1e-9)
    assert earthing.vm_n_kv == pytest.approx(100.0 * bus.ikss_ka, rel=1e-9)  # 6.3 kV across the reactor
