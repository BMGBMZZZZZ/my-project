"""Connectivity after a contingency and the automatic actions (framework 4.2, 7.4)."""

from __future__ import annotations

import pytest

import mini
from perunit_study.model import NetworkModel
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


class TestRings:
    """The ring rules of the mode tables, judged on the network after the event."""

    def test_both_35kv_ties_may_be_closed(self, model, cfg):
        # the same network as a single bus with the other tie closed, which was always allowed
        assert run(model, cfg, mini.BOTH_35, mini.MINE)[0].violations == []

    def test_the_station_ring_rule_when_switched_on(self, model, cfg):
        cfg["interlocks"]["forbid_station_ring_via_both_ties"] = True
        topo, _ = run(model, cfg, mini.BOTH_35, mini.MINE)
        assert topo.violations == ["STATION_RING_VIA_BOTH_TIES"]

    @pytest.mark.parametrize("line", ["LINE_STATION_I", "LINE_STATION_II"])
    def test_with_one_station_line_out_both_ties_may_be_closed(self, model, cfg, line):
        cfg["interlocks"]["forbid_station_ring_via_both_ties"] = True
        topo, _ = run(model, cfg, mini.BOTH_35, mini.MINE, Contingency("O", "元件N-1", outages=frozenset({line})))
        assert topo.violations == []
        (island,) = [i for i in topo.islands if i.energized]
        assert {"BUS_NEW_35_I", "BUS_NEW_35_II", "BUS_LOAD_10_I", "BUS_LOAD_10_II"} <= island.buses  # nothing is cut off

    def test_a_bus_fault_that_takes_a_station_line_breaks_the_ring_too(self, model, cfg):
        cfg["interlocks"]["forbid_station_ring_via_both_ties"] = True
        # the fault opens the tie at the dead bus, so this is no longer "both ties closed"
        topo, _ = run(model, cfg, mini.BOTH_35, mini.MINE, Contingency("F", "母线故障", dead_buses=frozenset({"BUS_NEW_35_II"})))
        assert "STATION_RING_VIA_BOTH_TIES" not in topo.violations

    def test_ring_across_35_and_10kv(self, model, cfg):
        assert run(model, cfg, mini.EM_RING, mini.ISLAND)[0].violations == ["EM_RING_35_10"]
        for out in ("LINE_STATION_I", "TR_MAIN_II"):  # either breaks it
            topo, _ = run(model, cfg, mini.EM_RING, mini.ISLAND, Contingency("O", "元件N-1", outages=frozenset({out})))
            assert "EM_RING_35_10" not in topo.violations, out

    def test_main_transformers_in_parallel_are_no_ring(self, model, cfg):
        assert run(model, cfg, mini.ALL_TIES, mini.MINE)[0].violations == []  # load side joined at 35 and at 10 kV

    def test_the_rules_can_be_switched_off(self, model, cfg):
        cfg["interlocks"]["forbid_station_ring_via_both_ties"] = False
        cfg["interlocks"]["forbid_em_ring_35_10"] = False
        assert run(model, cfg, mini.BOTH_35, mini.MINE)[0].violations == []
        assert run(model, cfg, mini.EM_RING, mini.ISLAND)[0].violations == []


class TestTransferThroughThe10kvTie:
    """35 kV power between the stations must not pass through the 10 kV tie (confirmed 2026-12-07)."""

    @staticmethod
    def out(line):
        return Contingency("O", "元件N-1", outages=frozenset({line}))

    def test_grid_and_new_energy_station_joined_only_through_the_10kv_side(self, model, cfg):
        # grid - load 35 I - TR I - 10 kV tie - TR II - load 35 II - line II - new-energy station
        topo, _ = run(model, cfg, mini.EM_RING, mini.MINE, self.out("LINE_STATION_I"))
        assert topo.violations == ["TRANSFER_35_VIA_10_TIE"]

    def test_a_section_that_is_only_energized_backwards_transfers_nothing(self, model, cfg):
        # supply at the new-energy station: load 35 I hangs on TR I with nothing behind it
        assert run(model, cfg, mini.EM_RING, mini.NEW, self.out("LINE_STATION_I"))[0].violations == []
        # supply at load 35 I, line II out: the same for load 35 II
        assert run(model, cfg, mini.EM_RING, mini.MINE, self.out("LINE_STATION_II"))[0].violations == []

    def test_a_10kv_tie_that_only_carries_10kv_load_is_allowed(self, model, cfg):
        topo, _ = run(model, cfg, mini.EM_RING, mini.MINE, self.out("TR_MAIN_II"))
        assert topo.violations == []

    def test_without_an_event_the_mode_table_decides(self, model, cfg):
        # two halves joined at 10 kV only is a legal mode of the tables (T4-M04 to M06)
        assert run(model, cfg, mini.COUPLED_AT_10, mini.MINE)[0].violations == []
        cfg["interlocks"]["forbid_35kv_transfer_via_10kv_tie"] = "always"
        assert run(model, cfg, mini.COUPLED_AT_10, mini.MINE)[0].violations == ["TRANSFER_35_VIA_10_TIE"]

    def test_the_rule_can_be_switched_off(self, model, cfg):
        cfg["interlocks"]["forbid_35kv_transfer_via_10kv_tie"] = "never"
        assert run(model, cfg, mini.EM_RING, mini.MINE, self.out("LINE_STATION_I"))[0].violations == []

    def test_an_unknown_scope_is_refused(self, model, cfg):
        cfg["interlocks"]["forbid_35kv_transfer_via_10kv_tie"] = True
        with pytest.raises(ValueError):
            run(model, cfg, mini.EM_RING, mini.MINE)


class TestGeneratorsAreNotRunInParallel:
    """Confirmed 2026-12-08: one generator per electrical island, whichever way the two would be joined."""

    BOTH = {"GEN_A": 10.0, "GEN_B": 10.0}

    def test_on_one_10kv_section(self, model, cfg):
        assert "GENERATORS_IN_PARALLEL" in run(model, cfg, mini.COUPLED_AT_10, mini.ISLAND, dispatch=self.BOTH)[0].violations

    def test_through_the_35kv_with_the_10kv_tie_open(self, model, cfg):
        ties = {"SW_TIE_NEW_35": True, "SW_TIE_LOAD_35": True, "SW_TIE_LOAD_10": False}
        assert "GENERATORS_IN_PARALLEL" in run(model, cfg, ties, mini.ISLAND, dispatch=self.BOTH)[0].violations

    def test_each_in_an_island_of_its_own_is_allowed(self, model, cfg):
        assert "GENERATORS_IN_PARALLEL" not in run(model, cfg, mini.SPLIT, mini.ISLAND, dispatch=self.BOTH)[0].violations

    def test_one_alone_is_allowed(self, model, cfg):
        assert "GENERATORS_IN_PARALLEL" not in run(model, cfg, mini.COUPLED_AT_10, mini.ISLAND, dispatch={"GEN_B": 10.0})[0].violations

    def test_the_rule_can_be_switched_off(self, model, cfg):
        cfg["interlocks"]["forbid_parallel_generators"] = False
        assert "GENERATORS_IN_PARALLEL" not in run(model, cfg, mini.COUPLED_AT_10, mini.ISLAND, dispatch=self.BOTH)[0].violations


def test_real_transformer_breakers_take_the_place_of_the_pseudo_switches(cfg):
    """The corrected TR4 inputs give each main transformer a breaker per side: those are what trips and separates."""
    real = NetworkModel(mini.with_transformer_breakers(mini.mini_model()), cfg)
    assert real.pseudo_switches == {} and real.separation_switches["TR_MAIN_I"] == ("SW_TR_MAIN_I_HV", "SW_TR_MAIN_I_LV")
    fault = Contingency("BUSFAULT", "母线故障", dead_buses=frozenset({"BUS_NEW_35_I"}))
    topo, _ = run(real, cfg, mini.SPLIT, mini.ISLAND, fault)
    assert topo.separated == ["TR_MAIN_I"] and "TR_MAIN_I" in topo.out_of_service
    assert not topo.switches["SW_TR_MAIN_I_HV"] and not topo.switches["SW_TR_MAIN_I_LV"] and topo.switches["SW_TR_MAIN_II_HV"]
    assert topo.island_of("BUS_LOAD_10_I").reference == ("generator", "GEN_A")
    # the same islands, references and dead buses as with the pseudo switches
    pseudo = NetworkModel(mini.mini_model(), cfg)
    other, _ = run(pseudo, cfg, mini.SPLIT, mini.ISLAND, fault)
    assert [(sorted(i.buses), i.reference) for i in topo.islands] == [(sorted(i.buses), i.reference) for i in other.islands]
    assert topo.out_of_service == other.out_of_service and topo.intentionally_dead == other.intentionally_dead
    # a fault at the 10 kV bus trips the breaker at that side only
    fault = Contingency("BUSFAULT", "母线故障", dead_buses=frozenset({"BUS_LOAD_10_I"}))
    topo, _ = run(real, cfg, mini.ALL_TIES, mini.MINE, fault)
    assert not topo.switches["SW_TR_MAIN_I_LV"] and topo.switches["SW_TR_MAIN_I_HV"] and "TR_MAIN_I" in topo.out_of_service
