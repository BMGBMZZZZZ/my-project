"""The Ik max scan (framework 4.3, 7.1), with a case worked by hand."""

from __future__ import annotations

import copy
import math

import pytest

import mini
from perunit_study import sc
from perunit_study.inputs import Mode
from perunit_study.model import NetworkModel
from perunit_study.topology import NO_EVENT, Contingency

ONE_SIDE = {"SW_TIE_NEW_35": True, "SW_TIE_LOAD_35": False, "SW_TIE_LOAD_10": False}


@pytest.fixture()
def network(cfg_controls):
    return NetworkModel(mini.mini_model(), cfg_controls)


def test_what_is_in_service_follows_the_configuration(network, cfg_controls):
    grid = sc.sources_in_service(network, "MINE", cfg_controls)
    island = sc.sources_in_service(network, "ISLAND", cfg_controls)
    assert grid["GEN_A"] == grid["GEN_B"] == 0.0  # no generator beside the grid
    assert island["GEN_A"] == island["GEN_B"] == 0.0  # off grid one per island: ik_max puts them in, one choice at a time
    both = copy.deepcopy(cfg_controls)
    both["short_circuit"]["sources"]["generators_island"] = "all_in_service"
    assert sc.sources_in_service(network, "ISLAND", both)["GEN_B"] == 1.0
    assert grid["BESS_A"] == grid["PV_A"] == 1.0 and grid["MOTOR_I"] == pytest.approx(-2.5 / 0.91)
    cfg_controls["short_circuit"]["sources"]["motors"] = "some"
    with pytest.raises(ValueError, match="motors"):
        sc.sources_in_service(network, "MINE", cfg_controls)


def test_grid_fed_fault_at_10kv_by_hand(network, cfg_controls, kernel):
    """Grid, one transformer, a fault at the 10 kV bus; converters and motors out.

    IEC 60909-0:2016, highest current, c = 1.1. Referred to 10 kV:
    grid  Z = c Un^2 / S"k = 1.1 x 35^2 / 1016 x (10/35)^2 = 0.108268 ohm, R/X = 0.1;
    transformer  Z = 7.5 % x 10^2 / 25 = 0.3 ohm, R = 0.02 ohm, corrected by
    K_T = 0.95 c / (1 + 0.6 x_T) = 1.000096;
    I"k = c Un / (sqrt 3 |Z|) = 15.556 kA.
    """
    cfg = copy.deepcopy(cfg_controls)
    cfg["short_circuit"]["sources"].update(converters="out", motors="out")
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg)
    found = sc.ik_max(network, state, NO_EVENT, config=cfg, kernel=kernel)

    z_grid = 1.1 * 10.0**2 / 1016.0
    x_grid = z_grid / math.sqrt(1 + 0.1**2)
    r_t, x_t = 0.005 * 4, math.sqrt(0.075**2 - 0.005**2) * 4
    k_t = 0.95 * 1.1 / (1 + 0.6 * math.sqrt(0.075**2 - 0.005**2))
    z = complex(0.1 * x_grid + k_t * r_t, x_grid + k_t * x_t)
    ik = 1.1 * 10.0 / (math.sqrt(3) * abs(z))
    assert ik == pytest.approx(15.556, abs=1e-3)  # the number worked out on paper
    assert found.ik_ka["BUS_LOAD_10_I"] == pytest.approx(ik, abs=1e-6)
    assert found.ik_ka["BUS_LOAD_35_I"] == pytest.approx(1.1 * 35.0 / (math.sqrt(3) * 1.1 * 35.0**2 / 1016.0), abs=1e-6)  # the grid alone: S"k / (sqrt 3 Un)
    assert "BUS_GRID_35_MINE" not in found.ik_ka and "BUS_BESS_A_LV" not in found.ik_ka  # only 35 and 10 kV buses of the stations


def test_converters_add_to_the_current_as_current_sources(network, cfg_controls, kernel):
    cfg_controls["short_circuit"]["sources"]["motors"] = "out"
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    with_all = sc.ik_max(network, state, NO_EVENT, config=cfg_controls, kernel=kernel)
    cfg = copy.deepcopy(cfg_controls)
    cfg["short_circuit"]["sources"]["converters"] = "out"
    grid_only = sc.ik_max(network, state, NO_EVENT, config=cfg, kernel=kernel)
    rated = (1.5 * 25.2 * 2 + 1.2 * 25.6) / (math.sqrt(3) * 35.0)  # k x rated current of the three converters, at 35 kV
    gain = with_all.ik_ka["BUS_NEW_35_I"] - grid_only.ik_ka["BUS_NEW_35_I"]
    assert 0.9 * rated < gain <= rated + 1e-9  # at their own bus nearly all of it; never more


def test_a_part_fed_by_converters_alone_is_not_evaluated(network, cfg_controls, kernel):
    cfg = copy.deepcopy(cfg_controls)
    cfg["short_circuit"]["sources"]["generators_island"] = "out"
    state = network.initial_state({**ONE_SIDE, **mini.ISLAND}, config=cfg)
    found = sc.ik_max(network, state, NO_EVENT, config=cfg, kernel=kernel)
    assert found.ik_ka == {} and "BUS_LOAD_10_I" in found.not_evaluated
    assert found.converter_bound_ka["BUS_NEW_35_I"] == pytest.approx((1.5 * 25.2 * 2 + 1.2 * 25.6) / (math.sqrt(3) * 35.0))
    verdict = sc.verdict(network, found, cfg)
    assert not verdict.evaluated and "K4" in verdict.detail  # framework 7.2: the iteration is a kernel stage
    # with the generators in, the island has a voltage source and is evaluated
    found = sc.ik_max(network, state, NO_EVENT, config=cfg_controls, kernel=kernel)
    assert found.not_evaluated == [] and found.ik_ka["BUS_LOAD_10_I"] > found.ik_ka["BUS_LOAD_35_I"]


def test_the_verdict_holds_the_highest_current_against_the_rating(network, cfg_controls, kernel):
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    found = sc.ik_max(network, state, NO_EVENT, config=cfg_controls, kernel=kernel)
    verdict = sc.verdict(network, found, cfg_controls)
    worst = max(found.ik_ka.values())
    assert verdict.passed and verdict.margin == pytest.approx((31.5 - worst) / 31.5)
    cfg_controls["short_circuit"]["ik_max_ka"]["10"] = 18.0
    verdict = sc.verdict(network, found, cfg_controls)
    assert not verdict.passed and "BUS_LOAD_10_I" in verdict.detail
    assert not sc.verdict(network, None, cfg_controls).evaluated


def test_a_combination_that_is_not_allowed_is_not_computed(network, cfg_controls, kernel):
    state = network.initial_state({**mini.SPLIT, **mini.MINE}, config=cfg_controls)
    found = sc.ik_max(network, state, NO_EVENT, config=cfg_controls, kernel=kernel)
    assert found.violations == ["SPLIT_WHEN_GRID_CONNECTED"] and found.ik_ka == {}
    assert not sc.verdict(network, found, cfg_controls).evaluated


def test_the_scan_in_the_generic_structure(network, cfg_controls, kernel, tmp_path):
    modes = [Mode("M1", "MINE", {**ONE_SIDE, **mini.MINE}), Mode("M2", "MINE", {**mini.SPLIT, **mini.MINE})]
    events = [NO_EVENT, Contingency("OUT_LINE_PV_A", "元件N-1", outages=frozenset({"LINE_PV_A"}))]
    found = sc.scan(network, modes, events, config=cfg_controls, kernel=kernel)
    matrix = sc.as_matrix(network, modes, events, found, cfg_controls).evaluate()
    assert matrix.counts() == {"rows": 2, "columns": 2, "cells": 4, "passed": 2, "rows_covered": 2}
    assert matrix.cell(events[0], modes[1]).binding == "interlock"
    cell = matrix.cell(events[0], modes[0])
    assert cell.record["ik_max_10kv_ka"] == pytest.approx(max(v for b, v in found[("M1", "NONE")].ik_ka.items() if network.vn_kv[b] == 10.0))
    sc.write(matrix, tmp_path / "ik_max.csv")
    lines = (tmp_path / "ik_max.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("event,mode,pcc,passed,binding,margin,detail,ik_max_35kv_ka,ik_max_10kv_ka") and len(lines) == 5


def test_off_grid_one_generator_per_island_and_the_higher_current_of_the_choices(network, cfg_controls, kernel):
    """Two generators are not run in parallel (confirmed 2026-12-08): either may be the one that runs."""
    cfg = copy.deepcopy(cfg_controls)
    cfg["short_circuit"]["sources"].update(converters="out", motors="out")
    state = network.initial_state({**mini.COUPLED_AT_10, **mini.ISLAND}, config=cfg)
    envelope = sc.ik_max(network, state, NO_EVENT, config=cfg, kernel=kernel)
    assert envelope.violations == []

    def alone(generator):
        dispatch = {**sc.sources_in_service(network, "ISLAND", cfg), generator: 1.0}
        return sc._ik_max(network, state, NO_EVENT, dispatch, cfg, kernel)

    a, b = alone("GEN_A"), alone("GEN_B")
    assert a.ik_ka.keys() == b.ik_ka.keys() == envelope.ik_ka.keys()
    assert all(envelope.ik_ka[bus] == max(a.ik_ka[bus], b.ik_ka[bus]) for bus in envelope.ik_ka)
    # both at once is what the interlock forbids, and it would give about twice the current at the 10 kV
    cfg["short_circuit"]["sources"]["generators_island"] = "all_in_service"
    assert sc.ik_max(network, state, NO_EVENT, config=cfg, kernel=kernel).violations == ["GENERATORS_IN_PARALLEL"]
    cfg["interlocks"]["forbid_parallel_generators"] = False
    both = sc.ik_max(network, state, NO_EVENT, config=cfg, kernel=kernel)
    assert both.ik_ka["BUS_LOAD_10_I"] > 1.8 * envelope.ik_ka["BUS_LOAD_10_I"]


def test_the_rated_voltage_of_the_generators_is_a_configured_value(network, cfg_controls, kernel):
    cfg = copy.deepcopy(cfg_controls)
    cfg["short_circuit"]["sources"].update(converters="out", motors="out")
    state = network.initial_state({**mini.COUPLED_AT_10, **mini.ISLAND}, config=cfg)
    at_105 = sc.ik_max(network, state, NO_EVENT, config=cfg, kernel=kernel).ik_ka["BUS_LOAD_10_I"]
    cfg["short_circuit"]["generator_vn_kv"] = 10.0
    at_100 = sc.ik_max(network, state, NO_EVENT, config=cfg, kernel=kernel).ik_ka["BUS_LOAD_10_I"]
    assert at_105 < at_100  # the same reactance in per unit is more ohms at 10.5 kV
