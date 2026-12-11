"""Recheck the B1 2.5% fault regressions against the original raw RMS evidence."""

import argparse
import csv
import importlib.util
import json
import math
from pathlib import Path
import re
import sys


HERE = Path(__file__).resolve().parent
DROOP = 0.025
T4_CASES = (
    (0.26, 0.005, "command_cap_accepted"),
    (0.66, 0.005, "command_cap_ratings"),
    (0.66, 0.0025, "command_cap_step2p5"),
)
S7_CASES = (
    ("calibrated_recheck", "I01_ES2", "mdm15", ("FX1_3ph", "FX1_2ph", "LF2_3ph")),
    ("calibrated_step2p5", "I01_ES2", "mdm15", ("FX1_3ph", "LF2_3ph")),
    ("calibrated_split_cap", "Iopen_ES2", "mdm15", ("FX1_3ph",)),
    ("split_asym_confirm", "Iopen_ES2", "mdm15", ("FX1_2ph",)),
    ("synchronized_unload", "I01_ES2", "mdm15syncpost", ("FX1_3ph",)),
    ("sync_half_step", "I01_ES2", "mdm15syncpost", ("FX1_3ph",)),
)
D3_CASES = ("fault_h2_10ms", "fault_h2_10ms_dt05")
CONVERGENCE = re.compile(r"不收敛|迭代最大|non.?convergen|not converg|did not converge", re.I)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_module(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def same_fields(prior, current, keys):
    return all(prior.get(key) == current.get(key) for key in keys)


def explained_parameter_change(old, new):
    if not old or old.keys() != new.keys():
        return False
    for name, values in old.items():
        changed = new[name]
        if changed.keys() != values.keys() or not math.isclose(values["mp"], 0.04, abs_tol=1e-9):
            return False
        expected = {**values, "mp": DROOP}
        if not all(math.isclose(changed[key], value, rel_tol=2e-7, abs_tol=1e-8)
                   for key, value in expected.items()):
            return False
    return True


def native_gate(audit):
    commands = audit.get("native_commands", [])
    names = {command["command"] for command in commands}
    return {"ComLdf", "ComInc", "ComSim"} <= names and all(
        command.get("rc") == 0 and not command.get("errors") for command in commands
    )


def sim_convergence(audit):
    sim, = [cmd for cmd in audit["native_commands"] if cmd["command"] == "ComSim"]
    return not any(CONVERGENCE.search(line) for line in sim.get("warnings", sim.get("output", [])))


def t4_values(evaluator, path, audit):
    measured, rows = evaluator.evaluate(path.parent.name, path, 0.02)
    named = ("station_frequency_and_voltage_recovery_s", "median_pcs_fault_current_pu",
             "max_post_clear_station_voltage_pu", "min_tail_station_voltage_pu",
             "max_tail_station_voltage_pu", "min_tail_frequency_hz", "max_tail_frequency_hz",
             "max_tail_pcs_apparent_pu", "pcs_trip")
    metrics = {name: measured.get(name) for name in named}
    metrics.update(
        peak_actual_current_in=evaluator.fleet_peak(rows, evaluator.i_pu),
        peak_modulation_pu=evaluator.fleet_peak(rows, lambda row, unit:
                                               evaluator.dsl_magnitude(row, unit, "u1r_in", "u1i_in")),
        native_convergence_warning_count=audit.get("frequency_study", audit.get("converter_and_solver", {}))
        .get("nonconvergence_count"),
    )
    checks = {
        "native_commands_returned_zero": native_gate(audit),
        "original_fault_current_voltage_frequency_and_trip_gates": measured["original_study_gate_pass"],
        "native_convergence": bool(measured.get("clean_study_gate_pass"))
        and metrics["native_convergence_warning_count"] == 0,
        "actual_current_within_1p52_in": (metrics["peak_actual_current_in"] or math.inf) <= 1.52,
        "modulation_within_1p15_pu": (metrics["peak_modulation_pu"] or math.inf) <= 1.15 + 1e-6,
    }
    return metrics, checks


def s7_values(evaluator, index, case, trace):
    screened, rows = evaluator.summarized(index, {**case, "trace": str(trace)})
    healthy = case["healthy"]
    holds = [screened.get(f"{relay}_joint_low_voltage_pickup_max_s") for relay in evaluator.CURRENT_PICKUP_KA]
    metrics = {
        "maximum_joint_low_voltage_and_pickup_s": max((item for item in holds if item is not None), default=None),
        **{key: screened.get(key) for key in
           ("minimum_healthy_motor_tail_speed_pu", "healthy_bus_min_tail_pu", "pcs_actual_max_tail_pu", "pcs_trip")},
    }
    torque_errors = []
    if rows:
        for side in healthy:
            initial = case["mechanical_calibration"][str(side)]["preload_torque_pu"]
            torque = f"motor{side}_shaft_load_torque_pu"
            torque_errors.extend(abs(row[torque] - initial) for row in (rows[0], rows[-1]))
    metrics["max_initial_or_restored_shaft_torque_error_pu"] = max(torque_errors, default=None)
    checks = {
        "native_commands_returned_zero": native_gate(case),
        "original_s7_protection_and_motor_gates": screened.get("study_gate_pass") is True,
        "native_convergence": bool(screened.get("status") == "native RMS complete")
        and not case.get("nonconvergence_warning") and sim_convergence(case),
        "original_shaft_torque_restored": bool(torque_errors) and max(torque_errors) <= 2e-7,
        "healthy_motors_powered": bool(rows) and all(rows[-1][f"motor{side}_active_mw"] > 2 for side in healthy),
        "faulted_lf2_isolated": case["fault"] != "LF2_3ph" or bool(rows)
        and abs(rows[-1]["BC10_current_ka"]) < 1e-4 and abs(rows[-1]["motor2_current_ka"]) < 1e-4,
    }
    return metrics, checks


def d3_values(evaluator, path, audit):
    data = evaluator.values(path)
    metrics = evaluator.fault_metrics(data)
    recovery = metrics["frequency_active_and_angle_recovery_after_clear_s"]
    return {
        "joint_recovery_after_clear_s": recovery,
        "fault_voltage_max_pu": metrics["fault_voltage_max_pu"],
        "fault_current_min_in": metrics["fault_current_ka"][0] / evaluator.I_BASE,
        "fault_current_max_in": metrics["fault_current_ka"][1] / evaluator.I_BASE,
        "abs_tail_angle_deviation_deg": max(map(abs, metrics["tail_8_to_10s_angle_deg"])),
        "pcs_trip": metrics["trip_signal_max"],
    }, {
        "native_commands_returned_zero": native_gate(audit),
        "native_convergence": sim_convergence(audit),
        "frequency_active_power_angle_recovery": recovery is not None,
        "trace_covers_full_run": math.isclose(float(data["time_s"][-1]), 10.0, abs_tol=1e-8),
    }


def relative(path, root):
    return path.relative_to(root.parent).as_posix()


def compare(root, group, case, previous, current, compute):
    record = {
        "group": group, "case": case, "baseline_record": relative(previous, root),
        "candidate_record": relative(current, root),
    }
    if not current.is_file():
        return {**record, "status": "missing", "reasons": ["missing_native_audit"]}
    try:
        measured, baseline, checks, prior_checks = compute()
        differences = {
            key: value - baseline[key] for key, value in measured.items()
            if type(value) in (int, float) and type(baseline.get(key)) in (int, float)
        }
        checks["baseline_still_matches_original_gates"] = all(prior_checks.values())
        reasons = [key for key, passed in checks.items() if not passed]
        return {**record, "status": "failed" if reasons else "passed", "reasons": reasons,
                "checks": checks, "metrics": measured, "baseline_metrics": baseline, "delta_vs_baseline": differences}
    except (AssertionError, KeyError, OSError, StopIteration, TypeError, ValueError) as exc:
        return {**record, "status": "failed", "reasons": [type(exc).__name__ + ": " + str(exc)]}


def t4_cases(root, closure):
    evaluator = load_module("t4_fault_metrics", closure / "t4" / "report.py")
    for duration, step, old_group in T4_CASES:
        name = f"grid_fault_B1_BUS_LOAD_10_II_{duration:g}"
        before = closure / "t4" / old_group / (name + ".json")
        after = root / "t4" / f"mp0p025_step{step:g}".replace(".", "p") / (name + ".json")

        def compute():
            old, new = read_json(before), read_json(after)
            if new.get("error"):
                raise ValueError(new["error"])
            old_metrics, old_checks = t4_values(evaluator, before, old)
            metrics, checks = t4_values(evaluator, after, new)
            checks.update(
                only_b1_droop_changed=explained_parameter_change(old["parameters"], new["parameters"]),
                same_fault_and_dispatch=same_fields(
                    old, new, ("fault", "integration", "operating_point", "capacitor_steps", "source_pfd_sha256")
                ),
            )
            return metrics, old_metrics, checks, old_checks

        yield compare(root, "T4", f"{name} dt={step:g}", before, after, compute)


def s7_cases(root, closure):
    s7 = closure / "s7"
    evaluator = load_module("s7_fault_metrics", s7 / "plot_and_report.py")
    after = root / "s7/mp0p025/native.json"
    report = read_json(after) if after.is_file() else {"cases": []}
    pairs = {(item["prior_run"], item["case"]): item for item in report["cases"]}
    if len(pairs) != len(report["cases"]):
        raise ValueError("S7 audit contains duplicate cases")
    for subgroup, state, profile, faults in S7_CASES:
        before = s7 / subgroup / "native.json"
        original = {item["case"]: item for item in read_json(before)["cases"]}
        for fault in faults:
            name = f"{state}_B1_{fault}_{profile}"

            def compute():
                old, new = original[name], pairs[subgroup, name]
                if new.get("error"):
                    raise ValueError(new["error"])
                old_metrics, old_checks = s7_values(evaluator, before, old, s7 / old["trace"])
                metrics, checks = s7_values(evaluator, after, new, root / "s7" / new["trace"])
                checks.update(
                    only_b1_droop_changed=explained_parameter_change(
                        old["controller_parameters"], new["controller_parameters"]
                    ),
                    same_fault_and_motor_settings=same_fields(
                        old, new, ("state", "mode", "fault", "profile", "step_s", "iteration_ceiling", "share",
                                   "exponent", "smooth_limiter", "torque_channels", "on_s", "open_s",
                                   "clear_s", "fault_duration_s", "healthy", "network", "mechanical_calibration")
                    ) and bool(old.get("command_cap")) == bool(new.get("command_cap"))
                    and [(unit, action["field"], action["runback_fraction"]) for unit, action in
                         old["torque_actions"].items()] == [(unit, action["field"], action["runback_fraction"])
                                                           for unit, action in new["torque_actions"].items()],
                )
                if "syncpost" in profile:
                    checks["mechanical_unloading_at_original_event"] = all(
                        math.isclose(action["unload_s"], new["open_s"] + 0.02, abs_tol=1e-9)
                        for action in new["torque_actions"].values()
                    )
                return metrics, old_metrics, checks, old_checks

            result = compare(root, "S7", f"{subgroup}/{name}", before, after, compute)
            if (subgroup, name) not in pairs:
                result.update(status="missing", reasons=["missing_native_case"])
            yield result


def d3_cases(root):
    baseline = root.parent / "route-v0.11-b1-sync"
    sys.path.insert(0, str(baseline))
    try:
        evaluator = load_module("d3_fault_metrics", baseline / "analyze_b1.py")
    finally:
        sys.path.remove(str(baseline))
    before, after = baseline / "native_audit.json", root / "d3/native_audit.json"
    original = {item["case"]: item for item in read_json(before)["cases"]}
    updated = {item["case"]: item for item in read_json(after)["cases"]} if after.is_file() else {}
    for name in D3_CASES:

        def compute():
            old, new = original[name], updated[name]
            if new.get("error"):
                raise ValueError(new["error"])
            old_metrics, old_checks = d3_values(evaluator, before.with_name(name + ".csv"), old)
            metrics, checks = d3_values(evaluator, after.with_name(name + ".csv"), new)
            checks.update(
                only_b1_droop_changed=explained_parameter_change(
                    {"D3": old["initial"]["controller_parameters"]}, {"D3": new["initial"]["controller_parameters"]}
                ),
                same_fault_and_integration=same_fields(old, new, ("event", "integration")),
            )
            return metrics, old_metrics, checks, old_checks

        result = compare(root, "D3", name, before, after, compute)
        if name not in updated:
            result.update(status="missing", reasons=["missing_native_case"])
        yield result


def collect_regressions(root=HERE):
    root = Path(root).resolve()
    closure = root.parent / "route-v0.11-fault-closure"
    cases = [*t4_cases(root, closure), *s7_cases(root, closure), *d3_cases(root)]
    counts = {name: sum(case["status"] == status for case in cases) for name, status in (
        ("passing_cases", "passed"), ("failed_cases", "failed"), ("missing_cases", "missing")
    )}
    return {"mp": DROOP, "expected_cases": len(cases), **counts,
            "all_pass": counts["passing_cases"] == len(cases), "cases": cases}


def verify_expected_cases(root=HERE, *, require_pass=True):
    result = collect_regressions(root)
    expected_by_group = {"T4": 3, "S7": 9, "D3": 2}
    actual = {group: sum(case["group"] == group for case in result["cases"]) for group in expected_by_group}
    if actual != expected_by_group or result["missing_cases"] or (require_pass and not result["all_pass"]):
        unpassed = [(case["case"], case["reasons"]) for case in result["cases"] if case["status"] != "passed"]
        raise AssertionError(f"B1 regression expected {expected_by_group}, found {actual}. Unpassed: {unpassed}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    result = collect_regressions()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "regression_summary.json").write_text(
        json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8"
    )
    rows = []
    for case in result["cases"]:
        row = {key: case[key] for key in ("group", "case", "status", "baseline_record", "candidate_record")}
        row["reasons"] = " | ".join(case["reasons"])
        for key in ("metrics", "baseline_metrics", "delta_vs_baseline"):
            row.update({f"{key}_{metric}": value for metric, value in case.get(key, {}).items()})
        rows.append(row)
    columns = list(dict.fromkeys(key for row in rows for key in row))
    with (args.output / "regression_summary.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        writer.writerows(rows)
    print(f"B1 regressions: {result['passing_cases']} passed, {result['failed_cases']} failed, "
          f"{result['missing_cases']} missing of {result['expected_cases']}.", flush=True)
    return 0 if result["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
