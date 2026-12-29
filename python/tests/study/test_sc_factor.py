"""The converter contribution factor of the Ik max scan, and the ranking against it (framework 11, no. 14)."""

from __future__ import annotations

import copy
import json
import math

import pytest

import mini
from perunit_study import config as config_module
from perunit_study import e3, sc, sc_factor
from perunit_study.model import NetworkModel
from perunit_study.topology import NO_EVENT

from test_e3 import SMALL, small_e3  # noqa: F401  (the E3 run this scan reads)

ONE_SIDE = {"SW_TIE_NEW_35": True, "SW_TIE_LOAD_35": False, "SW_TIE_LOAD_10": False}


@pytest.fixture()
def network(cfg_controls):
    return NetworkModel(mini.mini_model(), cfg_controls)


def test_the_packaged_factor_is_one_and_the_factors_scanned_are_the_four_agreed(cfg_controls):
    assert cfg_controls["converter_short_circuit"]["contribution_factor"] == 1.0  # the conclusions are those of the arithmetic sum
    assert cfg_controls["sensitivity"]["converter_contribution_factors"] == [1.0, 0.9, 0.8, 0.7]


@pytest.mark.parametrize("factor", [0.0, -0.5, 1.01, "0.9", True, None])
def test_a_factor_outside_zero_to_one_is_refused(cfg_controls, factor):
    cfg_controls["converter_short_circuit"]["contribution_factor"] = factor
    with pytest.raises(config_module.ConfigError, match="contribution factor"):
        config_module.check(cfg_controls)


def test_the_factors_scanned_are_checked_too(cfg_controls):
    for broken in ([], [1.0, 1.0], [1.0, 1.2]):
        cfg = copy.deepcopy(cfg_controls)
        cfg["sensitivity"]["converter_contribution_factors"] = broken
        with pytest.raises(config_module.ConfigError, match="factor"):
            config_module.check(cfg)
    cfg = copy.deepcopy(cfg_controls)
    del cfg["converter_short_circuit"]["contribution_factor"]
    with pytest.raises(config_module.ConfigError, match="contribution_factor"):  # no default in the code
        config_module.check(cfg)


def test_the_converter_part_of_the_current_is_in_proportion_to_the_factor(network, cfg_controls, kernel):
    """I"k = (voltage sources) + factor x (k x rated current that reaches the fault), added as magnitudes.

    Grid and one transformer, motors out. At the 35 kV bus of the converters
    nearly all of k x In arrives: (1.5 x 25.2 x 2 + 1.2 x 25.6) MVA / (sqrt 3 x 35 kV) = 1.754 kA.
    """
    cfg_controls["short_circuit"]["sources"]["motors"] = "out"
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    full = sc.ik_max(network, state, NO_EVENT, config=cfg_controls, kernel=kernel)
    without = copy.deepcopy(cfg_controls)
    without["short_circuit"]["sources"]["converters"] = "out"
    sources = sc.ik_max(network, state, NO_EVENT, config=without, kernel=kernel)
    assert (1.5 * 25.2 * 2 + 1.2 * 25.6) / (math.sqrt(3) * 35.0) == pytest.approx(1.754, abs=5e-4)
    for factor in (0.9, 0.7, 0.25):
        found = sc.ik_max(network, state, NO_EVENT, config=sc_factor.with_factor(cfg_controls, factor), kernel=kernel)
        for bus, value in full.ik_ka.items():
            assert value > sources.ik_ka[bus]
            assert found.ik_ka[bus] == pytest.approx(sources.ik_ka[bus] + factor * (value - sources.ik_ka[bus]), abs=1e-9), bus
    # the network is a cached one: after another factor, 1.0 gives the same numbers again, to the bit
    again = sc.ik_max(network, state, NO_EVENT, config=sc_factor.with_factor(cfg_controls, 1.0), kernel=kernel)
    assert again.ik_ka == full.ik_ka


def test_the_bound_of_a_part_fed_by_converters_alone_follows_the_factor(network, cfg_controls, kernel):
    cfg = sc_factor.with_factor(cfg_controls, 0.8)
    cfg["short_circuit"]["sources"]["generators_island"] = "out"
    state = network.initial_state({**ONE_SIDE, **mini.ISLAND}, config=cfg)
    found = sc.ik_max(network, state, NO_EVENT, config=cfg, kernel=kernel)
    assert found.ik_ka == {} and found.converter_bound_ka["BUS_NEW_35_I"] == pytest.approx(0.8 * (1.5 * 25.2 * 2 + 1.2 * 25.6) / (math.sqrt(3) * 35.0))


def test_with_factor_leaves_the_configuration_it_was_given(cfg_controls):
    changed = sc_factor.with_factor(cfg_controls, 0.7)
    assert changed["converter_short_circuit"]["contribution_factor"] == 0.7 and cfg_controls["converter_short_circuit"]["contribution_factor"] == 1.0
    assert sc_factor.label(0.9) == "factor_0.900" and sc_factor.label(1.0) == "factor_1.000"


def test_where_a_margin_crosses_zero():
    at, note = sc_factor.crossing([1.0, 0.9, 0.8], [-0.02, 0.02, 0.06])
    assert at == pytest.approx(0.95) and "0.9" in note and "1" in note
    assert sc_factor.crossing([1.0, 0.9], [0.1, 0.2])[0] is None
    assert sc_factor.crossing([1.0, 0.9], [-0.2, -0.1]) == (None, "over the rating at every factor, down to 0.9")
    assert sc_factor.crossing([1.0, 0.9], [None, None])[0] is None  # a combination that is not allowed


# --- on the published inputs -------------------------------------------------

TWO = (1.0, 0.8)


@pytest.fixture(scope="module")
def small(small_e3, cases_root, sections_root, tmp_path_factory):  # noqa: F811
    e3_out, _ = small_e3
    cfg = config_module.load()
    cfg["sensitivity"]["converter_contribution_factors"] = list(TWO)
    out = tmp_path_factory.mktemp("sc_factor")
    return e3_out, out, cfg, sc_factor.run(e3_out, cases_root, sections_root, out, config=cfg, topologies=("T1",))


def test_at_factor_one_the_matrix_is_the_one_of_e3(small):
    e3_out, out, _, summary = small
    assert summary["factor_of_the_e3_run"] == 1.0
    for name in ("matrix.csv", "ik_max.csv"):
        assert (out / "factor_1.000" / "e3" / "T1" / name).read_bytes() == (e3_out / "T1" / name).read_bytes(), name
    t1 = summary["by_factor"]["factor_1.000"]["topologies"]["T1"]
    assert (t1["cells"], t1["cells_passed"], t1["scenarios_covered"]) == (352, 260, 88)  # the numbers of test_e3
    assert t1["cells_failing_short_circuit_only"] == 24 and t1["modes"] == ["T1-M01", "T1-M03", "T1-M02", "T1-M04", "T1-M05"]


def test_judged_again_is_solved_again(small, cases_root, sections_root, tmp_path):
    """What keeps the shortcut honest: at 0.8 the matrix judged again from cells.csv is the one a full E3 run writes."""
    _, out, cfg, _ = small
    e3.run(cases_root, sections_root, tmp_path, config=sc_factor.with_factor(cfg, 0.8), topologies=("T1",), sections=SMALL)
    for name in ("matrix.csv", "ik_max.csv"):
        assert (out / "factor_0.800" / "e3" / "T1" / name).read_bytes() == (tmp_path / "T1" / name).read_bytes(), name


def test_small_scan_has_the_recorded_outcome(small):
    """A change here is a change of results: explain it.

    2026-12-29: 33.7872, 31.9235 and 0.8149 became 33.7880, 31.9241 and
    0.8148, since the shares of the converters are summed by magnitude
    (docs/reports/M2S.md, difference 13). No verdict changed.
    """
    _, out, _, summary = small
    low = summary["by_factor"]["factor_0.800"]["topologies"]["T1"]
    full = summary["by_factor"]["factor_1.000"]["topologies"]["T1"]
    # with x"d = 0.18 the off-grid modes are within the rating at 1.0 already. Grid connected with the 10 kV tie closed
    # stays over it at 0.8 with both station lines in service (32.46 and 31.92 kA); on the NEW side with one station
    # line out it is 32.69 kA at 1.0 and 31.40 kA at 0.8, which is the 8 cells that pass at 0.8 only
    assert (full["cells_passed"], low["cells_passed"]) == (260, 268)
    assert (full["cells_failing_short_circuit_only"], low["cells_failing_short_circuit_only"]) == (24, 16)
    assert low["short_circuit_scan"]["highest_ik_max_10kv_ka"] < full["short_circuit_scan"]["highest_ik_max_10kv_ka"] == pytest.approx(33.7880, abs=1e-4)
    assert low["short_circuit_scan"]["highest_ik_max_35kv_ka"] < full["short_circuit_scan"]["highest_ik_max_35kv_ka"]
    rows = {(r["event"], r["mode"]): r for r in __import__("csv").DictReader(open(out / "thresholds.csv", encoding="utf-8", newline=""))}
    assert ("NONE", "T1-M06") not in rows  # off grid, 10 kV tie closed: 29.79 kA at 1.0, within the rating
    grid = rows[("NONE", "T1-M05")]  # NEW side, 10 kV tie closed: 33.23 kA at 1.0, 31.92 kA at 0.8
    assert grid["passed_at_1"] == grid["passed_at_0.8"] == "0" and grid["factor_at_the_rating"] == "" and "0.8" in grid["note"]
    assert float(grid["ik_max_10kv_ka_at_0.8"]) == pytest.approx(31.9241, abs=1e-4)
    out_of_service = rows[("OUT_LINE_STATION_I", "T1-M05")]
    assert (out_of_service["passed_at_1"], out_of_service["passed_at_0.8"]) == ("0", "1") and float(out_of_service["factor_at_the_rating"]) == pytest.approx(0.8148, abs=1e-4)
    assert summary["inputs"]["e3"]["files"].keys() == {"T1/matrix.csv", "T1/cells.csv"} and summary["config"]["values"]["sensitivity"]["converter_contribution_factors"] == list(TWO)
    assert summary["by_factor"]["factor_0.800"]["order_and_levels"] == "T1" and summary["ranking_changes_between"] == []  # one topology: nothing to change places
    ranking = (out / "ranking.csv").read_text(encoding="utf-8").splitlines()
    assert ranking[0].startswith("factor,rank,topology") and len(ranking) == 3


def test_a_second_run_writes_the_same_bytes(small, cases_root, sections_root, tmp_path):
    e3_out, out, cfg, _ = small
    sc_factor.run(e3_out, cases_root, sections_root, tmp_path, config=cfg, topologies=("T1",))
    for name in ("summary.json", "ranking.csv", "thresholds.csv", "factor_0.800/e3/T1/matrix.csv", "factor_0.800/e4/summary.json", "factor_0.800/e4/T1/cover.csv"):
        assert (tmp_path / name).read_bytes() == (out / name).read_bytes(), name


def test_an_e3_run_with_another_configuration_is_refused(small, cases_root, sections_root, tmp_path):
    e3_out, _, cfg, _ = small
    other = copy.deepcopy(cfg)
    other["short_circuit"]["ik_max_ka"]["10"] = 40.0
    with pytest.raises(config_module.ConfigError, match="another configuration"):
        sc_factor.run(e3_out, cases_root, sections_root, tmp_path, config=other, topologies=("T1",))
    assert json.loads((e3_out / "summary.json").read_text(encoding="utf-8"))["config"]["values"]["converter_short_circuit"]["contribution_factor"] == 1.0
