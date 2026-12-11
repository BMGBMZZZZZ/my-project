"""Join the K4 residual-voltage keyset to explicit study-duration hypotheses."""

import argparse
from collections import Counter
from itertools import product
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from native_support import WEEK1, read_csv, write_csv, write_json

DURATIONS = (
    ("S7_island_feeder_stage1", 0.26, "S7 nominal FX + breaker"),
    ("S7_island_backup", 0.66, "S7 nominal BC10 + breaker"),
    ("S7_grid_zone_backup", 0.96, "S7 nominal grid-zone BC10 + breaker"),
    ("S2_island_bus_backup", 1.06, "S2 nominal bus-tie backup + breaker"),
    ("S2_nominal_with_breaker_failure", 1.31, "S2 study bound with breaker-failure budget"),
    ("single_machine_zero_voltage_validation", 1.50, "D3 native RMS benchmark duration"),
)


def assessment(row, duration):
    if row["device_group"] != "BESS":
        return "PV equipment ride-through curve required", None
    if row["fault"] != "3PH":
        # The stored minimum phase-to-phase voltage is not the positive-sequence
        # measurement in the REGFM CPU model.
        return "unbalanced minimum line voltage retained; positive-sequence timer not evaluated", None
    if float(row["short_pu"]) >= 0.30:
        return "project timer not picked up at constant 1.5 In residual", None
    return "project 2 s timer margin at constant 1.5 In residual", 2.0 - duration


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    old = args.workspace / "outputs/tr4_week1/source/verified_route_v02"
    samples = read_csv(old / "ride_through/voltage_pairs.csv")
    keys = ("section", "fault_bus", "fault", "negative_strategy", "device_group")
    assert len(samples) == len({tuple(row[k] for k in keys) for row in samples}) == 512
    d6 = read_csv(WEEK1 / "d6_time_chain/pcs_2s_margins.csv")
    evidence = {(row["scheme"], float(row["nominal_clear_s"])) for row in d6}
    assert all(key in evidence for key in (("7", 0.26), ("7", 0.66), ("7", 0.96),
                                           ("2", 1.06), ("2", 1.31)))
    results = []
    for row, (scenario, seconds, reference) in product(samples, DURATIONS):
        diagnosis, margin = assessment(row, seconds)
        results.append({**{key: row[key] for key in keys},
                        "source_fault_state": row["source_fault_state"],
                        "terminal_quantity": row["terminal_quantity"],
                        "project_1p5_in_residual_pu": float(row["short_pu"]),
                        "sensitivity_1p1_in_residual_pu": float(row["sustained_pu"]),
                        "duration_s": seconds, "duration_hypothesis": scenario,
                        "duration_basis": reference, "project_timer_margin_s": margin,
                        "assessment": diagnosis})
    write_csv(out / "voltage_duration.csv", results)
    margins = [r["project_timer_margin_s"] for r in results if r["project_timer_margin_s"] is not None]
    write_json(out / "screening.json", {
        "residual_keys": len(samples), "combinations": len(results),
        "assessment_counts": Counter(row["assessment"] for row in results),
        "project_timer_pickup_pu": 0.30, "project_timer_delay_s": 2.0,
        "timer_margin_min_s": min(margins), "timer_margin_max_s": max(margins),
        "duration_hypotheses_are_independent_of_T4_fault_location": True,
        "durations_s": [entry[1] for entry in DURATIONS],
    })
    print(f"{len(results)} T4 voltage x duration combinations", flush=True)


if __name__ == "__main__":
    main()
