"""perunit.calc_fault where the converters can be in more than one state
during a fault, or where no state is worth much.

For one converter all states follow from one equation in the magnitude of
its voltage. They are found here by looking along that magnitude, with the
operating point before the fault from a quadratic equation: nothing is taken
from the engine. Where there are more converters the laws of all elements are
held against the tables by :mod:`fault_state`.
"""

import itertools
import math
import warnings

import numpy as np
import pandapower as pp
import pytest
from fault_state import check

import perunit

ROOT3 = math.sqrt(3.0)


def told(net, *args, **options):
    """The warnings of calc_fault."""
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        perunit.calc_fault(net, *args, branch_results=True, **options)
    return [str(warning.message) for warning in seen]


# ---------------------------------------------- a converter behind two lines

Z_BASE = 20.0**2 / 10.0
RATED_KA = 10.0 / (ROOT3 * 20.0)


def behind_two_lines(z1, z2, p_mw, q_mvar, **law):
    """A stiff grid of 20 kV, z1 to bus 1, z2 to bus 2 with a converter of
    10 MVA."""
    net = pp.create_empty_network(sn_mva=10.0)
    pp.create_buses(net, 3, 20.0)
    pp.create_ext_grid(net, 0, s_sc_max_mva=1e8, rx_max=0.1)
    for bus, z in enumerate((z1, z2)):
        pp.create_line_from_parameters(net, bus, bus + 1, 1.0, z.real, z.imag, 0.0, 1.0)
    pp.create_sgen(net, 2, p_mw, q_mvar, sn_mva=10.0)
    perunit.create_converter(net, 0, control="grid_following", **law)
    return net


def all_states(z1, z2, p_mw, q_mvar, k_factor, k, r_ohm, angle_reference):
    """Every voltage at the converter, per unit, at which the current that it
    then feeds in makes that voltage, ascending, each with the current of a
    three-phase fault behind r_ohm at bus 1 in kA; and the voltage before."""
    z1, z2, r = z1 / Z_BASE, z2 / Z_BASE, r_ohm / Z_BASE
    p, q = p_mw / 10.0, q_mvar / 10.0
    # before the fault U - 1 = Z conj(S / U), so |U|^2 - conj(U) = Z conj(S)
    drop = (z1 + z2) * (p - 1j * q)
    before = complex(0.5 + math.sqrt(0.25 + drop.real - drop.imag**2), drop.imag)
    u0 = abs(before)
    # what it sees of the network with the fault
    share, seen = r / (r + z1), z2 + z1 * r / (z1 + r)

    def current(u):  # along the voltage that its angle refers to
        reactive = q / u0 + k_factor * max(min(0.9, u0) - u, 0.0)
        reactive = min(max(reactive, -k), k)
        return min(p / u, math.sqrt(k**2 - reactive**2)) - 1j * reactive

    def left(u):
        if angle_reference == "terminal":
            return abs(u - seen * current(u)) - abs(share)
        return abs(share + seen * current(u) * before / u0) - u

    found = []
    grid = np.linspace(1e-3, 2.0, 40_001)
    values = [left(u) for u in grid]
    for n in range(len(grid) - 1):
        if values[n] * values[n + 1] < 0.0:
            low, high = grid[n], grid[n + 1]
            for _ in range(50):
                u = 0.5 * (low + high)
                low, high = (u, high) if left(u) * values[n] > 0.0 else (low, u)
            along = share / (u - seen * current(u)) if angle_reference == "terminal" else before / u0
            i = current(u) * along
            found.append((u, abs(share + seen * i - z2 * i) / r * RATED_KA))
    return found, u0


@pytest.mark.parametrize(
    "z1, z2, p_mw, q_mvar, k_factor, k, r_ohm, angle_reference, taken, other",
    [
        (12 + 12j, 7 + 11j, 8, -3, 10, 1.1, 10, "terminal", 0.6612, 0.3198),
        (1 + 5j, 13 + 8j, 4, -3, 6, 1.0, 3, "terminal", 1.9539, 1.7134),
        # the lower state of these two could not be held
        (3 + 7j, 10 + 3j, 4, -5, 4, 1.2, 3, "terminal", 1.3704, None),
        (3 + 10j, 6 + 12j, 9, -1, 4, 1.2, 2, "terminal", 1.2447, None),
        (10 + 11j, 10 + 5j, 7, -5, 6, 1.0, 8, "terminal", 0.7393, None),
        (11 + 8j, 8 + 4j, 4, -3, 4, 1.0, 5, "prefault", 0.8548, 0.8264),
        (7 + 6j, 11 + 0j, 2, -3, 3, 1.0, 2, "prefault", 1.3016, 1.2655),
        (12 + 10j, 9 + 0j, 2, -1, 6, 1.0, 10, "prefault", 0.6381, 0.6244),
    ],
)
def test_of_several_states_the_nearest_to_that_before_the_fault_is_given_and_the_others_are_named(
    z1, z2, p_mw, q_mvar, k_factor, k, r_ohm, angle_reference, taken, other
):
    states, before = all_states(z1, z2, p_mw, q_mvar, k_factor, k, r_ohm, angle_reference)
    # every other one can be held, from the highest down: a control that lets
    # the current follow the voltage drives the network away from the rest
    held = states[::-1][::2]
    u, ka = min(held, key=lambda state: abs(state[0] - before))
    assert ka == pytest.approx(taken, abs=1e-4)
    others = sorted(state[1] for state in held if state[0] != u)
    assert (others == []) if other is None else (others[-1] == pytest.approx(other, abs=1e-4))

    net = behind_two_lines(z1, z2, p_mw, q_mvar, k_factor=k_factor, k=k, angle_reference=angle_reference)
    said = told(net, 1, r_fault_ohm=float(r_ohm), tolerance_mva=1e-10)
    assert net.res_bus.vm_pu[2] == pytest.approx(before, rel=1e-6)
    assert net.res_bus_fault.converged[1] == 1
    assert net.res_converter_fault.vm_1_pu[0] == pytest.approx(u, rel=1e-5)
    assert net.res_bus_fault.ikss_ka[1] == pytest.approx(ka, rel=1e-5)
    if other is None:
        assert said == []
    else:
        currents = " or ".join(f"{current:.4g}" for current in [ka, *others]).replace(" or", " kA or", 1)
        assert len(said) == 1 and f"bus 1 ({currents})" in said[0], (currents, said)


# --------------------------------------------- a converter with a capacitor


@pytest.mark.parametrize("x1_pu", [0.05, 0.2])
def test_the_state_of_an_island_with_a_capacitor_is_found(x1_pu):
    """A converter at its limit k feeds in E - U = j x f k with some f above
    1, so that |E| = k |Z + j x f|: a quadratic equation in f. It has one
    root where the current without a limit is above it. Where that is not,
    it has two or none, and the network stays linear."""
    net = pp.create_empty_network(sn_mva=5.0)
    bus = pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, bus)
    pp.create_load(net, bus, 0.0)
    pp.create_shunt(net, bus, q_mvar=0.0)
    perunit.create_converter(net, 0, "ext_grid", control="grid_forming", sn_mva=5.0, k=1.2, x1_pu=x1_pu)
    at_the_limit = 0
    for k, p, q, r in itertools.product((1.0, 1.2), (0.0, 1.5, 3.0), (0.5, 1.0, 2.0), (10.0, 20.0, 25.0, 40.0)):
        y = (p + 1j * q) / 5.0
        if abs(y) > k:
            continue
        e, z = 1.0 + 1j * x1_pu * y, 1.0 / (y + 20.0 / r)
        i = abs(e / (z + 1j * x1_pu))
        if i > k:
            assert (-z.imag + math.sqrt((abs(e) / k) ** 2 - z.real**2)) / x1_pu > 1.0
            i = k
            at_the_limit += 1
        net.load["p_mw"], net.shunt["q_mvar"], net.converter["k"] = p, -q, k
        assert told(net, bus, r_fault_ohm=r, tolerance_mva=1e-10) == []
        assert net.res_bus_fault.converged[bus] == 1, (k, p, q, r)
        assert net.res_converter_fault.vm_1_pu[0] == pytest.approx(i * abs(z), rel=1e-7), (k, p, q, r)
        assert net.res_bus_fault.ikss_ka[bus] == pytest.approx(i * abs(z) * 10.0 / ROOT3 / r, rel=1e-7)
    assert 20 < at_the_limit < 60


def test_a_converter_that_need_not_limit_does_not():
    """5 Mvar of capacitors at a converter of 5 MVA: the fault leaves the
    voltage where it was. That the equations also hold at the limit, with
    1.4 times the voltage, drives nothing there."""
    net = pp.create_empty_network(sn_mva=5.0)
    bus = pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, bus)
    pp.create_load(net, bus, 0.5)
    pp.create_shunt(net, bus, q_mvar=-5.0)
    perunit.create_converter(net, 0, "ext_grid", control="grid_forming", sn_mva=5.0, k=1.5, x1_pu=0.1)
    said = told(net, bus, r_fault_ohm=80.0, tolerance_mva=1e-10)
    # E = 1 + j 0.1 (0.1 + j 1), without a limit E / (Z + j 0.1) through Z
    z = 1.0 / (0.1 + 1.0j + 20.0 / 80.0)
    i = abs((0.9 + 0.01j) / (z + 0.1j))
    assert i < 1.5 and net.res_converter_fault.i_pu[0] == pytest.approx(i, rel=1e-7)
    assert net.res_bus_fault.ikss_ka[bus] == pytest.approx(i * abs(z) * 10.0 / ROOT3 / 80.0, rel=1e-7)
    assert net.res_converter_fault.vm_1_pu[0] == pytest.approx(0.9993, abs=1e-4)
    # the state at the limit: |E| = 1.5 |Z + j 0.1 f| with f above 1
    f = (-z.imag + math.sqrt((abs(0.9 + 0.01j) / 1.5) ** 2 - z.real**2)) / 0.1
    assert f > 1.0 and 1.5 * abs(z) == pytest.approx(1.4158, abs=1e-4) and said == []


# ------------------------------------------------- voltages no converter has


def cable_with_two_converters(km, load_mw, b, **of_a):
    """A converter that forms an island at one end of a cable of 10 kV and
    another one at the other."""
    net = pp.create_empty_network(sn_mva=1.0)
    pp.create_buses(net, 2, 10.0)
    pp.create_ext_grid(net, 0)
    pp.create_line_from_parameters(net, 0, 1, km, 0.12, 0.12, 250.0, 1.0, r0_ohm_per_km=0.4, x0_ohm_per_km=0.4, c0_nf_per_km=250.0)
    if load_mw:
        pp.create_load(net, 0, load_mw)
    rating = {key: b.pop(key) for key in ("p_mw", "sn_mva")}
    pp.create_sgen(net, 1, **rating)
    perunit.create_converter(net, 0, "ext_grid", control="grid_forming", x1_pu=0.1, **of_a)
    perunit.create_converter(net, 0, k=1.1, **b)
    return net


@pytest.mark.parametrize(
    "km, load_mw, fault, ka",
    [(2.0, 0.0, "2ph", 0.001574), (10.0, 0.0, "2ph", 0.007912), (10.0, 0.05, "2ph", 0.009367), (10.0, 0.5, "2ph", 0.050239)],
)
def test_a_cable_without_load_has_no_state_of_many_times_the_voltage(km, load_mw, fault, ka):
    """What carries the negative-sequence current stops: the capacitances are
    left for it, and a few amperes flow. With the converter at its limit the
    equations have a second solution at up to 76 times the voltage."""
    b = dict(p_mw=1.0, sn_mva=10.0, control="grid_following", k_factor=0.0, x2_pu=0.1, vm_block_pu=0.3)
    net = cable_with_two_converters(km, load_mw, b, sn_mva=2.0, k=1.2)
    told(net, 1, fault=fault, tolerance_mva=1e-10)
    row = net.res_bus_fault.loc[1]
    assert row.converged == 1 and row.blocked == 1 and row.limited == 0
    assert row.ikss_ka == pytest.approx(ka, abs=1e-6)
    assert net.res_converter_fault.vm_1_pu.tolist() == pytest.approx([1.0, 1.0], abs=0.01)
    # it has stopped, and does not start again during the fault
    net.converter.loc[1, "vm_block_pu"] = 2.0
    what, off = check(net, 1, fault, "max").worst()
    assert off < 1e-6, (what, off)


def test_two_converters_on_a_cable_stay_near_the_nominal_voltage():
    b = dict(p_mw=0.0, sn_mva=2.0, control="grid_forming", x1_pu=0.15, x2_pu=0.1)
    net = cable_with_two_converters(3.0, 0.0, b, sn_mva=10.0, k=1.2)
    told(net, 1, fault="2ph-g", tolerance_mva=1e-10)
    row = net.res_bus_fault.loc[1]
    assert row.converged == 1 and row.limited == 1
    assert net.res_converter_fault[["vm_1_pu", "vm_2_pu"]].max(axis=None) < 1.0
    what, off = check(net, 1, "2ph-g", "max").worst()
    assert off < 1e-6, (what, off)


def test_a_voltage_that_no_converter_has_is_a_warning():
    """An earthing reactor of 3 x 15 ohm in series with the 50 ohm of a
    capacitor, which alone takes the negative-sequence current: nearly a
    resonance, at whatever current the converter can give."""
    net = pp.create_empty_network(sn_mva=5.0)
    bus = pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, bus)
    pp.create_shunt(net, bus, q_mvar=-2.0)
    perunit.create_converter(net, 0, "ext_grid", control="grid_forming", sn_mva=5.0, k=1.2, x1_pu=0.1)
    perunit.create_earthing(net, bus, xn_ohm=15.0)
    said = told(net, bus, fault="1ph")
    assert net.res_bus_fault.converged[bus] == 1
    highest = net.res_converter_fault.vm_2_pu[0]
    assert highest > 1.5
    ours = [text for text in said if "ext_grid[0] in a fault at bus 0: more than one and a half times" in text]
    assert len(ours) == 1 and f"up to {highest:.3f} p.u." in ours[0], said
    # and without it none
    net.earthing["xn_ohm"] = 500.0
    assert not any("one and a half times" in text for text in told(net, bus, fault="1ph"))
    assert net.res_converter_fault[["vm_1_pu", "vm_2_pu"]].max(axis=None) < 1.5


# ----------------------------------------------- no voltage to take an angle of


def test_a_bolted_fault_leaves_nothing_to_follow():
    """At right angles to the voltage that a tiny resistance leaves the
    current of the converter is a leg of a triangle whose hypotenuse is that
    of the grid; at the angle of the voltage before the fault the two nearly
    add up."""
    net = pp.create_empty_network(sn_mva=10.0)
    a, b = pp.create_bus(net, 20.0), pp.create_bus(net, 20.0)
    pp.create_ext_grid(net, a, s_sc_max_mva=1e8, rx_max=0.1)
    pp.create_line_from_parameters(net, a, b, 1.0, 1.0, 12.0, 0.0, 1.0)
    pp.create_sgen(net, b, 6.0, sn_mva=10.0)
    perunit.create_converter(net, 0, control="grid_following", k=1.2, k_factor=2.0, angle_reference="terminal")
    of_the_grid = 1.0 / ((1.0 + 12.0j) / Z_BASE)
    said = {r: told(net, b, r_fault_ohm=r) for r in (0.0, 1e-6)}
    assert net.res_bus_fault.ikss_ka[b] == pytest.approx(RATED_KA * math.sqrt(abs(of_the_grid) ** 2 - 1.2**2), rel=1e-5)
    for texts in said.values():
        assert len(texts) == 1 and "sgen[0] in a fault at bus 1: the fault leaves nothing of the voltage" in texts[0]
    told(net, b)
    before = np.exp(1j * np.radians(net.res_bus.va_degree[b]))
    assert net.res_bus_fault.ikss_ka[b] == pytest.approx(RATED_KA * abs(of_the_grid - 1.2j * before), rel=1e-5)
    # with an angle of its own, or none of its current, there is nothing to say
    net.converter["angle_reference"] = "prefault"
    assert told(net, b) == []
    net.converter["angle_reference"], net.converter["vm_block_pu"] = "terminal", 0.2
    assert told(net, b) == []
    assert net.res_bus_fault.ikss_ka[b] == pytest.approx(RATED_KA * abs(of_the_grid), rel=1e-5)
