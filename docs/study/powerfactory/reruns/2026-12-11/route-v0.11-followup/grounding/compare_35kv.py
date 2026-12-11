"""35 kV neutral grounding comparison for the documented station and utility capacitance range."""

import argparse
import cmath
from itertools import product
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from native_support import read_csv, write_csv, write_json

VLL = 35000.0
E = VLL / math.sqrt(3)
OMEGA = 2 * math.pi * 50
DAMPING = 0.03
A = cmath.exp(2j * math.pi / 3)
OPTIONS = {
    "isolated": ("none", 0.0),
    "coil_tuned": ("coil_ratio", 1.0),
    "coil_over_8pct": ("coil_ratio", 1.08),
    "coil_over_12pct": ("coil_ratio", 1.12),
    "coil_fixed_69p1A": ("coil_fixed", 69.1),
    "resistor_200A": ("resistor", 200),
    "resistor_400A": ("resistor", 400),
    "resistor_600A": ("resistor", 600),
    "resistor_1000A": ("resistor", 1000),
}


def fault(ic, strength_mva, rf, mode, value):
    b = ic / E
    yd = DAMPING * b + 1j * b
    yn = 0j
    inductance = None
    resistance = None
    if mode.startswith("coil"):
        bl = b * value if mode == "coil_ratio" else value / E
        yn = -1j * bl
        inductance = 1 / (OMEGA * bl)
    elif mode == "resistor":
        resistance = E / value
        yn = 1 / resistance
    # Yd is the aggregate three-phase shunt admittance seen by a common neutral
    # shift. Z0 = 3/(Yd + Yn) in the sequence network.
    y = yd + yn
    z0 = 3 / y
    z1 = (VLL ** 2 / (strength_mva * 1e6)) * (1 + 10j) / abs(1 + 10j)
    z2 = z1
    i = 3 * E / (z0 + z1 + z2 + 3 * rf)
    v0, v1, v2 = -z0 * i / 3, E - z1 * i / 3, -z2 * i / 3
    va = v0 + v1 + v2
    vb = v0 + A ** 2 * v1 + A * v2
    vc = v0 + A * v1 + A ** 2 * v2
    assert abs(v0 * y + i) < 1e-9
    assert abs(va - rf * i) < 1e-7
    return {
        "neutral_inductance_h": inductance, "neutral_resistance_ohm": resistance,
        "fault_current_a": abs(i), "neutral_element_current_a": abs(yn * v0),
        "faulted_phase_voltage_pu": abs(va) / E,
        "healthy_phase_max_voltage_pu": max(abs(vb), abs(vc)) / E,
        "three_u0_kv": 3 * abs(v0) / 1000,
        "resistor_energy_066s_mj": (abs(yn * v0) ** 2 * resistance * 0.66 / 1e6
                                     if resistance is not None else None),
        "resistor_energy_131s_mj": (abs(yn * v0) ** 2 * resistance * 1.31 / 1e6
                                     if resistance is not None else None),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    hand = args.workspace.resolve() / "TR4_T4_my-project/docs/study/results/pf_handover/T4"
    lines = read_csv(hand / "build/line.csv")
    c0_per_phase = sum(float(r["c0_nf_per_km"]) * float(r["length_km"]) * float(r["parallel"]) for r in lines)
    geometry_a = 3 * E * OMEGA * c0_per_phase * 1e-9
    point_grid = (0.0, *(10 ** (4 * k / 24) for k in range(25)))
    rows = []
    for local, upstream, strength, rf, config in product(
        (24.5, 49.1), (0, 20, 50), (711.2, 1016.0), point_grid, OPTIONS.items()
    ):
        label, (kind, value) = config
        ic = local + upstream
        rows.append({"station_capacitive_a": local, "utility_capacitive_a": upstream,
                     "total_capacitive_a": ic, "grid_strength_mva": strength,
                     "transition_resistance_ohm": rf, "option": label, **fault(ic, strength, rf, kind, value)})
    write_csv(out / "sweep.csv", rows)
    metallic = [r for r in rows if r["transition_resistance_ohm"] == 0]
    write_csv(out / "metallic.csv", metallic)
    options = []
    for label in OPTIONS:
        sample = [r for r in metallic if r["option"] == label]
        faulted = [r for r in rows if r["transition_resistance_ohm"] >= 100 - 1e-9 and r["option"] == label]
        options.append({
            "option": label, "metallic_min_a": min(r["fault_current_a"] for r in sample),
            "metallic_max_a": max(r["fault_current_a"] for r in sample),
            "max_healthy_phase_pu": max(r["healthy_phase_max_voltage_pu"] for r in sample),
            "metallic_above_10a_cases": sum(r["fault_current_a"] > 10 for r in sample),
            "min_at_rf_ge_100_a": min(r["fault_current_a"] for r in faulted),
        })
    write_csv(out / "option_ranges.csv", options)
    theoretical = fault(49.1, 1e12, 0, "none", 0)
    assert abs(theoretical["fault_current_a"] - math.hypot(49.1, DAMPING * 49.1)) < 1e-5
    assert abs(theoretical["healthy_phase_max_voltage_pu"] - math.sqrt(3)) < 1e-5
    tune = fault(49.1, 1e12, 0, "coil_ratio", 1.0)
    assert abs(tune["fault_current_a"] - DAMPING * 49.1) < 1e-5
    write_json(out / "verification.json", {
        "topology": "35 kV equivalent with no other effective neutral return path",
        "line_c0_all_t4_nf_per_phase": c0_per_phase,
        "line_c0_all_t4_capacitive_a": geometry_a,
        "station_bounds_from_v011_a": [24.5, 49.1],
        "utility_assumption_a": [0, 20, 50],
        "network_damping_ratio": DAMPING,
        "bolted_checks": len(metallic), "sweep_rows": len(rows),
        "compensation_current_range_a_for_8pct_overcompensation": [1.08 * 24.5, 1.08 * 99.1],
        "resistance_study_values_ohm": {label: E / value for label, (kind, value) in OPTIONS.items() if kind == "resistor"},
    })
    print(f"{len(rows)} 35 kV zero-sequence cases, all KCL and fault-voltage checks passed", flush=True)


if __name__ == "__main__":
    main()
