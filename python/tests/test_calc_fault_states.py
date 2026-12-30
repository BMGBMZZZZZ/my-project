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
        # as phasors the lower one, at 0.11 instead of 0.45 p.u., is nearer to that before
        (6 + 19j, 6 + 0j, 1, -1, 2, 1.2, 10, "terminal", 0.5022, 0.2435),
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


@pytest.mark.parametrize(
    "z1, z2, p_mw, q_mvar, k_factor, k, r_ohm, angle_reference, currents",
    [
        (12 + 12j, 7 + 11j, 8, -3, 10, 1.1, 10, "terminal", [0.6612, 0.3198]),
        (11 + 8j, 8 + 4j, 4, -3, 4, 1.0, 5, "prefault", [0.8548, 0.8264]),
        (6 + 19j, 6 + 0j, 1, -1, 2, 1.2, 10, "terminal", [0.5022, 0.2435]),
    ],
)
def test_a_state_in_which_the_converter_stops_is_named_by_what_is_left_without_it(
    z1, z2, p_mw, q_mvar, k_factor, k, r_ohm, angle_reference, currents
):
    """With a threshold between the voltages of two states the network does
    not stay in the lower one: the current that counts for the sensitivity
    of a protection is then the one without the converter, which can be the
    larger or the smaller of the two."""
    states, before = all_states(z1, z2, p_mw, q_mvar, k_factor, k, r_ohm, angle_reference)
    high, low = states[::-1][::2]
    assert [high[1], low[1]] == pytest.approx(currents, abs=1e-4)
    without = 20.0 / ROOT3 / abs(z1 + r_ohm)
    net = behind_two_lines(z1, z2, p_mw, q_mvar, k_factor=k_factor, k=k, angle_reference=angle_reference)
    for vm_block_pu, other in ((0.5 * (high[0] + low[0]), without), (0.99 * low[0], low[1])):
        net.converter["vm_block_pu"] = vm_block_pu
        said = told(net, 1, r_fault_ohm=float(r_ohm), tolerance_mva=1e-10)
        row = net.res_bus_fault.loc[1]
        assert row.converged == 1 and row.blocked == 0 and row.ikss_ka == pytest.approx(high[1], rel=1e-5)
        assert len(said) == 1 and f"bus 1 ({high[1]:.4g} kA or {other:.4g})" in said[0], said
    # above both: it stops in any case, and only what is left without it is a state
    net.converter["vm_block_pu"] = 0.5 * (high[0] + before)
    assert told(net, 1, r_fault_ohm=float(r_ohm), tolerance_mva=1e-10) == []
    row = net.res_bus_fault.loc[1]
    assert row.blocked == 1 and row.ikss_ka == pytest.approx(without, rel=1e-5)


@pytest.mark.parametrize(
    "z1, z2, p_mw, q_mvar, k_factor, k, r_ohm",
    [
        (2 + 3j, 4 + 14j, 6, -2, 8, 1.0, 0.42372),
        (1 + 2j, 11 + 9j, 3, -3, 6, 1.1, 0.883),
        (1 + 4j, 11 + 14j, 1, -1, 10, 1.1, 1.62),
    ],
)
def test_two_states_that_are_about_to_merge_are_no_reason_for_no_result(z1, z2, p_mw, q_mvar, k_factor, k, r_ohm):
    """A little less resistance in the fault, and there is no state. Here
    there are two that are less than a hundredth apart, and whatever leads to
    them is slow."""
    states, before = all_states(z1, z2, p_mw, q_mvar, k_factor, k, r_ohm, "terminal")
    assert len(states) == 2 and 1e-3 < states[1][0] - states[0][0] < 1e-2
    assert all_states(z1, z2, p_mw, q_mvar, k_factor, k, 0.99 * r_ohm, "terminal")[0] == []
    net = behind_two_lines(z1, z2, p_mw, q_mvar, k_factor=k_factor, k=k, angle_reference="terminal")
    assert told(net, 1, r_fault_ohm=r_ohm, tolerance_mva=1e-10) == []
    assert net.res_bus_fault.converged[1] == 1
    # the grid of the test is not quite as stiff as that of the formula
    assert net.res_converter_fault.vm_1_pu[0] == pytest.approx(states[1][0], abs=1e-4)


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
    perunit.create_converter(net, 0, "ext_grid", control="grid_forming", **{"x1_pu": 0.1, **of_a})
    perunit.create_converter(net, 0, **{"k": 1.1, **b})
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


NONE = float("nan")


def every_state(net, bus, r_ohm):
    """Every state of a cable with two converters that hold a voltage, in a
    line-to-line fault at one end, that Newton iterations find from 200 random
    voltages at once. These are the equations of the two buses in both
    sequences and that of the fault, per unit of 10 kV and 1 MVA, with slopes
    from differences. Of each state: the magnitudes at the converters in the
    positive sequence, the largest one of both sequences, the current of the
    fault in kA, whether controls could hold it, whether a current is limited."""
    line, of = net.line.loc[0], net.converter
    before = (net.res_bus.vm_pu * np.exp(1j * np.radians(net.res_bus.va_degree))).to_numpy()
    z = complex(line.r_ohm_per_km, line.x_ohm_per_km) * line.length_km / 100.0
    charging = 0.5j * 100.0 * math.pi * line.c_nf_per_km * 1e-9 * line.length_km * 100.0
    y = np.array([[1.0 / z + charging, -1.0 / z], [-1.0 / z, 1.0 / z + charging]])
    y += np.diag([net.load.p_mw.sum() / abs(before[0]) ** 2, -1j * net.shunt.q_mvar.sum()])
    # unknown are V1 and V2 at both and the current I of the fault, which
    # leaves the one sequence and enters the other: V1 - V2 = 2 r I
    whole = np.zeros((5, 5), complex)
    whole[:2, :2] = whole[2:4, 2:4] = y
    whole[bus, 4] = whole[4, bus] = 1.0
    whole[2 + bus, 4] = whole[4, 2 + bus] = -1.0
    whole[4, 4] = -2.0 * r_ohm / 100.0
    of_currents = np.linalg.inv(whole)[:, :4]
    rated = of.sn_mva.fillna(net.sgen.sn_mva[0]).to_numpy()
    y1, y2 = (-1j * rated / x.fillna(math.inf).to_numpy() for x in (of.x1_pu, of.x2_pu))
    fed = [complex(net[table].p_mw[0], net[table].q_mvar[0]) for table in ("res_ext_grid", "res_sgen")]
    held = before + np.conj(fed / before) / y1

    def currents(v):
        """Both sequences smaller by one factor where a line is above the limit."""
        i1, i2 = (held - v[..., :2]) * y1, -v[..., 2:] * y2
        turned = [np.exp(2j * np.pi * n / 3.0) for n in range(3)]
        largest = np.max([abs(i1 * a + i2 / a) for a in turned], axis=0)
        share = np.minimum(1.0, of.k.to_numpy() * rated / np.maximum(largest, 1e-9))
        return np.concatenate([i1 * share, i2 * share], axis=-1), (share < 1.0).any(axis=-1)

    def left(x):
        v = x[..., :4] + 1j * x[..., 4:]
        v = v - currents(v)[0] @ of_currents[:4].T
        return np.concatenate([v.real, v.imag], axis=-1)

    def slopes(x, h=1e-7):
        return np.stack([(left(x + h * unit) - left(x - h * unit)) / (2.0 * h) for unit in np.eye(8)], axis=-1)

    many, rng = 200, np.random.default_rng(1)
    v = rng.uniform(0.0, 1.0, (many, 4)) * np.exp(1j * rng.uniform(-np.pi, np.pi, (many, 4)))
    v[::2], v[1::2] = 2.0 * v[::2], np.append(before, [0.0, 0.0]) + 0.1 * v[1::2]
    x = np.concatenate([v.real, v.imag], axis=-1)
    for _ in range(60):
        off, length = np.linalg.norm(left(x), axis=-1), np.ones(many)
        step = np.linalg.solve(slopes(x) + 1e-13 * np.eye(8), -left(x)[..., None])[..., 0]
        for _ in range(12):
            after = np.linalg.norm(left(x + length[:, None] * step), axis=-1)
            nearer = after < (1.0 - 1e-4 * length) * off
            length[~nearer] /= 2.0
        x[nearer] += (length[:, None] * step)[nearer]
    states = []
    for one in x[np.linalg.norm(left(x), axis=-1) < 1e-9]:
        if all(np.linalg.norm(one - other[0]) > 1e-5 for other in states):
            v = one[:4] + 1j * one[4:]
            i, limited = currents(v)
            # sqrt(3) I in lines b and c, of a current of 1 / (10 sqrt(3)) kA
            ka = abs(of_currents[4] @ i) / 10.0
            states.append((one, abs(v[:2]), abs(v).max(), ka, np.linalg.det(slopes(one)) > 0.0, limited))
    return [state[1:] for state in states]


@pytest.mark.parametrize(
    "km, load_mw, capacitor_mvar, first, second, bus, r_ohm, ka, other",
    [
        # sn_mva, k, x1_pu and x2_pu of the two, for the second one after p_mw
        # two states: the one nearer to the voltages before the fault, be its voltage the higher or the lower one
        (1.0, 0.05, 2.0, (2.0, 1.2, 0.15, NONE), (0.0, 2.0, 1.2, 0.1, 0.2), 1, 5.0, 0.03794, 0.1876),
        (1.0, 0.2, 2.0, (2.0, 1.1, 0.2, 0.1), (0.0, 2.0, 1.2, 0.1, 0.1), 0, 60.0, 0.08422, 0.02751),
        (1.0, 0.0, 3.0, (5.0, 1.1, 0.15, 0.1), (0.5, 1.0, 1.2, 0.2, 0.2), 1, 0.0, 0.04501, 0.3597),
        (20.0, 0.05, 0.0, (1.0, 1.2, 0.15, 0.1), (1.0, 1.0, 1.2, 0.1, NONE), 1, 60.0, 0.08052, 0.08191),
        (10.0, 0.2, 2.0, (2.0, 1.5, 0.2, 0.1), (0.5, 2.0, 1.5, 0.1, 0.1), 0, 20.0, 0.23989, 0.03204),
        (1.0, 0.0, 3.0, (5.0, 1.1, 0.15, NONE), (0.0, 1.0, 1.1, 0.1, 0.1), 1, 20.0, 0.15141, 0.2568),
        (2.0, 0.0, 3.0, (5.0, 1.1, 0.2, NONE), (1.0, 1.0, 1.2, 0.1, 0.1), 1, 20.0, 0.15767, 0.2589),
        # of the other state nothing is said, with 1.6 to 3.8 times the voltage
        (2.0, 0.2, 3.0, (10.0, 1.2, 0.1, NONE), (1.0, 5.0, 1.1, 0.2, 0.2), 1, 5.0, 0.23697, None),
        (10.0, 0.0, 2.0, (2.0, 1.1, 0.1, 0.1), (0.5, 5.0, 1.2, 0.1, 0.2), 0, 0.0, 0.45921, None),
        (1.0, 0.0, 3.0, (10.0, 1.2, 0.2, NONE), (1.0, 1.0, 1.1, 0.2, 0.1), 1, 60.0, 0.07109, None),
        (5.0, 0.0, 3.0, (10.0, 1.1, 0.2, NONE), (0.5, 1.0, 1.2, 0.2, 0.1), 1, 60.0, 0.06986, None),
        (20.0, 0.5, 3.0, (5.0, 1.1, 0.2, NONE), (0.5, 1.0, 1.1, 0.1, 0.1), 0, 60.0, 0.06007, None),
        (2.0, 0.5, 3.0, (5.0, 1.2, 0.1, NONE), (0.5, 1.0, 1.2, 0.15, 0.1), 0, 20.0, 0.12116, None),
        (5.0, 0.0, 2.0, (2.0, 1.5, 0.15, NONE), (0.5, 1.0, 1.5, 0.2, 0.1), 1, 60.0, 0.04353, None),
        (20.0, 0.2, 3.0, (5.0, 1.2, 0.1, NONE), (0.5, 1.0, 1.1, 0.1, 0.1), 0, 60.0, 0.06534, None),
        (20.0, 0.0, 3.0, (5.0, 1.5, 0.1, NONE), (0.5, 1.0, 1.5, 0.15, 0.1), 0, 60.0, 0.06431, None),
        # one state only
        (10.0, 0.0, 2.0, (10.0, 1.5, 0.1, NONE), (1.0, 1.0, 1.2, 0.2, 0.1), 0, 60.0, 0.05251, None),
        # no limit is reached, and what else would be a state at one is not named
        (2.0, 1.0, 1.0, (2.0, 1.2, 0.2, NONE), (0.0, 1.0, 1.2, 0.15, NONE), 0, 0.5, 0.14999, None),
        (10.0, 0.5, 3.0, (5.0, 1.2, 0.1, NONE), (0.0, 2.0, 1.5, 0.1, NONE), 1, 0.0, 0.3448, None),
    ],
)
def test_of_the_states_of_two_converters_that_hold_a_voltage_the_nearest_is_given(
    km, load_mw, capacitor_mvar, first, second, bus, r_ohm, ka, other
):
    names = ("p_mw", "sn_mva", "k", "x1_pu", "x2_pu")
    b = dict(zip(names, second), control="grid_forming")
    net = cable_with_two_converters(km, load_mw, b, **dict(zip(names[1:], first)))
    pp.create_shunt(net, 1, q_mvar=-capacitor_mvar)
    said = told(net, bus, fault="2ph", r_fault_ohm=r_ohm, tolerance_mva=1e-10)
    before = net.res_bus.vm_pu.to_numpy()
    states = sorted(every_state(net, bus, r_ohm), key=lambda state: np.sum((state[0] - before) ** 2))
    # nothing drives a network to a limit that is none without it
    free = [state for state in states if not state[4]]
    (vm_1_pu, _, current, *_), *others = free or [state for state in states if state[3] and state[1] < 1.5]
    assert current == pytest.approx(ka, abs=1e-5)
    assert net.res_converter_fault.vm_1_pu.to_numpy() == pytest.approx(vm_1_pu, rel=1e-6)
    assert net.res_bus_fault.ikss_ka[bus] == pytest.approx(current, rel=1e-6)
    named = [text for text in said if "more than one state of the network" in text]
    if other is None:
        assert others == [] and named == []
    else:
        assert others[0][2] == pytest.approx(other, abs=1e-4)
        assert len(named) == 1 and f"bus {bus} ({ka:.4g} kA or {other:.4g})" in named[0]


def test_a_voltage_that_no_converter_has_is_a_warning():
    """An earthing reactor of 3 x 15 ohm in series with the 50 ohm of a
    capacitor, which alone takes the negative-sequence current: nearly a
    resonance, at whatever current the converter can give."""
    net = pp.create_empty_network(sn_mva=5.0)
    bus = pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, bus)
    pp.create_shunt(net, bus, q_mvar=-2.0)
    perunit.create_converter(net, 0, "ext_grid", control="grid_forming", sn_mva=5.0, k=1.2, x1_pu=0.1)
    perunit.create_earthing(net, bus, x0_ohm=0.0, xn_ohm=15.0)
    said = told(net, bus, fault="1ph")
    assert net.res_bus_fault.converged[bus] == 1
    highest = net.res_converter_fault.vm_2_pu[0]
    assert highest > 1.5
    ours = [text for text in said if "ext_grid[0] in a fault at bus 0: more than one and a half times" in text]
    assert len(ours) == 1 and f"up to {highest:.3f} p.u." in ours[0], said
    # a little above the limit, a little below, and far from any resonance
    for xn_ohm, pu in ((25.0, 1.846), (28.0, 1.386), (500.0, 0.999)):
        net.earthing["xn_ohm"] = xn_ohm
        said = told(net, bus, fault="1ph")
        assert net.res_converter_fault[["vm_1_pu", "vm_2_pu"]].max(axis=None) == pytest.approx(pu, abs=1e-3)
        assert any("one and a half times" in text for text in said) == (pu > 1.5), xn_ohm


# ----------------------------------------------- no voltage to take an angle of


@pytest.mark.parametrize("angle_reference", ["prefault", "terminal"])
def test_without_active_power_none_is_fed_into_a_bolted_fault(angle_reference):
    """The active current is the active power over the voltage. Rounding
    leaves something else than zero of both here, and their quotient can be
    any number: it is the reactive current before the fault alone that adds
    to the current of the grid."""
    for z in (2 + 3.5j, 2.6 + 4.55j, 5.4 + 9.45j, 1 + 12j):
        for q_mvar in (-3.0, -0.7, 0.5, 1.0, 4.0):
            # before the fault, as in all_states
            drop = z / Z_BASE * (-1j * q_mvar / 10.0)
            before = complex(0.5 + math.sqrt(0.25 + drop.real - drop.imag**2), drop.imag)
            reactive = q_mvar / 10.0 / abs(before)
            current = Z_BASE / z - 1j * reactive * before / abs(before)
            net = pp.create_empty_network(sn_mva=10.0)
            pp.create_buses(net, 2, 20.0)
            pp.create_ext_grid(net, 0, s_sc_max_mva=1e9, rx_max=0.1)
            pp.create_line_from_parameters(net, 0, 1, 1.0, z.real, z.imag, 0.0, 1.0)
            pp.create_sgen(net, 1, 0.0, q_mvar, sn_mva=10.0)
            perunit.create_converter(net, 0, control="grid_following", k=1.5, k_factor=0.0, angle_reference=angle_reference)
            told(net, 1, tolerance_mva=1e-10)
            assert net.res_converter_fault.i_pu[0] == pytest.approx(abs(reactive), rel=1e-6), (z, q_mvar)
            assert net.res_bus_fault.ikss_ka[1] == pytest.approx(RATED_KA * abs(current), rel=1e-5), (z, q_mvar)
            assert net.res_bus_fault.limited[1] == 0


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
    # below one per cent of the voltage there is nothing that a control could measure
    for r, pu in ((0.1, 0.00776), (0.13, 0.01010)):
        said = told(net, b, r_fault_ohm=r)
        assert net.res_converter_fault.vm_1_pu[0] == pytest.approx(pu, abs=1e-5)
        assert ["the fault leaves nothing" in text for text in said] == [True] * (pu < 0.01), r
    # with an angle of its own, or none of its current, there is nothing to say
    net.converter["angle_reference"] = "prefault"
    assert told(net, b) == []
    net.converter["angle_reference"], net.converter["vm_block_pu"] = "terminal", 0.2
    assert told(net, b) == []
    assert net.res_bus_fault.ikss_ka[b] == pytest.approx(RATED_KA * abs(of_the_grid), rel=1e-5)
    net.converter["vm_block_pu"], net.converter["k_factor"], net.sgen["p_mw"] = 0.0, 0.0, 0.0
    assert told(net, b) == []
    assert net.res_converter_fault.loc[0, ["i_pu", "blocked"]].tolist() == pytest.approx([0.0, 0.0], abs=1e-9)
