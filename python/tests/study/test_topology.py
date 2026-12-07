"""Connectivity after a contingency and the automatic actions (framework 4.2, 7.4)."""

from __future__ import annotations

import pytest

import mini
from perunit_study.topology import NO_EVENT, Contingency, analyse, components


def run(model, cfg, ties, pcc, event=NO_EVENT, dispatch=None):
    state = model.initial_state({**ties, **pcc}, config=cfg)
    return analyse(model, state.switches, dispatch or {}, event, cfg), state


def test_components_follow_switches_and_outages(model, cfg):
    state = model.initial_state({**mini.SPLIT, **mini.ISLAND}, config=cfg)
    parts = components(model, state.switches)
    assert frozenset({"BUS_GRID_35_MINE"}) in parts and frozenset({"BUS_GRID_35_NEW"}) in parts
    side_i = next(p for p in parts if "BUS_NEW_35_I" in p)
    assert {"BUS_LOAD_35_I", "BUS_LOAD_10_I", "BUS_BESS_A_LV", "BUS_PV_A_LV"} <= side_i and "BUS_NEW_35_II" not in side_i
    cut = components(model, state.switches, outages={"LINE_STATION_I"})
    assert not any({"BUS_NEW_35_I", "BUS_LOAD_35_I"} <= p for p in cut)
    assert not any("BUS_NEW_35_I" in p for p in components(model, state.switches, dead_buses={"BUS_NEW_35_I"}))


def test_initial_state_holds_every_switch_tap_and_capacitor(model, cfg):
    state = model.initial_state({**mini.ALL_TIES, **mini.MINE}, config=cfg)
    assert state.switches["SW_PCC_MINE_35"] and not state.switches["SW_PCC_NEW_35"]
    assert state.switches["TR_MAIN_I:HV"] and state.switches["TR_MAIN_II:LV"]  # pseudo switches of the main transformers
    assert {"SW_ZIG_I", "SW_ZIG_II"} <= set(state.switches)
    assert set(state.taps.values()) == {0} and "TR_MAIN_I" in state.taps
    assert state.capacitors == {"CAP_LOAD_I": False}
    assert model.pcc_mode(state.switches) == "MINE"
    with pytest.raises(KeyError):
        model.initial_state({"SW_NOT_THERE": True}, config=cfg)


def test_grid_connected_one_island_grid_is_the_reference_and_earthing_is_out(model, cfg):
    topo, _ = run(model, cfg, mini.ALL_TIES, mini.MINE)
    assert topo.pcc == "MINE" and not topo.violations
    (island,) = [i for i in topo.islands if i.energized]
    assert island.reference == ("grid", "GRID_35_MINE")
    assert not topo.switches["SW_ZIG_I"] and not topo.switches["SW_ZIG_II"]  # default had ZIG_II closed
    assert island.earthing_in_service == []


def test_islanded_storage_is_the_reference_and_one_earthing_transformer_per_island(model, cfg):
    topo, _ = run(model, cfg, mini.ALL_TIES, mini.ISLAND)
    (island,) = [i for i in topo.islands if i.energized]
    assert island.reference == ("bess", "BESS_A")  # storage before generators, lowest ID
    assert island.earthing_in_service == ["ZIG_I"] and not topo.switches["SW_ZIG_II"]

    topo, _ = run(model, cfg, mini.SPLIT, mini.ISLAND)
    refs = sorted(i.reference for i in topo.islands if i.energized)
    assert refs == [("bess", "BESS_A"), ("bess", "BESS_C")]
    assert sorted(z for i in topo.islands for z in i.earthing_in_service) == ["ZIG_I", "ZIG_II"]
    assert not topo.violations  # split while islanded is allowed, each island forms its grid


def test_split_while_grid_connected_is_a_violation(model, cfg):
    topo, _ = run(model, cfg, mini.SPLIT, mini.MINE)
    assert topo.violations == ["SPLIT_WHEN_GRID_CONNECTED"]
    # ... and so is losing the bus the closed PCC breaker stands at
    topo, _ = run(model, cfg, mini.ALL_TIES, mini.NEW, Contingency("F", "母线故障", dead_buses=frozenset({"BUS_NEW_35_I"})))
    assert topo.violations == ["SPLIT_WHEN_GRID_CONNECTED"]


def test_a_dead_island_is_a_violation(model, cfg):
    data = mini.mini_model()
    data["generators"] = [g for g in data["generators"] if g["id"] != "GEN_B"]
    data["switches"] = [s for s in data["switches"] if s["id"] != "SW_GEN_B"]
    from perunit_study.model import NetworkModel

    topo, _ = run(NetworkModel(data, cfg), cfg, mini.SPLIT, mini.ISLAND, Contingency("O", "元件N-1", outages=frozenset({"LINE_STATION_II"})))
    assert topo.violations == ["DEAD_ISLAND"]


def test_a_bus_fault_trips_every_breaker_at_the_bus(model, cfg):
    fault = Contingency("BUSFAULT", "母线故障", dead_buses=frozenset({"BUS_LOAD_10_I"}))
    topo, state = run(model, cfg, mini.ALL_TIES, mini.MINE, fault)
    for sid in ("SW_TIE_LOAD_10", "SW_LOAD_I_IMPORTANT", "SW_MOTOR_I", "SW_CAP_LOAD_I", "SW_GEN_A", "TR_MAIN_I:LV"):
        assert not topo.switches[sid], sid
    assert topo.switches["TR_MAIN_I:HV"] and "TR_MAIN_I" in topo.out_of_service
    assert not topo.energized("BUS_LOAD_10_I")
    assert state.switches["SW_TIE_LOAD_10"]  # the input state is left as it was


def test_a_load_station_on_its_own_opens_its_main_transformers_and_runs_on_generators(model, cfg):
    # islanded, new-energy bus section I faulted: load side I has lost the station and has no grid
    fault = Contingency("BUSFAULT", "母线故障", dead_buses=frozenset({"BUS_NEW_35_I"}))
    topo, _ = run(model, cfg, mini.SPLIT, mini.ISLAND, fault)
    assert not topo.violations
    assert topo.separated == ["TR_MAIN_I"] and "TR_MAIN_I" in topo.out_of_service
    assert not topo.switches["TR_MAIN_I:HV"] and not topo.switches["TR_MAIN_I:LV"]
    assert topo.intentionally_dead == {"BUS_LOAD_35_I"} and not topo.energized("BUS_LOAD_35_I")
    assert topo.started == ["GEN_A"] and topo.switches["SW_GEN_A"]
    assert topo.island_of("BUS_LOAD_10_I").reference == ("generator", "GEN_A")
    # the other side keeps its storage, its 35 kV and one earthing transformer
    other = topo.island_of("BUS_NEW_35_II")
    assert other.reference == ("bess", "BESS_C") and other.earthing_in_service == ["ZIG_II"]
    assert topo.island_of("BUS_LOAD_10_I").earthing_in_service == []
    # the PV feeder of the dead section hangs on nothing and takes no part
    assert not topo.energized("BUS_PV_A_LV")


def test_station_separation_can_be_switched_off(model, cfg):
    cfg["station_separation"]["enabled"] = False
    fault = Contingency("BUSFAULT", "母线故障", dead_buses=frozenset({"BUS_NEW_35_I"}))
    topo, _ = run(model, cfg, mini.SPLIT, mini.ISLAND, fault)
    assert topo.separated == [] and topo.energized("BUS_LOAD_35_I")  # 35 kV stays live, without an earthing source


def test_generator_breaker_follows_the_dispatch(model, cfg):
    topo, _ = run(model, cfg, mini.ALL_TIES, mini.ISLAND, dispatch={"GEN_A": 5.0})
    assert topo.switches["SW_GEN_A"] and not topo.switches["SW_GEN_B"] and topo.started == []
    assert topo.island_of("BUS_LOAD_10_I").reference == ("bess", "BESS_A")


def test_interlock_as_given_leaves_the_earthing_breakers_alone(model, cfg):
    cfg["grounding"]["interlock"]["grid_connected"] = "as_given"
    topo, _ = run(model, cfg, mini.ALL_TIES, mini.MINE)
    assert topo.switches["SW_ZIG_II"] and [i.earthing_in_service for i in topo.islands if i.energized] == [["ZIG_II"]]


def test_unknown_elements_are_refused(model, cfg):
    with pytest.raises(KeyError):
        run(model, cfg, mini.ALL_TIES, mini.MINE, Contingency("X", "元件N-1", outages=frozenset({"LINE_NOWHERE"})))
