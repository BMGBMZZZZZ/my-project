"""What every source feeds into the network during a fault: ``res_ext_grid_sc``, ``res_gen_sc``, ``res_motor_sc`` and
``res_sgen_sc`` of :func:`perunit.calc_sc`.

pandapower does not write them, so they are checked by hand and by Kirchhoff's current law: what the sources at a bus
feed in is what leaves it through its branches, its connections to earth and the fault.
"""

import copy
import math
import warnings

import numpy as np
import pandapower as pp
import pandas as pd
import pytest
from decaying_faults import dc_left, factors, has_only_decays, heat, kappa, mu, q, transient
from pi_section import pi_section
from random_sc_networks import random_net
from random_sequence_networks import random_net as random_sequence_net
from random_sequence_networks import random_net_with_three_windings

import perunit

SQRT2, SQRT3 = math.sqrt(2.0), math.sqrt(3.0)
SOURCES = ("ext_grid", "gen", "motor", "sgen")


def split(z, rx):
    """The magnitude ``z`` with the ratio ``rx`` of resistance to reactance."""
    x = z / math.hypot(1.0, rx)
    return complex(rx * x, x)


def phasor(row, *names):
    """The current of a row with its angle: ``phasor(row, "a", "hv")`` is ``ikss_a_hv_ka`` at ``ikss_a_hv_degree``."""
    name = "_".join(("ikss", *names))
    return row[f"{name}_ka"] * np.exp(1j * np.deg2rad(row[f"{name}_degree"]))


def in_phases(sequences):
    """The currents of the three phases from those of the zero, positive and negative sequence."""
    i0, i1, i2 = sequences
    turn = np.exp(2j * np.pi / 3.0)
    return np.array([i0 + turn ** (2 * k) * i1 + turn**k * i2 for k in range(3)])


def station():
    """10 kV: a feeder, a generator, a motor and an asynchronous generator at bus 0, a cable to bus 1 with a converter
    there; and the impedances of the sources in ohm, the correction factor of the generator included."""
    net = pp.create_empty_network(sn_mva=10.0)
    near, far = pp.create_bus(net, 10.0), pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, near, s_sc_max_mva=300.0, rx_max=0.1, s_sc_min_mva=200.0, rx_min=0.2)
    pp.create_gen(net, near, 5.0, vn_kv=10.5, sn_mva=12.0, xdss_pu=0.16, rdss_ohm=0.06, cos_phi=0.8)
    pp.create_motor(net, near, 2.0, 0.88, vn_kv=10.0, efficiency_n_percent=96.0, cos_phi_n=0.88, lrc_pu=5.5, rx=0.12)
    pp.create_sgen(net, near, 1.0, sn_mva=1.6, generator_type="async", lrc_pu=5.0, rx=0.2, current_source=False)
    pp.create_line_from_parameters(net, near, far, 1.0, 0.32, 0.12, 0.0, 0.4, endtemp_degree=80.0)
    pp.create_sgen(net, far, 1.0, sn_mva=3.0, k=1.2)
    k_g = 10.0 / 10.5 * 1.1 / (1.0 + 0.16 * 0.6)
    ohm = {
        ("ext_grid", 0): split(1.1 * 10.0**2 / 300.0, 0.1),
        ("gen", 0): k_g * complex(0.06, 0.16 * 10.5**2 / 12.0),
        ("motor", 0): split(10.0**2 / (5.5 * 2.0 / (0.96 * 0.88)), 0.12),
        ("sgen", 0): split(10.0**2 / (5.0 * 1.6), 0.2),
    }
    return net, ohm


def test_what_every_source_feeds_in_by_hand():
    net, ohm = station()
    e = 1.1 * 10.0 / SQRT3
    # at bus 0 every impedance has the whole voltage, and the converter behind the cable feeds the fault all of its current
    perunit.calc_sc(net, bus=0, branch_results=True)
    for (element, index), z in ohm.items():
        row = net[f"res_{element}_sc"].loc[index]
        assert phasor(row) == pytest.approx(e / z, rel=1e-12), element
    converter = 1.2 * 3.0 / (SQRT3 * 10.0)
    assert net.res_sgen_sc.ikss_ka[1] == pytest.approx(converter, rel=1e-12)
    # without an angle of its own it has that of the impedance it feeds into
    z = 1.0 / sum(1.0 / z for z in ohm.values()) + complex(0.32, 0.12)
    assert net.res_sgen_sc.ikss_degree[1] == pytest.approx(-np.degrees(np.angle(z)), rel=1e-12)

    # behind the cable the sources share the current of the fault as their admittances, less what the converter sends back
    perunit.calc_sc(net, bus=1, branch_results=True)
    v = e * (1.0 - (z - complex(0.32, 0.12)) / z)  # what is left at bus 0
    for (element, index), z_source in ohm.items():
        row = net[f"res_{element}_sc"].loc[index]
        assert phasor(row) == pytest.approx((e - v) / z_source, rel=1e-12), element
    assert phasor(net.res_sgen_sc.loc[1]) == pytest.approx(converter * np.exp(-1j * np.angle(z)), rel=1e-12)


@pytest.mark.parametrize("method", ["C", "B", "radial"])
def test_the_peak_and_the_thermal_current_of_a_source(method):
    """Each source by its own d.c. component, not by the factor of the whole fault, and whatever the method for that is: at the
    busbar the feeder and the machines are alone with their impedances. ``R/X`` of the generator is 0.07 there, by the
    standard's resistance for the peak, and that of the feeder 0.8."""
    net, ohm = station()
    net.ext_grid["rx_max"] = 0.8
    ohm["ext_grid", 0] = split(abs(ohm["ext_grid", 0]), 0.8)
    options = dict(topology="radial") if method == "radial" else dict(topology="meshed", kappa_method=method)
    perunit.calc_sc(net, bus=0, ip=True, ith=True, tk_s=0.4, branch_results=True, **options)
    of_the_fault = net.res_bus_sc.ip_ka[0] / SQRT2 / net.res_bus_sc.ikss_ka[0]
    for (element, index), z in ohm.items():
        row = net[f"res_{element}_sc"].loc[index]
        factor = kappa(z.real / z.imag if element != "gen" else 0.07)
        assert row.ip_ka == pytest.approx(SQRT2 * factor * row.ikss_ka, rel=1e-7), element
        assert row.ith_ka == pytest.approx(row.ikss_ka * math.sqrt(1.0 + heat(factor, 50.0, 0.4)), rel=1e-7), element
        assert abs(factor / of_the_fault - 1.0) > 0.02, element
    converter = 1.2 * 3.0 / (SQRT3 * 10.0)
    # what a converter feeds in begins at once and does not decay
    assert net.res_sgen_sc.ip_ka[1] == pytest.approx(SQRT2 * converter, rel=1e-12)
    assert net.res_sgen_sc.ith_ka[1] == pytest.approx(converter, rel=1e-12)


@pytest.mark.parametrize("angle", [None, 20.0, -10.0, -90.0, -170.0])
@pytest.mark.parametrize("fault", ["3ph", "2ph", "1ph", "2ph-g"])
@pytest.mark.parametrize("bus", [0, 1, 2])
def test_a_large_converter_beside_machines_by_hand(bus, fault, angle):
    """60 MVA behind the cable, with an angle of its own: what it feeds in comes back out of the machines, has no d.c.
    component there and does not decay. Three buses in ohm, the feeder and the machines at the first."""
    net, ohm = station()
    far = pp.create_bus(net, 10.0)
    pp.create_line_from_parameters(net, 0, far, 1.0, 0.03, 0.12, 0.0, 0.4, endtemp_degree=80.0)
    net.sgen.loc[1, "sn_mva"] = 60.0
    net.sgen["current_angle_degree"] = [math.nan, math.nan if angle is None else angle]
    net.ext_grid["x0x_max"], net.ext_grid["r0x0_max"] = 1.0, 0.1
    net.line["r0_ohm_per_km"], net.line["x0_ohm_per_km"], net.line["c0_nf_per_km"] = 1.0, 0.4, 0.0
    cables, e = [complex(0.32, 0.12), complex(0.03, 0.12)], 1.1 * 10.0 / SQRT3
    near, (y1, y2) = sum(1.0 / z for z in ohm.values()), (1.0 / z for z in cables)
    z = np.linalg.inv(np.array([[near + y1 + y2, -y1, -y2], [-y1, y1, 0.0], [-y2, 0.0, y2]]))
    # the peak and the heat of every source, with the resistance that the generator has for them
    for_peak = dict(ohm) | {("gen", 0): complex(0.07 * ohm["gen", 0].imag, ohm["gen", 0].imag)}
    ways = [(None, 0, own, 1.0) for own in for_peak.values()] + [(0, 1, cables[0], 1.0), (0, 2, cables[1], 1.0), (bus, None, 0j, 1.0)]
    lam, parts = transient(3, ways)
    of_loops = {source: factors(lam, part, 50.0, 0.3) for source, part in zip(for_peak, parts)}
    current = 1.2 * 60.0 / (SQRT3 * 10.0) * np.exp(1j * (-np.angle(z[1, 1]) if angle is None else np.deg2rad(angle)))
    raised = z[:, 1] * current
    zero = ohm["ext_grid", 0].imag * complex(0.1, 1.0)
    z0 = zero + (complex(1.0, 0.4) if bus else 0.0)

    def drawn(voltage):
        """The zero, positive and negative sequence of the fault, for this voltage at its bus."""
        if fault == "3ph":
            return 0.0, voltage / z[bus, bus], 0.0
        if fault == "2ph":
            return 0.0, voltage / (2.0 * z[bus, bus]), -voltage / (2.0 * z[bus, bus])
        if fault == "1ph":
            return (voltage / (2.0 * z[bus, bus] + z0),) * 3
        i1 = voltage / (z[bus, bus] + z[bus, bus] * z0 / (z[bus, bus] + z0))
        return -i1 * z[bus, bus] / (z[bus, bus] + z0), i1, -i1 * z0 / (z[bus, bus] + z0)

    def largest(sequences):
        return np.abs(in_phases(sequences)).max()

    options = dict(ip=True, ith=True, tk_s=0.3, ib=True, tmin_s=0.1, branch_results=True)
    without = copy.deepcopy(net)
    without.sgen.loc[1, "in_service"] = False
    perunit.calc_sc(net, bus=bus, fault=fault, **options)
    perunit.calc_sc(without, bus=bus, fault=fault, **options)
    rated = {("gen", 0): 12.0 / (SQRT3 * 10.5), ("motor", 0): 2.0 / (0.96 * 0.88) / (SQRT3 * 10.0), ("sgen", 0): 1.6 / (SQRT3 * 10.0)}
    for source, own in ohm.items():
        def feeds(voltage, before, sequences, own=own, source=source):
            """The sequences of what the source gives, which has ``before`` across it without the fault."""
            i0, i1, i2 = sequences
            return np.array([i0 if source[0] == "ext_grid" else 0.0, (z[0, bus] * i1 - before) / own, z[0, bus] * i2 / own])

        driven = feeds(e, 0.0, drawn(e))
        returned = feeds(raised[bus], raised[0], drawn(raised[bus]))
        row = net[f"res_{source[0]}_sc"].loc[source[1]]
        assert row.ikss_ka == pytest.approx(largest(driven + returned), rel=1e-9), source
        factor, m = of_loops[source]
        assert row.ip_ka == pytest.approx(SQRT2 * largest(factor * driven + returned), rel=3e-4), source
        with_heat = [math.hypot(abs(whole), math.sqrt(m) * abs(part)) for whole, part in zip(in_phases(driven + returned), in_phases(driven))]
        assert row.ith_ka == pytest.approx(max(with_heat), rel=1e-3), source
        keeps = 1.0
        if fault == "3ph" and source in rated:
            multiple = largest(driven) / rated[source]
            assert multiple > 2.0
            keeps = mu(multiple, 0.1) * {"gen": 1.0, "motor": q(2.0, 0.1), "sgen": q(1.6, 0.1)}[source[0]]
        assert row.ib_ka == pytest.approx(largest(keeps * driven + returned), rel=1e-9), source
        alone = without[f"res_{source[0]}_sc"].loc[source[1]]
        assert alone.ikss_ka == pytest.approx(largest(driven), rel=1e-9)
        assert row.idc_ka == pytest.approx(alone.idc_ka, rel=1e-9) and alone.idc_ka > 0.0


@pytest.mark.parametrize("mva, km, turned", [(50.0, 25.0, True), (40.0, 30.0, True), (20.0, 10.0, False)])
def test_a_converter_on_the_way_can_turn_the_current_of_a_feeder_round(mva, km, turned):
    """Of what it feeds in most comes back out of the feeder when the fault is far. The d.c. component of the feeder is
    against the alternating current then, and the peak is that of the other half-wave."""
    net = pp.create_empty_network(sn_mva=1.0)
    grid, on_the_way, far = (pp.create_bus(net, 20.0) for _ in range(3))
    pp.create_ext_grid(net, grid, s_sc_max_mva=300.0, rx_max=0.5)
    pp.create_sgen(net, on_the_way, 0.0, sn_mva=mva, k=1.2)
    net.sgen["current_angle_degree"] = -65.0
    pp.create_line_from_parameters(net, grid, on_the_way, 3.0, 0.16, 0.35, 0.0, 1.0)
    pp.create_line_from_parameters(net, on_the_way, far, km, 0.16, 0.35, 0.0, 1.0)
    before, behind = split(1.1 * 20.0**2 / 300.0, 0.5) + 3.0 * (0.16 + 0.35j), km * (0.16 + 0.35j)
    loop = before + behind
    driven = 1.1 * 20.0 / SQRT3 / loop
    returned = -1.2 * mva / (SQRT3 * 20.0) * np.exp(-1j * np.deg2rad(65.0)) * behind / loop
    decaying = (kappa(loop.real / loop.imag) - 1.0) * driven
    symmetrical = driven + returned
    assert (symmetrical * np.conj(driven)).real < 0.0 or not turned
    peak = SQRT2 * max(abs(symmetrical + decaying), abs(symmetrical - decaying))
    # what it takes away from the alternating current it does not take away from the d.c. component
    assert abs(symmetrical) < abs(driven)
    thermal = math.sqrt(abs(symmetrical) ** 2 + heat(kappa(loop.real / loop.imag), 50.0, 0.1) * abs(driven) ** 2)
    perunit.calc_sc(net, bus=far, ip=True, ith=True, tk_s=0.1, branch_results=True)
    for row in (net.res_ext_grid_sc.loc[0], net.res_line_sc.loc[0]):
        assert row.ikss_ka == pytest.approx(abs(symmetrical), rel=1e-12)
        assert row.ip_ka == pytest.approx(peak, rel=1e-9)
        assert row.ip_ka >= SQRT2 * row.ikss_ka
        assert row.ith_ka == pytest.approx(thermal, rel=1e-9)


@pytest.mark.parametrize("mva", [20.0, 50.0])
@pytest.mark.parametrize("fault", ["2ph", "1ph", "2ph-g"])
def test_the_thermal_current_of_a_feeder_is_that_of_one_phase(fault, mva):
    """Behind converters the phase with the largest alternating current need not be the one with the d.c. component."""
    net = pp.create_empty_network(sn_mva=1.0)
    grid, on_the_way, far = (pp.create_bus(net, 20.0) for _ in range(3))
    pp.create_ext_grid(net, grid, s_sc_max_mva=300.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    pp.create_sgen(net, on_the_way, 0.0, sn_mva=mva, k=1.2)
    net.sgen["current_angle_degree"] = -80.0
    line = {"r_ohm_per_km": 0.06, "x_ohm_per_km": 0.35, "c_nf_per_km": 0.0, "max_i_ka": 1.0}
    line |= {"r0_ohm_per_km": 0.06, "x0_ohm_per_km": 0.35, "c0_nf_per_km": 0.0}
    pp.create_line_from_parameters(net, grid, on_the_way, 3.0, **line)
    pp.create_line_from_parameters(net, on_the_way, far, 25.0, **line)
    # the same impedance in all three sequences
    before, behind = split(1.1 * 20.0**2 / 300.0, 0.1) + 3.0 * (0.06 + 0.35j), 25.0 * (0.06 + 0.35j)
    z = before + behind
    converters = 1.2 * mva / (SQRT3 * 20.0) * np.exp(-1j * np.deg2rad(80.0))

    def fault_current(voltage):
        """In the zero, positive and negative sequence."""
        parts = {"2ph": (0.0, 1.0 / 2.0, -1.0 / 2.0), "1ph": (1.0 / 3.0,) * 3, "2ph-g": (-1.0 / 3.0, 2.0 / 3.0, -1.0 / 3.0)}[fault]
        return voltage / z * np.array(parts)

    driven = in_phases(fault_current(1.1 * 20.0 / SQRT3))
    whole = in_phases(fault_current(1.1 * 20.0 / SQRT3 + before * converters) - converters * np.array([0.0, 1.0, 0.0]))
    m = heat(kappa(z.real / z.imag), 50.0, 0.1)
    by_phase = [math.hypot(abs(all_of_it), math.sqrt(m) * abs(part)) for all_of_it, part in zip(whole, driven)]
    assert math.hypot(np.abs(whole).max(), math.sqrt(m) * np.abs(driven).max()) > 1.02 * max(by_phase)
    perunit.calc_sc(net, fault=fault, bus=far, ith=True, tk_s=0.1, branch_results=True)
    row = net.res_ext_grid_sc.loc[0]
    assert row.ikss_ka == pytest.approx(np.abs(whole).max(), rel=1e-9)
    assert row.ith_ka == pytest.approx(max(by_phase), rel=1e-9)


def test_no_peak_is_below_that_of_the_alternating_current():
    checked = 0
    for seed in range(100):
        balanced = seed % 2 == 0
        net, options = (random_net if balanced else random_sequence_net)(seed)
        rng = np.random.default_rng(seed)
        options |= {"bus": int(rng.choice(net.bus.index)), "case": "max", "ip": True, "branch_results": True}
        if not balanced:
            options["fault"] = str(rng.choice(["1ph", "2ph", "2ph-g"]))
        for bus in rng.choice(net.bus.index, 2):  # as strong as the network there
            pp.create_sgen(net, int(bus), 0.0, sn_mva=10.0 ** rng.uniform(0.0, 3.0), k=1.2)
        perunit.calc_sc(net, **options)
        for table in ("line", *SOURCES):
            rows = net[f"res_{table}_sc"].dropna(subset=["ikss_ka"])
            assert (rows.ip_ka >= SQRT2 * rows.ikss_ka * (1.0 - 1e-9)).all(), (seed, table)
            checked += (rows.ikss_ka > 0.0).sum()
    assert checked > 500


def test_converters_take_nothing_away_from_the_heat_of_the_dc_component_of_a_line():
    """In every phase of a line the d.c. component is that of what flows there without the converters. Where they add to
    the current it is counted by the whole of it, as the standard's factor has it."""
    checked = 0
    for seed in range(100):
        balanced = seed % 2 == 0
        net, options = (random_net if balanced else random_sequence_net)(seed)
        rng = np.random.default_rng(seed)
        options |= {"bus": int(rng.choice(net.bus.index)), "case": "max", "ith": True, "branch_results": True, "tk_s": 0.05}
        if not balanced:
            options["fault"] = str(rng.choice(["1ph", "2ph", "2ph-g"]))
        for bus in rng.choice(net.bus.index, 2):  # as strong as the network there
            pp.create_sgen(net, int(bus), 0.0, sn_mva=10.0 ** rng.uniform(0.0, 3.0), k=1.2, generator_type="current_source")
        without = copy.deepcopy(net)
        is_machine = without.sgen.generator_type.isin(["async", "async_doubly_fed"])
        without.sgen["in_service"] &= is_machine
        for each in (net, without):
            perunit.calc_sc(each, **options)
        whole, driven = net.res_line_sc, without.res_line_sc
        if not (driven.ikss_ka > 0.0).any():
            continue
        m = ((driven.ith_ka / driven.ikss_ka) ** 2 - 1.0).max()  # one for the whole fault
        ends = [f"ikss_{end}_ka" if balanced else f"ikss_{phase}_{end}_ka" for end in ("from", "to") for phase in "abc"]
        there = [(whole[end], driven[end]) for end in ends]
        expected = np.max([np.sqrt(i**2 + m * np.maximum(i, i1) ** 2) for i, i1 in there], axis=0)
        rows = whole.ikss_ka.notna()
        assert whole.ith_ka[rows].to_numpy() == pytest.approx(expected[rows], rel=1e-7, abs=1e-9), (seed, options)
        checked += (rows & (whole.ith_ka > 1.01 * whole.ikss_ka * math.sqrt(1.0 + m))).sum()
    assert checked > 20


def test_a_negative_resistance_elsewhere_leaves_the_source_at_the_fault_its_own_factors():
    """The equivalent of a network can have a negative resistance. What comes through it has no d.c. component that decays, and
    no peak, no heat and nothing left of it are written; the feeder at the fault does not know of it."""
    net = pp.create_empty_network(sn_mva=1.0)
    here, there = pp.create_bus(net, 110.0), pp.create_bus(net, 110.0)
    pp.create_ext_grid(net, here, s_sc_max_mva=2000.0, rx_max=0.3)
    pp.create_ext_grid(net, there, s_sc_max_mva=5000.0, rx_max=0.05)
    pp.create_impedance(net, here, there, -0.01, 0.08, 100.0)
    options = dict(bus=here, ip=True, ith=True, tk_s=0.5, ib=True, tmin_s=0.1, branch_results=True)
    with pytest.warns(UserWarning) as said:
        perunit.calc_sc(net, **options)
    said = " ".join(str(w.message) for w in said)
    assert "ip_ka and ith_ka of the sources in whose currents it has a part are NaN" in said, said
    assert "negative resistance or reactance" in said and "idc_ka is NaN" in said, said
    assert net.res_bus_sc.rk_ohm[here] > 0.0 and net.res_bus_sc.ip_ka[here] > 0.0
    own, other = net.res_ext_grid_sc.loc[0], net.res_ext_grid_sc.loc[1]
    assert own.ikss_ka == pytest.approx(2000.0 / (SQRT3 * 110.0), rel=1e-12)
    assert own.ip_ka == pytest.approx(SQRT2 * kappa(0.3) * own.ikss_ka, rel=1e-9)
    assert own.ith_ka == pytest.approx(own.ikss_ka * math.sqrt(1.0 + heat(kappa(0.3), 50.0, 0.5)), rel=1e-9)
    assert own.idc_ka == pytest.approx(SQRT2 * own.ikss_ka * math.exp(-0.3 * 2.0 * math.pi * 50.0 * 0.1), abs=1e-6)
    assert other.ikss_ka > 0.0 and other[["ip_ka", "ith_ka", "idc_ka"]].isna().all()
    # through an impedance of the fault both have a way in common
    with pytest.warns(UserWarning, match="of the sources in whose currents"):
        perunit.calc_sc(net, r_fault_ohm=0.1, **options)
    assert net.res_ext_grid_sc[["ip_ka", "ith_ka", "idc_ka"]].isna().all(axis=None)


def with_negative_branches(seed, stations=0):
    """A random network at 110 kV for the lowest currents, in which impedance elements have a negative resistance or a
    negative reactance and the star of a three-winding transformer often has, and at one of its buses a line to a row of
    ``stations`` with feeders of their own. Returns the bus where it ends, the number of buses with that of a star, and the
    ways between them in ohm at 110 kV, the feeders first."""
    rng = np.random.default_rng(seed)
    net = pp.create_empty_network(sn_mva=float(rng.choice([1.0, 100.0])))
    n = int(rng.integers(2, 6))
    pp.create_buses(net, n, 110.0)
    feeders, others = [], []

    def feeder(bus, mva, rx):
        pp.create_ext_grid(net, bus, s_sc_min_mva=mva, rx_min=rx)
        feeders.append((bus, None, split(110.0**2 / mva, rx), 1.0))  # c is 1 for the lowest currents

    def line(a, b, km, r, x):
        pp.create_line_from_parameters(net, a, b, km, r, x, 0.0, 1.0, endtemp_degree=20.0)
        others.append((a, b, km * complex(r, x), 1.0))

    for bus in rng.permutation(n)[: rng.integers(1, 4)]:
        feeder(int(bus), rng.uniform(300.0, 5000.0), rng.uniform(0.05, 0.5))
    pairs = [(int(rng.integers(bus)), bus) for bus in range(1, n)] + [tuple(map(int, rng.permutation(n)[:2])) for _ in range(2)]
    for a, b in pairs:
        if rng.random() < 0.6:
            line(a, b, rng.uniform(5.0, 60.0), rng.uniform(0.05, 0.3), rng.uniform(0.3, 0.42))
        else:
            r, x = rng.uniform(-0.03, 0.05), rng.uniform(0.02, 0.1) * rng.choice([1.0, 1.0, 1.0, -1.0])
            pp.create_impedance(net, a, b, r, x, 100.0)
            others.append((a, b, complex(r, x) * 121.0, 1.0))
    legs = []
    if rng.random() < 0.5:
        hv, mv, lv = int(rng.integers(n)), pp.create_bus(net, 20.0), pp.create_bus(net, 10.0)
        vk = dict(vk_hv_percent=rng.uniform(9.0, 13.0), vk_mv_percent=rng.uniform(5.0, 8.0), vk_lv_percent=rng.uniform(16.0, 20.0))
        pp.create_transformer3w_from_parameters(
            net, hv, mv, lv, 110.0, 20.0, 10.0, 40.0, 40.0, 40.0, **vk,
            vkr_hv_percent=0.4, vkr_mv_percent=0.3, vkr_lv_percent=0.5, pfe_kw=0.0, i0_percent=0.0)  # fmt: skip
        pair = [complex(vkr, math.sqrt(v**2 - vkr**2)) / 100.0 * 110.0**2 / 40.0 for v, vkr in zip(vk.values(), (0.4, 0.3, 0.5))]
        # hv-mv, mv-lv and hv-lv: a leg is in two of them
        legs = [(bus, (sum(pair) - 2.0 * pair[(k + 1) % 3]) / 2.0) for k, bus in enumerate((hv, mv, lv))]
        feeder(mv, rng.uniform(30.0, 300.0), rng.uniform(0.05, 0.5))
    bus = int(rng.integers(n))
    for _ in range(stations):
        there = pp.create_bus(net, 110.0)
        line(bus, there, rng.uniform(5.0, 60.0), 0.05, 0.4)
        feeder(there, rng.uniform(1000.0, 10000.0), rng.uniform(0.05, 0.3))
        bus = there
    star = len(net.bus)
    return net, bus, star + 1, feeders + others + [(a, star, z, 1.0) for a, z in legs]


@pytest.mark.parametrize("stations", [0, 3])
def test_no_source_has_a_peak_where_its_dc_component_can_grow(stations):
    """A branch may have a negative resistance or reactance if what lies in every loop with it makes up for that. If not, a
    part of the d.c. component grows, and whatever has more than next to nothing of it, a source or the fault, is without the
    peak, the heat and what is left. All that is given is that of the exact transient."""
    options = dict(case="min", ip=True, ith=True, tk_s=0.5, ib=True, tmin_s=0.06, branch_results=True)
    counted = dict.fromkeys(["nothing grows", "it grows elsewhere", "it grows"], 0)
    for seed in range(120):
        net, bus, n, ways = with_negative_branches(seed, stations)
        ohm = float(np.random.default_rng(seed).choice([0.0, 0.0, 5.0]))
        ways.append((bus, None, complex(ohm), 1.0))
        with warnings.catch_warnings(record=True) as said:
            warnings.simplefilter("always")
            perunit.calc_sc(net, bus=bus, r_fault_ohm=ohm, **options)
        said = [str(w.message) for w in said if "negative resistance or reactance" in str(w.message)]
        fault, sources = net.res_bus_sc.loc[bus], net.res_ext_grid_sc
        lam, parts = transient(n, ways)
        grows = lam.real < -1e-4  # by more than three per cent in a second
        missing = [("idc_ka is NaN", math.isnan(fault.idc_ka))]
        for k, row in [(-1, fault), *zip(range(len(sources)), sources.itertuples())]:
            of_its_own = k >= 0 and net.ext_grid.bus[k] == bus and ohm == 0.0
            given = [not math.isnan(value) for value in ([row.idc_ka] if k < 0 else [row.ip_ka, row.ith_ka, row.idc_ka])]
            assert len(set(given)) == 1, seed
            if k >= 0:
                missing.append(("of the sources in whose currents it has a part", not given[0]))
            if row.ikss_ka < 0.001 * fault.ikss_ka:
                continue
            growing = np.abs(parts[k][grows]).sum() / abs(parts[k].sum())
            if not given[0]:
                assert not has_only_decays(n, ways) and not of_its_own, seed
                counted["it grows"] += growing > 0.01
                continue
            assert growing < 3e-4, (seed, k, growing)
            counted["it grows elsewhere" if growing > 0.0 or not has_only_decays(n, ways) else "nothing grows"] += 1
            off = 2e-3 if growing > 0.0 else 1e-6
            decaying = parts[k][~grows]
            left = SQRT2 * dc_left(lam[~grows], decaying, 6.0 * math.pi) * row.ikss_ka
            assert row.idc_ka == pytest.approx(left, abs=off * row.ikss_ka), (seed, k)
            if k >= 0 and not np.iscomplexobj(lam):
                factor, m = factors(lam[~grows], decaying, 50.0, 0.5)
                off = 1e-3 * np.abs(decaying).sum() / abs(decaying.sum())
                assert row.ip_ka == pytest.approx(SQRT2 * factor * row.ikss_ka, rel=off), (seed, k)
                assert row.ith_ka == pytest.approx(math.sqrt(1.0 + m) * row.ikss_ka, rel=off), (seed, k)
        for words, some in ((words, any(is_so for of, is_so in missing if of == words)) for words, _ in missing):
            assert any(words in one for one in said) == some, (seed, words, said)
        assert bool(said) == any(is_so for _, is_so in missing), (seed, said)
    assert counted["nothing grows"] > 40 and counted["it grows"] > 40 and (counted["it grows elsewhere"] > 40) == (stations > 0), counted


@pytest.mark.parametrize("degree", [0.0, 30.0, -20.0])
@pytest.mark.parametrize("bus", [0, 1])
def test_a_phase_shifter_beside_a_line_in_phase_coordinates(bus, degree):
    """A feeder and a generator, a line between them and a phase shifter beside it, a fault between two lines. The shifter
    turns the negative sequence the other way, so that the sources share the two differently."""
    net = pp.create_empty_network(sn_mva=10.0)
    a, b = pp.create_bus(net, 20.0), pp.create_bus(net, 20.0)
    pp.create_ext_grid(net, a, s_sc_max_mva=300.0, rx_max=0.1)
    pp.create_gen(net, b, 1.0, vn_kv=20.0, sn_mva=15.0, xdss_pu=0.2, rdss_ohm=0.2, cos_phi=0.8)
    pp.create_line_from_parameters(net, a, b, 5.0, 0.8, 0.3, 0.0, 0.4)
    pi_section(net, a, b, 0.005, 0.1, 0.0, 1.0, degree, 40.0)
    z_grid, z_gen = split(1.1 * 400.0 / 300.0, 0.1), 1.1 / 1.12 * complex(0.2, 0.2 * 400.0 / 15.0)
    z_line, z_shifter = 5.0 * complex(0.8, 0.3), 10.0 * complex(0.005, 0.1)
    turn, one = np.exp(2j * np.pi / 3.0), np.eye(3)
    positive = np.array([[turn ** ((c - r) % 3) for c in range(3)] for r in range(3)]) / 3.0
    negative, zero = positive.conj(), np.ones((3, 3)) / 3.0
    shift = positive * np.exp(-1j * np.deg2rad(degree)) + negative * np.exp(1j * np.deg2rad(degree)) + zero
    y = np.block([
        [one / z_grid + one / z_line + one / z_shifter, -one / z_line - shift.conj().T / z_shifter],
        [-one / z_line - shift / z_shifter, one / z_gen + one / z_line + one / z_shifter],
    ])  # fmt: skip
    between = np.zeros(6, complex)
    between[[3 * bus + 1, 3 * bus + 2]] = 1.0, -1.0  # from line b to line c
    e = 1.1 * 20.0 / SQRT3 * (turn**2 - turn)
    v = np.linalg.solve(y, between)
    current = e / (between @ v)
    perunit.calc_sc(net, bus=bus, fault="2ph", branch_results=True)
    assert net.res_bus_sc.ikss_ka[bus] == pytest.approx(abs(current), rel=1e-9)
    for name, z, at in (("ext_grid", z_grid, 0), ("gen", z_gen, 3)):
        lines, row = current * v[at : at + 3] / z, net[f"res_{name}_sc"].loc[0]
        assert row[["ikss_a_ka", "ikss_b_ka", "ikss_c_ka"]].tolist() == pytest.approx(np.abs(lines).tolist(), rel=1e-9, abs=1e-9), name
        sequences = [abs((part @ lines)[0]) for part in (positive, negative)]
        assert row[["ikss_1_ka", "ikss_2_ka"]].tolist() == pytest.approx(sequences, rel=1e-9), name
        # at the fault every source has the same of both, all of the voltage being across it
        assert (abs(sequences[0] / sequences[1] - 1.0) > 1e-3) == (degree != 0.0 and at != 3 * bus), name
    lines = current * (v[3:] - v[:3]) / z_line
    row = net.res_line_sc.loc[0]
    assert row[[f"ikss_{name}_from_ka" for name in "abc"]].tolist() == pytest.approx(np.abs(lines).tolist(), rel=1e-9, abs=1e-9)


@pytest.mark.parametrize("fault", ["3ph", "1ph", "2ph", "2ph-g"])
def test_what_does_not_feed_a_fault_is_nan(fault):
    net, _ = station()
    net.ext_grid["x0x_max"], net.ext_grid["r0x0_max"] = 1.0, 0.1
    net.ext_grid["x0x_min"], net.ext_grid["r0x0_min"] = 1.0, 0.1
    net.line["r0_ohm_per_km"], net.line["x0_ohm_per_km"], net.line["c0_nf_per_km"] = 1.0, 0.4, 0.0
    pp.create_sgen(net, 0, 1.0, sn_mva=1.0, k=1.0, current_source=False)  # neither an impedance nor a source of current
    out = pp.create_motor(net, 0, 1.0, 0.9, vn_kv=10.0, efficiency_n_percent=96.0, cos_phi_n=0.88, lrc_pu=5.0, rx=0.1, in_service=False)
    other = pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, other, s_sc_max_mva=100.0, rx_max=0.1, s_sc_min_mva=80.0, rx_min=0.1, x0x_max=1.0, r0x0_max=0.1, x0x_min=1.0, r0x0_min=0.1)
    pp.create_sgen(net, other, 1.0, sn_mva=1.0, k=1.0)
    perunit.calc_sc(net, bus=1, fault=fault, branch_results=True)
    assert net.res_sgen_sc.loc[2].isna().all() and net.res_motor_sc.loc[out].isna().all()
    # a source in a network that nothing joins to the fault feeds nothing into it
    assert net.res_ext_grid_sc.ikss_ka[1] == 0.0 and net.res_sgen_sc.ikss_ka[3] == 0.0
    # machines and converters do not count for the lowest currents
    perunit.calc_sc(net, bus=1, fault=fault, case="min", branch_results=True)
    assert net.res_motor_sc.isna().all(axis=None) and net.res_sgen_sc.isna().all(axis=None)
    assert net.res_gen_sc.ikss_ka[0] > 0.0
    # a fault at a bus without voltage: no row has a value
    net.bus.loc[1, "in_service"] = False
    net.sgen.loc[1, "in_service"] = net.line.loc[0, "in_service"] = False
    perunit.calc_sc(net, bus=1, fault=fault, branch_results=True)
    assert net.res_ext_grid_sc.isna().all(axis=None) and len(net.res_ext_grid_sc.columns) > 0


def test_the_tables_belong_to_the_last_calculation():
    net, _ = station()
    perunit.calc_sc(net, bus=0, branch_results=True)
    assert set(net.res_gen_sc.columns) == {"ikss_ka", "ikss_degree"}
    assert list(net.res_sgen_sc.index) == list(net.sgen.index)
    perunit.calc_sc(net)
    assert all(net[f"res_{element}_sc"].empty for element in SOURCES)


# --- Kirchhoff's current law ----------------------------------------------------


def nodes(net):
    """For every bus the first of those that closed bus-bus switches join it to, whatever their impedance."""
    node = {bus: bus for bus in net.bus.index}

    def find(bus):
        while node[bus] != bus:
            bus = node[bus]
        return bus

    for switch in net.switch.itertuples():
        if switch.et == "b" and switch.closed and net.bus.in_service[[switch.bus, switch.element]].all():
            node[find(switch.bus)] = find(switch.element)
    return {bus: find(bus) for bus in net.bus.index}


def sums(net, names):
    """For every node and each of ``names`` what the sources feed in less what flows into the branches and through the
    rows of ``net.earthing`` at buses into earth, as phasors in kA. Without the nodes of three-winding transformers
    for a three-phase fault, whose currents have no angles."""
    node = pd.Series(nodes(net))
    index = pd.Index(node.unique())
    total = {name: np.zeros(len(index), dtype=complex) for name in names}
    without_angles = []

    def add(buses, currents, sign):
        for name in names:
            np.add.at(total[name], index.get_indexer(node[buses]), sign * currents(name))

    def known(table):
        return table[table.notna().any(axis=1)]

    for element in SOURCES:
        table = known(net[f"res_{element}_sc"])
        add(net[element].bus[table.index], lambda name, table=table: phasor(table, *name).to_numpy(), 1.0)
    for element, sides in (("line", ("from", "to")), ("trafo", ("hv", "lv")), ("trafo3w", ("hv", "mv", "lv"))):
        table = net[f"res_{element}_sc"]
        for side in sides if len(table) else ():
            if not any(column.endswith(f"_{side}_degree") for column in table):
                without_angles.extend(node[net[element][f"{side}_bus"]])
                continue
            end = known(table.filter(regex=f"_{side}_(ka|degree)$"))
            buses = net[element][f"{side}_bus"][end.index]
            add(buses, lambda name, end=end, side=side: phasor(end, *name, side).to_numpy(), -1.0)
    if "earthing" in net and "e" in names:
        at_buses = known(net.res_earthing_sc[net.earthing.element_type == "bus"])
        into_earth = phasor(at_buses, "e").to_numpy()
        share = {"e": 1.0, "1": 0.0, "2": 0.0}  # of what goes to earth each line has a third
        add(net.earthing.element[at_buses.index], lambda name: share.get(name, 1.0 / 3.0) * into_earth, -1.0)
    return pd.DataFrame(total, index=index).drop(index=without_angles)


def assert_kirchhoff(net, bus, fault):
    """At every node the currents add up to nothing, at the fault to the current of the fault."""
    names = [""] if fault == "3ph" else ["a", "b", "c", "e", "1", "2"]
    total, faulted = sums(net, names), nodes(net)[bus]
    rest = total.drop(index=faulted, errors="ignore").abs()
    assert (rest < 1e-10 * max(1.0, net.res_bus_sc.ikss_ka[bus])).all(axis=None), rest
    if faulted not in total.index:
        return
    at_fault = total.loc[faulted]
    found = {name: abs(at_fault[name]) for name in names[:4]}
    expected = {name: net.res_bus_sc[f"ikss_{name}_ka" if name else "ikss_ka"][bus] for name in names[:4]}
    machines = net.sgen["generator_type"].isin(["async", "async_doubly_fed"]) if "generator_type" in net.sgen else False
    converters = net.res_sgen_sc.ikss_ka.notna() & ~machines if len(net.sgen) else np.array([False])
    for name in names[:4]:
        if converters.any():  # their shares are added by magnitude at the fault, here they are phasors
            assert found[name] <= expected[name] * (1.0 + 1e-9) + 1e-9
        else:
            assert found[name] == pytest.approx(expected[name], rel=1e-9, abs=1e-9), name


def test_the_currents_of_random_networks_add_up_at_every_bus():
    checked = 0
    for seed in range(120):
        net, options = random_net(seed)
        options.pop("bus", None)
        rng = np.random.default_rng(seed)
        bus = int(rng.choice(net.bus.index))
        perunit.calc_sc(net, bus=bus, branch_results=True, **options)
        if np.isnan(net.res_bus_sc.ikss_ka[bus]):
            continue
        assert_kirchhoff(net, bus, "3ph")
        checked += 1
    assert checked > 110


@pytest.mark.parametrize("networks", [random_sequence_net, random_net_with_three_windings])
def test_the_currents_of_unbalanced_faults_add_up_in_every_line(networks):
    checked = 0
    for seed in range(60):
        net, options = networks(seed)
        rng = np.random.default_rng(seed)
        options.pop("bus", None)
        options["fault"] = str(rng.choice(["1ph", "2ph", "2ph-g"]))
        net.impedance = net.impedance.iloc[:0]  # no table has their currents
        # an earthing transformer at one bus and a generator with a resistor at its neutral at another
        medium = net.bus.index[net.bus.vn_kv == 20.0]
        at, of_gen = (int(b) for b in rng.choice(medium, 2, replace=False))
        perunit.create_earthing(net, at, r0_ohm=1.0, x0_ohm=9.0, rn_ohm=30.0)
        gen = pp.create_gen(net, of_gen, 1.0, vn_kv=20.0, sn_mva=8.0, xdss_pu=0.15, rdss_ohm=0.3, cos_phi=0.8)
        perunit.create_earthing(net, gen, "gen", r0_ohm=0.5, x0_ohm=2.0, rn_ohm=12.0)
        if rng.random() < 0.5:
            pp.create_sgen(net, int(rng.choice(medium)), 0.5, sn_mva=2.0, k=1.1)
        bus = int(rng.choice(net.bus.index))
        perunit.calc_sc(net, bus=bus, branch_results=True, **options)
        if np.isnan(net.res_bus_sc.ikss_ka[bus]):
            continue
        assert_kirchhoff(net, bus, options["fault"])
        # the neutral of the generator carries what its three lines have in common
        neutral = net.res_earthing_sc.loc[1]
        if not np.isnan(net.res_gen_sc.ikss_ka[gen]) and options["fault"] != "2ph":
            assert net.res_gen_sc.ikss_e_ka[gen] == pytest.approx(neutral.ikss_e_ka, rel=1e-12, abs=1e-12)
        checked += 1
    assert checked > 50


@pytest.mark.parametrize("fault", ["1ph", "2ph", "2ph-g"])
def test_an_unbalanced_fault_by_hand(fault):
    """The sources behind a cable, each with its share of every sequence."""
    net, ohm = station()
    net.ext_grid["x0x_max"], net.ext_grid["r0x0_max"] = 3.0, 0.2
    net.line["r0_ohm_per_km"], net.line["x0_ohm_per_km"], net.line["c0_nf_per_km"] = 1.1, 0.5, 0.0
    net.sgen = net.sgen.drop(index=1)
    perunit.create_earthing(net, 0, "gen", r0_ohm=0.1, x0_ohm=0.8, rn_ohm=5.0)
    perunit.calc_sc(net, bus=1, fault=fault, branch_results=True)
    near = 1.0 / sum(1.0 / z for z in ohm.values())
    z1 = near + complex(0.32, 0.12)
    k_g = 10.0 / 10.5 * 1.1 / (1.0 + 0.16 * 0.6)
    x0 = 3.0 * ohm["ext_grid", 0].imag
    zero = {"ext_grid": complex(0.2 * x0, x0), "gen": k_g * complex(0.1, 0.8) + 15.0}
    near0 = 1.0 / sum(1.0 / z for z in zero.values())
    z0, e = near0 + complex(1.1, 0.5), 1.1 * 10.0 / SQRT3
    if fault == "1ph":
        i0 = i1 = i2 = e / (2 * z1 + z0)
    elif fault == "2ph":
        i0, i1, i2 = 0j, e / (2 * z1), -e / (2 * z1)
    else:
        i1 = e / (z1 + z1 * z0 / (z1 + z0))
        i2, i0 = -i1 * z0 / (z1 + z0), -i1 * z1 / (z1 + z0)
    for (element, index), z in ohm.items():
        row = net[f"res_{element}_sc"].loc[index]
        assert phasor(row, "1") == pytest.approx(i1 * near / z, rel=1e-11), element
        assert phasor(row, "2") == pytest.approx(i2 * near / z, rel=1e-11), element
        share = i0 * near0 / zero[element] if element in zero else 0j
        assert phasor(row, "e") == pytest.approx(3.0 * share, rel=1e-11, abs=1e-12), element
        a = np.exp(2j * np.pi / 3)
        lines = [share + a ** (2 * k) * i1 * near / z + a**k * i2 * near / z for k in range(3)]
        for name, current in zip("abc", lines, strict=True):
            assert phasor(row, name) == pytest.approx(current, rel=1e-11, abs=1e-11), (element, name)
        assert row.ikss_ka == pytest.approx(max(map(abs, lines)), rel=1e-11)


def test_the_order_of_the_rows_does_not_matter():
    net, _ = station()
    perunit.calc_sc(net, bus=1, branch_results=True)
    other = copy.deepcopy(net)
    other.sgen, other.gen.index = other.sgen.iloc[::-1], [17]
    perunit.calc_sc(other, bus=1, branch_results=True)
    assert np.allclose(other.res_sgen_sc.loc[net.sgen.index], net.res_sgen_sc, rtol=1e-12, atol=0)
    assert other.res_gen_sc.ikss_ka[17] == pytest.approx(net.res_gen_sc.ikss_ka[0], rel=1e-12)


@pytest.mark.parametrize("strength", [1e4, 1e8, 1e12, 1e15])
@pytest.mark.parametrize("fault", ["3ph", "2ph", "1ph", "2ph-g"])
def test_the_share_of_a_feeder_does_not_depend_on_how_strong_it_is(fault, strength):
    """An infinite busbar is often written as a feeder of very many MVA. The voltage behind it moves by less than any
    number worth writing, and it feeds the whole of the fault all the same."""
    net = pp.create_empty_network(sn_mva=1.0)
    near, far, low, other = (pp.create_bus(net, vn) for vn in (20.0, 20.0, 0.4, 20.0))
    pp.create_ext_grid(net, near, s_sc_max_mva=strength, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    zero = {"r0_ohm_per_km": 1.0, "x0_ohm_per_km": 1.4, "c0_nf_per_km": 0.0}
    pp.create_line_from_parameters(net, near, far, 10.0, 0.2, 0.35, 0.0, 0.4, **zero)
    pp.create_line_from_parameters(net, near, other, 10.0, 0.2, 0.35, 0.0, 0.4, **zero)
    pp.create_transformer_from_parameters(
        net, near, low, 0.4, 20.0, 0.4, 1.1, 4.0, 0.0, 0.0, 150.0, vector_group="Dyn", vk0_percent=4.0,
        vkr0_percent=1.1, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.9,
    )  # fmt: skip
    for bus, ratio, table, end in ((far, 1.0, "res_line_sc", "from"), (low, 0.4 / 20.0, "res_trafo_sc", "hv")):
        perunit.calc_sc(net, bus=bus, fault=fault, ip=True, ith=True, branch_results=True)
        source, branch, at_the_fault = net.res_ext_grid_sc.loc[0], net[table].loc[0], net.res_bus_sc.loc[bus]
        assert at_the_fault.ikss_ka > 1.0
        for sequence in [()] if fault == "3ph" else ["1", "2", "e"]:
            through = phasor(branch, *sequence, end)
            assert phasor(source, *sequence) == pytest.approx(through, rel=1e-9, abs=1e-9), sequence
        if fault == "3ph":
            assert source.ikss_ka == pytest.approx(ratio * at_the_fault.ikss_ka, rel=1e-9)
            assert source.ip_ka == pytest.approx(ratio * at_the_fault.ip_ka, rel=1e-6)
            assert source.ith_ka == pytest.approx(ratio * at_the_fault.ith_ka, rel=1e-6)
        elif bus == far:
            assert source.ikss_ka == pytest.approx(at_the_fault.ikss_ka, rel=1e-9)
        # nothing flows where the fault draws nothing
        assert net.res_line_sc.ikss_ka[1] == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize("strength", [1e4, 1e8, 1e12])
@pytest.mark.parametrize("fault", ["3ph", "2ph", "1ph", "2ph-g"])
def test_a_strong_feeder_in_a_fault_from_an_operating_point(fault, strength):
    net = pp.create_empty_network(sn_mva=1.0)
    near, far = pp.create_bus(net, 20.0), pp.create_bus(net, 20.0)
    pp.create_ext_grid(net, near, s_sc_max_mva=strength, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    pp.create_line_from_parameters(
        net, near, far, 10.0, 0.2, 0.35, 0.0, 0.4, r0_ohm_per_km=1.0, x0_ohm_per_km=1.4, c0_nf_per_km=0.0
    )
    perunit.calc_fault(net, far, fault=fault, branch_results=True)
    source, line = net.res_ext_grid_fault.loc[0], net.res_line_fault.loc[0]
    assert line.ikss_ka > 1.0
    for sequence in "12e":
        assert phasor(source, sequence) == pytest.approx(phasor(line, sequence, "from"), rel=1e-4, abs=1e-6), sequence
