"""Consolidate native baseline, finer-step retries, and load-shedding trials."""

import argparse
import csv
import gzip
from collections import Counter, defaultdict
from itertools import product
import json
from pathlib import Path
import shutil
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from matrix import EVENTS, STATES, case_key, write_json
sys.path.insert(0, str(HERE.parent))
from native_support import write_csv


def consolidate(sources):
    selected = {}
    for path in sources:
        data = json.loads(path.read_text(encoding="utf-8"))
        for record in data["cases"]:
            has_metrics = "metrics" in record
            key = record["case"]
            if key in selected and "metrics" in selected[key][0] and not has_metrics:
                continue
            selected[key] = (record, path.parent, data["step_s"])
    return selected


def copy_trace(source, name, folder):
    f = source / "traces" / f"{name}.csv.gz"
    assert f.is_file(), f
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f.name
    if f.resolve() != target.resolve():
        shutil.copy2(f, target)
    return target.name


def attributes(key, reading, mode, out):
    item, source, step = reading
    state, share, inertia, torque, controller = item["design"]
    row = {"case": key, "state": state, "motor_share": share, "inertia_time_s": inertia,
           "load_torque_exponent": torque, "controller": controller, "fault": item["fault_case"],
           "step_s": step, "status": "", "study_gate_pass": "", "maximum_hold_below_042_s": "",
           "maximum_joint_gate_time_s": "", "minimum_healthy_motor_tail_speed_pu": "",
           "pcs_trips": "", "load_shed_mw": item.get("trial_shed_mw", ""),
           "sequence": mode, "trace": "", "engine_error": item.get("error", "")}
    if item.get("not_energized"):
        row["status"] = "fault point not energized in this state"
    elif "metrics" not in item:
        row["status"] = "native RMS interrupted"
    else:
        m = item["metrics"]
        folder = out / ("traces" if mode == "baseline" else f"{mode}_traces")
        name = copy_trace(source, key, folder)
        row.update(status="native RMS complete", study_gate_pass=m["passes_study_gate"],
                   maximum_hold_below_042_s=max(m["voltage_below_042_after_clear_s"].values()),
                   maximum_joint_gate_time_s=max(m["post_clear_joint_voltage_current_endurance_s"].values()),
                   minimum_healthy_motor_tail_speed_pu=min(m["healthy_motor_min_tail_speed_pu"].values()),
                   pcs_trips=m["pcs_trip"], trace=f"{folder.name}/{name}")
    return row


def quality_check(rows, out):
    verified = []
    for row in rows:
        if row["study_gate_pass"] is not True:
            continue
        with gzip.open(out / row["trace"], "rt", encoding="utf-8-sig", newline="") as handle:
            wave = list(csv.DictReader(handle))
        fields = ("L1_voltage_pu",) if row["state"] == "Iopen_ES2" or row["fault"] == "LF2_3ph" else (
            "L1_voltage_pu", "L2_voltage_pu"
        )
        last_time = float(wave[-1]["time_s"])
        post = max(float(r[k]) for r in wave if float(r["time_s"]) >= 2.0 for k in fields)
        tail = max(float(r[k]) for r in wave if float(r["time_s"]) >= last_time - 0.5 for k in fields)
        verified.append({"case": row["case"], "sequence": row["sequence"], "maximum_healthy_voltage_after_2s_pu": post,
                         "max_tail_healthy_voltage_pu": tail, "extreme_voltage_gt2_pu": post > 2.0})
    return verified


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, action="append", required=True)
    parser.add_argument("--static", type=Path, action="append", default=[])
    parser.add_argument("--staged", type=Path, action="append", default=[])
    parser.add_argument("--refined", type=Path, action="append", default=[])
    parser.add_argument("--quality-replay", type=Path, action="append", default=[])
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    out = args.output.resolve()
    selected = consolidate(args.baseline)
    expected = {case_key(state, share, inertia, torque, mode, event) for state, share, inertia, torque, mode, event
                in product(STATES, ("base", "0.3", "0.9"), (1.0, 3.0), (0.0, 2.0), ("A1", "B1"), EVENTS)}
    assert set(selected) <= expected
    out.mkdir(parents=True, exist_ok=True)
    baseline = [attributes(k, selected[k], "baseline", out) for k in sorted(selected)]
    write_csv(out / "baseline_screen.csv", baseline)
    # Store selected native solver outputs alongside the waveforms, including interrupted runs.
    write_json(out / "baseline_evidence.json", {"cases": [selected[k][0] for k in sorted(selected)]})
    count = Counter(row["status"] for row in baseline)
    per_state = defaultdict(Counter)
    for row in baseline:
        label = ("pass" if row["study_gate_pass"] is True else "fails_gate"
                 if row["study_gate_pass"] is False else row["status"])
        per_state[row["state"]][label] += 1
    totals = {"planned": len(expected), "observed": len(selected),
              "missing": sorted(expected - selected.keys()), "baseline_status": count,
              "baseline_passes": sum(r["study_gate_pass"] is True for r in baseline),
              "baseline_by_state": per_state}
    quality = quality_check(baseline, out)
    for mode, paths in (("static", args.static), ("staged", args.staged), ("refined", args.refined),
                        ("quality_replay", args.quality_replay)):
        if not paths:
            continue
        cases = consolidate(paths)
        results = [attributes(k, cases[k], mode, out) for k in sorted(cases)]
        write_csv(out / f"{mode}_screen.csv", results)
        quality.extend(quality_check(results, out))
        write_json(out / f"{mode}_evidence.json", {"cases": [cases[k][0] for k in sorted(cases)]})
        baseline_map = {row["case"]: row for row in baseline}
        cleared = [row["case"] for row in results if row["study_gate_pass"] is True]
        prior_failures = [key for key in cleared if baseline_map[key]["study_gate_pass"] is False]
        prior_interrupted = [key for key in cleared if baseline_map[key]["status"] == "native RMS interrupted"]
        totals[mode] = {"trials": len(results), "passes": len(cleared),
                        "passes_after_prior_failed_gate": prior_failures,
                        "passes_after_prior_interruption": prior_interrupted,
                        "status": Counter(r["status"] for r in results)}
    write_csv(out / "voltage_quality.csv", quality)
    totals["quality_flags_gt2pu"] = [r for r in quality if r["extreme_voltage_gt2_pu"]]
    write_json(out / "comparison.json", totals)
    print(f'S7 results: {len(selected)}/{len(expected)} documented, {count["native RMS complete"]} complete', flush=True)


if __name__ == "__main__":
    main()
