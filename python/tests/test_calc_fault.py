"""perunit.calc_fault: faults from an operating point, with converters whose
current is limited.

Against what knows nothing of the code: arithmetic by hand; the laws of
every element and Kirchhoff's current law, held against the tables by
:mod:`fault_state`; ``calc_sc`` where there is no load and pandapower's
superposition method where there is no converter; and, for a network that
converters alone supply, PowerFactory's complete method and the prototype of
the TR4 study.
"""

import copy
import itertools
import logging
import math
import warnings

import numpy as np
import pandapower as pp
import pandapower.shortcircuit as sc
import pandas as pd
import pytest
from fault_state import check
from pi_section import pi_section
from powerfactory_t4 import K4, island
from random_sequence_networks import random_net, random_net_with_three_windings, with_impedance_elements
from windings import group as group_of

import perunit

logging.getLogger("pandapower").setLevel(logging.ERROR)

ROOT3 = math.sqrt(3.0)
KINDS = ("3ph", "1ph", "2ph", "2ph-g")


def quiet(net, *args, **options):
    """calc_fault without its warnings, which other tests are about."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        perunit.calc_fault(net, *args, **options)


# ---------------------------------------------------------------- by hand

LOAD_MVA, LINE_OHM, RATED_MVA = 2.0 + 0.5j, 0.4 + 0.2j, 5.0


def one_converter(k, x2_pu=math.nan, load=True, r0_ohm=None):
    """A grid-forming converter of 5 MVA with a reactance of 0.1 per unit at
    10 kV, a load beside it, and a line of 0.4 + j 0.2 ohm to bus 1."""
    net = pp.create_empty_network(sn_mva=3.0)
    a, b = pp.create_bus(net, 10.0), pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, a, vm_pu=1.0)
    pp.create_line_from_parameters(
        net, a, b, 2.0, r_ohm_per_km=0.2, x_ohm_per_km=0.1, c_nf_per_km=0.0, max_i_ka=1.0,
        r0_ohm_per_km=0.8, x0_ohm_per_km=0.35, c0_nf_per_km=0.0,
    )  # fmt: skip
    if load:
        pp.create_load(net, a, LOAD_MVA.real, LOAD_MVA.imag)
    perunit.create_converter(net, 0, "ext_grid", control="grid_forming", k=k, sn_mva=RATED_MVA, x1_pu=0.1, x2_pu=x2_pu)
    if r0_ohm is not None:
        perunit.create_earthing(net, a, x0_ohm=0.0, rn_ohm=r0_ohm / 3.0)
    return net


def test_a_converter_at_its_limit_by_hand():
    """At the limit the current is known whatever holds it there: k times the
    rated one, into the load and the line side by side."""
    net = one_converter(k=1.5)
    perunit.calc_fault(net, 1, branch_results=True)
    limit = 1.5 * RATED_MVA / (ROOT3 * 10.0)
    y_load = LOAD_MVA.conjugate() / 10.0**2
    beside = 1.0 / (y_load + 1.0 / LINE_OHM)
    voltage, current = limit * abs(beside), limit * abs(beside) / abs(LINE_OHM)
    assert net.res_bus_fault.ikss_ka[1] == pytest.approx(current, rel=1e-9)
    assert net.res_bus_fault.columns.tolist() == [
        "ikss_ka", "ikss_a_ka", "ikss_b_ka", "ikss_c_ka", "ikss_e_ka", "limited", "blocked", "converged",
    ]  # fmt: skip
    assert net.res_bus_fault.loc[1, ["limited", "blocked", "converged"]].tolist() == [1, 0, 1]
    assert net.res_bus_v_fault.vm_1_pu[0] == pytest.approx(voltage / (10.0 / ROOT3), rel=1e-9)
    converter = net.res_converter_fault.loc[0]
    assert converter.i_pu == pytest.approx(1.5, rel=1e-9) and converter.k == 1.5 and converter.limited == 1
    # the power into the load and the line, three times U^2 Y
    power = 3.0 * voltage**2 * (1.0 / beside).conjugate()
    assert [converter.p_mw, converter.q_mvar] == pytest.approx([power.real, power.imag], rel=1e-9)
    assert net.res_ext_grid_fault.ikss_ka[0] == pytest.approx(limit, rel=1e-9)
    assert net.res_line_fault.ikss_ka[0] == pytest.approx(current, rel=1e-9)


def test_a_converter_below_its_limit_by_hand():
    """A voltage behind its reactance: the one that gives the current before
    the fault, not the one at the terminals."""
    net = one_converter(k=100.0)
    perunit.calc_fault(net, 1, branch_results=True)
    x = 0.1j * 10.0**2 / RATED_MVA
    before = LOAD_MVA.conjugate() / (ROOT3 * 10.0)
    held = 10.0 / ROOT3 + x * before
    y_load = LOAD_MVA.conjugate() / 10.0**2
    beside = 1.0 / (y_load + 1.0 / LINE_OHM)
    current = held / (x + beside)
    fault = current * beside / LINE_OHM
    assert net.res_bus_fault.ikss_ka[1] == pytest.approx(abs(fault), rel=1e-9)
    assert net.res_bus_fault.limited[1] == 0
    row = net.res_ext_grid_fault.loc[0]
    assert row.ikss_a_ka == pytest.approx(abs(current), rel=1e-9)
    assert row.ikss_a_degree == pytest.approx(math.degrees(np.angle(current)), abs=1e-7)
    assert row.ikss_b_degree == pytest.approx(math.degrees(np.angle(current)) + 240.0, abs=1e-7)
    # a resistance of the fault adds to the line
    quiet(net, 1, r_fault_ohm=5.0)
    beside = 1.0 / (y_load + 1.0 / (LINE_OHM + 5.0))
    fault = held / (x + beside) * beside / (LINE_OHM + 5.0)
    assert net.res_bus_fault.ikss_ka[1] == pytest.approx(abs(fault), rel=1e-9)


def test_two_lines_at_a_converter_by_hand():
    """Without load the converter alone feeds the two lines. Its limit is one
    of the current in a line, not of the positive sequence."""
    volts, base = 10.0 / ROOT3, 10.0**2 / RATED_MVA
    unlimited = ROOT3 * volts / ((0.1 + 0.2) * base)
    rated = RATED_MVA / (ROOT3 * 10.0)
    net = one_converter(k=100.0, x2_pu=0.2, load=False)
    perunit.calc_fault(net, 0, fault="2ph", branch_results=True)
    assert net.res_bus_fault.ikss_ka[0] == pytest.approx(unlimited, rel=1e-9)
    row = net.res_ext_grid_fault.loc[0]
    assert row.ikss_1_ka == pytest.approx(unlimited / ROOT3, rel=1e-9)
    assert row.ikss_2_ka == pytest.approx(unlimited / ROOT3, rel=1e-9)
    net.converter["k"] = 1.5
    perunit.calc_fault(net, 0, fault="2ph", branch_results=True)
    assert net.res_bus_fault.ikss_ka[0] == pytest.approx(1.5 * rated, rel=1e-9)
    assert net.res_ext_grid_fault.ikss_1_ka[0] == pytest.approx(1.5 * rated / ROOT3, rel=1e-9)


def test_a_line_to_earth_by_hand():
    """Through an earthing transformer beside the converter: the three
    sequences in series."""
    volts, base = 10.0 / ROOT3, 10.0**2 / RATED_MVA
    net = one_converter(k=100.0, x2_pu=0.2, load=False, r0_ohm=60.0)
    perunit.calc_fault(net, 1, fault="1ph", branch_results=True)
    zero = 60.0 + 1.6 + 0.7j
    around = 0.3j * base + 2.0 * LINE_OHM + zero
    assert net.res_bus_fault.ikss_ka[1] == pytest.approx(3.0 * volts / abs(around), rel=1e-9)
    assert net.res_bus_fault.zero_path[1] == 2
    earthing = net.res_earthing_fault.loc[0]
    assert earthing.ikss_e_ka == pytest.approx(3.0 * volts / abs(around), rel=1e-9)
    assert earthing.vm_n_kv == pytest.approx(20.0 * earthing.ikss_e_ka, rel=1e-9)


@pytest.mark.parametrize("r_fault_ohm", [0.0, 0.6])
@pytest.mark.parametrize("fault, earthed", [("2ph", False), ("2ph-g", False), ("2ph-g", True), ("1ph", True), ("3ph", False)])
def test_where_no_negative_sequence_current_flows_the_fault_sets_the_voltage(fault, earthed, r_fault_ohm):
    """An island without load on a converter that lets no negative-sequence
    current flow. The lines that the fault joins to each other, or to earth,
    have one voltage all the same: that is the limit for a converter whose
    reactance in the negative sequence is very large, at the bus of the fault
    and behind a transformer that turns the phases."""
    v = []
    for x2_pu in (math.nan, 1e6):
        net = one_converter(k=1.5, x2_pu=x2_pu, load=False, r0_ohm=20.0 if earthed else None)
        pp.create_bus(net, 0.4)
        pp.create_transformer_from_parameters(net, 1, 2, 1.0, 10.0, 0.4, 0.5, 6.0, 0.0, 0.0, vector_group="Dyn", shift_degree=150.0)
        quiet(net, 1, fault=fault, branch_results=True, r_fault_ohm=r_fault_ohm)
        table, converter = net.res_bus_v_fault, net.res_converter_fault.loc[0]
        assert [converter.vm_1_pu, converter.vm_2_pu] == pytest.approx(table.loc[0, ["vm_1_pu", "vm_2_pu"]].tolist(), rel=1e-9)
        assert (converter.vm_2_pu > 0.1) == (fault != "3ph")
        v.append([table[f"vm_{x}_pu"] * np.exp(1j * np.radians(table[f"va_{x}_degree"])) for x in "abc012"])
    assert np.array(v[0]) == pytest.approx(np.array(v[1]), abs=1e-5)
    if fault == "2ph":
        # no current, and the healthy line at twice its voltage
        assert net.res_bus_fault.ikss_ka[1] == pytest.approx(0.0, abs=1e-5)
        assert np.abs(np.array(v[0]))[:3, 1] == pytest.approx([2.0, 1.0, 1.0], rel=1e-9)


def test_a_line_to_earth_fault_alone_does_not_set_two_voltages():
    """Where neither zero- nor negative-sequence current flows it fixes the sum of the two only."""
    net = one_converter(k=1.5, load=False)
    quiet(net, 1, fault="1ph", branch_results=True)
    assert net.res_bus_fault.ikss_ka[1] == 0.0
    row = net.res_bus_v_fault.loc[1]
    assert row[["vm_a_pu", "vm_b_pu", "vm_c_pu", "vm_0_pu", "vm_2_pu"]].isna().all() and row.vm_1_pu == pytest.approx(1.0, rel=1e-9)
    assert np.isnan(net.res_converter_fault.vm_2_pu[0])


def test_a_ward_counts_as_the_impedance_it_was_before_the_fault():
    """With both of its parts, as a load and a shunt do."""
    net = one_converter(k=1.5)
    perunit.calc_fault(net, 1)
    beside_a_load = net.res_bus_fault.copy()
    net.load["in_service"] = False
    perunit.calc_fault(net, 1)
    assert net.res_bus_fault.ikss_ka[1] > 1.001 * beside_a_load.ikss_ka[1]
    # at 1 per unit it takes what the load took
    pp.create_ward(net, 0, ps_mw=0.5, qs_mvar=0.1, pz_mw=1.5, qz_mvar=0.4)
    perunit.calc_fault(net, 1)
    pd.testing.assert_frame_equal(net.res_bus_fault, beside_a_load, rtol=1e-9)


def test_the_rated_power_of_the_row_counts_before_that_of_the_element():
    """At its own terminals a converter feeds in k times its rated current."""
    net = grid_with_a_plant(sn_mva=8.0)
    assert net.sgen.sn_mva[0] == 4.0
    perunit.calc_fault(net, 1, branch_results=True)
    assert net.res_converter_fault.i_pu[0] == pytest.approx(1.2, rel=1e-9)
    assert net.res_sgen_fault.ikss_ka[0] == pytest.approx(1.2 * 8.0 / (ROOT3 * 20.0), rel=1e-9)


@pytest.mark.parametrize("earthed, c0_nf_per_km, path", [(True, 250.0, 2), (False, 250.0, 1), (False, 0.0, 0)])
def test_the_way_back_of_the_zero_sequence_is_named_as_in_calc_sc(earthed, c0_nf_per_km, path):
    net = grid_with_a_plant(k_factor=2.0)
    net.line[["r0_ohm_per_km", "x0_ohm_per_km", "c0_nf_per_km"]] = [0.5, 0.3, c0_nf_per_km]
    net.sgen["k"] = 1.2  # for calc_sc
    if not earthed:
        net.ext_grid["x0x_max"] = np.inf
    for solve, table in ((perunit.calc_sc, "res_bus_sc"), (quiet, "res_bus_fault")):
        solve(net, 1, fault="1ph")
        row = net[table].loc[1]
        assert row.zero_path == path and (row.ikss_e_ka > 0.0) == (path > 0), table


@pytest.mark.parametrize("fault", ["1ph", "2ph", "2ph-g"])
def test_a_network_the_fault_does_not_reach_keeps_its_voltages(fault):
    # an island of its own on a converter that lets no negative-sequence
    # current through, without a load that could and without an earth
    net = one_converter(k=1.5, load=False)
    a = pp.create_bus(net, 20.0)
    pp.create_ext_grid(net, a, s_sc_max_mva=300.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    quiet(net, a, fault=fault, branch_results=True)
    beside = net.res_bus_v_fault.loc[[0, 1]]
    for column, value in {"vm_a_pu": 1.0, "vm_b_pu": 1.0, "vm_c_pu": 1.0, "vm_0_pu": 0.0, "vm_2_pu": 0.0}.items():
        assert beside[column].to_list() == pytest.approx([value] * 2, abs=1e-9), column
    assert (net.res_line_fault.filter(like="ikss").fillna(0.0) == 0.0).all(axis=None)
    # where the fault is it sets them, or leaves them open: without any current two lines have
    # one voltage, or both that of the earth, or a single one has
    quiet(net, 1, fault=fault, branch_results=True)
    first, others = {"1ph": (np.nan, np.nan), "2ph": (2.0, 1.0), "2ph-g": (3.0, 0.0)}[fault]
    there = net.res_bus_v_fault.loc[[0, 1], ["vm_a_pu", "vm_b_pu", "vm_c_pu"]].to_numpy()
    assert there == pytest.approx(np.array([[first, others, others]] * 2), abs=1e-9, nan_ok=True)
    assert net.res_bus_v_fault.loc[a, ["vm_a_pu", "vm_0_pu", "vm_2_pu"]].to_list() == pytest.approx([1.0, 0.0, 0.0])


@pytest.mark.parametrize("fault", KINDS)
def test_a_converter_that_the_fault_does_not_reach_feeds_in_what_it_did(fault):
    net = one_converter(k=1.5)
    a = pp.create_bus(net, 20.0)
    pp.create_ext_grid(net, a, s_sc_max_mva=300.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    quiet(net, a, fault=fault, branch_results=True)
    row = net.res_converter_fault.loc[0]
    assert [row.p_mw, row.q_mvar] == pytest.approx([LOAD_MVA.real, LOAD_MVA.imag], rel=1e-9)
    assert row.i_pu == pytest.approx(abs(LOAD_MVA) / RATED_MVA, rel=1e-9)
    assert row.limited == 0 and row.blocked == 0 and net.res_bus_fault.limited[a] == 0


@pytest.mark.parametrize("fault", ["1ph", "2ph", "2ph-g"])
def test_a_phase_shift_that_contradicts_its_vector_group_is_refused_where_the_fault_is(fault):
    net = pp.create_empty_network(sn_mva=100.0)
    for _ in range(2):  # two stations that nothing joins
        high, low = (pp.create_bus(net, kv) for kv in (110.0, 20.0))
        pp.create_ext_grid(net, high, s_sc_max_mva=5000.0, rx_max=0.1, x0x_max=2.0, r0x0_max=0.1)
        pp.create_transformer_from_parameters(
            net, high, low, 25.0, 110.0, 20.0, 0.5, 12.0, 0.0, 0.0, vector_group="Dyn5", shift_degree=150.0,
            vk0_percent=10.0, vkr0_percent=0.4,
        )  # fmt: skip
        pp.create_load(net, low, 5.0, 1.0)
    quiet(net, 1, fault=fault, branch_results=True)
    right = {name: net[name].copy() for name in ("res_bus_fault", "res_trafo_fault", "res_bus_v_fault")}
    net.trafo.loc[1, "vector_group"] = "Dyn11"
    quiet(net, 1, fault=fault, branch_results=True)
    for name, table in right.items():
        assert net[name].loc[table.index].equals(table), name
    with pytest.raises(perunit.NetworkError, match=r"trafo\[1\].shift_degree"):
        quiet(net, 3, fault=fault)


def test_voltage_support_by_hand():
    """A photovoltaic plant on a strong grid behind 4 ohm: at the voltage the
    fault leaves it adds k_factor times the drop below 0.9."""
    net = pp.create_empty_network(sn_mva=1.0)
    a, b, c = (pp.create_bus(net, 20.0) for _ in range(3))
    pp.create_ext_grid(net, a, vm_pu=1.0, s_sc_max_mva=1e9, rx_max=0.0)
    for f, t in ((a, b), (b, c)):
        pp.create_line_from_parameters(net, f, t, 10.0, r_ohm_per_km=0.0, x_ohm_per_km=0.4, c_nf_per_km=0.0, max_i_ka=1.0)
    pp.create_sgen(net, b, 0.0, sn_mva=4.0)
    perunit.create_converter(net, 0, control="grid_following", k=1.2, k_factor=2.0)
    # a fault behind 10 ohm: the plant is at j 14 against j 4 of the grid
    quiet(net, c, x_fault_ohm=10.0, branch_results=True)
    # everything is a reactance, so the magnitudes add: V (1/4 + 1/14) = 1/4 E + I;
    # the grid itself has 0.4 microohm
    rated = 4.0 / (ROOT3 * 20.0)
    per_volt = 2.0 * rated / (20.0 / ROOT3)
    volts = (20.0 / ROOT3 / 4.0 + 2.0 * rated * 0.9) / (1.0 / 4.0 + 1.0 / 14.0 + per_volt)
    assert 0.5 < volts / (20.0 / ROOT3) < 0.9
    row = net.res_converter_fault.loc[0]
    assert row.vm_1_pu == pytest.approx(volts * ROOT3 / 20.0, rel=1e-7)
    assert row.i_pu == pytest.approx(2.0 * (0.9 - row.vm_1_pu), rel=1e-9) and row.limited == 0
    assert net.res_bus_fault.ikss_ka[c] == pytest.approx(volts / 14.0, rel=1e-7)
    # bolted, 1.2 times the rated current is less than it asks for: 2 (0.9 - V)
    quiet(net, b, branch_results=True)
    assert net.res_converter_fault.i_pu[0] == pytest.approx(1.2) and net.res_converter_fault.limited[0] == 1
    # one that blocks below 0.2 feeds in nothing there
    net.converter["vm_block_pu"] = 0.2
    quiet(net, b, branch_results=True)
    assert net.res_converter_fault.loc[0, ["i_pu", "limited", "blocked"]].tolist() == [0, 0, 1]
    assert net.res_bus_fault.blocked[b] == 1 and net.res_sgen_fault.ikss_ka[0] == 0.0


# ------------------------------------------------- the laws of the elements


def network_with_converters(seed, draw=random_net):
    """A random network with load, a synchronous machine and up to four
    converters of both kinds, 40 % of them an island that a converter forms."""
    net, options = draw(seed)
    rng = np.random.default_rng(10_000 + seed)
    mv = [int(b) for b in net.bus.index[net.bus.vn_kv == 20.0]]
    for b in rng.choice(mv, min(3, len(mv)), replace=False):
        pp.create_load(
            net, int(b), float(rng.uniform(0.2, 4)), float(rng.uniform(-0.5, 2)),
            const_z_p_percent=float(rng.choice([0, 30])), const_i_p_percent=float(rng.choice([0, 40])),
        )  # fmt: skip
    if rng.random() < 0.4:
        pp.create_shunt(net, int(rng.choice(mv)), q_mvar=float(rng.uniform(-2, 2)), p_mw=0.01)
    if rng.random() < 0.5:
        g = pp.create_gen(
            net, int(rng.choice(mv)), float(rng.uniform(0.5, 6)), vm_pu=1.0, sn_mva=8.0, vn_kv=21.0,
            xdss_pu=float(rng.uniform(0.1, 0.25)), rdss_ohm=0.1, cos_phi=0.8,
        )  # fmt: skip
        if rng.random() < 0.5:
            perunit.create_earthing(net, g, "gen", x0_ohm=2.0, rn_ohm=float(rng.uniform(0, 40)))
    for _ in range(int(rng.integers(1, 5))):
        sn = float(rng.uniform(1, 12))
        p, q = float(rng.uniform(0, 0.95)) * sn, float(rng.uniform(-0.2, 0.2)) * sn
        if rng.random() < 0.5:
            law = dict(control="grid_forming", x1_pu=float(rng.uniform(0.05, 0.3)), r1_pu=float(rng.uniform(0, 0.05)))
        else:
            law = dict(
                control="grid_following", k_factor=float(rng.choice([0, 1.5, 2, 3, 6])), vm_support_pu=float(rng.uniform(0.85, 0.95))
            )
        law.update(
            k=float(rng.uniform(1.0, 2.0)), x2_pu=float(rng.choice([np.nan, 0.2, 0.5])), vm_block_pu=float(rng.choice([0, 0, 0, 0.2]))
        )
        b = int(rng.choice(mv))
        if rng.random() < 0.5:
            element = pp.create_storage(net, b, p_mw=p * float(rng.choice([-1, 1])), max_e_mwh=1.0, sn_mva=sn, q_mvar=q)
            perunit.create_converter(net, element, "storage", **law)
        else:
            element = pp.create_sgen(net, b, p_mw=p, sn_mva=sn, q_mvar=q)
            perunit.create_converter(net, element, "sgen", **law)
    if rng.random() < 0.4:
        perunit.create_converter(
            net, 0, "ext_grid", control="grid_forming", sn_mva=float(rng.uniform(30, 80)), k=1.5, x1_pu=0.1,
            x2_pu=float(rng.choice([np.nan, 0.2])),
        )  # fmt: skip
    for t in net.trafo.index:
        if np.isfinite(net.trafo.tap_neutral[t]) and rng.random() < 0.6:
            net.trafo.loc[t, "tap_pos"] = net.trafo.tap_neutral[t] + int(rng.integers(-3, 4))
    if seed % 2:  # an earthing transformer beside whatever else is earthed
        perunit.create_earthing(net, mv[seed % len(mv)], r0_ohm=1.0, x0_ohm=20.0, rn_ohm=5.0 + seed)
    return net, {name: options.get(name, default) for name, default in (("case", "max"), ("r_fault_ohm", 0.0), ("x_fault_ohm", 0.0))}


def with_three_windings(seed):
    """The same beside three-winding transformers of any group, off their
    neutral taps, and reactors."""
    groups = ["".join(group) for group in itertools.product(("Y", "YN", "D"), ("y", "yn", "d"), ("y", "yn", "d"))]
    net, options = random_net_with_three_windings(seed, groups)
    rng = np.random.default_rng(20_000 + seed)
    for t in net.trafo3w.index:
        changer = {
            "tap_side": str(rng.choice(["hv", "mv", "lv"])), "tap_neutral": 0, "tap_pos": int(rng.integers(-8, 9)),
            "tap_step_percent": 1.25, "tap_step_degree": np.nan, "tap_at_star_point": False, "tap_changer_type": "Ratio",
        }  # fmt: skip
        for column, value in changer.items():
            net.trafo3w.loc[t, column] = value
        for side, letter in zip(("hv", "mv", "lv"), group_of(net.trafo3w.vector_group[t])):
            if letter == "yn" and rng.random() < 0.6:  # a coil, a resistor or an open disconnector
                perunit.create_earthing(
                    net, t, "trafo3w", side=side, rn_ohm=float(rng.uniform(0, 30)), xn_ohm=float(rng.choice([0, 5, 50])),
                    closed=bool(rng.random() < 0.7),
                )  # fmt: skip
    return net, options


def place_of(net, seed, fault):
    """The bus of a fault: any that has a voltage, or if there are
    three-winding transformers a terminal of one, another for every kind."""
    live = net.bus.index[net.res_bus.vm_pu.notna()]
    sides = [bus for side in ("hv", "mv", "lv") for bus in net.trafo3w[f"{side}_bus"] if bus in live]
    if sides:
        return int(sides[(seed + KINDS.index(fault)) % len(sides)])
    return int(live[(7 * seed + len(fault)) % len(live)])


@pytest.mark.parametrize("draw", [random_net, with_three_windings])
@pytest.mark.parametrize("first", range(0, 24, 6))
def test_every_law_holds_in_random_networks(first, draw):
    seen = np.zeros(4)
    for seed in range(first, first + 6):
        net, options = network_with_converters(seed, draw)
        quiet(net, max_iteration=30, **options)  # which buses have a voltage
        for fault in KINDS:
            bus = place_of(net, seed, fault)
            quiet(net, bus, fault=fault, branch_results=True, max_iteration=30, **options)
            row = net.res_bus_fault.loc[bus]
            assert row.converged == 1, (seed, fault)
            what, off = check(net, bus, fault, **options).worst()
            assert off < 1e-6, (seed, fault, bus, what, off)
            seen += [1, row.limited, row.blocked, row.ikss_ka > 0]
    # they are networks in which something is at stake
    assert seen[0] == 24 and seen[1] >= 6 and seen[3] >= 20


# ---------------------------------------------------------- other programs


@pytest.mark.parametrize("seed", range(12))
def test_an_idle_network_has_the_lowest_currents_of_iec_60909(seed):
    """At the nominal voltage and without load the operating point is the one
    of the standard but for its voltage factor c."""
    net, options = random_net(seed)
    for table in ("load", "motor", "sgen"):
        net[table]["in_service"] = False
    net.line["c_nf_per_km"], net.line["endtemp_degree"] = 0.0, 20.0
    net.trafo[["pfe_kw", "i0_percent"]] = 0.0
    for side in ("hv", "lv"):
        net.trafo[f"vn_{side}_kv"] = net.bus.vn_kv.loc[net.trafo[f"{side}_bus"]].to_numpy()
    if seed % 2:
        g = pp.create_gen(net, 4, 0.0, vm_pu=1.0, sn_mva=8.0, vn_kv=20.0, xdss_pu=0.15, rdss_ohm=0.1, cos_phi=0.8)
        perunit.create_earthing(net, g, "gen", x0_ohm=2.0, rn_ohm=10.0)
    options = dict(
        case="min", lv_tol_percent=options["lv_tol_percent"], r_fault_ohm=options.get("r_fault_ohm", 0.0),
        x_fault_ohm=options.get("x_fault_ohm", 0.0),
    )  # fmt: skip
    at_low_voltage = 0.95 if options["lv_tol_percent"] == 6 else 0.9
    c = np.where(net.bus.vn_kv < 1.0, at_low_voltage, 1.0)
    for fault in KINDS:
        quiet(net, fault=fault, **options)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            perunit.calc_sc(net, fault=fault, **options)
        for column in ["ikss_ka"] + ([] if fault == "3ph" else ["ikss_a_ka", "ikss_b_ka", "ikss_c_ka", "ikss_e_ka"]):
            ours, theirs = net.res_bus_fault[column] * c, net.res_bus_sc[column]
            ours, theirs = ours[net.res_bus.vm_pu.notna()], theirs[net.res_bus.vm_pu.notna()]
            assert len(ours) >= 4
            assert np.allclose(ours, theirs, rtol=1e-10, atol=1e-12), (fault, column)


def test_phase_shifters_in_loops_give_both_calculations_the_same_currents():
    """Impedance elements that turn the voltage by up to 40 degrees against a transformer beside them drive a current
    around the loop without any load. What a fault sees is the same either way: its current is that of IEC 60909, by
    the voltage before the fault in place of c. Here every angle is in the matrices, there the vector groups are not."""
    shifters = 0
    for seed in range(12):
        net, options = random_net(seed)
        for table in ("load", "motor", "sgen"):
            net[table]["in_service"] = False
        net.line["c_nf_per_km"], net.line["endtemp_degree"] = 0.0, 20.0
        transformers, net = with_impedance_elements(net, seed, up_to_degree=40.0)
        options = dict(case="min", lv_tol_percent=options["lv_tol_percent"])
        c = np.where(net.bus.vn_kv < 1.0, 0.95 if options["lv_tol_percent"] == 6 else 0.9, 1.0)
        for fault, columns in (("3ph", ["ikss_ka"]), ("2ph", ["ikss_ka", "ikss_b_ka", "ikss_c_ka"])):
            quiet(net, fault=fault, **options)
            live = net.res_bus.vm_pu.notna()
            ours = net.res_bus_fault[columns].mul(c / net.res_bus.vm_pu, axis=0)[live]
            perunit.calc_sc(net, fault=fault, **options)
            assert np.allclose(ours, net.res_bus_sc.loc[live, columns], rtol=1e-10, atol=1e-12), (seed, fault)
        shifters += (net.res_bus.vm_pu[live] < 0.999).any()
    assert shifters > 5


@pytest.mark.parametrize("hours", range(0, 12, 2))
def test_two_earthed_stars_at_any_even_hour_keep_every_law(hours):
    net = pp.create_empty_network(sn_mva=10.0)
    high, low, far = (pp.create_bus(net, kv) for kv in (110.0, 20.0, 20.0))
    pp.create_ext_grid(net, high, s_sc_max_mva=1500.0, rx_max=0.1, x0x_max=2.0, r0x0_max=0.1)
    pp.create_transformer_from_parameters(
        net, high, low, 25.0, 110.0, 21.0, 0.5, 12.0, 20.0, 0.1, vector_group=f"YNyn{hours}", shift_degree=30.0 * hours,
        vk0_percent=10.0, vkr0_percent=0.4, mag0_percent=100.0, mag0_rx=0.1, si0_hv_partial=0.4, rn_ohm=3.0, xn_ohm=1.0,
    )  # fmt: skip
    pp.create_line_from_parameters(
        net, low, far, 4.0, 0.1, 0.35, 10.0, 1.0, r0_ohm_per_km=0.3, x0_ohm_per_km=1.2, c0_nf_per_km=6.0,
    )  # fmt: skip
    pp.create_load(net, far, 9.0, 2.0)
    for bus, fault in itertools.product((high, far), ("1ph", "2ph", "2ph-g")):
        quiet(net, bus, fault=fault, r_fault_ohm=0.5, branch_results=True)
        what, off = check(net, bus, fault, "max", r_fault_ohm=0.5).worst()
        assert off < 1e-8, (bus, fault, what, off)


@pytest.mark.parametrize("fault", ["3ph", "2ph"])
@pytest.mark.parametrize("ratio, shift", [(1.0, 30.0), (1.05, -30.0), (0.95, 150.0), (1.0, 180.0)])
def test_an_impedance_that_turns_the_phases_turns_the_negative_sequence_the_other_way(fault, ratio, shift):
    """A transformer, and the same written as a pi section with its angle in unlike impedances from its two sides."""
    net = pp.create_empty_network(sn_mva=100.0)
    grid, high, low, far = (pp.create_bus(net, vn_kv) for vn_kv in (110.0, 110.0, 20.0, 20.0))
    pp.create_ext_grid(net, grid, s_sc_max_mva=2500.0, rx_max=0.1)
    pp.create_line_from_parameters(net, grid, high, 10.0, 0.1, 0.4, 0.0, 1.0)
    pp.create_line_from_parameters(net, low, far, 2.0, 0.2, 0.3, 0.0, 1.0)
    pp.create_load(net, far, 8.0, 2.0)
    other = copy.deepcopy(net)
    pp.create_transformer_from_parameters(net, high, low, 40.0, 110.0 * ratio, 20.0, 1.0, 12.0, 0.0, 0.0, shift_degree=shift)
    pi_section(other, high, low, 0.01, math.sqrt(0.12**2 - 0.01**2), 0.0, ratio, shift, 40.0)
    for bus in (high, far):
        for n in (net, other):
            perunit.calc_fault(n, bus=bus, fault=fault, branch_results=True)
        assert net.res_line_fault.ikss_c_from_ka[0] > 0.4
        for table in ("res_bus_fault", "res_line_fault", "res_bus_v_fault", "res_ext_grid_fault"):
            for column in net[table]:
                a, b = net[table][column].to_numpy(dtype=float), other[table][column].to_numpy(dtype=float)
                if column.endswith("_degree"):
                    size = net[table][column.replace("_degree", "_ka" if "ikss" in column else "_pu").replace("va_", "vm_")]
                    a, b = (np.where(size < 1e-6, 0.0, np.exp(1j * np.deg2rad(angle))) for angle in (a, b))
                assert np.allclose(a, b, rtol=1e-7, atol=1e-7, equal_nan=True), (table, column, a, b)


@pytest.mark.parametrize("seed", range(12))
def test_without_converters_it_is_pandapowers_superposition_method(seed):
    net, options = random_net(seed)
    rng = np.random.default_rng(seed)
    net.sgen["in_service"] = False
    for b in rng.choice(net.bus.index[net.bus.vn_kv == 20.0], 2, replace=False):
        pp.create_load(net, int(b), float(rng.uniform(0.5, 5)), float(rng.uniform(-1, 2)))
    net.trafo["tap_pos"] = net.trafo.tap_neutral + rng.integers(-3, 4, len(net.trafo))
    options = {name: options[name] for name in ("case", "lv_tol_percent", "r_fault_ohm", "x_fault_ohm") if name in options}
    theirs = copy.deepcopy(net)
    pp.runpp(theirs, calculate_voltage_angles=False, tolerance_mva=1e-10, max_iteration=30)
    if options["case"] == "min":  # a motor that feeds nothing is a load, which pandapower leaves out with it
        theirs.motor["in_service"] = False
        for m in net.motor.index:
            pp.create_load(theirs, net.motor.bus[m], theirs.res_motor.p_mw[m], theirs.res_motor.q_mvar[m])
    dead = theirs.res_bus.vm_pu.isna()
    theirs.bus.loc[dead, "in_service"] = False
    theirs.res_bus = theirs.res_bus.fillna(1.0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(theirs, use_pre_fault_voltage=True, **options)
    quiet(net, tolerance_mva=1e-10, max_iteration=30, **options)
    ours, theirs = net.res_bus_fault.ikss_ka[~dead], theirs.res_bus_sc.ikss_ka.reindex(net.bus.index)[~dead]
    assert np.allclose(ours, theirs, rtol=1e-8, atol=0.0)


BUSES = {"NEW35": "BUS_NEW_35_I", "LOAD35": "BUS_LOAD_35_I", "LOAD10_I": "BUS_LOAD_10_I", "LOAD10_II": "BUS_LOAD_10_II"}


@pytest.mark.parametrize("section", ["S005", "S006", "S007", "S035", "S036", "S038", "S039", "S042"])
def test_eight_islands_of_converters_against_the_studys_prototype(section):
    """64 faults each: four places, four kinds, two limits, two controls of
    the negative sequence. The prototype solves the same equations written
    down another way, for this network only."""
    table = pd.read_csv(K4 / "k4/faults.csv", encoding="utf-8-sig")
    table = table[table.section == section]
    assert len(table) == 64
    kinds = {"3PH": "3ph", "LL": "2ph", "LLG": "2ph-g", "LG": "1ph"}
    limited = 0
    for (_, negative), some in table.groupby(["stage", "neg_strategy"]):
        net, voltages = island(
            section, some.bess_limit_pu.iloc[0], some.pv_limit_pu.iloc[0], negative={"suppress": 0.0, "admittance_0.5": 0.5}[negative]
        )
        label = {name: net["at"][bus][1] for name, bus in BUSES.items()}
        for fault, rows in some.groupby("fault"):
            quiet(net, sorted(set(label.values())), fault=kinds[fault], case="min")
            for r in rows.itertuples():
                ours = net.res_bus_fault.loc[label[r.fault_bus]]
                got = ours[["ikss_a_ka", "ikss_b_ka", "ikss_c_ka", "ikss_e_ka"]].to_numpy(dtype=float)
                expected = np.array([r.ia_ka, r.ib_ka, r.ic_ka, r.i_earth_ka])
                assert np.abs(got - expected).max() < 1e-6 * r.ik_max_phase_ka, (fault, r.fault_bus, got, expected)
                limited += ours.limited > 0
        # the operating point is PowerFactory's
        for bus, vm_pu in voltages.items():
            assert net.res_bus.vm_pu[net["at"][bus][1]] == pytest.approx(vm_pu, abs=1e-8)
    assert limited >= 30


@pytest.mark.parametrize(("stage", "k"), [("short", 1.5), ("sustained", 1.1)])
def test_an_island_of_storage_against_powerfactory(stage, k):
    """PowerFactory's complete method, S006: four storage units at their
    limit. With the motors as load the currents are 0.12 to 0.20 % apart
    (PowerFactory leaves a small voltage at the fault), with motors that
    feed back 0.7 to 0.9 %, where the models of the motor differ."""
    theirs = pd.read_csv(K4 / "k4_pf/motor_effect.csv", encoding="utf-8-sig")
    theirs = theirs[theirs.stage == stage].set_index("bus")
    net, _ = island("S006", k, 1.2)
    label = {name: net["at"][bus][1] for name, bus in BUSES.items()}
    for case, column, apart in (("min", "native_static_pq_ka", 0.0025), ("max", "native_asm_ka", 0.01)):
        quiet(net, list(label.values()), case=case)
        assert (net.res_bus_fault.limited == 4).all()
        for name, bus in label.items():
            assert net.res_bus_fault.ikss_ka[bus] == pytest.approx(theirs.at[name, column], rel=apart)


# ----------------------------------------------- what is said, and refused


def grid_with_a_plant(**law):
    """A 20 kV feeder, 10 km of cable, a photovoltaic plant at its end."""
    net = pp.create_empty_network(sn_mva=1.0)
    a, b = pp.create_bus(net, 20.0), pp.create_bus(net, 20.0)
    pp.create_ext_grid(net, a, s_sc_max_mva=500.0, rx_max=0.1, s_sc_min_mva=300.0, rx_min=0.1, x0x_max=1.0, r0x0_max=0.1)
    pp.create_line(net, a, b, 10.0, "NA2XS2Y 1x240 RM/25 12/20 kV")
    pp.create_load(net, b, 1.0, 0.2)
    pp.create_sgen(net, b, 3.0, sn_mva=4.0)
    if law:
        perunit.create_converter(net, 0, **{"control": "grid_following", "k": 1.2, "k_factor": 2.0, **law})
    return net


def test_a_converter_needs_its_row():
    net = grid_with_a_plant()
    with pytest.raises(perunit.NetworkError, match=r"sgen\[0\] is a converter.*create_converter"):
        perunit.calc_fault(net)
    # the power flow is written all the same, and no fault
    assert net.converged and net.res_bus.vm_pu.notna().all() and net.res_bus_fault.empty
    perunit.create_converter(net, 0, control="grid_following", k=1.2, k_factor=2.0)
    perunit.calc_fault(net)
    assert len(net.res_bus_fault) == 2 and (net.res_bus_fault.converged == 1).all()
    # a row that does not count is none
    net.converter["in_service"] = False
    with pytest.raises(perunit.NetworkError, match="create_converter"):
        perunit.calc_fault(net)
    assert net.res_bus_fault.empty
    # an element out of service needs none
    net.sgen["in_service"] = False
    perunit.calc_fault(net)
    # nor does an asynchronous machine, whose data are those of calc_sc
    net.sgen["in_service"], net.sgen["generator_type"] = True, "async"
    with pytest.raises(perunit.NetworkError, match=r"sgen\[0\].lrc_pu"):
        perunit.calc_fault(net)
    net.sgen["lrc_pu"], net.sgen["rx"] = 5.0, 0.1
    perunit.calc_fault(net, 1, branch_results=True)
    assert net.res_sgen_fault.ikss_ka[0] > 0.3
    perunit.calc_fault(net, 1, case="min", branch_results=True)
    assert net.res_sgen_fault.ikss_ka[0] == 0.0 and net.res_bus_fault.limited[1] == 0
    net.converter["in_service"] = True
    with pytest.raises(perunit.NetworkError, match="names an asynchronous machine"):
        perunit.calc_fault(net)


def test_more_current_before_the_fault_than_the_limit_is_an_error():
    net = grid_with_a_plant(k=0.7)
    with pytest.raises(perunit.NetworkError, match=r"sgen\[0\] carries 0\.7\d\d times its rated current .* k = 0.7 of converter\[0\]"):
        perunit.calc_fault(net)


def test_what_a_row_cannot_say():
    for change, message in (
        ({"control": "grid_supporting"}, 'control.*"grid_forming" or "grid_following"'),
        ({"control": None}, 'control.*"grid_forming" or "grid_following"'),
        ({"k": np.nan}, r"converter\[0\]\.k"),
        ({"k_factor": np.nan}, "k_factor"),
        ({"k_factor": np.inf}, "k_factor"),
        ({"angle_reference": "grid"}, "angle_reference"),
        ({"control": "grid_forming"}, "x1_pu"),
        ({"x2_pu": 0.0}, "x2_pu"),
        ({"vm_block_pu": 1.2}, "above the voltage before the fault"),
        ({"element": 7}, "does not exist"),
        ({"element_type": "load"}, 'element_type.*"sgen", "storage"'),
        ({"element_type": "ext_grid", "sn_mva": 100.0}, "only a grid-forming converter does"),
    ):
        net = grid_with_a_plant(k_factor=2.0)
        if change.get("element_type") == "ext_grid":
            net = grid_with_a_plant()
            perunit.create_converter(net, 0, control="grid_following", k=1.2, k_factor=2.0)
            perunit.create_converter(net, 0, "ext_grid", control="grid_following", k=1.2, k_factor=2.0, sn_mva=100.0)
        for column, value in change.items():
            if change.get("element_type") != "ext_grid":
                net.converter[column] = value
        with pytest.raises(perunit.NetworkError, match=message):
            perunit.calc_fault(net, fault="2ph")
    net = grid_with_a_plant(k_factor=2.0)
    net.converter = pd.concat([net.converter, net.converter.rename(index={0: 1})])
    with pytest.raises(perunit.NetworkError, match="another row in service"):
        perunit.calc_fault(net)
    net.converter = net.converter.rename(columns={"k": "k_max"})
    with pytest.raises(perunit.NetworkError, match="none of its own"):
        perunit.calc_fault(net)


def test_elements_that_are_not_modelled_are_refused():
    net = grid_with_a_plant(k_factor=2.0)
    pp.create_xward(net, 1, 0.0, 0.0, 0.0, 0.0, 0.1, 1.0, 1.0)
    with pytest.raises(perunit.NetworkError, match="extended ward in a fault"):
        perunit.calc_fault(net)
    net.xward["in_service"] = False
    perunit.calc_fault(net)
    # a DC line feeds in at either end, whatever supplies the other
    alone = pp.create_bus(net, 20.0)
    for ends in ((0, 1), (0, alone), (alone, 1)):
        pp.create_dcline(net, *ends, 0.1, 0.0, 0.0, 1.0, 1.0)
        with pytest.raises(perunit.NetworkError, match=rf"dcline\[{net.dcline.index[-1]}\] uses a DC line in a fault"):
            perunit.calc_fault(net)
        net.dcline["in_service"] = False
    perunit.calc_fault(net)


def test_a_generator_that_holds_the_angle_of_the_network_follows_none():
    net = grid_with_a_plant(k_factor=2.0)
    pp.create_gen(net, 0, 0.0, vm_pu=1.0, sn_mva=100.0, slack=True)
    perunit.create_converter(net, 0, "gen", control="grid_following", k=1.2, k_factor=2.0)
    with pytest.raises(perunit.NetworkError, match=r"converter\[1\].*only a grid-forming converter does"):
        perunit.calc_fault(net)
    net.gen["slack"] = False
    perunit.calc_fault(net)


def test_a_converter_that_follows_its_own_terminals_can_lose_synchronism():
    """Near a fault with a resistance on the way a current at right angles to
    the voltage it makes is none that the network can take."""
    net = grid_with_a_plant(angle_reference="terminal", k_factor=6.0)
    net.line["r_ohm_per_km"] = 0.4
    with pytest.warns(UserWarning, match="at bus 0 the results are NaN: no currents were found"):
        perunit.calc_fault(net)
    assert np.isnan(net.res_bus_fault.ikss_ka[0]) and net.res_bus_fault.converged.tolist() == [0, 1]
    with pytest.warns(UserWarning, match="synchronism"):
        perunit.calc_fault(net, 0, branch_results=True)
    assert net.res_line_fault.isna().all(axis=None) and net.res_converter_fault.isna().all(axis=None)
    # against the voltage before the fault there is one
    net.converter["angle_reference"] = "prefault"
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.calc_fault(net)
    assert (net.res_bus_fault.converged == 1).all()


def test_warnings_of_what_a_result_rests_on():
    # no converter carries negative-sequence current: the load does
    net = one_converter(k=1.5)
    with pytest.warns(UserWarning, match="only loads, capacitances and the cores"):
        perunit.calc_fault(net, fault="2ph")
    net.converter["x2_pu"] = 0.2
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.calc_fault(net, fault="2ph")
        net.converter["x2_pu"] = np.nan
        perunit.calc_fault(net)  # nor has a three-phase fault any
        perunit.calc_fault(grid_with_a_plant(k_factor=2.0), fault="2ph")  # a grid does
    # a load that feeds in
    pp.create_load(net, 0, -0.1)
    with pytest.warns(UserWarning, match=r"load\[1\]: feeds in active power and counts as an impedance"):
        perunit.calc_fault(net)
    # an island without a reference
    net = grid_with_a_plant(k_factor=2.0)
    c = pp.create_bus(net, 20.0)
    pp.create_storage(net, c, -1.0, 1.0, sn_mva=2.0)
    perunit.create_converter(net, 0, "storage", control="grid_forming", k=1.5, x1_pu=0.1)
    with pytest.warns(UserWarning, match="at bus 2 the results are NaN.*no operating point.*slack = True$"):
        perunit.calc_fault(net)
    assert net.res_bus_fault.ikss_ka.isna().tolist() == [False, False, True]
    # or one that only something feeds that is not modelled
    d = pp.create_bus(net, 20.0)
    pp.create_xward(net, c, 1.0, 0.0, 0.0, 0.0, 0.1, 1.0, 1.0)
    pp.create_dcline(net, c, d, 1.0, 1.0, 0.0, 1.0, 1.0)
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        perunit.calc_fault(net)
    said = [str(warning.message) for warning in record]
    assert any("only storage[0], xward[0] and dcline[0]" in text and text.endswith(
        "with slack = True, in place of xward[0] and dcline[0], which calc_fault does not model") for text in said), said  # fmt: skip
    assert any(text.startswith("at bus 3 ") and text.endswith("in place of dcline[0], which calc_fault does not model") for text in said), said


def two_unlike_transformers(steps):
    """An island at 20 kV on a grid-forming converter of 2 MVA that carries no negative-sequence current,
    and two transformers of 1 MVA in parallel to 0.4 kV, one of them ``steps`` of 2.5 % off."""
    net = pp.create_empty_network(sn_mva=1.0)
    a, b = pp.create_bus(net, 20.0), pp.create_bus(net, 0.4)
    source = pp.create_ext_grid(net, a)
    perunit.create_converter(net, source, "ext_grid", control="grid_forming", k=3.0, sn_mva=2.0, x1_pu=0.1)
    for position in (0, steps):
        pp.create_transformer_from_parameters(
            net, a, b, 1.0, 20.0, 0.4, 1.0, 4.0, 0.0, 0.0, shift_degree=150.0, vector_group="Dyn5",
            vk0_percent=4.0, vkr0_percent=1.0, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.5,
            tap_side="hv", tap_neutral=0, tap_min=-4, tap_max=4, tap_pos=position, tap_step_percent=2.5,
            tap_changer_type="Ratio", tap_step_degree=0.0,
        )  # fmt: skip
    return net


@pytest.mark.parametrize("fault", ["1ph", "2ph"])
@pytest.mark.parametrize("steps", [4, 1, -2])
def test_a_current_circulates_in_transformers_of_unlike_ratio_in_the_negative_sequence_too(steps, fault):
    """Nothing in the island goes to earth, but with a voltage a current
    flows around two transformers whose ratios are not the same: they are a
    way back. That the current hangs on this alone is said. By hand with two
    buses, per unit of 1 MVA."""
    net = two_unlike_transformers(steps)
    y, x1 = 100.0 / complex(1.0, math.sqrt(15.0)), 0.05j
    two = sum(y * np.array([[1 / r**2, -1 / r], [-1 / r, 1]]) for r in (1.0, 1.0 + 0.025 * steps))
    before = np.array([1.0, -two[1, 0] / two[1, 1]])
    z1, z2, z0 = np.linalg.inv(two + np.diag([1 / x1, 0])), np.linalg.inv(two), 1 / y / 2
    i = before[1] / (z1[1, 1] + z2[1, 1] + (z0 if fault == "1ph" else 0))
    v1, v2, v0 = before - z1[:, 1] * i, z2[:, 1] * i * (-1 if fault == "1ph" else 1), -z0 * i if fault == "1ph" else 0
    turn = np.exp(2j * np.pi / 3)
    lines = [abs(v0 + v1[1] + v2[1]), abs(v0 + turn**2 * v1[1] + turn * v2[1]), abs(v0 + turn * v1[1] + turn**2 * v2[1])]
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        perunit.calc_fault(net, 1, fault=fault, branch_results=True, tolerance_mva=1e-12)
    said = [str(w.message) for w in caught]
    assert len(said) == 1 and said[0].startswith("at bus 1 no machine, no external grid and no converter"), said
    assert "only circulates in transformers whose ratios are not the same" in said[0]
    factor = 3.0 if fault == "1ph" else math.sqrt(3.0)
    assert net.res_bus_fault.ikss_ka[1] == pytest.approx(factor * abs(i) / (math.sqrt(3.0) * 0.4), rel=1e-9)
    found = net.res_bus_v_fault
    assert found.vm_1_pu.tolist() == pytest.approx(np.abs(v1), rel=1e-9)
    assert found.vm_2_pu.tolist() == pytest.approx(np.abs(v2), rel=1e-9)
    assert found.loc[1, ["vm_a_pu", "vm_b_pu", "vm_c_pu"]].tolist() == pytest.approx(lines, rel=1e-9, abs=1e-9)


@pytest.mark.parametrize("beside", ["a load", "the cores"])
def test_what_circulates_is_named_beside_what_goes_through_a_load_or_the_cores(beside):
    """A load of 1 kW, or a no-load current of 0.1 %, was named as all that carries the negative sequence, also beside
    transformers of unlike ratio, in which nearly all of it circulates."""
    currents, said = [], []
    for steps in (4, 0):
        net = two_unlike_transformers(steps)
        if beside == "a load":
            pp.create_load(net, 1, 0.001)
        else:
            net.trafo["i0_percent"] = 0.1
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            perunit.calc_fault(net, 1, fault="1ph")
        currents.append(net.res_bus_fault.ikss_ka[1])
        said += [str(w.message) for w in caught]
    assert len(said) == 2 and all(text.startswith("at bus 1 no machine, no external grid and no converter") for text in said), said
    assert "through loads, capacitances and the cores of transformers, and circulates in transformers whose ratios are" in said[0]
    assert "only loads, capacitances and the cores of transformers" in said[1]
    # with like ratios there is next to nothing left of it
    assert 0.0 < currents[1] < 0.05 * currents[0]


def fault_beside_an_impedance_of_two_directions(fault, earthed=False, load_mw=0.0):
    """A fault behind a line and beside it an impedance element with 0.05 p.u. in one direction and 0.06 in the other, on a
    converter that has no negative sequence. Returns the network and what was said."""
    net = pp.create_empty_network(sn_mva=1.0)
    pp.create_buses(net, 2, 20.0)
    pp.create_ext_grid(net, 0)
    perunit.create_converter(net, 0, "ext_grid", control="grid_forming", sn_mva=5.0, k=1.5, x1_pu=0.1)
    line = dict(r0_ohm_per_km=0.4, x0_ohm_per_km=0.9, c0_nf_per_km=0.0)
    pp.create_line_from_parameters(net, 0, 1, 1.0, 0.2, 0.3, 0.0, 1.0, **line)
    pp.create_impedance(net, 0, 1, 0.01, 0.05, 5.0, rtf_pu=0.01, xtf_pu=0.06, rft0_pu=0.02, xft0_pu=0.1)
    if earthed:
        perunit.create_earthing(net, 0, x0_ohm=8.0)
    if load_mw:
        pp.create_load(net, 1, load_mw)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        perunit.calc_fault(net, 1, fault=fault, branch_results=True, tolerance_mva=1e-12)
    return net, [str(warning.message) for warning in caught]


@pytest.mark.parametrize("fault, earthed", [("2ph", False), ("2ph-g", False), ("1ph", True), ("2ph-g", True)])
def test_what_circulates_in_an_impedance_of_two_directions_is_no_way_back(fault, earthed):
    """With a voltage of the negative sequence a current flows around the line and the impedance, and all that goes in at one
    end comes out at the other. That was taken for the way back of the fault, in transformers of which there is none. By hand,
    the two directions having changed places in the negative sequence, per unit of 5 MVA."""
    net, said = fault_beside_an_impedance_of_two_directions(fault, earthed)
    assert len(said) == 1 and said[0].startswith("at bus 1 nothing carries the negative-sequence current of the fault"), said
    if not (fault == "2ph-g" and earthed):
        assert net.res_bus_fault.ikss_ka[1] == 0.0
    # the fault sets the voltage: to earth against that of the positive sequence, with two lines joined to the same
    v1, v2 = (net.res_bus_v_fault[f"vm_{sequence}_pu"].to_numpy() for sequence in (1, 2))
    assert v2[1] == pytest.approx(v1[1], rel=1e-9) and 0.1 < v2[1] < 1.0 + 1e-9
    y, there, back = 80.0 / complex(0.2, 0.3), 1 / complex(0.01, 0.05), 1 / complex(0.01, 0.06)
    ratio = (y + back) / (y + there)
    assert v2[0] / v2[1] == pytest.approx(abs(ratio), rel=1e-9)
    around = abs(y * (ratio - 1.0)) * v2[1] * 5.0 / (math.sqrt(3.0) * 20.0)
    assert net.res_line_fault.ikss_2_from_ka[0] == pytest.approx(around, rel=1e-9) and around > 0.05


def test_what_circulates_in_an_impedance_of_two_directions_does_not_divide_a_voltage_to_earth():
    """Nothing says what of it the negative and what the zero sequence has. All of it was the zero sequence's, and nothing said.
    The current that circulates goes with that voltage: it was 0."""
    net, said = fault_beside_an_impedance_of_two_directions("1ph")
    assert len(said) == 1 and said[0].startswith("at bus 1 neither the negative- nor the zero-sequence current of the fault"), said
    v = net.res_bus_v_fault
    assert v.vm_1_pu.tolist() == pytest.approx([1.0, 1.0], abs=1e-9)
    assert v[["vm_0_pu", "vm_2_pu", "vm_b_pu", "vm_c_pu"]].isna().all(axis=None) and net.res_bus_fault.ikss_ka[1] == 0.0
    # a line behind the two, and a transformer with three windings in place of the first one
    pp.create_buses(net, 2, 20.0)
    pp.create_line_from_parameters(net, 1, 2, 1.0, 0.2, 0.3, 0.0, 1.0, r0_ohm_per_km=0.4, x0_ohm_per_km=0.9, c0_nf_per_km=0.0)
    around = ["ikss_ka", "ikss_a_from_ka", "ikss_2_from_ka", "ikss_2_to_ka", "ikss_2_from_degree"]
    with pytest.warns(UserWarning, match="nothing determines the voltages of the two other lines"):
        perunit.calc_fault(net, 1, fault="1ph", branch_results=True)
    assert net.res_line_fault.loc[0, around].isna().all() and net.res_line_fault.loc[0, "ikss_1_from_ka"] == 0.0
    assert (net.res_line_fault.loc[1, around] == 0.0).all()
    pp.create_transformer3w_from_parameters(net, 0, 1, 3, 20.0, 20.0, 20.0, 5.0, 5.0, 5.0, 6.0, 6.0, 6.0, 0.6, 0.6, 0.6, 0.0, 0.0, vector_group="Yyy")
    net.trafo3w.loc[0, ["vk0_hv_percent", "vk0_mv_percent", "vk0_lv_percent", "vkr0_hv_percent", "vkr0_mv_percent", "vkr0_lv_percent"]] = 3 * [6.0] + 3 * [0.6]
    net.line.loc[0, "in_service"] = False
    with pytest.warns(UserWarning, match="nothing determines the voltages of the two other lines"):
        perunit.calc_fault(net, 1, fault="1ph", branch_results=True)
    there = net.res_trafo3w_fault.loc[0]
    assert there[["ikss_ka", "ikss_2_hv_ka", "ikss_2_mv_ka"]].isna().all() and there.ikss_2_lv_ka == 0.0
    # with two lines joined the voltage is known, and with it that current
    with pytest.warns(UserWarning, match="nothing carries the negative-sequence current of the fault"):
        perunit.calc_fault(net, 1, fault="2ph", branch_results=True)
    there = net.res_trafo3w_fault.loc[0]
    assert there.ikss_ka == pytest.approx(there.ikss_2_hv_ka) and there.ikss_2_hv_ka > 0.05 and there.ikss_2_lv_ka == 0.0


@pytest.mark.parametrize("beside", [False, True])
@pytest.mark.parametrize("fault", ["1ph", "2ph"])
def test_two_loops_that_are_unlike_in_two_ways_return_nothing_together(fault, beside):
    """Around the line and the impedance of the last test the ratios of the voltages do not multiply to one, those of the
    currents do. Around two transformers, one of them 5 % off, and an impedance whose two directions differ by as much, it is
    the other way round. The loops have nothing but a bus in common, or there is a branch as well, beside a line. No current
    comes back from either, but it was said to circulate in transformers whose ratios are not the same."""
    net, _ = fault_beside_an_impedance_of_two_directions("2ph")
    c, d = pp.create_bus(net, 10.0), pp.create_bus(net, 20.0)
    for hv, vn_kv in ((1, 20.0), (d, 21.0)):
        pp.create_transformer_from_parameters(
            net, hv, c, 5.0, vn_kv, 10.0, 0.6, 6.0, 0.0, 0.0, shift_degree=0.0, vector_group="Yy",
            vk0_percent=6.0, vkr0_percent=0.6, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.5,
        )  # fmt: skip
    pp.create_impedance(net, 1, d, 0.01, 0.05, 5.0, rtf_pu=0.01 * 1.05, xtf_pu=0.05 * 1.05, rft0_pu=0.02, xft0_pu=0.1)
    if beside:
        # from the first loop into the second one: now they are one
        pp.create_line_from_parameters(net, 0, d, 1.0, 0.2, 0.3, 0.0, 1.0, r0_ohm_per_km=0.4, x0_ohm_per_km=0.9, c0_nf_per_km=0.0)
        perunit.create_earthing(net, 0, x0_ohm=8.0)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        perunit.calc_fault(net, c, fault=fault, branch_results=True, tolerance_mva=1e-12)
    said = [str(warning.message) for warning in caught]
    current, circulates = net.res_bus_fault.ikss_ka[c], net.res_line_fault.ikss_2_from_ka[0]
    if beside and fault == "1ph":
        # which is as good as any other way back: there is none for the zero sequence, and nothing to say
        assert said == [] and current == 0.0 and net.res_bus_v_fault.vm_2_pu[c] == 0.0
    elif beside:
        assert len(said) == 1 and "only circulates in transformers whose ratios are not the same" in said[0], said
        # by hand, per unit of 5 MVA, with the two directions of the impedances in each other's place in the negative sequence
        ys = 80.0 / complex(0.2, 0.3), 1 / complex(0.01, 0.05), 1 / complex(0.01, 0.06), 100 / complex(0.6, math.sqrt(35.64))
        two = np.zeros((2, 4, 4), complex)
        for a, b, ft, tf, off in ((0, 1, ys[0], ys[0], 1.0), (0, 3, ys[0], ys[0], 1.0), (0, 1, ys[1], ys[2], 1.0),
                                  (1, 3, ys[1], ys[1] / 1.05, 1.0), (1, 2, ys[3], ys[3], 1.0), (3, 2, ys[3], ys[3], 1.05)):  # fmt: skip
            for y, (there, back) in zip(two, ((ft, tf), (tf, ft))):
                y[[a, a, b, b], [a, b, a, b]] += [ft / off**2, -there / off, -back / off, tf]
        # one per unit at the converter before the fault, and 0.1 behind it
        before = np.linalg.solve(two[0, 1:, 1:], -two[0, 1:, 0])[c - 1]
        two[0, 0, 0] += 1 / 0.1j
        z1, z2 = np.linalg.inv(two)
        by_hand = math.sqrt(3.0) * abs(before / (z1[c, c] + z2[c, c]))
        assert current == pytest.approx(by_hand * 5.0 / (math.sqrt(3.0) * 10.0), rel=1e-6) and current > 0.001
    elif fault == "2ph":
        assert len(said) == 1 and said[0].startswith(f"at bus {c} nothing carries the negative-sequence current of the fault"), said
        assert current == 0.0 and circulates > 0.05
    else:
        assert len(said) == 1 and said[0].startswith(f"at bus {c} neither the negative- nor the zero-sequence current"), said
        assert current == 0.0 and math.isnan(circulates) and (net.res_trafo_fault.ikss_2_hv_ka == 0.0).all()


@pytest.mark.parametrize("fault", ["2ph", "2ph-g"])
def test_beside_an_impedance_of_two_directions_it_is_the_load_that_is_named(fault):
    net, said = fault_beside_an_impedance_of_two_directions(fault, load_mw=1.0)
    assert len(said) == 1 and "only loads, capacitances and the cores of transformers" in said[0], said
    # 20 kV over the 400 ohm of the load, and next to nothing in the way
    assert net.res_bus_fault.ikss_ka[1] == pytest.approx(0.05, rel=0.01)


def test_without_a_way_back_a_fault_sets_the_negative_sequence_behind_like_transformers():
    """With the same ratios nothing circulates, and the voltages are those of the ratios."""
    net = two_unlike_transformers(0)
    net.trafo["tap_pos"] = 2
    with pytest.warns(UserWarning, match="at bus 1 nothing carries the negative-sequence current"):
        perunit.calc_fault(net, 1, fault="2ph", branch_results=True, tolerance_mva=1e-12)
    assert net.res_bus_fault.ikss_ka[1] == 0.0
    assert net.res_bus_v_fault.vm_2_pu.tolist() == pytest.approx([1.0, 1.0 / 1.05], rel=1e-9)


@pytest.mark.parametrize("c_nf", [0.0, 1.0])
def test_a_few_metres_of_line_carry_what_is_left_beside_a_connection_of_next_to_no_impedance(c_nf):
    """In an island without any load the capacitances share the voltage of an
    earth fault between the zero and the negative sequence, however small they are."""
    voltages = []
    for ohm in (None, 1e-6):
        net = one_converter(k=1.5)
        net.load.drop(net.load.index, inplace=True)
        net.line.loc[:, ["c_nf_per_km", "c0_nf_per_km"]] = c_nf / net.line.length_km.iloc[0], 0.5 * c_nf / net.line.length_km.iloc[0]
        net.line.loc[:, ["r0_ohm_per_km", "x0_ohm_per_km"]] = 0.5, 1.0
        end = pp.create_bus(net, net.bus.vn_kv[1])
        if ohm is None:
            pp.create_switch(net, 1, end, "b")
        else:
            pp.create_line_from_parameters(net, 1, end, 1.0, 0.0, ohm, 0.0, 1.0, r0_ohm_per_km=0.0, x0_ohm_per_km=ohm, c0_nf_per_km=0.0)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            perunit.calc_fault(net, end, fault="1ph", branch_results=True, tolerance_mva=1e-12)
        voltages.append(net.res_bus_v_fault.loc[end, ["vm_0_pu", "vm_1_pu", "vm_2_pu", "vm_b_pu"]].tolist())
    assert voltages[1] == pytest.approx(voltages[0], rel=1e-6, nan_ok=True)
    if c_nf:
        # as 1 / c0 and 1 / c1
        assert voltages[0][:3] == pytest.approx([2.0 / 3.0, 1.0, 1.0 / 3.0], rel=1e-3)
    else:
        assert np.isnan(voltages[0][0]) and voltages[0][1] == pytest.approx(1.0, rel=1e-6)


def test_the_warnings_about_the_negative_sequence_say_what_is_so():
    """In an island on a converter without x2_pu, at 20 kV, with no neutral earthed."""

    def told(fault, load_mw=0.0, c_nf=0.0, c0_nf=0.0, earthed=False):
        net = pp.create_empty_network(sn_mva=1.0)
        a, b = pp.create_bus(net, 20.0), pp.create_bus(net, 20.0)
        source = pp.create_ext_grid(net, a)
        perunit.create_converter(net, source, "ext_grid", control="grid_forming", k=1.5, sn_mva=2.0, x1_pu=0.1)
        pp.create_line_from_parameters(net, a, b, 5.0, 0.2, 0.3, c_nf, 1.0, r0_ohm_per_km=0.5, x0_ohm_per_km=1.0, c0_nf_per_km=c0_nf)
        if load_mw:
            pp.create_load(net, b, load_mw)
        if earthed:
            perunit.create_earthing(net, b, x0_ohm=10.0)
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always")
            perunit.calc_fault(net, b, fault=fault, branch_results=True, tolerance_mva=1e-12)
        lines = net.res_bus_v_fault.loc[b, ["vm_a_pu", "vm_b_pu", "vm_c_pu"]].tolist()
        return [str(warning.message) for warning in seen], net.res_bus_fault.ikss_ka[b], lines

    # nothing carries it, and nothing but the fault sets the voltages, if that does
    for earthed in (False, True):
        said, ikss_ka, lines = told("2ph", earthed=earthed)
        assert len(said) == 1 and "at bus 1 nothing carries the negative-sequence current" in said[0]
        assert ikss_ka == 0.0 and lines == pytest.approx([2.0, 1.0, 1.0], rel=1e-6)
    said, ikss_ka, lines = told("1ph")
    assert len(said) == 1 and "nor the zero-sequence current" in said[0] and "NaN" in said[0], said
    assert ikss_ka == 0.0 and np.isnan(lines).all()
    said, ikss_ka, lines = told("1ph", earthed=True)
    assert len(said) == 1 and "at bus 1 nothing carries the negative-sequence current" in said[0]
    assert ikss_ka == 0.0 and lines == pytest.approx([0.0, math.sqrt(3.0), math.sqrt(3.0)], abs=1e-6)
    said, ikss_ka, lines = told("2ph-g", earthed=True)
    assert len(said) == 1 and "at bus 1 nothing carries the negative-sequence current" in said[0]
    assert ikss_ka > 0.0
    # the load does, if the fault draws one
    for fault, options in (("2ph", {}), ("2ph-g", {}), ("1ph", {"earthed": True}), ("1ph", {"c0_nf": 1.0})):
        said, ikss_ka, _ = told(fault, load_mw=1.0, **options)
        assert len(said) == 1 and "only loads, capacitances and the cores" in said[0], (fault, said)
        assert ikss_ka > 0.0
    for options in ({"load_mw": 1.0}, {"c_nf": 10.0}):
        said, ikss_ka, lines = told("1ph", **options)
        assert said == [] and ikss_ka == 0.0
        assert lines[1:] == pytest.approx([math.sqrt(3.0)] * 2, rel=0.01)


def test_a_part_of_the_network_that_nothing_can_feed_needs_no_warning():
    """An island on a battery with its feeder open: behind the switch there is
    a substation without voltage. That no current flows there is no news;
    where a converter could feed one it is, and the converter is named."""
    net = one_converter(k=1.5)
    hv, lv, beside = pp.create_bus(net, 110.0), pp.create_bus(net, 0.4), pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, hv, s_sc_max_mva=1000.0, rx_max=0.1, in_service=False)
    pp.create_load(net, hv, 1.0)
    pp.create_motor(net, lv, 0.1, 0.9, vn_kv=0.4, lrc_pu=5.0, rx=0.1)
    storage = pp.create_storage(net, beside, 0.0, 1.0, sn_mva=2.0, in_service=False)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.calc_fault(net)
    assert net.res_bus_fault.ikss_ka.isna().tolist() == [False, False, True, True, True]

    def told():
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            perunit.calc_fault(net)
        assert net.res_bus_fault.ikss_ka.isna().tolist() == [False, False, True, True, True]
        return [str(warning.message) for warning in record]

    net.storage["in_service"] = True
    perunit.create_converter(net, storage, "storage", control="grid_forming", k=1.5, x1_pu=0.1)
    (message,) = told()
    assert message.startswith("at bus 4 the results are NaN") and "only storage[0]" in message
    # every part has a warning of its own; a load that feeds in stands for a source
    pp.create_gen(net, hv, 1.0, vn_kv=110.0, xdss_pu=0.2, rdss_ohm=0.0, cos_phi=0.8, sn_mva=5.0)
    pp.create_load(net, lv, -0.05)
    at_hv, at_lv, at_the_storage = told()
    assert at_hv.startswith("at bus 2 the") and "only gen[0]" in at_hv
    assert at_lv.startswith("at bus 3 the") and "only load[2]" in at_lv
    assert at_the_storage == message


@pytest.mark.parametrize("what", ["xward", "dcline"])
def test_a_part_that_only_an_extended_ward_or_a_dc_line_holds_is_no_dead_one(what):
    """Both hold a voltage, and neither is a reference. In a part that has
    one calc_fault refuses them, here it said nothing."""
    net = one_converter(k=1.5)
    c, d = pp.create_bus(net, 10.0), pp.create_bus(net, 10.0)
    if what == "xward":
        pp.create_xward(net, c, -1.0, 0.0, 0.0, 0.0, 0.1, 0.5, 1.0)
    else:
        pp.create_dcline(net, c, d, 1.0, 0.0, 0.0, 1.0, 1.0)

    def told():
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            perunit.calc_fault(net)
        assert net.res_bus_fault.ikss_ka.isna().tolist() == [False, False, True, True]
        said = [str(warning.message) for warning in record]
        assert all(f"supplies this part of the network, only {what}[0], so that" in message for message in said)
        return [message.split(" the results are NaN")[0] for message in said]

    assert told() == (["at bus 2"] if what == "xward" else ["at bus 2", "at bus 3"])
    # one part with both ends of the DC line in it has it once
    pp.create_line_from_parameters(net, c, d, 1.0, 0.1, 0.4, 0.0, 1.0)
    assert told() == ["at buses 2 and 3"]
    net[what]["in_service"] = False
    assert told() == []


def test_the_tables_of_the_power_flow_are_those_of_runpp():
    net = grid_with_a_plant(k_factor=2.0)
    alone = copy.deepcopy(net)
    perunit.runpp(alone, algorithm="nr_damped", tolerance_mva=1e-10)
    before = {name: net[name].copy() for name in ("bus", "line", "load", "sgen", "converter")}
    perunit.calc_fault(net, 1, branch_results=True, algorithm="nr_damped", tolerance_mva=1e-10)
    for name in ("res_bus", "res_line", "res_sgen", "res_load", "res_ext_grid"):
        pd.testing.assert_frame_equal(net[name], alone[name])
    for name, table in before.items():
        pd.testing.assert_frame_equal(net[name], table)
    assert net.converged
    # and nothing of a fault before is left when one cannot be calculated
    net.load["p_mw"] = 1e4
    with pytest.raises(perunit.PowerFlowNotConverged):
        perunit.calc_fault(net)
    assert net.res_bus_fault.empty and net.res_line_fault.empty and net.res_bus.vm_pu.isna().all() and not net.converged


def test_what_is_said_of_the_power_flow_is_said_where_the_fault_fails():
    """Its tables are written then as well."""
    net = pp.create_empty_network(sn_mva=10.0)
    a, b = pp.create_bus(net, 20.0), pp.create_bus(net, 21.0)
    pp.create_ext_grid(net, a, s_sc_max_mva=500.0, rx_max=0.1)
    pp.create_line_from_parameters(net, a, b, 1.0, 1.0, 2.0, 0.0, 1.0)
    pp.create_sgen(net, b, 3.0, sn_mva=5.0)
    said = []
    for run in (perunit.runpp, perunit.calc_fault):
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always")
            if run is perunit.runpp:
                run(net)
            else:
                with pytest.raises(perunit.NetworkError, match=r"sgen\[0\] is a converter"):
                    run(net, b)
        assert net.res_bus.vm_pu.notna().all()
        said.append([str(warning.message) for warning in seen])
    assert said[0] == said[1] and len(said[0]) == 1 and "nominal voltage" in said[0][0]


def test_a_static_generator_out_of_service_may_have_any_type():
    net = grid_with_a_plant(k_factor=2.0)
    perunit.calc_fault(net, 1)
    alone = net.res_bus_fault.copy()
    pp.create_sgen(net, 1, 3.0, sn_mva=5.0, in_service=False)
    net.sgen["generator_type"] = [None, "nonsense"]
    perunit.calc_fault(net, 1)
    pd.testing.assert_frame_equal(net.res_bus_fault, alone)
    net.sgen["in_service"] = True
    with pytest.raises(perunit.NetworkError, match=r"sgen\[1\].generator_type"):
        perunit.calc_fault(net, 1)


def test_options():
    net = grid_with_a_plant(k_factor=2.0)
    perunit.calc_fault(net, [1, 0, 1], r_fault_ohm=1.0)
    assert net.res_bus_fault.index.tolist() == [1, 0, 1]
    for wrong, options in (
        (ValueError, dict(fault="4ph")), (ValueError, dict(case="mean")), (ValueError, dict(bus=9)), (TypeError, dict(bus=True)),
        (ValueError, dict(r_fault_ohm=-1.0)), (TypeError, dict(x_fault_ohm="1")), (ValueError, dict(lv_tol_percent=5)),
        (TypeError, dict(branch_results=1, bus=1)), (NotImplementedError, dict(branch_results=True)),
        (ValueError, dict(voltage_dependent_loads="pandapower")), (TypeError, dict(ip=True)), (ValueError, dict(init="results")),
    ):  # fmt: skip
        with pytest.raises(wrong):
            perunit.calc_fault(net, **options)
    with pytest.raises(TypeError, match=r"calc_fault\(\) got an unexpected keyword argument 'topology'"):
        perunit.calc_fault(net, topology="radial")


def test_create_converter():
    net = grid_with_a_plant()
    assert perunit.create_converter(net, 0, control="grid_following", k=1.2, k_factor=2.0, name="PV") == 0
    row = net.converter.loc[0]
    assert (row["name"], row.element_type, row.element, row.control, row.k, row.k_factor) == ("PV", "sgen", 0, "grid_following", 1.2, 2.0)
    assert np.isnan(row.sn_mva) and np.isnan(row.x2_pu) and row.vm_support_pu == 0.9 and row.angle_reference == "prefault"
    schema = perunit.schema()["converter"]
    assert net.converter.columns.tolist() == schema.index.tolist() and schema.loc["element", "required"]
    pp.create_storage(net, 1, -1.0, 1.0, sn_mva=2.0)
    assert perunit.create_converter(net, 0, "storage", control="grid_forming", k=1.5, x1_pu=0.1, index=5) == 5
    for wrong in (
        dict(element=0),  # has a row
        dict(element=3),
        dict(element_type="load"),
        dict(element_type="ext_grid"),  # has no rated power
        dict(element_type="ext_grid", sn_mva=10.0, control="droop"),
        dict(element_type="ext_grid", sn_mva=10.0, k=0.0),
        dict(element_type="ext_grid", sn_mva=10.0, k_factor=-1.0),
        dict(element_type="ext_grid", sn_mva=10.0, k_factor=np.inf),
        dict(element_type="ext_grid", sn_mva=10.0, control="grid_forming"),  # without a reactance
        dict(element_type="ext_grid", sn_mva=10.0, control="grid_forming", x1_pu=0.0),
        dict(element_type="ext_grid", sn_mva=10.0, x2_pu=0.0),
        dict(element_type="ext_grid", sn_mva=10.0, vm_block_pu=np.nan),
        dict(element_type="ext_grid", sn_mva=10.0, angle_reference="pll"),
        dict(element_type="ext_grid", sn_mva=10.0, index=5),
    ):
        with pytest.raises(ValueError):
            perunit.create_converter(net, **{"element": 0, "control": "grid_following", "k": 1.2, "k_factor": 2.0, **wrong})
    assert net.converter.index.tolist() == [0, 5]
    # a row out of service leaves room for another
    net.converter.loc[0, "in_service"] = False
    assert perunit.create_converter(net, 0, control="grid_following", k=1.1, k_factor=2.0) == 6
