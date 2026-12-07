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
    assert v["motor_start"]["10"]["lower"] == -0.15 and v["motor_start"]["stage"] == "reserved"
    assert cfg["loading"]["line_max_percent"] == cfg["loading"]["trafo_max_percent"] == 100.0
    assert cfg["source_capacity"]["max_percent_of_sn"] == 100.0
    assert cfg["short_circuit"]["ik_max_ka"] == {"35": 31.5, "10": 31.5}
    g = cfg["grounding"]
    assert (g["voltage_level_kv"], g["grid_connected_max_in_service"], g["island_in_service_per_island"]) == (35, 0, 1)
    assert g["generator_neutral"] == "isolated" and g["neutral_resistance_ohm"] == 50.5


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
    [("solve", "converter_cos_phi", 0.95), ("solve", "capacitors_in_service", True), ("solve", "tap_position", 1), ("solve", "non_slack_generator", "pq")],
)
def test_what_later_stages_bring_is_refused(cfg, section, key, value):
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
