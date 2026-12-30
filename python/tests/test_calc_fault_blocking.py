"""perunit.calc_fault with converters that stop because the voltage at their
bus is too low (``vm_block_pu`` in ``net.converter``).

The states are calculated here by hand from the sequence networks, with the
operating point before the fault from the power flow.
"""

import math
import warnings

import numpy as np
import pandapower as pp
import pytest

import perunit

ROOT3 = math.sqrt(3.0)
LOADS_ONLY = "only loads, capacitances and the cores of transformers"


def told(net, *args, **options):
    """The warnings of calc_fault."""
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        perunit.calc_fault(net, *args, branch_results=True, tolerance_mva=1e-10, **options)
    return [str(warning.message) for warning in seen]


# ----------------------------------------------- one that cannot run anywhere


@pytest.mark.parametrize("r_ohm, ka", [(0.1, 1.4433), (0.5, 1.4406)])
@pytest.mark.parametrize("angle_reference", ["prefault", "terminal"])
def test_a_converter_that_no_current_brings_above_its_threshold_stops(angle_reference, r_ohm, ka):
    """A fault close to a stiff grid leaves next to nothing of the voltage,
    and what the converter can add with all of its current stays below its
    threshold. That its control finds no angle does not matter then."""
    net = pp.create_empty_network(sn_mva=10.0)
    pp.create_buses(net, 3, 20.0)
    pp.create_ext_grid(net, 0, s_sc_max_mva=1e8, rx_max=0.1)
    pp.create_line_from_parameters(net, 0, 1, 1.0, 0.0, 8.0, 0.0, 1.0)
    pp.create_line_from_parameters(net, 1, 2, 1.0, 2.0, 8.0, 0.0, 1.0)
    pp.create_sgen(net, 2, 8.0, sn_mva=10.0)
    perunit.create_converter(
        net, 0, control="grid_following", k=1.1, k_factor=2.0, angle_reference=angle_reference, vm_block_pu=0.3
    )
    # per unit of 40 ohm: |U| is at most |share| + 1.1 |z|
    z1, z2, r = 0.2j, 0.05 + 0.2j, r_ohm / 40.0
    share, z = r / (r + z1), z2 + z1 * r / (z1 + r)
    assert abs(share) + 1.1 * abs(z) < 0.3
    of_the_grid = 20.0 / ROOT3 / abs(8.0j + r_ohm)
    assert of_the_grid == pytest.approx(ka, abs=1e-4)

    assert told(net, 1, r_fault_ohm=r_ohm) == []
    row = net.res_bus_fault.loc[1]
    assert row.converged == 1 and row.blocked == 1 and row.limited == 0
    assert row.ikss_ka == pytest.approx(of_the_grid, rel=1e-6)
    assert net.res_converter_fault.vm_1_pu[0] == pytest.approx(abs(share), rel=1e-6)
    assert net.res_converter_fault.i_pu[0] == 0.0


@pytest.mark.parametrize("r_ohm, vm_block_pu, stops", [(0.1, 0.2, True), (0.5, 0.2, True), (0.5, 0.05, False), (0.1, 0.0, False)])
def test_a_converter_without_an_angle_stops_if_its_voltage_without_it_is_too_low(r_ohm, vm_block_pu, stops):
    """What it wants to feed in is a state at no angle of its voltage, and it
    could reach the threshold at some. It slips through all of them, and
    stops where what is left without it is below its threshold. Where that is
    above there is no telling, and no result."""
    net = pp.create_empty_network(sn_mva=10.0)
    pp.create_buses(net, 3, 20.0)
    pp.create_ext_grid(net, 0, s_sc_max_mva=1e8, rx_max=0.1)
    pp.create_line_from_parameters(net, 0, 1, 1.0, 0.0, 8.0, 0.0, 1.0)
    pp.create_line_from_parameters(net, 1, 2, 1.0, 2.0, 8.0, 0.0, 1.0)
    pp.create_sgen(net, 2, 8.0, sn_mva=10.0)
    perunit.create_converter(
        net, 0, control="grid_following", k=1.1, k_factor=2.0, angle_reference="terminal", vm_block_pu=vm_block_pu
    )
    z1, z2, r = 0.2j, 0.05 + 0.2j, r_ohm / 40.0
    share, z = r / (r + z1), z2 + z1 * r / (z1 + r)
    # |U - z i| = |share| has no solution for the currents of the law
    for u in np.linspace(1e-3, 1.5, 3000):
        reactive = min(2.0 * max(0.9 - u, 0.0), 1.1)
        i = min(0.8 / u, math.sqrt(1.1**2 - reactive**2)) - 1j * reactive
        assert abs(u - z * i) > abs(share)
    assert abs(share) + 1.1 * abs(z) > vm_block_pu and (0.0 < abs(share) < vm_block_pu) == stops

    said = told(net, 1, r_fault_ohm=r_ohm)
    row = net.res_bus_fault.loc[1]
    assert len(said) == 1 and ("out of step" if stops else "loses synchronism") in said[0], said
    if stops:
        assert row.converged == 1 and row.blocked == 1 and "sgen[0] in a fault at bus 1" in said[0]
        assert row.ikss_ka == pytest.approx(20.0 / ROOT3 / abs(8.0j + r_ohm), rel=1e-6)
        assert net.res_converter_fault.vm_1_pu[0] == pytest.approx(abs(share), rel=1e-6)
    else:
        assert row.converged == 0 and np.isnan(row.ikss_ka) and "at bus 1 the results are NaN" in said[0]


@pytest.mark.parametrize("block_b, certain", [(0.0, False), (0.28, True)])
def test_what_others_that_run_can_add_counts_for_what_is_certain(block_b, certain):
    """The large converter finds no angle, and alone its 1.1 times the rated
    current cannot bring it to its threshold. With the small one beside it
    could: nobody can tell then, and its synchronism is what fails. If that
    one is below its own threshold in any case both stop for certain."""
    net = pp.create_empty_network(sn_mva=10.0)
    pp.create_buses(net, 3, 20.0)
    pp.create_ext_grid(net, 0, s_sc_max_mva=1e8, rx_max=0.1)
    pp.create_line_from_parameters(net, 0, 1, 1.0, 0.0, 8.0, 0.0, 1.0)
    pp.create_line_from_parameters(net, 1, 2, 1.0, 2.0, 8.0, 0.0, 1.0)
    law = {"control": "grid_following", "k": 1.1, "k_factor": 2.0}
    pp.create_sgen(net, 2, 8.0, sn_mva=10.0)
    perunit.create_converter(net, 0, angle_reference="terminal", vm_block_pu=0.26, **law)
    pp.create_sgen(net, 2, 0.0, sn_mva=1.5)
    perunit.create_converter(net, 1, angle_reference="prefault", vm_block_pu=block_b, **law)
    z1, z2, r = 0.2j, 0.05 + 0.2j, 0.1 / 40.0
    share, z = r / (r + z1), z2 + z1 * r / (z1 + r)
    alone, both = (abs(share) + abs(z) * 1.1 * mva / 10.0 for mva in (10.0, 11.5))
    assert alone == pytest.approx(0.2400, abs=1e-4) and both == pytest.approx(0.2741, abs=1e-4)

    said = told(net, 1, r_fault_ohm=0.1)
    row = net.res_bus_fault.loc[1]
    assert row.converged == 1 and row.blocked == 1 + certain
    if certain:
        assert said == []
        assert row.ikss_ka == pytest.approx(20.0 / ROOT3 / abs(8.0j + 0.1), rel=1e-6)
    else:
        assert len(said) == 1 and "sgen[0] in a fault at bus 1: no angle was found" in said[0], said
        # the small one feeds in all it can at right angles to the voltage before the fault
        i = -0.165j * np.exp(1j * np.radians(net.res_bus.va_degree[2]))
        assert net.res_converter_fault.vm_1_pu[1] == pytest.approx(abs(share + z * i), rel=1e-6)
        ka = abs(share + z * i - z2 * i) / r * 10.0 / (ROOT3 * 20.0)
        assert row.ikss_ka == pytest.approx(ka, rel=1e-6)


# -------------------------------------------------- two that stop, or only one


def island(block_a, block_b, x2_b=0.1, load_q=0.5):
    """10 kV: a converter of 2 MVA that forms the island with a load at bus
    0, one of 10 MVA that follows at bus 1, which a short line joins."""
    net = pp.create_empty_network(sn_mva=5.0)
    pp.create_buses(net, 2, 10.0)
    pp.create_ext_grid(net, 0)
    pp.create_line_from_parameters(net, 0, 1, 1.0, 0.3, 0.3, 0.0, 1.0)
    pp.create_load(net, 0, 2.0, load_q)
    pp.create_sgen(net, 1, 1.0, sn_mva=10.0)
    perunit.create_converter(
        net, 0, "ext_grid", control="grid_forming", sn_mva=2.0, k=1.2, x1_pu=0.1, vm_block_pu=block_a
    )
    perunit.create_converter(net, 0, control="grid_following", k=1.1, k_factor=0.0, x2_pu=x2_b, vm_block_pu=block_b)
    return net


def by_hand(net):
    """Two lines joined at bus 1 with the converter of bus 0 alone: the load
    is the only way back of the negative sequence. In kV to earth and kA: the
    current of the fault, and the voltage at bus 0 per unit."""
    of_a, z_nominal = 2.0 / (ROOT3 * 10.0), 10.0**2 / 2.0
    kv = 10.0 / ROOT3
    s = complex(net.res_ext_grid.p_mw[0], net.res_ext_grid.q_mvar[0]) / 3.0
    held = kv + 0.1j * z_nominal * (s / kv).conjugate()
    load = 3.0 * kv**2 / complex(net.load.p_mw[0], -net.load.q_mvar[0])
    line = 0.3 + 0.3j
    through = line + line + load  # to the fault and back
    seen = 1.0 / (1.0 / load + 1.0 / through)
    limit = 1.2 * of_a
    assert abs(held / (0.1j * z_nominal + seen)) > limit
    # at the limit the reactance grows by f: |held| = limit |seen + j x f|
    f = (-seen.imag + math.sqrt((abs(held) / limit) ** 2 - seen.real**2)) / (0.1 * z_nominal)
    assert f > 1.0
    u = limit * abs(seen)
    return ROOT3 * u / abs(through), u / kv


@pytest.mark.parametrize("load_q, ka", [(0.5, 0.119106), (0.0, 0.119282)])
def test_when_what_carries_the_negative_sequence_stops_the_loads_are_left_with_it(load_q, ka):
    """The current then depends on the load of the moment, which is worth a
    warning whatever net.converter says of a converter that has stopped."""
    net = island(0.0, 0.3, load_q=load_q)
    said = told(net, 1, fault="2ph")
    expected, voltage = by_hand(net)
    assert expected == pytest.approx(ka, abs=1e-6)
    row = net.res_bus_fault.loc[1]
    assert row.converged == 1 and row.blocked == 1 and row.limited == 1
    assert row.ikss_ka == pytest.approx(expected, rel=1e-6)
    assert net.res_converter_fault.vm_1_pu[0] == pytest.approx(voltage, rel=1e-6)
    assert [LOADS_ONLY in text for text in said] == [True], said
    # and none while it runs
    net.converter["vm_block_pu"] = 0.0
    assert told(net, 1, fault="2ph") == []


def test_the_warning_is_about_the_faults_in_which_the_converter_has_stopped():
    """A long line away it runs on."""
    net = island(0.0, 0.3)
    far = pp.create_bus(net, 10.0)
    pp.create_line_from_parameters(net, 0, far, 1.0, 30.0, 30.0, 0.0, 1.0)
    said = told_of_all(net, "2ph")
    assert net.res_bus_fault.blocked.tolist() == [1, 1, 0]
    assert len(said) == 1 and LOADS_ONLY in said[0] and said[0].startswith("at buses 0 and 1 no machine"), said


@pytest.mark.parametrize("fault, vm_block_pu", [("2ph", 0.6), ("1ph", 0.75)])
def test_without_a_load_nothing_is_drawn_after_what_carries_the_negative_sequence_has_stopped(fault, vm_block_pu):
    net = island(0.0, vm_block_pu)
    net.load.drop(net.load.index, inplace=True)
    net.line.loc[:, ["r0_ohm_per_km", "x0_ohm_per_km", "c0_nf_per_km"]] = 1.0, 1.0, 0.0
    perunit.create_earthing(net, 0, x0_ohm=5.0)
    said = told(net, 1, fault=fault)
    assert net.res_bus_fault.blocked[1] == 1 and net.res_bus_fault.ikss_ka[1] == 0.0
    assert len(said) == 1 and "at bus 1 nothing carries the negative-sequence current" in said[0], said


def told_of_all(net, fault):
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        perunit.calc_fault(net, fault=fault, tolerance_mva=1e-10)
    return [str(warning.message) for warning in seen]


def test_all_that_are_below_their_threshold_stop_at_the_same_instant_and_it_is_said_if_one_need_not():
    """With both running they see 0.06 p.u., and both stop: no current is
    left. Would the large one stop alone its way for the negative sequence
    would be gone, and the voltage at the other one twice its threshold."""
    net = island(0.3, 0.3)
    said = told(net, 1, fault="2ph")
    row = net.res_bus_fault.loc[1]
    assert row.converged == 1 and row.blocked == 2 and row.ikss_ka == pytest.approx(0.0, abs=1e-12)
    ka, voltage = by_hand(net)
    assert voltage == pytest.approx(0.5864, abs=1e-4)
    ours = [text for text in said if "stop at the same instant" in text]
    assert len(ours) == 1 and f"bus 1 (0 kA or {ka:.4f})" in ours[0], said
    # A's threshold above what is left for it: it stops in any order
    net.converter.loc[0, "vm_block_pu"] = 0.6
    assert not any("stop at the same instant" in text for text in told(net, 1, fault="2ph"))
    assert net.res_bus_fault.blocked[1] == 2


def test_of_two_alike_the_current_with_the_one_that_stays_is_given_once():
    """Beside a grid behind 0.5 p.u., without load: two converters that take
    negative-sequence current through 0.3 p.u. each leave 0.19 p.u. of the
    positive sequence, one of them would leave 0.27, none leaves 0.5."""
    net = pp.create_empty_network(sn_mva=10.0)
    pp.create_buses(net, 2, 20.0)
    pp.create_ext_grid(net, 0, s_sc_max_mva=1e9, rx_max=0.0)
    pp.create_line_from_parameters(net, 0, 1, 1.0, 0.0, 20.0, 0.0, 1.0)
    for _ in range(2):
        plant = pp.create_sgen(net, 1, 0.0, sn_mva=10.0)
        perunit.create_converter(net, plant, control="grid_following", k=1.2, k_factor=0.0, x2_pu=0.3, vm_block_pu=0.23)
    left, ka = [], []
    for running in range(3):
        x2 = 1.0 / (1.0 / 0.5 + running / 0.3)
        left.append(x2 / (0.5 + x2))
        ka.append(ROOT3 / (0.5 + x2) * 10.0 / (ROOT3 * 20.0))
    assert left == pytest.approx([0.5, 0.2727, 0.1875], abs=1e-4) and left[1] / 0.3 < 1.2
    said = told(net, 1, fault="2ph")
    assert net.res_bus_fault.blocked[1] == 2 and net.res_bus_fault.ikss_ka[1] == pytest.approx(ka[0], rel=1e-6)
    assert len(said) == 1 and f"bus 1 ({ka[0]:.4f} kA or {ka[1]:.4f})" in said[0], said


# ------------------------------------------------------- nothing left that runs


@pytest.mark.parametrize("fault", ["3ph", "2ph", "2ph-g", "1ph"])
@pytest.mark.parametrize("load_mw, with_a_machine", [(0.0, False), (1.0, False), (1.0, True)])
def test_an_island_whose_converters_have_all_stopped_is_dead(fault, load_mw, with_a_machine):
    """Also without a load, where nothing gives the network a voltage, not
    even that of zero, and beside an asynchronous generator, which counts for
    nothing in the lowest currents. (At its limit the converter makes its own
    voltage of the negative sequence as large as that of the positive one,
    half the nominal one, so that the threshold has to be above that.)"""
    net = pp.create_empty_network(sn_mva=5.0)
    pp.create_buses(net, 2, 10.0)
    pp.create_ext_grid(net, 0)
    pp.create_line_from_parameters(
        net, 0, 1, 1.0, 0.3, 0.3, 0.0, 1.0, r0_ohm_per_km=1.0, x0_ohm_per_km=1.0, c0_nf_per_km=0.0
    )
    perunit.create_earthing(net, 0, x0_ohm=0.0, rn_ohm=1.0)
    if load_mw:
        pp.create_load(net, 1, load_mw)
    perunit.create_converter(
        net, 0, "ext_grid", control="grid_forming", sn_mva=2.0, k=1.2, x1_pu=0.1, x2_pu=0.1, vm_block_pu=0.7
    )
    options = dict(fault=fault)
    if with_a_machine:
        pp.create_sgen(net, 1, 0.2, sn_mva=0.3, generator_type="async", lrc_pu=6.0, rx=0.1, current_source=False)
        options["case"] = "min"
    assert told(net, 1, **options) == []
    # what a power flow with a coarse tolerance leaves open is no source
    perunit.calc_fault(net, 1, branch_results=True, tolerance_mva=1e-4, **options)
    row = net.res_bus_fault.loc[1]
    assert row.converged == 1 and row.blocked == 1 and row.limited == 0
    assert row.ikss_ka == 0.0
    assert net.res_converter_fault.vm_1_pu[0] == 0.0
    assert (net.res_bus_v_fault[["vm_a_pu", "vm_b_pu", "vm_c_pu"]] == 0.0).all(axis=None)
    # with a threshold below what is left it runs
    net.converter["vm_block_pu"] = 0.0
    told(net, 1, fault=fault)
    assert net.res_bus_fault.blocked[1] == 0 and net.res_bus_fault.ikss_ka[1] > 0.1


def test_converters_that_are_left_without_a_voltage_to_follow_are_named():
    """What forms the island has stopped, the plant has no threshold: its
    current is what net.converter asks for, and no plant keeps it up."""
    net = island(0.3, 0.0)
    said = told(net, 1)
    assert net.res_converter_fault.blocked.tolist() == [1, 0] and net.res_bus_fault.converged[1] == 1
    ours = [text for text in said if "every source that holds a voltage has stopped" in text]
    assert len(ours) == 1 and "fault at bus 1 " in ours[0], said
    # nor with a grid, nor if what forms the island runs, nor if nothing does
    net.converter["vm_block_pu"] = 0.0
    assert told(net, 1) == []
    net.converter["vm_block_pu"] = 0.3
    assert not any("every source that holds" in text for text in told(net, 1))
    net = island(0.3, 0.0)
    pp.create_gen(net, 0, 0.5, vn_kv=10.0, sn_mva=1.0, xdss_pu=0.2, cos_phi=0.8, rdss_ohm=0.5)
    assert not any("every source that holds" in text for text in told(net, 1))
    assert net.res_converter_fault.blocked[0] == 1
    # an asynchronous machine that has run down feeds nothing
    net = island(0.3, 0.0)
    net.sgen["generator_type"], net.sgen["lrc_pu"], net.sgen["rx"] = "async", 5.0, 0.1
    net.converter.loc[1, "in_service"] = False
    assert told(net, 1, case="min") == []
    assert net.res_converter_fault.blocked[0] == 1 and net.res_bus_fault.ikss_ka[1] == pytest.approx(0.0, abs=1e-9)
