"""The configuration file holds every threshold; the code holds none."""

from __future__ import annotations

import copy
import json

import pytest

from perunit_study import config as config_module


def test_packaged_values_are_those_of_the_framework(cfg):
    v = cfg["voltage"]
    assert v["normal"]["35"] == {"upper": 0.07, "lower": -0.03}  # 5.1: -3 % .. +7 %
    assert v["normal"]["10"] == {"upper": 0.07, "lower": -0.07}  # 5.1: +-7 %
    assert v["post_contingency"]["35"] == v["post_contingency"]["10"] == {"upper": 0.10, "lower": -0.10}
    assert v["motor_start"]["10"]["lower"] == -0.15  # 5.1: 85 %
    assert cfg["loading"]["line_max_percent"] == cfg["loading"]["trafo_max_percent"] == 100.0
    assert cfg["loading"]["trafo_post_contingency"]["max_percent"] == 130.0 and cfg["loading"]["trafo_post_contingency"]["transformers"] == ["TR_MAIN_I", "TR_MAIN_II"]
    assert cfg["source_capacity"]["max_percent_of_sn"] == {"bess": 100.0, "generator": 100.0, "pv": 110.0}  # PV: confirmed 2026-12-08, assumed
    pf = cfg["pcc_power_factor_min"]
    assert (pf["value"], pf["judged"], pf["tolerance_mvar"], pf["allow_reverse_reactive_power"]) == (0.95, True, 0.01, False)
    comp = cfg["controls"]["grid_bess_compensation"]
    assert cfg["controls"]["grid_bess"] == "compensate_to_power_factor" and (comp["q_min_mvar"], comp["q_max_mvar"], comp["sharing"]) == (0.0, "network", "proportional_to_sn")
    assert cfg["short_circuit"]["ik_max_ka"] == {"35": 31.5, "10": 31.5}
    g = cfg["grounding"]
    assert (g["voltage_level_kv"], g["grid_connected_max_in_service"], g["island_in_service_per_island"]) == (35, 0, 1)
    assert g["generator_neutral"] == "isolated" and g["neutral_resistance_ohm"] == 50.5


def test_control_values_are_those_of_the_framework_and_the_confirmed_ones(cfg_controls):
    cfg = cfg_controls
    assert cfg["controls"]["enabled"] is True and cfg["controls"]["max_rounds"] == 10
    assert (cfg["pcc_power_factor_min"]["value"], cfg["pcc_power_factor_min"]["allow_reverse_reactive_power"]) == (0.95, False)  # 6.2
    t = cfg["tap_control"]
    assert (t["steps_each_side"], t["step_percent"], t["target_vm_pu"], t["deadband_pu"]) == (3, 2.5, 1.0, 0.0125)  # 6.3; target and band confirmed
    assert t["block_when_10kv_formed_by_generator"] is True and t["parallel"] == "synchronous"
    assert cfg["capacitor_control"]["island"] == "enumerate_min_abs_bess_q"
    assert cfg["short_circuit"]["sources"]["generators_grid_connected"] == "out"  # confirmed: no generator beside the grid
    assert cfg["motor_start"]["power_factor"] == 0.2 and cfg["motor_start"]["events"] == ["NONE"]  # 6.5, 4.4
    assert config_module.without_controls(cfg)["controls"]["enabled"] is False and cfg["controls"]["enabled"] is True


def test_keys_of_framework_section_12_are_present(cfg):
    for key in ("pcc_power_factor_min", "tap_control", "capacitor_control", "converter_short_circuit", "grounding"):
        assert key in cfg
    assert {"normal", "post_contingency", "motor_start"} <= set(cfg["voltage"])


def test_a_missing_key_is_an_error_not_a_default(cfg):
    for section, key in (("voltage", "normal"), ("loading", "line_max_percent"), ("grounding", "interlock"), ("e1", "vm_tol_pu")):
        broken = copy.deepcopy(cfg)
        del broken[section][key]
        with pytest.raises(config_module.ConfigError, match=key):
            config_module.check(broken)
    broken = copy.deepcopy(cfg)
    del broken["supply"]
    with pytest.raises(config_module.ConfigError, match="supply"):
        config_module.check(broken)


@pytest.mark.parametrize(
    "section, key, value",
    [("solve", "converter_cos_phi", 0.95), ("solve", "non_slack_generator", "pq"), ("tap_control", "side", "lv"), ("capacitor_control", "island", "greedy")],
)
def test_what_is_not_implemented_is_refused(cfg, section, key, value):
    cfg[section][key] = value
    with pytest.raises(config_module.ConfigError, match="not implemented"):
        config_module.check(cfg)


def test_a_band_needs_lower_below_upper(cfg):
    cfg["voltage"]["normal"]["35"] = {"upper": -0.1, "lower": 0.1}
    with pytest.raises(config_module.ConfigError, match="lower < upper"):
        config_module.check(cfg)


def test_load_reads_a_file_and_snapshot_is_stable(tmp_path, cfg):
    path = tmp_path / "criteria.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    assert config_module.load(path) == cfg
    a, b = config_module.snapshot(cfg), config_module.snapshot(json.loads(json.dumps(cfg)))
    assert a == b and len(a["sha256"]) == 64
    cfg["voltage"]["normal"]["35"]["upper"] = 0.05
    assert config_module.snapshot(cfg)["sha256"] != a["sha256"]


def test_level_key():
    assert config_module.level_key(35.0) == "35" and config_module.level_key(10) == "10" and config_module.level_key(0.69) == "0.69"


def test_values_confirmed_on_2026_12_08_for_version_1_6(cfg_controls):
    assert cfg_controls["version"] == "1.7"  # 2026-12-09: droop is the balancing of the study, plants are turned down, three more sensitivity cases
    sc = cfg_controls["short_circuit"]
    assert sc["generator_xdss_pu"] == sc["generator_vn_kv"] == "network"  # the corrected inputs hold 0.18 p.u. and 10.5 kV
    assert sc["ip_max_ka"] == {"35": 80.0, "10": 80.0} and sc["kappa_method"] == "C" and sc["converter_only_island"] == "sum_of_k_in_bound"
    assert sc["min"]["record_only"] is True and sc["min"]["sources"]["motors"] == "out" and sc["min"]["sources"]["grid"] == "s_sc_min_mva"
    step = cfg_controls["capacitor_step"]
    assert step == {**step, "enabled": True, "applies_when": "always", "state": "after_controls", "frozen": "taps_and_other_capacitors", "recorded_levels_kv": [35, 10],
                    "max_abs_dv_pu": 0.04, "grid_connected_correction": "q_step_over_grid_short_circuit_power", "grid_short_circuit_power": "s_sc_min_mva"}
    assert cfg_controls["voltage"]["judged_buses"] == "station_buses" and cfg_controls["loading"]["judged_transformers"] == "all"
    assert cfg_controls["source_capacity"]["applies_when"] == "always" and cfg_controls["source_capacity"]["judged_kinds"] == ["bess", "generator", "pv"]
    assert cfg_controls["controls"]["island_bess"] == "regulate_section_bus"
    assert cfg_controls["controls"]["island_bess_regulation"] == {**cfg_controls["controls"]["island_bess_regulation"], "target_vm_pu": 1.0, "sharing": "proportional_to_sn", "tolerance_mva": 1e-4, "max_iterations": 30}
    assert cfg_controls["binding_order"][-2:] == ["short_circuit", "peak_current"] and cfg_controls["cover"]["criteria_table_order"] == "grid_connected_first"
    for key, wrong in ((("loading", "judged_transformers"), "main"), (("short_circuit", "kappa_method"), "B"), (("capacitor_step", "max_abs_dv_pu"), 4.0), (("voltage", "judged_buses"), "some")):
        broken = copy.deepcopy(cfg_controls)
        broken[key[0]][key[1]] = wrong
        with pytest.raises(config_module.ConfigError, match=key[1]):
            config_module.check(broken)
    broken = copy.deepcopy(cfg_controls)
    del broken["short_circuit"]["ip_max_ka"]["10"]
    with pytest.raises(config_module.ConfigError, match="same voltage levels"):
        config_module.check(broken)
    for wrong in (0.0, 1.0, "0.18", True):
        broken = copy.deepcopy(cfg_controls)
        broken["short_circuit"]["generator_xdss_pu"] = wrong
        with pytest.raises(config_module.ConfigError, match="generator_xdss_pu"):
            config_module.check(broken)
    broken = copy.deepcopy(cfg_controls)
    broken["short_circuit"]["generator_xdss_pu"] = 0.18
    config_module.check(broken)
