"""Replay the archived D3 native RMS fault at the chosen B1 droop."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
from types import ModuleType


HERE = Path(__file__).resolve().parent
BASELINE = HERE.parents[1] / "route-v0.11-b1-sync"
CASES = ("fault_h2_10ms", "fault_h2_10ms_dt05")
ARCHIVED_DROOP = "math.atan2(e.imag, e.real), XL, 0.04, 0.05,"


def load_bench(droop):
    path = BASELINE / "run_b1_rms.py"
    manifest = json.loads((BASELINE / "manifest.json").read_text(encoding="utf-8-sig"))
    expected, = (item["sha256"] for item in manifest["files"] if item["path"] == path.name)
    source_bytes = path.read_bytes()
    if hashlib.sha256(source_bytes).hexdigest() != expected:
        raise ValueError(f"Archived D3 runner differs from its manifest: {path}")
    source = source_bytes.decode("utf-8-sig")
    if source.count(ARCHIVED_DROOP) != 1:
        raise ValueError("The archived D3 initial parameter vector changed")
    adjusted = ARCHIVED_DROOP.replace("XL, 0.04,", f"XL, {droop!r},")
    bench = ModuleType("d3_droop_regression")
    bench.__file__ = str(path)
    exec(compile(source.replace(ARCHIVED_DROOP, adjusted), str(path), "exec"), vars(bench))
    # This replay writes only the evidence for the two native cases.
    bench.EXPORT_CASE = None
    return bench, expected


def summarize(output, mp, source_hash, bench, return_code):
    sys.path.insert(0, str(BASELINE))
    import analyze_b1 as analysis

    audit = json.loads((output / "native_audit.json").read_text(encoding="utf-8-sig"))
    original = json.loads((BASELINE / "native_audit.json").read_text(encoding="utf-8-sig"))
    original_by_case = {item["case"]: item for item in original["cases"]}
    trial_by_case = {item["case"]: item for item in audit["cases"]}
    records = []
    for case in CASES:
        native = trial_by_case.get(case, {})
        record = {"case": case, "native_error": native.get("error"), "passes_study_gate": False}
        records.append(record)
        if native.get("error") or "initial" not in native:
            continue
        params = native["initial"]["controller_parameters"]
        expected = {**original_by_case[case]["initial"]["controller_parameters"], "mp": mp}
        same_parameters = params.keys() == expected.keys() and all(
            math.isclose(params[key], value, rel_tol=2e-7, abs_tol=1e-8)
            for key, value in expected.items()
        )
        original_event = original_by_case[case]["event"]
        event_matches = native["event"] == original_event and math.isclose(original_event["duration_s"], 1.5)
        integration_matches = native["integration"] == original_by_case[case]["integration"]
        sim, = [command for command in native["native_commands"] if command["command"] == "ComSim"]
        warnings = [line for line in sim["output"] if "不收敛" in line or "not converg" in line.lower()]
        record.update(
            step_s=native["integration"]["step_s"], parameters=params, native_rows=native["rows"],
            event=native["event"], identical_event_and_integration=event_matches and integration_matches,
            only_droop_changed=same_parameters, nonconvergence_messages=warnings,
        )
        data = analysis.values(output / f"{case}.csv")
        during = (data["time_s"] >= bench.FAULT_ON + 0.01) & (data["time_s"] <= bench.FAULT_OFF - 0.01)
        record.update(
            fault_current_in=analysis.signed_range(data["current_ka"][during] / analysis.I_BASE),
            fault_voltage_max_pu=float(data["voltage_pu"][during].max()),
            trip_signal_max=float(data["trip"].max()),
        )
        try:
            record["waveform_metrics"] = analysis.fault_metrics(data)
        except AssertionError:
            record["waveform_error"] = "Archived D3 zero voltage, current plateau, post-clear voltage or trip check failed"
            continue
        recovery = record["waveform_metrics"]["frequency_active_and_angle_recovery_after_clear_s"]
        record["recovery_after_clear_s"] = recovery
        record["passes_study_gate"] = (
            same_parameters and event_matches and integration_matches and not warnings
            and recovery is not None and all(
                command["rc"] == 0 and not command["errors"] for command in native["native_commands"]
            )
        )
    both_pass = all(record["passes_study_gate"] for record in records)
    difference = abs(records[0]["recovery_after_clear_s"] - records[1]["recovery_after_clear_s"]) if both_pass else None
    summary = {
        "source_runner_sha256": source_hash, "workspace": audit["workspace"], "mp": mp,
        "original_criteria": {
            "fault_voltage_max_pu": 1e-4, "fault_current_in": 1.5,
            "fault_current_relative_tolerance": 0.005, "post_clear_voltage_min_pu": 0.85,
            "frequency_band_hz": analysis.F_BAND, "active_band_mw": analysis.P_BAND,
            "angle_band_deg": analysis.ANGLE_BAND, "minimum_hold_s": analysis.MIN_HOLD,
        },
        "cases": records, "step_recovery_difference_s": difference,
        "all_study_gates_pass": not return_code and both_pass,
    }
    bench.write_json(output / "d3_metrics.json", summary)
    for record in records:
        print(f"{record['case']}: pass={record['passes_study_gate']} "
              f"recovery_s={record.get('recovery_after_clear_s')}", flush=True)
    return summary["all_study_gates_pass"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("pf_root", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--mp", type=float, required=True)
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    if not math.isfinite(args.mp) or args.mp <= 0:
        parser.error("--mp must be positive and finite")
    workspace = args.workspace.resolve()
    if not BASELINE.is_relative_to(workspace):
        parser.error("the archived D3 source is outside the specified workspace")
    output = args.output.resolve()
    if output == BASELINE or BASELINE in output.parents:
        parser.error("the replay output must be separate from the archived D3 baseline")
    bench, source_hash = load_bench(args.mp)
    arguments = [str(BASELINE / "run_b1_rms.py"), str(args.pf_root), str(args.runtime), "--output", str(output)]
    for name in CASES:
        arguments += ["--case", name]
    saved = sys.argv
    status = 0
    try:
        sys.argv = arguments
        bench.main()
    except SystemExit as exc:
        status = exc.code
    finally:
        sys.argv = saved
    return 0 if summarize(output, args.mp, source_hash, bench, status) else 1


if __name__ == "__main__":
    raise SystemExit(main())
