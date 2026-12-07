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
    "voltage": ("judged_levels_kv", "normal", "post_contingency", "post_contingency_applies_when"),
    "loading": ("line_max_percent", "trafo_max_percent", "judged_transformers"),
    "supply": ("critical_loads", "exclude_loads_on_faulted_bus"),
    "source_capacity": ("max_percent_of_sn", "applies_when", "judged_kinds"),
    "interlocks": ("split_islands", "forbid_dead_island", "forbid_station_ring_via_both_ties", "forbid_em_ring_35_10", "forbid_35kv_transfer_via_10kv_tie"),
    "grounding": ("voltage_level_kv", "grid_connected_max_in_service", "island_in_service_per_island", "interlock"),
    "station_separation": ("enabled", "transformers"),
    "solve": ("load_q", "converter_cos_phi", "capacitors_in_service", "tap_position", "slack", "non_slack_generator", "power_flow"),
    "scenario": ("grid_connected_states", "island_states", "island_availability", "mode_columns"),
    "topology": ("station_bus_prefixes", "pcc_switches", "station_lines", "main_transformers", "ties"),
    "e1": ("vm_tol_pu", "va_tol_degree", "published_vm_tol_pu"),
}

# What this stage implements; any other value of these keys is refused.
_SUPPORTED = {
    ("solve", "load_q"): {"network_pq_ratio"},
    ("solve", "converter_cos_phi"): {1.0},
    ("solve", "capacitors_in_service"): {False},
    ("solve", "tap_position"): {0},
    ("solve", "non_slack_generator"): {"pv_without_q_limits"},
    ("source_capacity", "applies_when"): {"island", "always"},
    ("scenario", "mode_columns"): {"all_combinations", "legal_before_contingency"},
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
    for tier in ("normal", "post_contingency"):
        for level in cfg["voltage"]["judged_levels_kv"]:
            band = cfg["voltage"][tier].get(level_key(level))
            if band is None or not band["lower"] < band["upper"]:
                raise ConfigError(f"voltage.{tier} needs lower < upper for {level} kV")
    return cfg


def level_key(vn_kv: float) -> str:
    """How a voltage level is written as a key: 35.0 -> "35", 0.69 -> "0.69"."""
    return str(int(vn_kv)) if float(vn_kv).is_integer() else str(vn_kv)


def snapshot(cfg: dict[str, Any]) -> dict[str, Any]:
    """The configuration as stored with a result, and its hash."""
    body = copy.deepcopy(cfg)
    text = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "values": body}
