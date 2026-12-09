"""Active power by frequency droop off grid (framework 6.1 and 9.4, stage E6): the shares by hand, then on a network."""

from __future__ import annotations

import copy

import pytest

import mini
from perunit_study import config as config_module
from perunit_study import droop
from perunit_study.model import NetworkModel
from perunit_study.solve import solve


def bess(name, p0, sn=25.2, percent=4.0):
    return droop.Unit(name, p0, sn, percent / 100.0, -sn, sn)


def test_two_equal_sources_share_a_deficit_equally():
    """Two 25.2 MW sources on 4 %, set to 5 and -3 MW, have to feed in 12 MW: 10 MW more, 5 MW each.

    df/fn = -5 / (25.2 / 0.04) = -1/126, df = -50/126 = -0.3968 Hz.
    """
    found = droop.share(12.0, [bess("A", 5.0), bess("B", -3.0)])
    assert found.feasible and found.at_limit == ()
    assert found.p_mw == pytest.approx({"A": 10.0, "B": 2.0}, abs=1e-12)
    assert found.x == pytest.approx(-1.0 / 126.0, abs=1e-15)
    assert 50.0 * found.x == pytest.approx(-0.396825, abs=1e-6)


def test_the_share_follows_rating_over_droop():
    """A: 20 MW on 4 % (500 MW per unit of frequency); B: 30 MW on 2 % (1500). 8 MW more: 2 MW and 6 MW, df = -8/2000 x 50 = -0.2 Hz."""
    a = droop.Unit("A", 10.0, 20.0, 0.04, -20.0, 20.0)
    b = droop.Unit("B", 10.0, 30.0, 0.02, -30.0, 30.0)
    found = droop.share(28.0, [a, b])
    assert found.p_mw == pytest.approx({"A": 12.0, "B": 16.0}, abs=1e-12)
    assert 50.0 * found.x == pytest.approx(-0.2, abs=1e-12)
    # nothing to make up: the set-points, rated frequency
    assert droop.share(20.0, [a, b]).x == pytest.approx(0.0, abs=1e-15)


def test_a_source_at_its_limit_stays_there_and_the_other_carries_on():
    """Set to 0 and 24 MW, 40 MW asked: an equal split would put B at 32 MW. B stays at 25.2 MW, A takes 14.8 MW.

    The frequency is that of A's droop: df = -14.8 / 630 x 50 = -1.1746 Hz.
    """
    found = droop.share(40.0, [bess("A", 0.0), bess("B", 24.0)])
    assert found.feasible and found.at_limit == ("B",)
    assert found.p_mw == pytest.approx({"A": 14.8, "B": 25.2}, abs=1e-12)
    assert 50.0 * found.x == pytest.approx(-1.174603, abs=1e-6)


def test_a_generator_does_not_run_backwards():
    """A 27 MW generator (0 to 27 MW) at 5 MW beside a storage converter at 10 MW; 2 MW asked.

    Along the droops the generator would go to -1.72 MW. It stays at 0, the
    converter feeds in the 2 MW: df = +8 / 630 x 50 = +0.6349 Hz.
    """
    generator = droop.Unit("G", 5.0, 27.0, 0.04, 0.0, 27.0)
    found = droop.share(2.0, [bess("A", 10.0), generator])
    assert found.at_limit == ("G",) and found.p_mw == pytest.approx({"A": 2.0, "G": 0.0}, abs=1e-12)
    assert 50.0 * found.x == pytest.approx(0.634921, abs=1e-6)


def test_beyond_all_limits_there_is_no_frequency():
    found = droop.share(60.0, [bess("A", 0.0), bess("B", 24.0)])
    assert not found.feasible and found.x is None
    assert found.p_mw == {"A": 25.2, "B": 25.2} and found.at_limit == ("A", "B")
    low = droop.share(-60.0, [bess("A", 0.0), bess("B", 24.0)])
    assert not low.feasible and low.p_mw == {"A": -25.2, "B": -25.2}
    # just at the limits is still shared
    edge = droop.share(50.4, [bess("A", 0.0), bess("B", 24.0)])
    assert edge.feasible and edge.p_mw == pytest.approx({"A": 25.2, "B": 25.2})


def test_units_are_made_by_the_rules_of_the_configuration(cfg):
    rule = cfg["droop"]
    assert rule["enabled"] is False  # the matrix of the study balances with one source; switching is not this stage's decision
    assert rule["droop_percent"] == {"default": 4.0, "by_source": {}} and rule["rated_frequency_hz"] == 50.0 and rule["flag_abs_df_hz"] == 0.5
    storage = droop.unit("BESS_A", "bess", {"sn_mva": 25.2}, 5.0, cfg)
    assert (storage.pn_mw, storage.p_min_mw, storage.p_max_mw, storage.droop, storage.p0_mw) == (25.2, -25.2, 25.2, 0.04, 5.0)
    generator = droop.unit("GEN_A", "generator", {"sn_mva": 33.75, "cos_phi": 0.8}, 0.0, cfg)
    assert (generator.pn_mw, generator.p_min_mw, generator.p_max_mw) == (27.0, 0.0, 27.0)
    cfg["droop"]["droop_percent"]["by_source"] = {"GEN_A": 5.0}  # each source can have its own
    assert droop.unit("GEN_A", "generator", {"sn_mva": 33.75, "cos_phi": 0.8}, 0.0, cfg).droop == 0.05
    assert droop.unit("BESS_A", "bess", {"sn_mva": 25.2}, 5.0, cfg).droop == 0.04


@pytest.mark.parametrize("percent", [0.0, -4.0, 101.0, "4", True])
def test_a_droop_outside_zero_to_a_hundred_percent_is_refused(cfg, percent):
    cfg["droop"]["droop_percent"]["default"] = percent
    with pytest.raises(config_module.ConfigError, match="droop_percent"):
        config_module.check(cfg)


# --- on a network: the three acceptance cases of E6 ---------------------------

DISPATCH = {"BESS_A": 5.0, "BESS_C": -3.0, "PV_A": 8.0, "LOAD_I_IMPORTANT": -6.0, "LOAD_II_IMPORTANT": -4.0, "MOTOR_I": -1.5, "GEN_A": 0.0}
ONE_ISLAND = {**mini.ALL_TIES, **mini.ISLAND}
GAIN = 25.2 / 0.04  # MW per unit of frequency of one storage converter


def with_droop(cfg, **rules):
    """Droop on; a lone source follows its droop line and no plant is turned down, unless ``rules`` say otherwise."""
    body = copy.deepcopy(cfg)
    body["droop"]["enabled"] = True
    body["droop"]["single_source_frequency"] = rules.get("single", "droop_line")
    body["droop"]["curtailment"]["enabled"] = rules.get("curtailment", False)
    return config_module.check(body)


@pytest.fixture(params=[False, True], ids=["baseline", "controls"])
def rules(request, cfg, cfg_controls):
    """Without the controls (the balancing converter holds its terminal voltage) and with them (the converters regulate their bus); a balancing source per island."""
    return config_module.with_balancing_source(cfg_controls) if request.param else cfg


def test_one_grid_forming_source_gives_the_result_of_the_balancing_node(rules, kernel):
    """Acceptance 1. BESS_C is switched off: BESS_A alone forms the island and carries what is asked."""
    network = NetworkModel(mini.mini_model(), rules)
    state = network.initial_state(ONE_ISLAND, config=rules).with_switches({"SW_LINE_BESS_C": False})
    named, _ = solve(network, state, DISPATCH, config=rules, kernel=kernel)
    shared, _ = solve(network, state, DISPATCH, config=with_droop(rules), kernel=kernel)
    assert named.converged and shared.converged
    for field in ("bus_vm_pu", "source_pq", "line_loading_percent", "trafo_loading_percent", "loss_mw", "power_flows"):
        assert getattr(shared, field) == getattr(named, field), field  # the same numbers, to the bit
    assert named.droop == [] and len(shared.droop) == 1
    entry = shared.droop[0]
    assert entry["single"] and entry["units"] == ["BESS_A"] and entry["at_limit"] == []
    # demand 11.5 MW, PV 8 MW: BESS_A feeds in 3.5 MW and the losses; set to 5 MW it is below its set-point, the frequency above 50 Hz
    p = shared.source_pq["BESS_A"][0]
    assert p == pytest.approx(3.5 + shared.loss_mw, abs=1e-6)
    assert entry["df_hz"] == pytest.approx(-(p - 5.0) / GAIN * 50.0, abs=1e-12) and 0.10 < entry["df_hz"] < 0.12


def test_the_sources_together_feed_in_the_demand_and_the_losses(rules, kernel):
    """Acceptance 2. Two equal converters move by the same amount from 5 and -3 MW; sources = demand + losses."""
    network = NetworkModel(mini.mini_model(), rules)
    state = network.initial_state(ONE_ISLAND, config=rules)
    named, _ = solve(network, state, DISPATCH, config=rules, kernel=kernel)
    shared, _ = solve(network, state, DISPATCH, config=with_droop(rules), kernel=kernel)
    assert shared.converged and shared.droop[0]["units"] == ["BESS_A", "BESS_C"] and not shared.droop[0]["single"]
    p_a, p_c = shared.source_pq["BESS_A"][0], shared.source_pq["BESS_C"][0]
    assert p_a - 5.0 == pytest.approx(p_c + 3.0, abs=2e-6)  # the same droop, the same rating: the same step
    assert sum(p for p, _ in shared.source_pq.values()) == pytest.approx(6.0 + 4.0 + 1.5 + shared.loss_mw, abs=1e-6)
    assert shared.source_pq["PV_A"][0] == 8.0  # not on droop
    # 11.5 MW of demand less 8 MW of PV and the 2 MW the set-points add up to: 1.5 MW and the losses to share, half each
    step = (1.5 + shared.loss_mw) / 2.0
    assert p_a == pytest.approx(5.0 + step, abs=2e-6)
    assert shared.droop[0]["df_hz"] == pytest.approx(-step / GAIN * 50.0, abs=1e-6) and -0.07 < shared.droop[0]["df_hz"] < -0.06
    # with a named balancing source BESS_C keeps its -3 MW and BESS_A takes all of it
    assert named.source_pq["BESS_C"][0] == -3.0 and named.source_pq["BESS_A"][0] == pytest.approx(5.0 + 2.0 * step, abs=0.02)  # the losses differ a little between the two


def test_a_running_generator_shares_in_proportion_to_its_rating(cfg, kernel):
    """A generator of 27 MW at 7 MW beside the two converters: every source moves by the same share of its rating."""
    network = NetworkModel(mini.mini_model(), cfg)
    state = network.initial_state(ONE_ISLAND, config=cfg)
    shared, _ = solve(network, state, {**DISPATCH, "GEN_A": 7.0}, config=with_droop(cfg), kernel=kernel)
    assert shared.converged and shared.droop[0]["units"] == ["BESS_A", "BESS_C", "GEN_A"]
    x = shared.droop[0]["df_hz"] / 50.0
    for source, p0, pn in (("BESS_A", 5.0, 25.2), ("BESS_C", -3.0, 25.2), ("GEN_A", 7.0, 27.0)):
        assert shared.source_pq[source][0] == pytest.approx(p0 - pn / 0.04 * x, abs=2e-6), source
    assert x > 0.0  # 9 MW set against 3.5 MW asked: the sources back off, the frequency is above 50 Hz


def test_a_source_at_its_limit_leaves_the_rest_to_the_others(rules, kernel):
    """Acceptance 3. BESS_C set to 24 MW of its 25.2, BESS_A to 0, 40 MW of load: BESS_C stops at 25.2 MW, BESS_A takes the rest."""
    network = NetworkModel(mini.mini_model(), rules)
    state = network.initial_state(ONE_ISLAND, config=rules)
    dispatch = {"BESS_A": 0.0, "BESS_C": 24.0, "LOAD_I_IMPORTANT": -20.0, "LOAD_II_IMPORTANT": -20.0}
    shared, _ = solve(network, state, dispatch, config=with_droop(rules), kernel=kernel)
    assert shared.converged
    entry = shared.droop[0]
    assert entry["at_limit"] == ["BESS_C"] and entry["feasible"]
    p_a, p_c = shared.source_pq["BESS_A"][0], shared.source_pq["BESS_C"][0]
    assert p_c == pytest.approx(25.2, abs=1e-9) and p_a == pytest.approx(40.0 + shared.loss_mw - 25.2, abs=2e-6)
    assert all(abs(p) <= 25.2 + 1e-9 for p in (p_a, p_c))
    assert entry["df_hz"] == pytest.approx(-p_a / GAIN * 50.0, abs=1e-6) and entry["df_hz"] < -1.1  # the droop of the one that is free
    # with 60 MW of load both are at their limit and there is no frequency: the power flow's balancing source takes the rest
    over, _ = solve(network, state, {**dispatch, "LOAD_I_IMPORTANT": -30.0, "LOAD_II_IMPORTANT": -30.0}, config=with_droop(rules), kernel=kernel)
    if over.converged:
        assert over.droop[0]["df_hz"] is None and not over.droop[0]["feasible"] and over.source_pq["BESS_C"][0] == pytest.approx(25.2)


def test_grid_connected_nothing_is_on_droop(cfg_controls, kernel):
    cfg_controls = config_module.with_balancing_source(cfg_controls)
    network = NetworkModel(mini.mini_model(), cfg_controls)
    state = network.initial_state({**mini.ALL_TIES, **mini.MINE}, config=cfg_controls)
    named, _ = solve(network, state, DISPATCH, config=cfg_controls, kernel=kernel)
    shared, _ = solve(network, state, DISPATCH, config=with_droop(cfg_controls), kernel=kernel)
    assert shared.droop == [] and shared.bus_vm_pu == named.bus_vm_pu and shared.source_pq == named.source_pq


def test_the_packaged_configuration_balances_by_droop_and_the_baseline_does_not(cfg, cfg_controls):
    """2026-12-09: the matrix of the study is the one with droop; the baseline without controls keeps a balancing source."""
    rule = cfg_controls["droop"]
    assert rule["enabled"] is True and cfg["droop"]["enabled"] is False
    assert rule["single_source_frequency"] == "isochronous" and rule["secondary_control"] == "restores_rated_frequency"
    assert rule["curtailment"] == {**rule["curtailment"], "enabled": True, "sources": "pv", "when": "all_sources_at_lower_limit", "target": "setpoints", "split": "proportional_to_output"}
    assert config_module.with_balancing_source(cfg_controls)["droop"]["enabled"] is False and cfg_controls["droop"]["enabled"] is True  # a copy


def test_one_grid_forming_source_alone_holds_the_frequency(rules, kernel):
    """Isochronous: the state is that of the balancing node and the deviation is zero, whatever its set-point."""
    network = NetworkModel(mini.mini_model(), rules)
    state = network.initial_state(ONE_ISLAND, config=rules).with_switches({"SW_LINE_BESS_C": False})
    line, _ = solve(network, state, DISPATCH, config=with_droop(rules), kernel=kernel)
    held, _ = solve(network, state, DISPATCH, config=with_droop(rules, single="isochronous"), kernel=kernel)
    assert held.converged and held.source_pq == line.source_pq and held.bus_vm_pu == line.bus_vm_pu
    assert line.droop[0]["df_hz"] != 0.0 and held.droop[0]["df_hz"] == 0.0 and held.droop[0]["single"]


SURPLUS = {"BESS_A": -22.0, "BESS_C": -22.0, "PV_A": 60.0, "LOAD_I_IMPORTANT": -1.0}


def test_plants_are_turned_down_when_every_source_is_at_its_lower_limit(rules, kernel):
    """59 MW to take with 2 x 25.2 MW of charging: the plant gives up what brings the converters back to -22 MW each."""
    network = NetworkModel(mini.mini_model(), rules)
    state = network.initial_state(ONE_ISLAND, config=rules)
    stuck, _ = solve(network, state, SURPLUS, config=with_droop(rules), kernel=kernel)
    assert stuck.converged and stuck.droop[0]["df_hz"] is None and not stuck.droop[0]["feasible"] and stuck.droop[0]["curtailed_mw"] == {}
    assert stuck.source_pq["PV_A"][0] == 60.0 and min(p for s, (p, _) in stuck.source_pq.items() if s.startswith("BESS")) < -25.2  # the balancing one is beyond its rating

    eased, _ = solve(network, state, SURPLUS, config=with_droop(rules, curtailment=True), kernel=kernel)
    entry = eased.droop[0]
    assert eased.converged and entry["feasible"] and entry["at_limit"] == [] and list(entry["curtailed_mw"]) == ["PV_A"]
    taken = entry["curtailed_mw"]["PV_A"]
    # what the sources had to take beyond their set-points: -44 MW set, about -57 MW asked (the losses of the first solve, a little off those here)
    asked = sum(stuck.source_pq[u][0] for u in entry["units"])
    assert taken == pytest.approx(-44.0 - asked, abs=0.05) and 12.0 < taken < 15.0
    assert eased.source_pq["PV_A"][0] == pytest.approx(60.0 - taken, abs=1e-9)
    p_a, p_c = eased.source_pq["BESS_A"][0], eased.source_pq["BESS_C"][0]
    assert p_a == pytest.approx(p_c, abs=2e-6) and abs(p_a + 22.0) < 0.5  # back at the set-points, but for what the losses changed
    assert entry["df_hz"] == pytest.approx(-(p_a + 22.0) / GAIN * 50.0, abs=1e-6) and abs(entry["df_hz"]) < 0.05
    balance = sum(p for p, _ in eased.source_pq.values()) - 1.0 - eased.loss_mw
    assert abs(balance) < 1e-5


def test_no_plant_is_turned_down_while_a_source_can_still_take_more(rules, kernel):
    network = NetworkModel(mini.mini_model(), rules)
    state = network.initial_state(ONE_ISLAND, config=rules)
    dispatch = {**SURPLUS, "PV_A": 40.0}
    off, _ = solve(network, state, dispatch, config=with_droop(rules), kernel=kernel)
    on, _ = solve(network, state, dispatch, config=with_droop(rules, curtailment=True), kernel=kernel)
    assert on.droop[0]["feasible"] and on.droop[0]["curtailed_mw"] == {} and on.source_pq == off.source_pq and on.power_flows == off.power_flows


def test_a_lone_source_does_not_turn_plants_down(rules, kernel):
    """One grid-forming source has no limit in the droop power flow; the source-capacity criterion judges it."""
    network = NetworkModel(mini.mini_model(), rules)
    state = network.initial_state(ONE_ISLAND, config=rules).with_switches({"SW_LINE_BESS_C": False})
    alone, _ = solve(network, state, SURPLUS, config=with_droop(rules, curtailment=True, single="isochronous"), kernel=kernel)
    if alone.converged:
        assert alone.droop[0]["curtailed_mw"] == {} and alone.source_pq["PV_A"][0] == 60.0
