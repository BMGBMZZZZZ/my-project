"""The equations of a power flow have more than one solution. One that the network is not operated at is said to be none, and the
ways that look for the right one find it: against closed forms of machines along lines."""

import cmath
import math
import re
import warnings

import pytest

import perunit

pp = pytest.importorskip("pandapower")
pn = pytest.importorskip("pandapower.networks")

NOT_OPERATED_AT = "the solution is not one that the network is operated at"
WIDE = 9.0  # Mvar, a limit that nothing here comes to


def machines_in_a_row(*rows, limit=WIDE):
    """Rows of 0.4 kV from one busbar of an external grid. For each the impedance of its stretches in ohm, and for the machine at
    the end of each stretch its power in MW and its setpoint."""
    net = pp.create_empty_network(sn_mva=1.0)
    grid = pp.create_bus(net, 0.4)
    pp.create_ext_grid(net, grid)
    for z_ohm, machines in rows:
        before = grid
        for p_mw, vm_pu in machines:
            bus = pp.create_bus(net, 0.4)
            pp.create_line_from_parameters(net, before, bus, 1.0, z_ohm.real, z_ohm.imag, 0.0, 1.0)
            pp.create_gen(net, bus, p_mw, vm_pu, min_q_mvar=-limit, max_q_mvar=limit)
            before = bus
    return net


def across(z_ohm, p_mw, vm_pu, side):
    """By how many radians a machine that feeds in `p_mw` at the end of a line is ahead of its beginning at 1 p.u.: `side` 1 before
    the top of its power-angle curve, or -1 past it. None if the line cannot bring the power."""
    z = z_ohm / 0.4**2
    cos = (vm_pu**2 * z.real - p_mw * abs(z) ** 2) / (vm_pu * abs(z))
    return side * math.acos(cos) - cmath.phase(z) if abs(cos) <= 1 else None


def two_in_a_row(z_ohm, powers, sides):
    """The angles in degrees of two machines in a row at 1 p.u."""
    second = across(z_ohm, powers[1], 1.0, sides[1])
    into_second = ((1.0 - cmath.rect(1.0, second)) / (z_ohm / 0.4**2)).conjugate().real
    first = across(z_ohm, powers[0] - into_second, 1.0, sides[0])
    return [math.degrees(first), math.degrees(first + second)]


def solve(net, **how):
    """What `runpp` says of the solution being none that the network is operated at."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        perunit.runpp(net, **how)
    said = [str(warning.message) for warning in caught]
    return [text for text in said if NOT_OPERATED_AT in text]


def is_at(net, bus, degrees):
    turn = net.res_bus.va_degree[bus] - degrees
    return abs((turn + 180.0) % 360.0 - 180.0) < 1e-4


CABLE_OHM_PER_KM = 0.642 + 0.083j
NETWORKS = [
    (km * CABLE_OHM_PER_KM, p_mw, vm_pu)
    for km in (0.3, 0.7, 1.5)
    for vm_pu in (0.95, 1.0, 1.05)
    for p_mw in (-0.1, 0.0, 0.1, 0.2, 0.3, 0.5, 0.7, 0.9)
    if across(km * CABLE_OHM_PER_KM, p_mw, vm_pu, 1)
]


@pytest.mark.parametrize(
    ("how", "goes_past"),
    [
        ({}, True),
        ({"init": "flat"}, True),
        ({"algorithm": "nr_damped"}, True),
        ({"init": "continuation"}, False),
        ({"enforce_q_lims": True}, False),
        ({"enforce_q_lims": "pandapower"}, True),
    ],
    ids=str,
)
def test_a_machine_at_the_end_of_a_cable_is_before_the_top_of_its_curve_or_said_to_be_past_it(how, goes_past):
    """The voltage and the reactive power say nothing: the one is the setpoint, and the other within the limits."""
    past = 0
    for z_ohm, p_mw, vm_pu in NETWORKS:
        net = machines_in_a_row((z_ohm, [(p_mw, vm_pu)]))
        said = solve(net, **how)
        assert net.res_bus.vm_pu[1] == pytest.approx(vm_pu, abs=1e-9)
        before, after = (math.degrees(across(z_ohm, p_mw, vm_pu, side)) for side in (1, -1))
        if is_at(net, 1, before):
            assert not said
            continue
        assert is_at(net, 1, after)
        past += 1
        assert len(said) == 1 and said[0].startswith(f"at bus 1 {NOT_OPERATED_AT}: a machine is past the angle")
        if "enforce_q_lims" in how:
            assert said[0].endswith("enforce_q_lims=True looks for another one")
        else:
            voltage = re.escape(f"{vm_pu:.4f} p.u. at ")
            text = rf'another one, which init="continuation" finds, with {voltage}(\S+) degrees at bus 1 instead of {voltage}(\S+) degrees$'
            degrees = [float(value) for value in re.search(text, said[0]).groups()]
            assert degrees[0] == pytest.approx(before, abs=0.051)
            assert degrees[1] == pytest.approx(net.res_bus.va_degree[1], abs=0.051)
    assert len(NETWORKS) > 40
    assert past > 5 if goes_past else past == 0


def test_two_machines_that_are_both_past_the_top():
    """The determinant of the Jacobian has its usual sign there, and the losses are the smaller ones."""
    z_ohm, powers = 0.16 + 0.02j, (0.78, 0.54)
    before, past = (two_in_a_row(z_ohm, powers, sides) for sides in ((1, 1), (-1, -1)))
    net = machines_in_a_row((z_ohm, [(p_mw, 1.0) for p_mw in powers]))
    said = solve(net)
    assert is_at(net, 1, past[0]) and is_at(net, 2, past[1])
    lost_mw = net.res_line.pl_mw.sum()
    assert len(said) == 1 and f"1.0000 p.u. at {before[1]:.1f} degrees at bus 2 instead of 1.0000 p.u. at {past[1]:.1f}" in said[0]
    for how in ({"init": "continuation"}, {"enforce_q_lims": True}):
        assert not solve(net, **how)
        assert is_at(net, 1, before[0]) and is_at(net, 2, before[1])
        assert net.res_line.pl_mw.sum() > lost_mw


def test_a_solution_that_the_injections_cannot_be_raised_to():
    """There is one before the top for both machines, but on the way to it the first line would have to carry more than it can. So a
    continuation ends at another one, and says so and how far it came."""
    z_ohm, powers = 0.112 + 0.112j, (1.95, 1.6)
    net = machines_in_a_row((z_ohm, [(p_mw, 1.0) for p_mw in powers]))
    said = solve(net, init="continuation")
    past = two_in_a_row(z_ohm, powers, (-1, 1))
    assert is_at(net, 1, past[0]) and is_at(net, 2, past[1])
    assert len(said) == 1 and said[0].endswith("No other one was found: the injections there can rise together to 85 % of what they are")
    # the most that the first line can carry, from where the second one leaves off: 85.73 %
    for level, is_there in ((0.857, True), (0.858, False), (0.996, False), (0.997, True)):
        second = across(z_ohm, level * powers[1], 1.0, 1)
        into_second = ((1.0 - cmath.rect(1.0, second)) / (z_ohm / 0.16)).conjugate().real
        assert (across(z_ohm, level * powers[0] - into_second, 1.0, 1) is not None) == is_there


def test_the_state_with_the_smallest_losses_can_be_beyond_a_limit():
    """Three machines with reactive limits along 2.5 km of 0.4 kV. Four states suit every controller, with 0.292, 0.399, 0.450 and
    0.537 MW lost (all 27 combinations of machines that hold their voltage or are at a limit, solved from 300 starts each with another
    Newton iteration). The determinant of the Jacobian has another sign than without injections in the first and the last one, and two
    machines are past the tops of their curves in the third. It is the second one that the network can come to."""
    net = pp.create_empty_network(sn_mva=1.0)
    for _ in range(4):
        pp.create_bus(net, 0.4)
    pp.create_ext_grid(net, 0, vm_pu=1.05)
    cables = (0.744, 0.642, 0.083, 210, 1), (1.123, 0.642, 0.083, 210, 1), (0.668, 0.443, 0.069, 0, 2)
    for bus, (km, r, x, c_nf, parallel) in enumerate(cables):
        pp.create_line_from_parameters(net, bus, bus + 1, km, r, x, c_nf, 0.3, parallel=parallel)
    for bus, p_mw, q_mvar in ((1, 0.014, -0.001), (2, 0.005, 0.006), (3, 0.018, 0.004)):
        pp.create_load(net, bus, p_mw, q_mvar)
    machines = (1, 0.185, 0.98, -0.1142, 0.1429), (2, 0.036, 1.05, -0.2362, 0.314), (3, 0.089, 1.0, -0.0952, 0.2642)
    for bus, p_mw, vm_pu, least, most in machines:
        pp.create_gen(net, bus, p_mw, vm_pu, min_q_mvar=least, max_q_mvar=most)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.runpp(net, enforce_q_lims=True)
    assert net.res_bus.vm_pu.tolist() == pytest.approx([1.05, 0.98, 1.05, 1.092852], abs=2e-6)
    assert all(is_at(net, bus, degrees) for bus, degrees in ((1, 53.4463), (2, 94.5442), (3, 99.6421)))
    assert net.res_line.pl_mw.sum() == pytest.approx(0.3991, abs=5e-5)


def test_rows_that_share_only_the_grid_are_judged_by_themselves():
    fine, wrong = (0.3 * CABLE_OHM_PER_KM, [(0.1, 1.0)]), (0.7 * CABLE_OHM_PER_KM, [(0.3, 0.95)])
    for rows, buses in (([fine, wrong], "bus 2"), ([wrong, fine, wrong], "buses 1 and 3"), ([fine, fine], None)):
        net = machines_in_a_row(*rows)
        said = solve(net)
        assert said == [] if buses is None else len(said) == 1 and said[0].startswith(f"at {buses} {NOT_OPERATED_AT}")
        assert not solve(net, init="continuation") and not solve(net, enforce_q_lims=True)


def test_a_fault_from_such_a_solution_comes_with_the_same_words():
    net = machines_in_a_row((0.7 * CABLE_OHM_PER_KM, [(0.3, 0.95)]))
    net.ext_grid["s_sc_max_mva"], net.ext_grid["rx_max"] = 20.0, 0.1
    perunit.create_converter(net, 0, "gen", control="grid_following", k=1.2, k_factor=2.0, sn_mva=0.5)
    said = solve(net)
    assert len(said) == 1
    for how, expected in (({}, said), ({"init": "continuation"}, []), ({"enforce_q_lims": True}, [])):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            perunit.calc_fault(net, 0, **how)
        assert [str(warning.message) for warning in caught if NOT_OPERATED_AT in str(warning.message)] == expected


@pytest.mark.parametrize("name", ["case9", "case14", "case30", "case39", "case57", "case118", "case145", "case300", "mv_oberrhein"])
def test_nothing_is_said_of_the_networks_of_the_library(name):
    net = getattr(pn, name)()
    for how in ({}, {"algorithm": "nr_damped"}, {"init": "continuation"}):
        assert solve(net, **how) == []
    if name != "case300":  # pandapower does not solve it within its limits either
        assert solve(net, enforce_q_lims=True) == [] and solve(net, enforce_q_lims="pandapower") == []
