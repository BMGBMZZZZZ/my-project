"""Short circuits against a third program: PowerFactory 24.0.2, IEC 60909-0:2016.

The TR4 study built its topology T4 in PowerFactory and exported three runs
of faults at every bus: three-phase, line-to-line, line-to-line-to-earth and
line-to-earth, highest and lowest currents, five operating modes with every
outage, 4 968 results each. pandapower had no part in them, so they check
what the comparison with pandapower cannot: converters in unbalanced faults,
the factors at the lowest currents, lines and an earthing transformer in the
zero-sequence network, line-to-line-to-earth faults.

The network is built from the same tables the PowerFactory model was built
from (:mod:`powerfactory_t4`). In the four modes with a grid every number is
compared as it comes. Off grid two settings of that PowerFactory run matter,
and they are not what the study's data say:

- power station units are found automatically (``i_autopsu = 1``): a
  generator and the 35/10 kV transformer of the whole station are corrected
  as one unit, and a fault between them has the generator's rated voltage as
  its source;
- the generator has no negative-sequence resistance (``r2sy = 0``).

``docs/reports/S.md`` has the figures.
"""

import json
import math
import warnings

import numpy as np
import pandas as pd
import pytest
from powerfactory_t4 import RERUN, STUDY, apply_state, build_net, read_export, switch_state

import perunit

FAULTS = {"3psc": "3ph", "2psc": "2ph", "2pgf": "2ph-g", "spgf": "1ph"}
TO_EARTH = ("spgf", "2pgf")
OFF_GRID = "T4-M21"
C_MAX = 1.1
A_FEW_MILLIAMPERES = 5e-6  # kA; the currents to earth of an isolated network are some ampere, and PowerFactory writes a trace at 10 kV
# export: (file, whether the interlock of the 10 kV tie acts, end temperature of the lines if not that of the hand-over)
EXPORTS = {
    "as the study has it": (RERUN / "pkg4_sc.csv", True, None),
    "10 kV tie left closed": (STUDY / "results/pf_exports/T4/pkg4_sc.csv", False, None),
    "lines at 20 degrees": (STUDY / "results/pf_exports/T4_fixed_R/pkg4_sc.csv", False, 20.0),
}


@pytest.fixture(scope="module", params=list(EXPORTS))
def export(request):
    path, interlock, temperature = EXPORTS[request.param]
    net = build_net()
    if temperature is not None:
        net.line["endtemp_degree"] = temperature
    table = read_export(path)
    assert len(table) == 4968
    return net, table, interlock


def states(net, table, interlock):
    """The net in the state of each group of rows, with those rows."""
    for (mode, event, case, choice), some in table.groupby(["mode_id", "event_id", "case", "generator_choice"], sort=False):
        apply_state(net, mode, event, [] if choice == "-" else choice.split(), interlock)
        yield case, some


def calculate(net, fault, case):
    with warnings.catch_warnings():
        # parts of the network without a source, and converters that drive a fault to earth through a resistor
        warnings.simplefilter("ignore", UserWarning)
        perunit.calc_sc(net, fault=fault, case=case, ip=True)
    return net.res_bus_sc.copy()


def buses(net, rows):
    return [net["at"][name][1] for name in rows["bus_id"]]


def test_the_breakers_stand_as_powerfactory_recorded_them():
    """So that a difference in the currents is not one of the network."""
    net = build_net()
    recorded = json.loads((RERUN / "pkg4_run.json").read_text(encoding="utf-8"))["choices"]
    assert len(recorded) == 98
    for state in recorded:
        generators = [g for g in state["generators"].split() if g != "-"]
        closed, out = switch_state(net, state["mode"], state["event"], generators, interlock_10kv=True)
        assert closed == {name: bool(position) for name, position in state["switches"].items()}, state
        # it also took out the motors for the lowest currents, and converters that no source is connected to
        assert out == {name for name in state["out_of_service"] if net["at"][name][0] not in ("motor", "sgen")}, state


def test_with_a_grid_every_current_is_powerfactorys(export):
    """Ik", ip and the current to earth, in the network as the tables have it.

    One thing is left out. After the loss of one of the two 35 kV buses of
    the converter station every branch at the other leads to one source at
    most. For the lowest currents of a fault to earth there PowerFactory
    adds the peaks of the branches, those of the lines' charging currents
    without a peak factor. perunit takes the factor of the three-phase fault
    for the whole current, as PowerFactory does everywhere else: also for
    this very fault with the same Ik" in the export with the 10 kV tie
    closed, which has nothing to do with an earth fault at 35 kV.
    """
    net, table, interlock = export
    table = table[table["mode_id"] != OFF_GRID]
    compared = {name: 0 for name in ("ikss_ka", "ip_ka", "ikss_e_ka", "peaks of the branches")}
    for case, some in states(net, table, interlock):
        for kind, rows in some.groupby("fault_type"):
            found = calculate(net, FAULTS[kind], case).loc[buses(net, rows)]
            for ours, theirs in (("ikss_ka", "ik_ka"), ("ip_ka", "ip_ka"), ("ikss_e_ka", "i3i0_ka")):
                if ours == "ikss_e_ka" and kind not in TO_EARTH:
                    continue
                expected = rows[theirs].to_numpy()
                if ours == "ip_ka" and case == "min" and kind in TO_EARTH:
                    left_out = rows["event_id"].str.startswith("BUSFAULT_BUS_NEW_35") & rows["bus_id"].str.startswith("BUS_NEW_35")
                    compared["peaks of the branches"] += int(left_out.sum())
                    expected = np.where(left_out, found[ours], expected)
                np.testing.assert_allclose(found[ours], expected, rtol=1e-6, atol=A_FEW_MILLIAMPERES, err_msg=f"{ours} {rows.iloc[0].to_dict()}")
                compared[ours] += len(rows)
    assert compared["ikss_ka"] == 3368 and compared["ikss_e_ka"] == 1684 and compared["peaks of the branches"] <= 24


def test_off_grid_the_lowest_three_phase_currents_have_no_correction_factor(export):
    """One or two generators and nothing else, which is where a factor K_G would show.

    At the bus of a generator whose main transformer is in, PowerFactory has
    a power station unit and with it 10.5 kV instead of 10 kV as the voltage
    of the source: 1.05 times the current.
    """
    net, table, interlock = export
    table = table[(table["mode_id"] == OFF_GRID) & (table["fault_type"] == "3psc") & (table["case"] == "min")]
    inside = 0
    for case, some in states(net, table, interlock):
        found = calculate(net, "3ph", case).loc[buses(net, some)]
        of_a_unit = [net.gen.bus[g] for g in power_station_units(net)]
        lift = np.where(found.index.isin(of_a_unit), 10.5 / 10.0, 1.0)
        inside += int((lift > 1).sum())
        np.testing.assert_allclose(found["ikss_ka"] * lift, some["ik_ka"], rtol=1e-6)
        np.testing.assert_allclose(found["ip_ka"] * lift, some["ip_ka"], rtol=1e-6)
    assert len(table) == 200 and inside == 18


def test_off_grid_with_the_two_settings_of_powerfactory_taken_over(export):
    """Ik" and the current to earth, all faults, highest and lowest: the settings explain all of the difference."""
    net, table, interlock = export
    table = table[table["mode_id"] == OFF_GRID]
    for case, some in states(net, table, interlock):
        found = as_powerfactory_was_set(net, case)
        for kind, rows in some.groupby("fault_type"):
            at = buses(net, rows)
            what = str(rows.iloc[0].to_dict())
            np.testing.assert_allclose(found[kind].loc[at, "ik"], rows["ik_ka"], rtol=5e-6, atol=1e-4, err_msg=what)
            if kind in TO_EARTH:
                np.testing.assert_allclose(found[kind].loc[at, "3i0"], rows["i3i0_ka"], rtol=5e-6, atol=1e-4, err_msg=what)
    assert len(table) == 1600


# --- PowerFactory's two settings ---------------------------------------------


def power_station_units(net):
    """Generator and transformer, where the generator's bus is the low-voltage side of a transformer and both are in."""
    units = {}
    for g, gen in net.gen[net.gen.in_service].iterrows():
        for t in net.trafo.index[net.trafo.in_service & (net.trafo.lv_bus == gen.bus)]:
            if net.switch.closed[(net.switch.et == "t") & (net.switch.element == t) & (net.switch.bus == gen.bus)].all():
                units[g] = t
    return units


def as_powerfactory_was_set(net, case):
    """Ik" and 3 I0 in kA at every bus and for every fault, for a fault in a unit with the unit's own source and factors."""
    found = with_units(net, case, faulted=None)
    for g in power_station_units(net):
        inside = with_units(net, case, faulted=g)
        for kind, table in found.items():
            table.loc[net.gen.bus[g]] = inside[kind].loc[net.gen.bus[g]]
    return found


def with_units(net, case, faulted):
    tables = net.gen.copy(), net.trafo.copy(), net.sgen.copy()
    if case == "max":
        correct_units(net, faulted)
    # in a unit the source has the generator's rated voltage; what converters add is on top of that and not raised
    lift = 1.0 if faulted is None else net.gen.vn_kv[faulted] / net.bus.vn_kv[net.gen.bus[faulted]]
    everything = {kind: calculate(net, fault, case) for kind, fault in FAULTS.items()}
    net.sgen["in_service"] = False
    machines = {kind: calculate(net, fault, case) for kind, fault in FAULTS.items()}
    net.gen["rdss_ohm"] = 0.0
    without_r2 = calculate(net, "3ph", case)
    net.gen, net.trafo, net.sgen = tables
    found = {}
    for kind in FAULTS:
        converters = (everything[kind]["ikss_ka"] / machines[kind]["ikss_ka"] - 1.0).fillna(0.0)
        change = pd.DataFrame(1.0, index=net.bus.index, columns=["ik", "3i0"])
        if kind != "3psc":
            for bus in net.bus.index[machines[kind]["ikss_ka"] > 0]:
                change.loc[bus] = change_with_z2(FAULTS[kind], machines[kind].loc[bus], without_r2.loc[bus])
        found[kind] = change.mul(lift + converters, axis=0)
        found[kind]["ik"] *= machines[kind]["ikss_ka"]
        found[kind]["3i0"] *= machines[kind].get("ikss_e_ka", np.nan)
    return found


def correct_units(net, faulted):
    """Factors of power station units for the highest currents, through what perunit does read.

    ``pg_percent`` divides K_G, and a transformer whose impedance is ``s``
    times its own ends up, with the factor K_T perunit gives it, at the
    impedance a unit has. The reactance of the transformer in K_S is related
    to the generator's rating: with its own rating the currents differ by up
    to 0.6 % from PowerFactory's.
    """
    units = power_station_units(net)
    for g, gen in net.gen[net.gen.in_service].iterrows():
        sin_phi = math.sqrt(1.0 - gen.cos_phi**2)
        in_unit = C_MAX / (1.0 + gen.xdss_pu * sin_phi)
        own = wanted = net.bus.vn_kv[gen.bus] / gen.vn_kv * in_unit
        if g in units:
            trafo = net.trafo.loc[units[g]]
            x_t = math.sqrt(trafo.vk_percent**2 - trafo.vkr_percent**2) / 100.0
            on_generator = x_t * (trafo.vn_lv_kv**2 / trafo.sn_mva) / (gen.vn_kv**2 / gen.sn_mva)
            ratio = net.bus.vn_kv[trafo.hv_bus] / gen.vn_kv * trafo.vn_lv_kv / trafo.vn_hv_kv
            k_s = ratio**2 * C_MAX / (1.0 + abs(gen.xdss_pu - on_generator) * sin_phi)
            wanted, of_trafo = (in_unit, 1.0) if g == faulted else (k_s, k_s)
            scale = of_trafo / (0.95 * C_MAX - 0.6 * x_t * of_trafo)
            net.trafo.loc[units[g], ["vk_percent", "vkr_percent"]] *= scale
        net.gen.loc[g, "pg_percent"] = 100.0 * (own / wanted - 1.0)


def change_with_z2(fault, result, without_r2):
    """The factors on Ik" and 3 I0 if the negative-sequence impedance is that of a generator without resistance."""
    z1, z2 = complex(result.rk_ohm, result.xk_ohm), complex(without_r2.rk_ohm, without_r2.xk_ohm)
    z0 = complex(result.rk0_ohm, result.xk0_ohm) if result.get("zero_path", 0) else None
    before, after = (sequence_currents(fault, z1, z, z0) for z in (z1, z2))
    turn = np.exp(2j * np.pi / 3)
    lines = np.array([[1, 1, 1], [1, turn**2, turn], [1, turn, turn**2]])
    return [abs(lines @ after).max() / abs(lines @ before).max(), abs(after[0] / before[0]) if before[0] else 1.0]


def sequence_currents(fault, z1, z2, z0):
    """Zero, positive and negative sequence of the current into the fault, for a source of one."""
    if fault == "1ph":
        return np.ones(3) / (z1 + z2 + z0)
    if fault == "2ph" or z0 is None:
        return np.array([0, 1, -1]) / (z1 + z2)
    positive = 1.0 / (z1 + z2 * z0 / (z2 + z0))
    left = 1.0 - z1 * positive
    return np.array([-left / z0, positive, -left / z2])
