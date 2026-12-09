"""The configuration file: every threshold and every assumed value.

Nothing in the study layer carries a threshold of its own; a missing key is
an error, not a default.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path(__file__).resolve().parent / "config" / "criteria.json"

_REQUIRED = {
    "voltage": ("judged_levels_kv", "judged_buses", "normal", "post_contingency", "post_contingency_applies_when"),
    "loading": ("line_max_percent", "trafo_max_percent", "judged_transformers", "trafo_post_contingency"),
    "supply": ("critical_loads", "exclude_loads_on_faulted_bus"),
    "source_capacity": ("max_percent_of_sn", "applies_when", "judged_kinds"),
    "interlocks": ("split_islands", "forbid_dead_island", "forbid_station_ring_via_both_ties", "forbid_em_ring_35_10", "forbid_35kv_transfer_via_10kv_tie", "forbid_parallel_generators"),
    "grounding": ("voltage_level_kv", "grid_connected_max_in_service", "island_in_service_per_island", "interlock"),
    "station_separation": ("enabled", "transformers"),
    "solve": ("load_q", "converter_cos_phi", "capacitors_in_service", "tap_position", "slack", "non_slack_generator", "power_flow"),
    "scenario": ("grid_connected_states", "island_states", "island_availability", "mode_columns"),
    "topology": ("station_bus_prefixes", "pcc_switches", "station_lines", "main_transformers", "ties"),
    "e1": ("vm_tol_pu", "va_tol_degree", "published_vm_tol_pu"),
    "controls": ("enabled", "island_bess", "island_bess_regulation", "grid_bess", "grid_bess_compensation", "max_rounds"),
    "pcc_power_factor_min": ("value", "allow_reverse_reactive_power", "judged", "tolerance_mvar"),
    "tap_control": ("transformers", "side", "steps_each_side", "step_percent", "target_vm_pu", "deadband_pu", "parallel", "block_when_10kv_formed_by_generator"),
    "capacitor_control": ("grid_connected", "grid_connected_order", "island", "island_no_feasible_combination"),
    "short_circuit": ("ik_max_ka", "ip_max_ka", "kappa_method", "case", "sources", "converter_only_island", "generator_vn_kv", "generator_xdss_pu", "min"),
    "capacitor_step": ("enabled", "applies_when", "state", "frozen", "recorded_levels_kv", "max_abs_dv_pu", "grid_connected_correction", "grid_short_circuit_power"),
    "motor_start": ("current_multiple", "power_factor", "events", "converter_current_limit", "over_limit"),
    "converter_short_circuit": ("current_multiple_pu", "contribution_factor"),
    "sensitivity": ("converter_contribution_factors", "cases"),
    "droop": ("enabled", "rated_frequency_hz", "droop_percent", "participants", "setpoint", "p_limits", "single_source_island", "single_source_frequency", "secondary_control", "curtailment", "network_frequency_dependence", "tolerance_mw", "max_iterations", "flag_abs_df_hz"),
    "voltage_stability": ("method", "load_growth", "sources", "controls", "max_factor", "resolution", "retry_init", "retry_max_iteration", "scope", "report_lowest"),
    "reuse": ("resolution", "r1", "r2", "r3", "r4", "r5"),
    "cover": ("switch_count", "margin", "retained_source_capacity", "uninterrupted_load", "weights", "switching_sequence", "island_mode_when_grid_available", "when_grid_available", "base_mode", "bus_fault_class", "criteria_table_order"),
}

# What is implemented; any other value of these keys is refused.
_SUPPORTED = {
    ("solve", "load_q"): {"network_pq_ratio"},
    ("solve", "converter_cos_phi"): {1.0},
    ("solve", "non_slack_generator"): {"pv_without_q_limits"},
    ("source_capacity", "applies_when"): {"island", "always"},
    ("scenario", "mode_columns"): {"all_combinations", "legal_before_contingency"},
    ("controls", "island_bess"): {"regulate_section_bus", "pv_with_q_limits", "pq_unity"},
    ("controls", "grid_bess"): {"compensate_to_power_factor", "none"},
    ("tap_control", "side"): {"hv"},
    ("tap_control", "parallel"): {"synchronous"},
    ("capacitor_control", "grid_connected"): {"pcc_power_factor", "none"},
    ("capacitor_control", "grid_connected_order"): {"lowest_bus_voltage_first"},
    ("capacitor_control", "island"): {"enumerate_min_abs_bess_q", "none"},
    ("capacitor_control", "island_no_feasible_combination"): {"largest_voltage_margin"},
    ("short_circuit", "case"): {"max"},
    ("short_circuit", "kappa_method"): {"C"},
    ("capacitor_step", "applies_when"): {"always", "island"},
    ("capacitor_step", "state"): {"after_controls"},
    ("capacitor_step", "frozen"): {"taps_and_other_capacitors"},
    ("capacitor_step", "grid_connected_correction"): {"q_step_over_grid_short_circuit_power", "none"},
    ("capacitor_step", "grid_short_circuit_power"): {"s_sc_min_mva", "s_sc_max_mva"},
    ("short_circuit", "converter_only_island"): {"sum_of_k_in_bound", "not_evaluated_needs_k4"},
    ("voltage", "judged_buses"): {"station_buses", "all"},
    ("cover", "criteria_table_order"): {"grid_connected_first", "most_sections_first"},
    ("motor_start", "over_limit"): {"needs_transient_review"},
    ("cover", "switch_count"): {"sum_of_differences_to_mode_1"},
    ("cover", "margin"): {"mean_of_best_margin_per_covered_scenario"},
    ("cover", "switching_sequence"): {"open_before_close"},
    ("cover", "island_mode_when_grid_available"): {"allowed", "excluded"},
    ("cover", "when_grid_available"): {"grid_connected_mode_where_one_passes", "any_passing_mode"},
    ("cover", "base_mode"): {"single", "per_grid_state"},
    ("cover", "bus_fault_class"): {"with_grid_only", "any_grid_state"},
    ("droop", "participants"): {"bess_in_service_and_running_generators"},
    ("droop", "setpoint"): {"section_dispatch"},
    ("droop", "single_source_island"): {"no_limit_same_as_balancing_node"},
    ("droop", "single_source_frequency"): {"isochronous", "droop_line"},
    ("droop", "secondary_control"): {"restores_rated_frequency", "none"},
    ("droop", "network_frequency_dependence"): {"none"},
    ("voltage_stability", "method"): {"bisection_on_load_factor"},
    ("voltage_stability", "load_growth"): {"all_loads_same_factor_constant_power_factor"},
    ("voltage_stability", "sources"): {"as_in_the_case"},
    ("voltage_stability", "controls"): {"frozen_at_base_state"},
    ("voltage_stability", "retry_init"): {"continuation", "none"},
    ("voltage_stability", "scope"): {"best_topology_x_cover_modes_x_all_scenarios"},
}


class ConfigError(ValueError):
    """The configuration lacks a key or asks for what is not implemented."""


def load(path: str | Path | None = None) -> dict[str, Any]:
    """Read and check a configuration file; ``None`` reads the packaged one."""
    path = DEFAULT_PATH if path is None else Path(path)
    return check(json.loads(path.read_text(encoding="utf-8")))


def check(cfg: dict[str, Any]) -> dict[str, Any]:
    for section, keys in _REQUIRED.items():
        if section not in cfg:
            raise ConfigError(f"configuration lacks the section {section!r}")
        for key in keys:
            if key not in cfg[section]:
                raise ConfigError(f"configuration lacks {section}.{key}")
    if "binding_order" not in cfg:
        raise ConfigError("configuration lacks 'binding_order'")
    for (section, key), allowed in _SUPPORTED.items():
        if cfg[section][key] not in allowed:
            raise ConfigError(
                f"{section}.{key} = {cfg[section][key]!r} is not implemented in this stage; supported: {sorted(allowed, key=str)}"
            )
    xdss = cfg["short_circuit"]["generator_xdss_pu"]
    if xdss != "network" and (isinstance(xdss, bool) or not isinstance(xdss, (int, float)) or not 0.0 < xdss < 1.0):
        raise ConfigError(f"short_circuit.generator_xdss_pu is \"network\" or a reactance in per unit between 0 and 1, not {xdss!r}")
    for key in ("target_vm_pu", "tolerance_mva", "max_iterations", "sharing"):
        if key not in cfg["controls"]["island_bess_regulation"]:
            raise ConfigError(f"configuration lacks controls.island_bess_regulation.{key}")
    if cfg["controls"]["island_bess_regulation"]["sharing"] != "proportional_to_sn":
        raise ConfigError("controls.island_bess_regulation.sharing: only 'proportional_to_sn' is implemented in this stage")
    comp = cfg["controls"]["grid_bess_compensation"]
    for key in ("q_min_mvar", "q_max_mvar", "sharing", "tolerance_mvar", "max_iterations"):
        if key not in comp:
            raise ConfigError(f"configuration lacks controls.grid_bess_compensation.{key}")
    if comp["sharing"] != "proportional_to_sn" or comp["q_max_mvar"] != "network" or float(comp["q_min_mvar"]) != 0.0:
        raise ConfigError("controls.grid_bess_compensation: only sharing 'proportional_to_sn', q_max_mvar 'network' and q_min_mvar 0 are implemented in this stage")
    limit = cfg["source_capacity"]["max_percent_of_sn"]
    if not isinstance(limit, dict) or set(limit) != set(cfg["source_capacity"]["judged_kinds"]):
        raise ConfigError("source_capacity.max_percent_of_sn gives one limit for each of source_capacity.judged_kinds")
    post = cfg["loading"]["trafo_post_contingency"]
    if set(post) < {"max_percent", "transformers"} or float(post["max_percent"]) < float(cfg["loading"]["trafo_max_percent"]):
        raise ConfigError("loading.trafo_post_contingency needs max_percent, not below loading.trafo_max_percent, and transformers")
    judged = cfg["loading"]["judged_transformers"]
    if judged != "all" and not (isinstance(judged, list) and all(isinstance(t, str) for t in judged)):
        raise ConfigError(f"loading.judged_transformers is \"all\" or a list of transformer IDs, not {judged!r}")
    low = cfg["short_circuit"]["min"]
    for key in ("case", "sources", "scr_level_kv"):
        if key not in low:
            raise ConfigError(f"configuration lacks short_circuit.min.{key}")
    if low["case"] != "min":
        raise ConfigError(f"short_circuit.min.case = {low['case']!r} is not implemented in this stage; supported: ['min']")
    if set(cfg["short_circuit"]["ip_max_ka"]) != set(cfg["short_circuit"]["ik_max_ka"]):
        raise ConfigError("short_circuit.ip_max_ka and short_circuit.ik_max_ka need the same voltage levels")
    if not 0.0 < float(cfg["capacitor_step"]["max_abs_dv_pu"]) < 1.0:
        raise ConfigError("capacitor_step.max_abs_dv_pu is a voltage change in per unit between 0 and 1")
    factors = [cfg["converter_short_circuit"]["contribution_factor"], *cfg["sensitivity"]["converter_contribution_factors"]]
    for factor in factors:
        # a sensitivity parameter on the arithmetic sum, which is an upper bound: it can only take the contribution down
        if isinstance(factor, bool) or not isinstance(factor, (int, float)) or not 0.0 < factor <= 1.0:
            raise ConfigError(f"a converter contribution factor is a number in (0, 1], not {factor!r}")
    if len(factors) == 1 or len(set(factors[1:])) != len(factors) - 1:
        raise ConfigError("sensitivity.converter_contribution_factors needs at least one factor and no factor twice")
    rule = cfg["droop"]
    values = [rule["droop_percent"].get("default"), *rule["droop_percent"].get("by_source", {}).values()]
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not 0.0 < v <= 100.0 for v in values):
        raise ConfigError("droop.droop_percent needs a default and, by source, droops in percent between 0 and 100")
    if set(rule["p_limits"]) != {"bess", "generator"} or rule["p_limits"]["bess"] != "plus_minus_sn" or rule["p_limits"]["generator"] != "zero_to_sn_cos_phi":
        raise ConfigError("droop.p_limits: only bess 'plus_minus_sn' and generator 'zero_to_sn_cos_phi' are implemented in this stage")
    if not isinstance(rule["enabled"], bool) or float(rule["tolerance_mw"]) <= 0.0 or int(rule["max_iterations"]) < 1:
        raise ConfigError("droop needs enabled true or false, a tolerance above 0 and at least one iteration")
    limiting = rule["curtailment"]
    if not isinstance(limiting.get("enabled"), bool) or (limiting.get("sources"), limiting.get("when"), limiting.get("target"), limiting.get("split")) != ("pv", "all_sources_at_lower_limit", "setpoints", "proportional_to_output"):
        raise ConfigError("droop.curtailment needs enabled true or false; only pv, all_sources_at_lower_limit, setpoints, proportional_to_output are implemented")
    margin = cfg["voltage_stability"]
    if not float(margin["max_factor"]) > 1.0 or not 0.0 < float(margin["resolution"]) < float(margin["max_factor"]) - 1.0:
        raise ConfigError("voltage_stability needs max_factor above 1 and a resolution between 0 and max_factor - 1")
    if int(margin["report_lowest"]) < 1 or int(margin["retry_max_iteration"]) < 1:
        raise ConfigError("voltage_stability needs report_lowest and retry_max_iteration of at least 1")
    reuse = cfg["reuse"]
    if isinstance(reuse["r3"].get("min_ratio"), bool) or not isinstance(reuse["r3"].get("min_ratio"), (int, float)) or not reuse["r3"]["min_ratio"] > 0.0:
        raise ConfigError("reuse.r3.min_ratio needs a number above 0")
    if reuse["resolution"] != "stored_extremes_per_voltage_level" or reuse["r3"].get("end_of_zone") != "own_bus" or reuse["r3"].get("ik_min") != "voltage_sources_only":
        raise ConfigError("reuse: only resolution 'stored_extremes_per_voltage_level', r3.end_of_zone 'own_bus' and r3.ik_min 'voltage_sources_only' are implemented in this stage")
    if int(reuse["r2"].get("top", 0)) < 1 or not reuse["r5"].get("grid_connected_availability"):
        raise ConfigError("reuse needs r2.top of at least 1 and r5.grid_connected_availability")
    if "10" not in cfg["voltage"].get("motor_start", {}):
        raise ConfigError("configuration lacks voltage.motor_start for 10 kV")
    for tier in ("normal", "post_contingency"):
        for level in cfg["voltage"]["judged_levels_kv"]:
            band = cfg["voltage"][tier].get(level_key(level))
            if band is None or not band["lower"] < band["upper"]:
                raise ConfigError(f"voltage.{tier} needs lower < upper for {level} kV")
    return cfg


def without_controls(cfg: dict[str, Any]) -> dict[str, Any]:
    """The same configuration with every control loop off and a balancing source per island: the baseline of E2."""
    body = copy.deepcopy(cfg)
    body["controls"]["enabled"] = False
    body["droop"]["enabled"] = False
    return body


def with_balancing_source(cfg: dict[str, Any]) -> dict[str, Any]:
    """The same configuration with every island off grid balanced by one named source, not by droop."""
    body = copy.deepcopy(cfg)
    body["droop"]["enabled"] = False
    return body


def level_key(vn_kv: float) -> str:
    """How a voltage level is written as a key: 35.0 -> "35", 0.69 -> "0.69"."""
    return str(int(vn_kv)) if float(vn_kv).is_integer() else str(vn_kv)


def snapshot(cfg: dict[str, Any]) -> dict[str, Any]:
    """The configuration as stored with a result, and its hash."""
    body = copy.deepcopy(cfg)
    text = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "values": body}
