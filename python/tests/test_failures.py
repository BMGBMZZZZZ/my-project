"""What a power flow that is not solved tells: how far it came and where to look."""

import cmath
import copy
import math
import pickle
import re
import warnings

import numpy as np
import pytest

import perunit

pp = pytest.importorskip("pandapower")
pn = pytest.importorskip("pandapower.networks")

NETWORKS = {
    "cigre_mv": lambda: pn.create_cigre_network_mv(with_der="pv_wind"),
    "mv_oberrhein": pn.mv_oberrhein,
    "case30": pn.case30,
    "case39": pn.case39,
    "case57": pn.case57,
    "case118": pn.case118,
}


def failure(net, **options):
    with pytest.raises(perunit.PowerFlowNotConverged) as caught:
        perunit.runpp(net, **options)
    assert net.converged is False and net.res_bus.vm_pu.isna().all()
    return caught.value


def a_thousand_times(column):
    def change(table, row):
        table.loc[row, column] *= 1000.0

    return change


def in_kv(table, row):
    table.loc[row, "vm_pu"] = 20.0


@pytest.mark.parametrize(
    ("table", "ends", "change", "unsolved_at_least"),
    [
        ("load", ("bus",), a_thousand_times("p_mw"), 50),
        ("gen", ("bus",), in_kv, 20),
        ("line", ("from_bus", "to_bus"), a_thousand_times("length_km"), 20),
    ],
    ids=("load in kW", "setpoint in kV", "length in m"),
)
def test_a_gross_error_is_at_one_of_the_buses_named(table, ends, change, unsolved_at_least):
    found = []
    rng = np.random.default_rng(1)
    for make in NETWORKS.values():
        network = make()
        elements = network[table]
        if table == "load":
            elements = elements[elements.p_mw > 0]
        rows = elements.index[elements.in_service.to_numpy(dtype=bool)]
        for row in rng.permutation(rows)[:12]:
            net = copy.deepcopy(network)
            change(net[table], row)
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    perunit.runpp(net)
            except perunit.PowerFlowNotConverged as error:
                if error.buses:  # none where step control solves it
                    found.append(any(net[table].at[row, end] in error.buses for end in ends))
    assert len(found) >= unsolved_at_least
    assert np.mean(found) >= 0.85, f"{sum(found)} of {len(found)}"


def test_the_message_names_the_bus_and_the_exception_has_it():
    net = pn.create_cigre_network_mv(with_der=False)
    net.load.loc[5, "p_mw"] *= 1000.0
    bus = int(net.load.bus[5])
    error = failure(net)
    assert error.iterations == 10 and error.mismatch_pu > 1.0 and error.buses[0] == bus and error.level is None
    assert str(error).startswith("the power flow did not converge within 10 Newton steps; largest mismatch ")
    assert f"look at bus {bus} first" in str(error)
    for algorithm in ("nr_damped", "fdxb", "fdbx"):
        assert failure(net, algorithm=algorithm).buses == error.buses
    # labels and not positions
    net.bus.index += 100
    for table, columns in (("load", ["bus"]), ("ext_grid", ["bus"]), ("line", ["from_bus", "to_bus"]), ("trafo", ["hv_bus", "lv_bus"])):
        net[table][columns] += 100
    net.switch["bus"] += 100
    net.switch.loc[net.switch.et == "b", "element"] += 100
    assert failure(net).buses == tuple(label + 100 for label in error.buses)


def test_steps_are_counted_as_they_were_taken():
    overloaded = pn.case9()
    overloaded.load[["p_mw", "q_mvar"]] *= 3.0
    for allowed in (10, 200):
        error = failure(overloaded, algorithm="nr_damped", max_iteration=allowed)
        assert error.iterations < 10
        assert f"after {error.iterations} Newton steps no fraction of the next one brings the mismatch down" in str(error)
    assert "within 2 Newton steps" in str(failure(overloaded, algorithm="nr_damped", max_iteration=2))
    # a run whose numbers overflow did not converge either
    for algorithm in ("fdxb", "fdbx"):
        errors = [failure(overloaded, algorithm=algorithm, max_iteration=allowed) for allowed in (30, 1000)]
        assert np.isfinite(errors[0].mismatch_pu) and errors[1].mismatch_pu == float("inf")
        assert errors[1].iterations < 1000 and "diverged" in str(errors[1])
    level = failure(overloaded, init="continuation").level
    assert 0.5 < level < 1.0
    overloaded.load[["p_mw", "q_mvar"]] *= level
    perunit.runpp(overloaded, init="continuation")


def test_what_step_control_solves_is_said():
    # one step is not enough for anything, which says nothing about the data
    net = pn.case118()
    error = failure(net, max_iteration=1)
    assert 'with step control it is solved: algorithm="nr_damped", max_iteration=10' in str(error) and error.buses == ()
    perunit.runpp(net, algorithm="nr_damped", max_iteration=10)
    # with limits that leave no solution, the network without them
    net = pn.case9()
    net.load[["p_mw", "q_mvar"]] *= 1.9
    perunit.runpp(net)
    net.gen[["min_q_mvar", "max_q_mvar"]] = [-1.0, 1.0]
    for limits in (True, "pandapower"):
        error = failure(net, enforce_q_lims=limits)
        assert "with the limits of the generators left out it has a solution" in str(error) and error.buses == ()


def beside_each_other(*feeders, apart):
    """Lines with a load and maybe a generator at the end of each: from one busbar, or each from a grid of its own.
    Returns the network and the buses at the ends."""
    net = pp.create_empty_network(sn_mva=1.0)
    ends = []
    for vn_kv, km, (r, x), p_mw, generator in feeders:
        if apart or not ends:
            grid = pp.create_bus(net, vn_kv)
            pp.create_ext_grid(net, grid)
        end = pp.create_bus(net, vn_kv)
        pp.create_line_from_parameters(net, grid, end, km, r, x, 0.0, 1.0)
        pp.create_load(net, end, p_mw)
        if generator is not None:
            vm_pu, most_mvar = generator
            pp.create_gen(net, end, 0.0, vm_pu=vm_pu, min_q_mvar=-most_mvar, max_q_mvar=most_mvar)
        ends.append(end)
    return net, ends


@pytest.mark.parametrize("apart", [False, True])
def test_of_several_feeders_the_one_that_is_not_solved_is_named(apart):
    """Beside it was the bus with the largest mismatch at the start, which was that with the largest load."""
    # 20 kV * 20 kV / (2 (|z| + r)) are 13.42 MW at the end of 30 km, and 80.5 at the end of 5
    r_and_x = (0.125, 0.35)
    for loads, unsolved in (((13.4, 13.5, 13.4), 1), ((13.44, 13.4), 0), ((8.0, 13.3, 13.4, 14.0), 3)):
        feeders = [(20.0, 30.0, r_and_x, p_mw, None) for p_mw in loads]
        net, ends = beside_each_other(*feeders, (20.0, 5.0, r_and_x, 70.0, None), apart=apart)
        for options in ({}, {"enforce_q_lims": True}, {"algorithm": "nr_damped"}, {"init": "continuation"}):
            error = failure(net, **options)
            assert error.buses == (ends[unsolved],), options
            assert f"look at bus {ends[unsolved]} first" in str(error)
        net.load.loc[unsolved, "p_mw"] = 13.0
        perunit.runpp(net, algorithm="nr_damped", max_iteration=40)


@pytest.mark.parametrize("apart", [False, True])
def test_limits_that_leave_one_part_of_a_network_without_a_solution_are_said_to(apart):
    """A feeder that is solved with its generator at a limit has no solution with the voltage held, and so the network has
    none with all limits left out. It is the other one that they leave without."""
    weak = (0.4, 1.0, (0.642, 0.083), 0.02, (1.05, 0.03))
    alone, _ = beside_each_other(weak, apart=apart)
    failure(alone)
    perunit.runpp(alone, enforce_q_lims=True)
    assert alone.res_bus.vm_pu.tolist() == pytest.approx([1.0, 0.9195], abs=1e-4)
    assert alone.res_gen.q_mvar[0] == pytest.approx(0.03, abs=1e-6)
    # 16 MW with 1 Mvar of support, where 14.1 is the most; with all that holds the voltage it is solved
    long = (20.0, 30.0, (0.125, 0.35), 16.0, (1.0, 1.0))
    # with 40 of them 0.24 ohm at 0.4 kV
    if not apart:
        long = (0.4, 1.0, (0.09, 0.25), 0.27, (1.0, 0.01))
    alone, _ = beside_each_other(long, apart=apart)
    error = failure(alone, enforce_q_lims=True)
    assert "; with the limits of the generators left out it has a solution" in str(error) and error.buses == ()
    for feeders, at in (((weak, long), 1), ((long, weak), 0), ((weak, long, weak), 1)):
        net, ends = beside_each_other(*feeders, apart=apart)
        error = failure(net, enforce_q_lims=True)
        said = f"; the part of the network with bus {ends[at]} is not solved: with the limits of the generators left out it has a solution"
        assert said in str(error) and error.buses == (ends[at],)
        # the limits of a part that is solved are not the reason
        net.gen = net.gen.drop(at)
        error = failure(net, enforce_q_lims=True)
        assert "limits" not in str(error) and error.buses == (ends[at],)


def stiff_feeder(p_mw, generator=None, r=0.5):
    """1 km of 20 kV, of which the reactance counts. Without a generator it brings 36.2 MW, `U^2 / (2 (|z| + r))`; with one
    that holds the nominal voltage 71.7 MW, `U^2 / |z| - U^2 r / |z|^2`."""
    return 20.0, 1.0, (r, 5.0), p_mw, generator


LEFT_OUT = "with the limits of the generators left out it has a solution"


@pytest.mark.parametrize("apart", [False, True])
def test_of_several_parts_without_a_solution_it_is_the_one_that_nothing_solves(apart):
    """It was the one that comes first, and what was said of it did not help the other one."""
    without_limits, never = stiff_feeder(50.0, (1.0, 1.0)), stiff_feeder(60.0)
    for feeders, at in (((without_limits, never), 1), ((never, without_limits), 0), ((without_limits, never, without_limits), 1)):
        net, ends = beside_each_other(*feeders, apart=apart)
        for limits in (True, False, "pandapower"):
            error = failure(net, enforce_q_lims=limits)
            assert error.buses == (ends[at],) and f"look at bus {ends[at]} first" in str(error), limits
        # with a load that the line can bring it is the other one
        net.load.loc[at, "p_mw"] = 30.0
        error = failure(net, enforce_q_lims=True)
        assert LEFT_OUT in str(error) and error.buses in [(end,) for end in ends if end != ends[at]]
        perunit.runpp(net)
    # more steps would solve the first one
    net, ends = beside_each_other(stiff_feeder(30.0), never, apart=apart)
    for limits in (True, False):
        error = failure(net, enforce_q_lims=limits, max_iteration=1)
        assert error.buses == (ends[1],) and "solved: " not in str(error), limits
    # and of two that need more steps it is the one that needs the most
    net, ends = beside_each_other(stiff_feeder(36.1995), stiff_feeder(30.0), apart=apart)
    error = failure(net, enforce_q_lims=True, max_iteration=1)
    steps = int(re.search(rf"with bus {ends[0]} is not solved: with more steps it is solved: max_iteration=(\d+)$", str(error))[1])
    assert steps > 10
    perunit.runpp(net, enforce_q_lims=True, max_iteration=steps)


def test_what_is_said_of_a_part_does_not_depend_on_what_is_beside_it():
    """The solution without the limits has 1 p.u. at bus 1 and 41 degrees across the line. 127 MW of an impedance beside it
    turn the voltage at bus 2 by more than 90 degrees at the start, and were held against bus 1."""
    first = stiff_feeder(50.0, (1.0, 1.0))
    for p_mw, impedance in ((1.0, 0.0), (127.0, 100.0)):
        net, ends = beside_each_other(first, stiff_feeder(p_mw), apart=False)
        net.load.loc[1, ["const_z_p_percent", "const_z_q_percent"]] = impedance
        for limits in (True, "pandapower"):
            error = failure(net, enforce_q_lims=limits)
            assert f"; the part of the network with bus 1 is not solved: {LEFT_OUT}" in str(error) and error.buses == (1,)
        perunit.runpp(net)
        assert net.res_bus.vm_pu[1] == pytest.approx(1.0) and net.res_bus.va_degree[1] == pytest.approx(-41.0, abs=0.1)
        # by hand for the impedance: 1 / |1 + z p / U^2|
        assert impedance == 0.0 or net.res_bus.vm_pu[2] == pytest.approx(1 / abs(1 + complex(0.5, 5.0) * 127.0 / 400.0))


def test_in_pandapowers_way_the_part_that_is_not_solved_is_named():
    """A generator at the end of a line that cannot bring 3 MW at its setpoint gives up the voltage at its limit. What was
    looked at were all voltages held, where it is that line that does not fit."""
    solved, not_solved = stiff_feeder(3.0, (1.1, 1.0), r=20.0), stiff_feeder(50.0, (1.0, 1.0))
    alone, _ = beside_each_other(solved, apart=False)
    perunit.runpp(alone, enforce_q_lims="pandapower")
    for feeders, at in (((solved, not_solved), 1), ((not_solved, solved), 0)):
        net, ends = beside_each_other(*feeders, apart=False)
        error = failure(net, enforce_q_lims="pandapower")
        said = f"; the part of the network with bus {ends[at]} is not solved: {LEFT_OUT}"
        assert said in str(error) and error.buses == (ends[at],)


def test_static_generators_keep_their_limits_when_those_of_the_others_are_left_out():
    """60 Mvar cannot be drawn through 10 ohm at 20 kV, but 1 Mvar can, which the static generator is limited to."""
    net, _ = beside_each_other(stiff_feeder(45.0, (1.0, 1.0)), apart=False)
    far = pp.create_bus(net, 20.0)
    pp.create_line_from_parameters(net, 1, far, 1.0, 0.5, 5.0, 0.0, 1.0)
    pp.create_sgen(net, far, 1.0, q_mvar=-60.0, min_q_mvar=-1.0, max_q_mvar=1.0)
    but_not = "the limits of the generators that hold a voltage left out, but not those of static generators, it has a solution"
    for limits in (True, "pandapower"):
        assert f"; with {but_not}" in str(failure(net, enforce_q_lims=limits))
    failure(net)
    # which is so
    net.gen[["min_q_mvar", "max_q_mvar"]] = np.nan
    perunit.runpp(net, enforce_q_lims=True)
    assert net.res_sgen.q_mvar[0] == -1.0
    # limits that do not bind are none to tell of
    net.gen[["min_q_mvar", "max_q_mvar"]] = [-1.0, 1.0]
    net.sgen["q_mvar"] = 0.5
    assert f"; {LEFT_OUT}" in str(failure(net, enforce_q_lims=True))
    perunit.runpp(net)


@pytest.mark.parametrize("largest_mvar", [None, 5.0, 2.0])
def test_what_only_raising_the_injections_solves_is_solved_with_reactive_limits_too(largest_mvar):
    """2 kW of a constant current behind 400 km of cable: Newton's method takes its voltage to nothing from every start, with
    step control too. A generator has another feeder for itself, where 2.42 Mvar hold its voltage."""
    net = pp.create_empty_network(sn_mva=1.0)
    grid, end = pp.create_buses(net, 2, 20.0)
    pp.create_ext_grid(net, grid)
    cable = dict(r_ohm_per_km=0.125, x_ohm_per_km=0.11, max_i_ka=0.3)
    pp.create_line_from_parameters(net, grid, end, 400.0, c_nf_per_km=300.0, **cable)
    pp.create_load(net, end, 0.002, 0.0004, const_i_p_percent=100.0, const_i_q_percent=100.0)
    if largest_mvar is not None:
        near = pp.create_bus(net, 20.0)
        pp.create_line_from_parameters(net, grid, near, 5.0, c_nf_per_km=300.0, **cable)
        pp.create_gen(net, near, 1.0, vm_pu=1.005, min_q_mvar=-largest_mvar, max_q_mvar=largest_mvar)
    # by hand, the current in phase with the voltage: U2 (y + yc) = y U1 - I
    z, yc = complex(0.125, 0.11), 1j * math.pi * 50.0 * 300e-9 * 400.0 * 400.0
    v = 1 / (1 + z * yc)
    for _ in range(200):
        v = (1 - z * complex(0.002, -0.0004) * v / abs(v)) / (1 + z * yc)
    perunit.runpp(net, enforce_q_lims=True)
    assert net.res_bus.vm_pu[end] == pytest.approx(abs(v), abs=1e-9) and abs(v) == pytest.approx(1.0438, abs=1e-4)
    if largest_mvar == 5.0:
        assert net.res_gen.q_mvar[0] == pytest.approx(2.425, abs=1e-3) and net.res_gen.vm_pu[0] == 1.005
    if largest_mvar == 2.0:
        assert net.res_gen.q_mvar[0] == pytest.approx(2.0, abs=1e-8) and 1.0 < net.res_gen.vm_pu[0] < 1.005

    # pandapower's way does not look for it. The limits have nothing to do with it, but the way that is told goes with them.
    raised = "with the injections raised step by step it is solved: "
    error = failure(net, enforce_q_lims="pandapower")
    assert f"; {raised}enforce_q_lims=True, max_iteration=10" in str(error) and error.buses == (end,)
    assert f'; {raised}init="continuation", algorithm="nr", max_iteration=10' in str(failure(net))
    perunit.runpp(net, init="continuation", algorithm="nr", max_iteration=10)
    if largest_mvar is None:
        return
    # which is not to be told where the cable hangs behind the generator
    net.line.loc[0, "from_bus"] = near
    error = str(failure(net, enforce_q_lims="pandapower"))
    assert "; with the injections raised step by step and the limits of the generators left out it has a solution" in error


def cable_with_little_load(net, km):
    """2 kW of a constant current behind 20-kV cable of its own grid. Behind 276 km it takes step control to solve, behind
    400 km a continuation. Returns the bus at the end."""
    grid, end = pp.create_buses(net, 2, 20.0)
    pp.create_ext_grid(net, grid)
    pp.create_line_from_parameters(net, grid, end, km, 0.125, 0.11, 300.0, 1.0)
    pp.create_load(net, end, 0.002, 0.0004, const_i_p_percent=100.0, const_i_q_percent=100.0)
    return end


def loaded_transformer(net):
    """90 MW behind a transformer of 40 MVA, on a grid of its own, which Newton's method solves in a few steps."""
    grid, end = pp.create_bus(net, 110.0), pp.create_bus(net, 20.0)
    pp.create_ext_grid(net, grid)
    pp.create_transformer_from_parameters(net, grid, end, 40.0, 110.0, 20.0, 0.4, 10.0, 20.0, 0.1)
    pp.create_load(net, end, 90.0)
    return end


@pytest.mark.parametrize("cable_first", [False, True])
def test_networks_beside_each_other_do_not_share_the_steps_of_step_control(cable_first):
    """Together they got no further with it, though each of them does alone, and the transformer was named besides."""
    net = pp.create_empty_network(sn_mva=1.0)
    if cable_first:
        end, other = cable_with_little_load(net, 276.0), loaded_transformer(net)
    else:
        other, end = loaded_transformer(net), cable_with_little_load(net, 276.0)
    alone = [pp.create_empty_network(sn_mva=1.0) for _ in range(2)]
    ends = cable_with_little_load(alone[0], 276.0), loaded_transformer(alone[1])
    for one in alone:
        perunit.runpp(one, algorithm="nr_damped", max_iteration=40)
    for init, begin in (("dc", ""), ("flat", 'init="flat", ')):
        error = failure(net, init=init)
        said = re.search(rf"; the part of the network with bus {end} is not solved: with step control it is solved: {begin}(.*)$", str(error))
        assert error.buses == (end,) and said[1] == 'algorithm="nr_damped", max_iteration=10'
        perunit.runpp(net, init=init, algorithm="nr_damped", max_iteration=10)
        for at, one, its in ((end, alone[0], ends[0]), (other, alone[1], ends[1])):
            assert net.res_bus.vm_pu[at] == pytest.approx(one.res_bus.vm_pu[its], abs=1e-9)


def test_a_solution_beside_the_part_that_is_not_solved_is_not_held_against_it():
    """What feeds in at the end of a line with 100 degrees across it is solved by itself. A continuation solves the cable, at
    voltages at which a network is operated, and it was said to end at others."""
    net = pp.create_empty_network(sn_mva=1.0)
    end = cable_with_little_load(net, 400.0)
    grid, far = pp.create_buses(net, 2, 20.0)
    pp.create_ext_grid(net, grid)
    pp.create_line_from_parameters(net, grid, far, 1.0, 10.0, 1.0, 0.0, 1.0)
    z, turned = complex(10.0, 1.0), complex(math.cos(math.radians(100.0)), math.sin(math.radians(100.0)))
    pp.create_gen(net, far, (400.0 * turned * ((turned - 1) / z).conjugate()).real)
    error = failure(net)
    way = 'with the injections raised step by step it is solved: init="continuation", algorithm="nr", max_iteration=10'
    assert error.buses == (end,) and f"look at bus {end} first" in str(error) and str(error).endswith(f"; {way}")
    with pytest.warns(UserWarning, match=r"^line\[1\]: the voltages at the two ends are more than 90 degrees apart"):
        perunit.runpp(net, init="continuation", algorithm="nr", max_iteration=10)
    assert net.res_bus.va_degree[far] == pytest.approx(100.0) and net.res_bus.vm_pu[end] == pytest.approx(1.0438, abs=1e-4)


def test_of_what_is_only_open_ends_at_a_grid_it_is_the_bus_of_that_grid():
    """100 km of cable that are open at bus 1, and the winding of a transformer that is alone at the grid. Named was the bus
    beyond the open switch, which another grid feeds."""
    cable = pp.create_empty_network(sn_mva=1.0)
    grid, beyond, other = pp.create_buses(cable, 3, 20.0)
    line = pp.create_line_from_parameters(cable, grid, beyond, 100.0, 0.2, 0.12, 300.0, 1.0)
    pp.create_switch(cable, beyond, line, "l", closed=False)
    transformer = pp.create_empty_network(sn_mva=1.0)
    beyond_hv, at_grid, lv, _ = [pp.create_bus(transformer, vn_kv) for vn_kv in (110.0, 20.0, 10.0, 110.0)]
    pp.create_transformer3w_from_parameters(
        transformer, beyond_hv, at_grid, lv, 110.0, 20.0, 10.0, 40.0, 25.0, 15.0, 10.0, 10.0, 10.0, 0.3, 0.3, 0.3, 40.0, 30.0
    )
    for bus in (beyond_hv, lv):
        pp.create_switch(transformer, bus, 0, "t3", closed=False)
    for net, at, name in ((cable, grid, f"open end of line[{line}]"), (transformer, at_grid, "star point of trafo3w[0]")):
        far = net.bus.index[-1]
        pp.create_ext_grid(net, at)
        pp.create_ext_grid(net, far)
        pp.create_line_from_parameters(net, far, 1 - at, 1.0, 0.2, 0.3, 0.0, 1.0)
        pp.create_load(net, 1 - at, 0.1)
        error = failure(net, max_iteration=1)
        assert f"the part of the network with the {name} is not solved" in str(error) and error.buses == (at,)
        perunit.runpp(net)


def test_what_every_part_solves_by_itself_is_the_solution_whatever_the_tolerance():
    """10 MVA are more than is missing at the end of the cable to begin with. It left that for 1e38 while the other one was
    iterated, and the network was refused."""
    net, (end,) = beside_each_other(stiff_feeder(34.0), apart=True)
    far = cable_with_little_load(net, 446.0)
    perunit.runpp(net, algorithm="fdbx", tolerance_mva=10.0)
    assert net.res_bus.vm_pu[[far, end]].to_numpy() == pytest.approx([1.0, 0.858], abs=1e-3)


def test_a_continuation_begins_in_every_part_where_that_one_can():
    """80 MW that a shunt of 100 MW needs beside what a line brings: without them it has no solution, so there is nothing to
    raise the injections from. The cable beside it needs just that."""
    net = pp.create_empty_network(sn_mva=1.0)
    grid, held = pp.create_buses(net, 2, 20.0)
    pp.create_ext_grid(net, grid)
    pp.create_line_from_parameters(net, grid, held, 25.0, 0.0, 0.4, 0.0, 1.0)
    pp.create_shunt(net, held, p_mw=100.0, q_mvar=0.0)
    pp.create_gen(net, held, 80.0)
    end = cable_with_little_load(net, 400.0)
    perunit.runpp(net, init="continuation")
    assert net.res_ext_grid.p_mw[0] == pytest.approx(20.0, abs=1e-6)
    assert net.res_bus.vm_pu[end] == pytest.approx(1.0438, abs=1e-4)
    # one that is solved up to some level, and one at none
    net.gen["p_mw"] = 0.0
    error = failure(net, init="continuation")
    assert math.isnan(error.level) and error.buses == (held,)
    net.gen["p_mw"], net.load["p_mw"] = 80.0, 200.0
    error = failure(net, init="continuation")
    assert 0.0 < error.level < 1.0 and error.buses == (end,)
    # of both it is the one at none, however much is missing at the other
    net.gen["p_mw"] = 0.0
    error = failure(net, init="continuation")
    assert math.isnan(error.level) and error.buses == (held,)


def test_of_a_continuation_it_is_the_part_that_it_solves_the_smallest_share_of():
    """The share was that of this one, and the bus that of the one where the most is missing."""
    # 36.2 MW at the end of 1 km, and 1.81 at the end of 20
    near, far = stiff_feeder(60.0), (20.0, 20.0, (0.5, 5.0), 3.6, None)
    for feeders, at in (((near, far), 1), ((far, near), 0)):
        net, ends = beside_each_other(*feeders, apart=False)
        error = failure(net, init="continuation")
        assert error.buses == (ends[at],) and error.level == pytest.approx(1.81 / 3.6, abs=1e-3)
        net.load.loc[at, "p_mw"] = 1.8
        error = failure(net, init="continuation")
        assert error.buses == (ends[1 - at],) and error.level == pytest.approx(36.2 / 60.0, abs=1e-3)


def test_another_way_than_a_continuation_is_recommended_without_it():
    """100 MW go to a load of 82.57 MW over 0.6 + j1 ohm at 20 kV, and what is left over is lost there. Of half of both only a
    quarter as much is lost, and what is left over then is more than the 2.7 MW that the line of 150 ohm to the grid takes."""
    net = pp.create_empty_network(sn_mva=1.0)
    grid, load, generator = pp.create_buses(net, 3, 20.0)
    pp.create_ext_grid(net, grid)
    pp.create_line_from_parameters(net, grid, load, 1.0, 0.0, 150.0, 0.0, 1.0)
    pp.create_line_from_parameters(net, load, generator, 1.0, 0.6, 1.0, 0.0, 1.0)
    pp.create_gen(net, load, 0.0)
    pp.create_gen(net, generator, 100.0)
    pp.create_load(net, load, 82.57)
    error = failure(net, init="continuation")
    assert 0.0 < error.level < 0.5
    # the continuation would be the same one again
    assert str(error).endswith('; with step control it is solved: init="dc", algorithm="nr_damped", max_iteration=10')
    perunit.runpp(net, init="dc", algorithm="nr_damped", max_iteration=10)
    assert net.res_line.p_from_mw[1] + net.res_line.p_to_mw[1] == pytest.approx(100.0 - 82.57, abs=2.7)


@pytest.mark.parametrize("limits", [False, True, "pandapower"])
def test_the_bus_to_look_at_is_in_the_part_that_is_not_solved(limits):
    """100 km of cable that are open at bus 2, which another grid feeds, and a transformer with three windings at a grid. More
    is missing at the open end and at the star point than at a bus, and these had the labels of bus 2 and of that grid."""
    net = pp.create_empty_network(sn_mva=1.0)
    grid, loaded, beyond, other = pp.create_buses(net, 4, 20.0)
    for at in (grid, other):
        pp.create_ext_grid(net, at)
    pp.create_line_from_parameters(net, grid, loaded, 1.0, 0.2, 0.3, 0.0, 1.0)
    pp.create_line_from_parameters(net, other, beyond, 1.0, 0.2, 0.3, 0.0, 1.0)
    cable = pp.create_line_from_parameters(net, loaded, beyond, 100.0, 0.2, 0.12, 300.0, 1.0)
    pp.create_switch(net, beyond, cable, "l", closed=False)
    pp.create_load(net, loaded, 5.0)
    error = failure(net, enforce_q_lims=limits, max_iteration=1)
    assert f"the part of the network with the open end of line[{cable}] is not solved" in str(error) and error.buses == (loaded,)
    perunit.runpp(net, enforce_q_lims=limits)

    net = pp.create_empty_network(sn_mva=1.0)
    grid, mv, lv, beside = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 10.0, 110.0)]
    pp.create_ext_grid(net, grid)
    pp.create_transformer3w_from_parameters(net, grid, mv, lv, 110.0, 20.0, 10.0, 40.0, 25.0, 15.0, 10.0, 10.0, 10.0, 0.3, 0.3, 0.3, 0.0, 0.0)
    pp.create_load(net, mv, 50.0)
    pp.create_load(net, lv, 30.0)
    pp.create_line_from_parameters(net, grid, beside, 1.0, 0.1, 0.4, 0.0, 1.0)
    error = failure(net, enforce_q_lims=limits, max_iteration=1)
    assert "the part of the network with the star point of trafo3w[0] is not solved" in str(error) and error.buses == (mv,)
    perunit.runpp(net, enforce_q_lims=limits)


@pytest.mark.parametrize("limits", [False, True, "pandapower"])
def test_a_part_whose_numbers_overflow_at_the_start_is_named(limits):
    """It was the other one, which more steps solve. How many it took is not to be taken from one that is solved."""
    needs_steps, too_much = stiff_feeder(30.0), stiff_feeder(0.0)
    for feeders, at in (((needs_steps, too_much), 1), ((too_much, needs_steps), 0)):
        net, ends = beside_each_other(*feeders, apart=False)
        net.load.loc[at, "q_mvar"] = 1.7e308
        pp.create_load(net, ends[at], 0.0, 1.7e308, const_i_q_percent=100.0)
        for steps in (2, 10):
            error = failure(net, enforce_q_lims=limits, max_iteration=steps)
            assert str(error).endswith(f"; look at bus {ends[at]} first, where the mismatch overflows at the start already")
            assert (error.buses, error.iterations, error.mismatch_pu) == ((ends[at],), 0, math.inf)


@pytest.mark.parametrize("p_mw, q_mvar", [(1.7e308, 0.0), (0.0, 1.7e308)])
def test_a_load_beyond_all_measure_is_named_and_not_the_one_behind_it(p_mw, q_mvar):
    """What overflows is the first step, or the angles to begin with. The other one was named, or none, or the start."""
    net, (end,) = beside_each_other(stiff_feeder(p_mw), apart=True)
    net.load["q_mvar"] = q_mvar
    behind = pp.create_bus(net, 20.0)
    pp.create_line_from_parameters(net, end, behind, 1.0, 0.5, 2.0, 0.0, 1.0)
    pp.create_load(net, behind, 1.0)
    ways = [{"algorithm": algorithm} for algorithm in ("nr", "nr_damped", "fdxb", "fdbx")]
    ways += [{"enforce_q_lims": True}, {"enforce_q_lims": "pandapower"}, {"init": "flat"}, {"init": "continuation"}]
    for options in ways:
        error = failure(net, **options)
        assert error.buses == (end,) and "at the start" not in str(error), options


@pytest.mark.parametrize("algorithm", ["nr", "nr_damped", "fdxb", "fdbx"])
def test_the_part_that_an_algorithm_does_not_solve_is_named(algorithm):
    """The bus with the largest load is in a part that is solved, wherever it stands."""
    for order in (1, -1):
        loads = [30.0, 40.0, 35.0][::order]
        feeders = [stiff_feeder(p_mw, r=2.0 if p_mw == 35.0 else 0.5) for p_mw in loads]
        # 5.385 ohm bring 27.1 MW, `U^2 / (2 (|z| + r))`, and 5.025 ohm 36.2, or 40.4 with 5 Mvar fed in at the end
        net, ends = beside_each_other(*feeders, apart=False)
        net.load.loc[loads.index(40.0), "q_mvar"] = -5.0
        error = failure(net, algorithm=algorithm, max_iteration=100)
        assert error.buses == (ends[loads.index(35.0)],), loads
        net.load.loc[loads.index(35.0), "p_mw"] = 25.0
        perunit.runpp(net, algorithm=algorithm, max_iteration=100)


def test_pandapowers_way_refers_to_the_other_one_where_a_voltage_cannot_be_held():
    """1.1 p.u. at the end of 0.3 + j0.05 ohm at 0.4 kV takes 49 kW fed in there, `(U2^2 r - U1 U2 |z|) / |z|^2`, whatever the
    reactive power, and there is a load of 39.7 kW. With the 30 kvar that there are it is supplied at 0.927 p.u."""
    net, ends = beside_each_other((0.4, 1.0, (0.3, 0.05), 0.0397, (1.1, 0.03)), stiff_feeder(1.0), apart=True)
    hint = "; enforce_q_lims=True may find a solution all the same"
    error = failure(net, enforce_q_lims="pandapower")
    assert error.buses == (ends[0],) and hint in str(error)
    assert hint not in str(failure(net))
    perunit.runpp(net, enforce_q_lims=True)
    v = net.res_bus.vm_pu[ends[0]]
    # by hand: |U2|^2 + z* s, with what the machine and the load make of it, is as large as U1 U2
    assert abs(v * v + complex(0.3, -0.05) / 0.16 * complex(0.0397, -0.03)) == pytest.approx(v, abs=1e-6)
    assert v == pytest.approx(0.9271, abs=1e-4)


def test_step_control_is_recommended_whether_limits_are_enforced_or_not_if_there_are_none():
    net = pn.case118()
    # with limits it cannot be told which of the two it is
    for limits in (True, "pandapower"):
        error = str(failure(net, max_iteration=1, enforce_q_lims=limits))
        assert "; with more steps and the limits of the generators left out it has a solution" in error
        perunit.runpp(net, max_iteration=10, enforce_q_lims=limits)
    net.gen[["min_q_mvar", "max_q_mvar"]] = np.nan
    assert 'with step control it is solved: algorithm="nr_damped", max_iteration=10' in str(failure(net, max_iteration=1))
    # which goes without limits only; pandapower's way has none
    said = "with step control it is solved: enforce_q_lims=True, max_iteration=10"
    assert said in str(failure(net, max_iteration=1, enforce_q_lims="pandapower"))
    # the search for the state of the machines controls the steps by itself
    assert "; with more steps it is solved: max_iteration=10" in str(failure(net, max_iteration=1, enforce_q_lims=True))
    perunit.runpp(net, max_iteration=10, enforce_q_lims=True)


def test_of_two_reasons_in_two_parts_of_a_network_one_is_told():
    """An impedance as good as zero says nothing of a load that is too large for a line elsewhere."""
    net = with_a_joint(1e-9, 110.0)
    grid, end = pp.create_buses(net, 2, 20.0)
    pp.create_ext_grid(net, grid)
    pp.create_line_from_parameters(net, grid, end, 30.0, 0.125, 0.35, 0.0, 1.0)
    load = pp.create_load(net, end, 20.0)
    error = failure(net)
    assert error.buses == (end,) and f"look at bus {end} first" in str(error) and "as good as zero" not in str(error)
    net.load.loc[load, "p_mw"] = 10.0
    for limits in (False, True):
        error = failure(net, enforce_q_lims=limits)
        assert set(error.buses) <= {20, 30} and "the impedance of line[2] is as good as zero" in str(error)


def test_a_way_to_a_state_at_which_no_network_is_operated_is_not_recommended():
    # a bus of 1 kV behind a transformer to 0.4 kV
    net = pp.create_empty_network(sn_mva=1.0)
    pp.create_bus(net, 20.0)
    pp.create_bus(net, 1.0)
    pp.create_bus(net, 20.0)
    pp.create_ext_grid(net, 2)
    pp.create_line_from_parameters(net, 2, 0, 1.0, r_ohm_per_km=0.125, x_ohm_per_km=0.11, c_nf_per_km=0.0, max_i_ka=1.0)
    pp.create_transformer(net, 0, 1, "0.4 MVA 20/0.4 kV")
    pp.create_load(net, 1, 0.1)
    pp.create_gen(net, 0, 0.0, min_q_mvar=-1.0, max_q_mvar=1.0)
    left_out = "; with step control and the limits of the generators left out it ends"
    for limits, said in ((False, "; with step control it ends"), ("pandapower", left_out)):
        error = failure(net, max_iteration=1, enforce_q_lims=limits)
        assert f"{said} at a solution at which no network is operated" in str(error) and "nr_damped" not in str(error)
    # with a few steps the search for the state of the machines goes on to that solution, and says what it is
    with pytest.warns(UserWarning, match="at bus 1 the voltage is below half the nominal one"):
        perunit.runpp(net, max_iteration=3, enforce_q_lims=True)
    # no limit is enforced at the bus of an external grid
    net.gen["bus"] = 2
    assert "; with step control it ends at a solution" in str(failure(net, max_iteration=1, enforce_q_lims="pandapower"))


def test_a_network_that_is_not_solved_without_injections_has_no_level():
    # 100 MW of a shunt at a voltage that is held, behind a line that brings
    # 20 kV * 20 kV / 10 ohm = 40 MW at most
    net = pp.create_empty_network(sn_mva=1.0)
    pp.create_buses(net, 2, 20.0)
    pp.create_ext_grid(net, 0)
    pp.create_line_from_parameters(net, 0, 1, 25.0, r_ohm_per_km=0.0, x_ohm_per_km=0.4, c_nf_per_km=0.0, max_i_ka=1.0)
    pp.create_shunt(net, 1, p_mw=100.0, q_mvar=0.0)
    pp.create_gen(net, 1, 0.0)
    error = failure(net, init="continuation")
    assert "has nothing to begin with, neither the network without any injections nor" in str(error) and math.isnan(error.level)
    # with 80 MW from the generator there is a solution, and it is found
    net.gen["p_mw"] = 80.0
    perunit.runpp(net, init="continuation")
    assert net.res_ext_grid.p_mw[0] == pytest.approx(20.0, abs=1e-6)


def test_an_impedance_as_good_as_zero_is_named():
    net = pp.create_empty_network(sn_mva=1.0)
    for label in (10, 20, 30, 40):
        pp.create_bus(net, 380.0, index=label)
    pp.create_ext_grid(net, 10)
    line = dict(r_ohm_per_km=0.03, x_ohm_per_km=0.3, c_nf_per_km=12.0, max_i_ka=2.0)
    pp.create_line_from_parameters(net, 10, 20, 40.0, **line)
    pp.create_switch(net, 20, 30, "b", z_ohm=1e-9)
    pp.create_line_from_parameters(net, 30, 40, 30.0, **line)
    pp.create_load(net, 40, 500.0, 100.0)
    error = failure(net)
    assert error.buses[0] in (20, 30)
    # 380 kV * 380 kV / 1e-9 ohm are 1.4e14 MVA, each way, to 16 digits
    assert "the impedance of switch[0] is as good as zero" in str(error) and "z_ohm = 0" in str(error)
    assert re.search(r"leaves up to 0\.\d+ MVA of the power at its buses to rounding", str(error))
    assert "raise tolerance_mva above that" in str(error)
    net.switch["z_ohm"] = 0.0
    perunit.runpp(net)
    net.switch["z_ohm"] = 1e-9
    perunit.runpp(net, tolerance_mva=1.0)
    # where the load is what is wrong it is named, and the impedance besides if the tolerance is below its rounding
    net.load["p_mw"] *= 1000.0
    for tolerance_mva, named in ((1e-8, True), (1.0, False)):
        error = failure(net, tolerance_mva=tolerance_mva)
        assert error.buses[0] == 40 and "look at bus 40 first" in str(error)
        assert ("; besides, the impedance of switch[0] is as good as zero" in str(error)) == named
        assert (set(error.buses) & {20, 30} != set()) == named


def with_a_joint(x_ohm, vn_kv):
    """A grid, 5 km of line, a joint of ``x_ohm`` or for none a closed switch, 3 km of line, a load."""
    net = pp.create_empty_network(sn_mva=1.0)
    for label in (10, 20, 30, 40):
        pp.create_bus(net, vn_kv, index=label)
    pp.create_ext_grid(net, 10, s_sc_max_mva=1000.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    earth = dict(c_nf_per_km=0.0, c0_nf_per_km=0.0, max_i_ka=1.0)
    for ends, km in (((10, 20), 5.0), ((30, 40), 3.0)):
        line = dict(r_ohm_per_km=0.1, x_ohm_per_km=0.4, r0_ohm_per_km=0.3, x0_ohm_per_km=1.2)
        pp.create_line_from_parameters(net, *ends, km, **line, **earth)
    if x_ohm is None:
        pp.create_switch(net, 20, 30, "b")
    else:
        joint = dict(r_ohm_per_km=0.0, x_ohm_per_km=x_ohm, r0_ohm_per_km=0.0, x0_ohm_per_km=x_ohm)
        pp.create_line_from_parameters(net, 20, 30, 1.0, **joint, **earth)
    pp.create_load(net, 40, {110.0: 10.0, 10.0: 1.0, 0.4: 0.02}[vn_kv])
    return net


@pytest.mark.parametrize("ohm", [1e-10, 1e-13, 1e-15, 1e-18, 1e-30, 1e-100])
@pytest.mark.parametrize("fault", ["3ph", "1ph", "2ph", "2ph-g"])
def test_an_impedance_as_good_as_zero_is_nothing_to_a_fault_in_another_part_of_the_network(ohm, fault):
    """However small it is: from about 1e-15 ohm on the matrix as a whole is singular. A fault that sees it is refused, and
    the message says where it is; one in a part of the network without it is calculated as if that other part were sound."""

    def two_parts(joint):
        net = pp.create_empty_network(sn_mva=1.0)
        here, there, a, b, c = pp.create_buses(net, 5, 110.0)
        for bus in (here, a):
            pp.create_ext_grid(net, bus, s_sc_max_mva=1000.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
        for ends, km, z in (((here, there), 10.0, (0.1, 0.4)), ((b, c), 10.0, (0.1, 0.4)), ((a, b), 1.0, (0.1 * joint, joint))):
            zero = dict(r0_ohm_per_km=3.0 * z[0], x0_ohm_per_km=3.0 * z[1], c0_nf_per_km=0.0, max_i_ka=1.0)
            pp.create_line_from_parameters(net, *ends, km, *z, 0.0, **zero)
        return net

    options = dict(fault=fault, branch_results=True)
    if fault == "3ph":
        options |= dict(ip=True, ith=True, tk_s=1.0, ib=True, tmin_s=0.1)
    net, sound = two_parts(ohm), two_parts(4.0)
    for each in (net, sound):
        perunit.calc_sc(each, bus=1, **options)
    for table in ("res_bus_sc", "res_ext_grid_sc", "res_line_sc"):
        found, expected = net[table], sound[table]
        assert len(found) == len(expected) and np.allclose(found, expected, rtol=1e-12, atol=1e-12, equal_nan=True), table
    if ohm > 1e-11:
        perunit.calc_sc(net, bus=4, **options)
    else:
        with pytest.raises(perunit.SolverError, match="an impedance at bus [23] is as good as zero"):
            perunit.calc_sc(net, bus=4, **options)


@pytest.mark.parametrize("vn_kv", [110.0, 10.0, 0.4])
@pytest.mark.parametrize("fault", ["3ph", "1ph", "2ph", "2ph-g", None])
def test_beside_an_impedance_as_good_as_zero_a_result_is_right_or_refused(vn_kv, fault):
    """In the matrix the impedance stands beside those of the lines, and
    from 1e-13 ohm on the rounding of the sum was a line of its own: 1e-14 ohm
    made 3.90 and 1e-18 ohm 30.1 kA of 4.55, and 9.85 of 10 MW."""

    def results(x_ohm):
        net = with_a_joint(x_ohm, vn_kv)
        if fault is None:
            perunit.rundcpp(net)
            return net.res_line.p_from_mw.to_numpy() / net.load.p_mw[0]
        perunit.calc_sc(net, fault=fault)
        return net.res_bus_sc.ikss_ka.to_numpy()

    right, refused = results(None), []
    for exponent in range(4, 21):
        try:
            result = results(10.0**-exponent)
        except (perunit.SolverError, perunit.NetworkError) as error:
            refused.append(exponent)
            assert "as good as zero" in str(error) and "a switch with z_ohm = 0" in str(error)
            assert re.search("line.2]" if fault is None else "bus [23]0", str(error))
        else:
            # over the joint flows what flows over the lines
            expected = np.append(right, right[0]) if fault is None else right
            assert result == pytest.approx(expected, rel=1e-3)
    # none is refused that is not, and from the first on all are
    assert refused == list(range(refused[0], 21)) and 10 < refused[0] < 14


@pytest.mark.parametrize("how", [{"init": "flat"}, {"init": "dc"}, {"algorithm": "nr_damped"}, {"algorithm": "fdbx"}])
def test_a_load_that_takes_more_current_than_the_network_can_bring_has_no_solution(how):
    # 0.64 + j0.04 ohm at 0.4 kV bring 0.36 kA to a short circuit at their end.
    # A load of 0.3 MW with a constant current takes 0.435 kA whatever the
    # voltage. With none at all no power is missing, and an iteration goes there.
    def feeder(p_mw):
        net = pp.create_empty_network(sn_mva=1.0)
        source, end = (pp.create_bus(net, 0.4, index=index) for index in (3, 7))
        pp.create_ext_grid(net, source)
        pp.create_line_from_parameters(net, source, end, 1.0, 0.64, 0.04, 0.0, 1.0)
        pp.create_load(net, end, p_mw, 0.1 * p_mw, const_i_p_percent=100.0, const_i_q_percent=100.0)
        return net

    net = feeder(0.3)
    with pytest.raises(perunit.PowerFlowNotConverged, match="the voltage at bus 7 goes to nothing") as failed:
        perunit.runpp(net, voltage_dependent_loads="per_load", **how)
    assert failed.value.buses == (7,)
    # the current that is missing, of 1 MVA: 0.435 kA less the 0.36 that flow
    if how.get("algorithm") != "fdbx":
        base_ka = 1.0 / (math.sqrt(3) * 0.4)
        missing = 0.3 * abs(1 + 0.1j) - 0.4 / math.sqrt(3) / abs(0.64 + 0.04j) / base_ka
        assert failed.value.mismatch_pu == pytest.approx(missing, rel=0.1)

    if how.get("algorithm") == "fdbx":
        return  # which does not converge on a line with that much resistance
    # what can flow does, at a voltage that is worth a word
    net = feeder(0.15)
    with pytest.warns(UserWarning, match="at bus 7 the voltage is below half the nominal one"):
        perunit.runpp(net, voltage_dependent_loads="per_load", **how)
    assert net.res_line.i_to_ka[0] == pytest.approx(0.15 * abs(1 + 0.1j) / (math.sqrt(3) * 0.4), rel=1e-6)


@pytest.mark.parametrize("vn_kv", [110.0, 10.0, 0.4])
@pytest.mark.parametrize("init", ["dc", "flat"])
def test_a_power_flow_beside_an_impedance_as_good_as_zero_is_right_or_says_so(vn_kv, init):
    """From 1e-15 ohm on nothing is left of the lines beside it in the
    matrix, which is singular then, or not, by chance. The reactances were
    said to cancel, or a load to be the place to look at first."""

    def voltage(x_ohm):
        net = with_a_joint(x_ohm, vn_kv)
        net.load.p_mw *= 0.1
        perunit.runpp(net, init=init)
        return net.res_bus.vm_pu[40]

    right, refused = voltage(None), []
    for exponent in range(4, 23):
        try:
            result = voltage(10.0**-exponent)
        except perunit.SolverError as error:
            refused.append(exponent)
            assert "as good as zero" in str(error) and "a switch with z_ohm = 0" in str(error)
            assert re.search(r"bus [23]0|line.2]", str(error))
        else:
            assert result == pytest.approx(right, rel=1e-4)
    # what rounding may leave of the power, 100 W, is there with 2e-7 ohm at
    # 110 kV, 2e-9 ohm at 10 kV and 3e-12 ohm at 0.4 kV
    assert refused == list(range({110.0: 7, 10.0: 9, 0.4: 12}[vn_kv], 23))


@pytest.mark.parametrize("vn_kv", [110.0, 10.0, 0.4])
def test_next_to_no_reactance_beside_a_resistance_is_none(vn_kv):
    """1e-18 ohm, the rounding of whatever wrote the table: the power flow
    has the resistance, and its DC start was undetermined."""

    def voltages(x_ohm):
        net = with_a_joint(x_ohm, vn_kv)
        net.line.loc[2, "r_ohm_per_km"] = 0.1
        net.load.p_mw *= 0.1
        perunit.runpp(net, init="dc")
        return net.res_bus.vm_pu.to_numpy()

    for exponent in range(4, 23):
        assert voltages(10.0**-exponent) == pytest.approx(voltages(0.0), abs=1e-3 if exponent < 7 else 1e-7)


def test_a_load_is_said_to_take_too_much_current_only_if_it_does():
    """One load of a constant current behind a line, its length entered in m or not. With the current ``i`` at an angle to
    the voltage ``v`` there is a solution if ``|a v + z i| = 1`` has one, a quadratic equation; that it does not start from
    the ones that usually do is no word against the load."""
    count = dict.fromkeys(["solved", "by a continuation", "too much current", "at another state"], 0)
    for km in (20.0, 100.0, 200.0, 400.0, 600.0, 1000.0, 2000.0, 5000.0):
        for r, x, c_nf in ((0.2, 0.12, 250.0), (0.125, 0.11, 300.0), (0.06, 0.39, 9.0)):
            for mw in (0.002, 0.02, 0.1, 0.3, 1.0, 3.0):
                z, y = complex(r, x) * km, 2j * math.pi * 50.0 * c_nf * 1e-9 * km
                a, b = 1.0 + z * y / 2.0, z * mw * (1.0 - 0.2j) / 20.0**2
                square, half, rest = abs(a) ** 2, (a * b.conjugate()).real, abs(b) ** 2 - 1.0
                root = half * half - square * rest
                right = [] if root < 0.0 else [(-half + sign * math.sqrt(root)) / square for sign in (1.0, -1.0)]
                right = [v for v in right if v > 1e-9]
                net = pp.create_empty_network(sn_mva=1.0)
                pp.create_buses(net, 2, 20.0)
                pp.create_ext_grid(net, 0)
                pp.create_line_from_parameters(net, 0, 1, km, r, x, c_nf, 1.0)
                pp.create_load(net, 1, mw, 0.2 * mw, const_i_p_percent=100.0, const_i_q_percent=100.0)
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    try:
                        perunit.runpp(net)
                        said, how = "", None
                    except perunit.PowerFlowNotConverged as error:
                        said, how = str(error), re.search(r"it is solved: (.*)$", str(error))
                        assert how is None or error.buses == (() if "nr_damped" in said else (1,))
                    if how is not None:
                        perunit.runpp(net, **eval(f"dict({how[1]})"))
                if how is not None or said == "":
                    count["by a continuation" if "continuation" in said else "solved"] += 1
                    assert min(abs(net.res_bus.vm_pu[1] - v) for v in right) < 1e-6
                elif "at bus 1 goes to nothing: loads of a constant current take more there than the network can bring" in said:
                    # more than a short circuit draws
                    count["too much current"] += 1
                    assert not right and abs(b) >= 1.0
                else:
                    # not in a state that anybody would operate
                    count["at another state"] += 1
                    assert "raised step by step it ends at a solution at which no network is operated" in said
                    assert all(not 0.5 < v < 1.5 or abs(cmath.phase(a * v + b)) > math.pi / 2.0 for v in right) and right
    assert count["solved"] > 60 and min(count.values()) > 5, count


def test_what_is_worth_a_word_about_the_data_is_said_before_the_failure():
    # a transformer connected as if it had no vector group beside one that has
    net = pp.create_empty_network(sn_mva=1.0)
    for vn_kv in (110.0, 20.0):
        pp.create_bus(net, vn_kv)
    pp.create_ext_grid(net, 0)
    for _ in range(2):
        pp.create_transformer(net, 0, 1, "25 MVA 110/20 kV")
    net.trafo.loc[1, "shift_degree"] = 0.0
    pp.create_load(net, 1, 200.0, 50.0)
    with pytest.warns(UserWarning, match="shift"):
        failure(net)


def left_between_shifts(second_grid=None, tap_degree=0.0, shift=30.0, three_windings=False):
    """What is said of two transformers in parallel whose vector groups do not fit, or of one between two grids."""
    net = pp.create_empty_network(sn_mva=100.0)
    high, low = pp.create_bus(net, 110.0), pp.create_bus(net, 20.0)
    pp.create_ext_grid(net, high)
    pp.create_load(net, low, 10.0, 2.0)
    if three_windings:
        for degrees in (0.0, shift):
            third = pp.create_bus(net, 10.0)
            pp.create_transformer3w_from_parameters(
                net, high, low, third, 110.0, 20.0, 10.0, 40.0, 20.0, 20.0, 10.0, 10.0, 10.0, 0.3, 0.3, 0.3, 0.0, 0.0, shift_mv_degree=degrees
            )
    else:
        tap = dict(tap_side="hv", tap_neutral=0, tap_min=-60, tap_max=60, tap_step_degree=0.5, tap_step_percent=0.0, tap_changer_type="Ideal")
        pp.create_transformer_from_parameters(
            net, high, low, 40.0, 110.0, 20.0, 0.4, 12.0, 0.0, 0.0, shift_degree=shift, tap_pos=round(tap_degree / 0.5), **tap
        )
        if second_grid is None:
            pp.create_transformer_from_parameters(net, high, low, 40.0, 110.0, 20.0, 0.4, 12.0, 0.0, 0.0, shift_degree=0.0)
        else:
            pp.create_ext_grid(net, low, va_degree=second_grid)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        perunit.runpp(net)
    said = [str(w.message) for w in caught if "phase shifts" in str(w.message)]
    return said, net.res_trafo3w.loading_percent.max() if three_windings else net.res_trafo.loading_percent.max()


def test_a_transformer_with_two_windings_beyond_the_limit_is_named_once():
    """Its star point has a voltage of its own. Held at 20 kV in opposition,
    by the least of the three reactances, it is in opposition to the other two."""
    net = pp.create_empty_network(sn_mva=100.0)
    for vn_kv, degrees in ((110.0, 0.0), (20.0, 180.0), (10.0, 0.0)):
        pp.create_ext_grid(net, pp.create_bus(net, vn_kv), va_degree=degrees)
    pp.create_transformer3w_from_parameters(net, 0, 1, 2, 110.0, 20.0, 10.0, 40.0, 40.0, 40.0, 12.0, 12.0, 20.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    with pytest.warns(UserWarning, match="more than 90 degrees apart, up to 180 degrees") as caught:
        perunit.runpp(net)
    # the reactances are 10, 2 and 10 %, the star point is at (10 - 50 + 10) / 70
    assert net.res_trafo3w.vm_internal_pu[0] == pytest.approx(3 / 7)
    assert [str(w.message).split(":")[0] for w in caught if "90 degrees" in str(w.message)] == ["trafo3w[0]"]


@pytest.mark.parametrize("tap_degree", [0.0, -0.5, -3.0, -10.0, -14.5, 5.0])
def test_a_tap_changer_does_not_hide_vector_groups_that_do_not_fit(tap_degree):
    said, loading = left_between_shifts(tap_degree=tap_degree)
    assert len(said) == 1 and loading > 100.0
    assert said[0].startswith("trafo[0] and trafo[1]: ") and f"an angle of {30 + tap_degree:.0f} degrees is left" in said[0]


@pytest.mark.parametrize("angle", [0.0, -0.6, -2.0, -5.0, 3.0])
def test_the_angle_of_a_second_grid_does_not_hide_a_vector_group_that_was_forgotten_in_it(angle):
    said, loading = left_between_shifts(second_grid=angle)
    assert len(said) == 1 and loading > 100.0 and said[0].startswith("trafo[0]: ")


def test_a_phase_shifter_that_is_left_with_as_much_as_a_vector_group_is_said_to_be():
    # 32 degrees by its tap changer alone
    said, loading = left_between_shifts(shift=0.0, tap_degree=32.0)
    assert len(said) == 1 and loading > 100.0
    assert said[0].startswith("trafo[0] and trafo[1]: ") and "an angle of 32 degrees is left" in said[0]


def test_angles_that_are_meant_are_not_said_to_be_left():
    # a phase shifter of 8 degrees, and one whose angle takes most of 30 degrees off
    assert left_between_shifts(shift=0.0, tap_degree=8.0)[0] == left_between_shifts(shift=0.0, tap_degree=29.0)[0] == []
    assert left_between_shifts(shift=30.0, tap_degree=-29.0)[0] == []
    # the angle of the second grid has the vector group in it, and a flow
    for shift, angle in ((30.0, -30.0), (30.0, -33.0), (150.0, -144.0), (0.0, 7.0)):
        assert left_between_shifts(shift=shift, second_grid=angle)[0] == []


def test_a_transformer_of_two_branches_is_named_once():
    # both of its windings are in the loop, one after the other from here and not from there
    said, loading = left_between_shifts(three_windings=True)
    assert len(said) == 1 and said[0].startswith("trafo3w[0] and trafo3w[1]: the phase shifts") and loading > 200.0


@pytest.mark.parametrize("name", NETWORKS)
def test_a_transformer_connected_the_wrong_way_round_is_named(name):
    """Between 345 and 138 kV in case118 the voltages do not show it: they stay between 0.94 and 1.19 p.u."""
    net = NETWORKS[name]()
    sides = ["hv_bus", "lv_bus"]
    levels = net.bus.vn_kv.loc[net.trafo.hv_bus].to_numpy() / net.bus.vn_kv.loc[net.trafo.lv_bus].to_numpy()
    for row, step in zip(net.trafo.index, levels, strict=True):
        turned = net.trafo.loc[row, sides[::-1]].to_numpy()
        net.trafo.loc[row, sides] = turned
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                perunit.runpp(net)
            except perunit.PowerFlowNotConverged:
                pass
        named = [warning for warning in caught if str(warning.message).startswith(f"trafo[{row}]: the rated voltages of the windings fit")]
        assert len(named) == (step != 1.0), (row, step)
        net.trafo.loc[row, sides] = turned[::-1]


def test_a_part_that_nothing_holds_is_named_by_its_label():
    # two lines whose reactances cancel: the third bus hangs on nothing
    net = pp.create_empty_network(sn_mva=1.0)
    for label in (5, 6, 7):
        pp.create_bus(net, 20.0, index=label)
    pp.create_ext_grid(net, 5)
    for start, end, x in ((5, 6, 0.4), (6, 7, 0.4), (6, 7, -0.4)):
        pp.create_line_from_parameters(net, start, end, 1.0, r_ohm_per_km=0.0, x_ohm_per_km=x, c_nf_per_km=0.0, max_i_ka=1.0)
    pp.create_load(net, 7, 1.0, 0.0)
    for run in (perunit.runpp, perunit.rundcpp):
        with pytest.raises(perunit.SolverError, match="leave the angle at bus 7 undetermined"):
            run(net)
    with pytest.raises(perunit.NetworkError, match="bus 7 is not connected to any other bus"):
        perunit.runpp(net, init="flat")


def test_the_exception_survives_a_process_boundary():
    net = pn.case9()
    net.load[["p_mw", "q_mvar"]] *= 3.0
    error = failure(net)
    assert isinstance(error, pp.LoadflowNotConverged)
    copied = pickle.loads(pickle.dumps(error))
    assert type(copied).__mro__[1:3] == type(error).__mro__[1:3] and str(copied) == str(error)
    assert vars(copied) == vars(error) and copied.buses
    plain = pickle.loads(pickle.dumps(perunit.PowerFlowNotConverged("text", iterations=3, buses=(4,))))
    assert (str(plain), plain.iterations, plain.buses, plain.level) == ("text", 3, (4,), None)


def test_every_error_keeps_its_message_between_processes():
    net = pn.case30()
    net.load.loc[0, "p_mw"] = np.nan
    with pytest.raises(perunit.NetworkError) as caught:
        perunit.runpp(net)
    for error in (caught.value, perunit.SolverError("no pivot"), perunit.NetworkError("no bus")):
        again = pickle.loads(pickle.dumps(error))
        assert type(again) is type(error) and again.args == error.args
    assert perunit.NetworkError.__module__ == "perunit._native"
