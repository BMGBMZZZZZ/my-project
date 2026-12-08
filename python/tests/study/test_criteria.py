"""The criteria of framework 5.1, on results built by hand."""

from __future__ import annotations

import pytest

import mini
from perunit_study import criteria
from perunit_study.solve import Result
from perunit_study.topology import NO_EVENT, Contingency, analyse


def case(model, cfg, ties, pcc, *, event=NO_EVENT, tier="normal", **fields):
    state = model.initial_state({**ties, **pcc}, config=cfg)
    topology = analyse(model, state.switches, {}, event, cfg)
    result = Result(topology, solved=True, converged=True, **fields)
    return criteria.Case(model, result, cfg, tier)


@pytest.mark.parametrize(
    "tier, bus, vm, passes",
    [
        ("normal", "BUS_NEW_35_I", 0.971, True),  # 35 kV normal: -3 % .. +7 %
        ("normal", "BUS_NEW_35_I", 0.969, False),
        ("normal", "BUS_NEW_35_I", 1.069, True),
        ("normal", "BUS_NEW_35_I", 1.071, False),
        ("normal", "BUS_LOAD_10_I", 0.931, True),  # 10 kV normal: +-7 %
        ("normal", "BUS_LOAD_10_I", 0.929, False),
        ("post_contingency", "BUS_NEW_35_I", 0.901, True),  # after a contingency: +-10 %
        ("post_contingency", "BUS_NEW_35_I", 0.899, False),
        ("post_contingency", "BUS_LOAD_10_I", 1.101, False),
        ("post_contingency", "BUS_LOAD_10_I", 1.099, True),
    ],
)
def test_voltage_bands_by_level_and_tier(model, cfg, tier, bus, vm, passes):
    v = criteria.voltage(case(model, cfg, mini.ALL_TIES, mini.MINE, tier=tier, bus_vm_pu={bus: vm}))
    assert v.passed is passes and (v.margin >= 0) is passes and bus in v.detail


def test_voltage_margin_is_the_distance_to_the_nearer_limit(model, cfg):
    v = criteria.voltage(case(model, cfg, mini.ALL_TIES, mini.MINE, bus_vm_pu={"BUS_NEW_35_I": 1.0, "BUS_LOAD_10_I": 0.95}))
    assert v.margin == pytest.approx(0.02) and "BUS_LOAD_10_I" in v.detail  # 10 kV: -5 % against -7 %; 35 kV has 3 %


def test_voltage_limits_come_from_the_configuration(model, cfg):
    vm = {"BUS_NEW_35_I": 0.96}
    assert not criteria.voltage(case(model, cfg, mini.ALL_TIES, mini.MINE, bus_vm_pu=vm)).passed
    cfg["voltage"]["normal"]["35"]["lower"] = -0.05
    assert criteria.voltage(case(model, cfg, mini.ALL_TIES, mini.MINE, bus_vm_pu=vm)).passed


def test_voltage_ignores_low_voltage_terminals_and_the_grid_equivalent(model, cfg):
    vm = {"BUS_BESS_A_LV": 0.5, "BUS_GRID_35_MINE": 1.5}
    assert not criteria.voltage(case(model, cfg, mini.ALL_TIES, mini.MINE, bus_vm_pu=vm)).evaluated


def test_loading_limits(model, cfg):
    c = case(model, cfg, mini.ALL_TIES, mini.MINE, line_loading_percent={"LINE_STATION_I": 100.0, "LINE_PV_A": 40.0},
             trafo_loading_percent={"TR_MAIN_I": 100.1, "TR_PV_A": 140.0})
    line, trafo = criteria.line_loading(c), criteria.trafo_loading(c)
    assert line.passed and line.margin == 0.0
    assert not trafo.passed and trafo.margin == pytest.approx(-0.4) and "TR_PV_A" in trafo.detail  # unit transformers are judged too
    cfg["loading"]["judged_transformers"] = ["TR_MAIN_I", "TR_MAIN_II"]
    trafo = criteria.trafo_loading(c)
    assert not trafo.passed and trafo.margin == pytest.approx(-0.001) and "TR_MAIN_I" in trafo.detail
    cfg["loading"]["trafo_max_percent"] = 110.0
    assert criteria.trafo_loading(c).passed


def test_main_transformers_may_run_at_their_short_time_limit_after_a_contingency(model, cfg):
    """Confirmed 2026-12-08: 130 % for the two main transformers in any case with a contingency (assumed value)."""
    loading = {"TR_MAIN_I": 129.0, "TR_PV_A": 99.0}
    outage = Contingency("O", "元件N-1", outages=frozenset({"TR_MAIN_II"}))
    fault = Contingency("F", "母线故障", dead_buses=frozenset({"BUS_LOAD_10_II"}))
    v = criteria.trafo_loading(case(model, cfg, mini.ALL_TIES, mini.MINE, trafo_loading_percent=loading))
    assert not v.passed and v.margin == pytest.approx(-0.29) and v.detail == "TR_MAIN_I 129.0%"  # no contingency: 100 %
    for event in (outage, fault):
        v = criteria.trafo_loading(case(model, cfg, mini.ALL_TIES, mini.MINE, event=event, trafo_loading_percent=loading))
        assert v.passed and v.margin == pytest.approx(0.01) and v.detail in ("TR_MAIN_I 129.0% of 130%", "TR_PV_A 99.0%")
    v = criteria.trafo_loading(case(model, cfg, mini.ALL_TIES, mini.MINE, event=outage, trafo_loading_percent={"TR_MAIN_I": 131.0}))
    assert not v.passed and v.margin == pytest.approx(-0.01)
    # unit transformers keep 100 % after a contingency
    v = criteria.trafo_loading(case(model, cfg, mini.ALL_TIES, mini.MINE, event=outage, trafo_loading_percent={"TR_MAIN_I": 120.0, "TR_PV_A": 101.0}))
    assert not v.passed and v.detail == "TR_PV_A 101.0%"


def test_source_capacity_judges_every_source_on_and_off_grid(model, cfg):
    pq = {"BESS_A": (20.0, 16.0), "PV_A": (25.0, 0.0), "GEN_A": (10.0, 0.0)}  # BESS_A: 25.6 MVA on 25.2
    for pcc in (mini.ISLAND, mini.MINE):  # grid connected as well
        v = criteria.source_capacity(case(model, cfg, mini.ALL_TIES, pcc, source_pq=pq))
        assert not v.passed and "BESS_A" in v.detail and v.margin == pytest.approx((100 - 100 * 25.612 / 25.2) / 100, abs=1e-4)
    # PV converters are judged against 110 %: 27 MW on 25.6 MVA (105.5 %) is within it, and the storage converter stays the worst
    v = criteria.source_capacity(case(model, cfg, mini.ALL_TIES, mini.MINE, source_pq={**pq, "PV_A": (27.0, 0.0)}))
    assert "BESS_A" in v.detail
    v = criteria.source_capacity(case(model, cfg, mini.ALL_TIES, mini.MINE, source_pq={"PV_A": (27.0, 0.0)}))
    assert v.passed and v.margin == pytest.approx(1.10 - 27.0 / 25.6)
    v = criteria.source_capacity(case(model, cfg, mini.ALL_TIES, mini.MINE, source_pq={**pq, "PV_A": (29.0, 0.0)}))
    assert not v.passed and "PV_A" in v.detail and v.margin == pytest.approx(1.10 - 29.0 / 25.6)  # 113.3 %: the smaller margin
    cfg["source_capacity"].update(applies_when="island", judged_kinds=["bess", "generator"])
    assert not criteria.source_capacity(case(model, cfg, mini.ALL_TIES, mini.MINE, source_pq=pq)).evaluated
    cfg["source_capacity"]["max_percent_of_sn"] = {"bess": 105.0, "generator": 105.0}
    assert criteria.source_capacity(case(model, cfg, mini.ALL_TIES, mini.ISLAND, source_pq=pq)).passed


def test_power_factor_at_the_pcc_judges_the_reactive_power_drawn(model, cfg):
    """Target 0.95: at 10 MW the PCC may draw 10 tan(acos 0.95) = 3.287 Mvar, with 0.01 Mvar of tolerance."""
    def judged(p, q, pcc=mini.MINE):
        return criteria.pcc_power_factor(case(model, cfg, mini.ALL_TIES, pcc, grid_pq={"GRID_35_MINE": (p, q)} if pcc is mini.MINE else {}))

    assert criteria.pcc_reactive_limit(10.0, cfg) == pytest.approx(3.2868, abs=1e-4)
    assert judged(10.0, 3.29).passed and not judged(10.0, 3.30).passed
    assert judged(-10.0, 3.29).passed and not judged(-10.0, 3.30).passed  # feeding active power back: the same allowance
    assert judged(10.0, -5.0).passed  # reactive power sent back is not judged
    assert not judged(0.0, 0.02).passed and judged(0.0, 0.005).passed  # no exchange of active power: nothing may be drawn
    v = judged(10.0, 3.30)
    assert v.margin is None and "allowed 3.287 Mvar" in v.detail
    assert not judged(10.0, 9.0, mini.ISLAND).evaluated
    cfg["pcc_power_factor_min"]["judged"] = False
    assert not judged(10.0, 9.0).evaluated


def test_supply_counts_critical_loads_but_not_those_at_the_faulted_bus(model, cfg):
    fault = Contingency("F", "母线故障", dead_buses=frozenset({"BUS_LOAD_10_I"}))
    served = {"LOAD_I_IMPORTANT": False, "LOAD_II_IMPORTANT": True, "MOTOR_I": False}
    assert criteria.supply(case(model, cfg, mini.SPLIT, mini.ISLAND, event=fault, served=served)).passed
    v = criteria.supply(case(model, cfg, mini.SPLIT, mini.ISLAND, served={"LOAD_I_IMPORTANT": True, "LOAD_II_IMPORTANT": False}))
    assert not v.passed and v.detail == "LOAD_II_IMPORTANT"
    cfg["supply"]["exclude_loads_on_faulted_bus"] = False
    assert not criteria.supply(case(model, cfg, mini.SPLIT, mini.ISLAND, event=fault, served=served)).passed


def test_interlock_and_power_flow(model, cfg):
    c = case(model, cfg, mini.SPLIT, mini.MINE)
    assert not criteria.interlock(c).passed and "SPLIT_WHEN_GRID_CONNECTED" in criteria.interlock(c).detail
    c.result.converged = False
    assert not criteria.power_flow(c).passed
    c.result.solved = False
    assert not criteria.power_flow(c).evaluated and not criteria.voltage(c).evaluated


class TestGrounding:
    """Framework 7.4: 35 kV only; none when grid connected, exactly one per island when islanded."""

    def test_the_interlock_satisfies_it(self, model, cfg):
        for ties in (mini.ALL_TIES, mini.SPLIT):
            assert criteria.grounding(case(model, cfg, ties, mini.ISLAND)).passed
        assert criteria.grounding(case(model, cfg, mini.ALL_TIES, mini.MINE)).passed

    def test_grid_connected_with_an_earthing_transformer_in_service_fails(self, model, cfg):
        cfg["grounding"]["interlock"]["grid_connected"] = "as_given"  # default position: ZIG_II closed
        v = criteria.grounding(case(model, cfg, mini.ALL_TIES, mini.MINE))
        assert not v.passed and "ZIG_II" in v.detail

    def test_an_island_without_one_fails(self, model, cfg):
        cfg["grounding"]["interlock"]["island"] = "as_given"  # ZIG_I open, ZIG_II closed
        v = criteria.grounding(case(model, cfg, mini.SPLIT, mini.ISLAND))
        assert not v.passed and v.detail == "0 in the island of BUS_LOAD_10_I"

    def test_an_island_with_two_fails(self, model, cfg):
        cfg["grounding"]["interlock"]["island"] = "as_given"
        c = case(model, cfg, mini.ALL_TIES, mini.ISLAND)
        assert criteria.grounding(c).passed  # one island, ZIG_II alone
        c.result.topology.islands[[i.energized for i in c.result.topology.islands].index(True)].earthing_in_service = ["ZIG_I", "ZIG_II"]
        v = criteria.grounding(c)
        assert not v.passed and v.detail.startswith("2 in the island")

    def test_a_part_whose_35kv_was_taken_out_is_not_judged(self, model, cfg):
        fault = Contingency("F", "母线故障", dead_buses=frozenset({"BUS_NEW_35_I"}))
        c = case(model, cfg, mini.SPLIT, mini.ISLAND, event=fault)
        assert c.result.topology.island_of("BUS_LOAD_10_I").earthing_in_service == []
        assert criteria.grounding(c).passed

    def test_without_the_separation_the_generator_fed_35kv_has_no_earthing_source(self, model, cfg):
        cfg["station_separation"]["enabled"] = False
        fault = Contingency("F", "母线故障", dead_buses=frozenset({"BUS_NEW_35_I"}))
        assert not criteria.grounding(case(model, cfg, mini.SPLIT, mini.ISLAND, event=fault)).passed

    def test_the_level_is_configured_and_10kv_is_not_judged(self, model, cfg):
        cfg["grounding"]["voltage_level_kv"] = 110  # no bus of that level: nothing to judge
        cfg["grounding"]["interlock"]["island"] = "as_given"
        assert criteria.grounding(case(model, cfg, mini.SPLIT, mini.ISLAND)).passed


def test_voltage_judges_the_station_buses_only(model, cfg):
    """Confirmed 2026-12-08: the ends of the collector lines are recorded, not judged."""
    vm = {"BUS_NEW_35_I": 1.0, "BUS_BESS_A_HV": 1.09}  # the end of a collector line, above +7 %
    assert criteria.voltage(case(model, cfg, mini.ALL_TIES, mini.MINE, bus_vm_pu=vm)).passed
    assert not criteria.voltage_judged(model, "BUS_BESS_A_HV", cfg) and criteria.voltage_judged(model, "BUS_LOAD_10_I", cfg)
    cfg["voltage"]["judged_buses"] = "all"
    v = criteria.voltage(case(model, cfg, mini.ALL_TIES, mini.MINE, bus_vm_pu=vm))
    assert not v.passed and "BUS_BESS_A_HV" in v.detail


def test_capacitor_step_against_its_limit(model, cfg):
    """The judged change, +-4 % (confirmed 2026-12-08), is the corrected one where a grid is in service."""
    import dataclasses

    base = case(model, cfg, mini.ALL_TIES, mini.MINE)
    assert not criteria.capacitor_step(base).evaluated  # nothing computed
    effect = {"dv_judged_pu": -0.0391, "dv_judged_step": "CAP_LOAD_I:out@BUS_LOAD_10_I"}
    v = criteria.capacitor_step(dataclasses.replace(base, capacitor_step=effect))
    assert v.passed and v.margin == pytest.approx(0.04 - 0.0391) and "CAP_LOAD_I:out" in v.detail
    v = criteria.capacitor_step(dataclasses.replace(base, capacitor_step={**effect, "dv_judged_pu": 0.0401}))
    assert not v.passed and v.margin == pytest.approx(-0.0001)
    assert not criteria.capacitor_step(dataclasses.replace(base, capacitor_step={**effect, "dv_judged_pu": None})).evaluated  # no step had a solution
    assert criteria.ADDED_BY_E3 == ("short_circuit", "peak_current", "capacitor_step", "pcc_power_factor") and criteria.capacitor_step not in criteria.E2_CRITERIA
