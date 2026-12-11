"""Replay the nine accepted B1 S7 runs in a separate native PowerFactory library."""

import argparse
import json
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent
PRIOR = HERE.parents[1] / "route-v0.11-fault-closure" / "s7"
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(PRIOR))
import run_s7 as previous
import native_support as support
from tuning import apply_b1_droop


def prior_cases():
    accepted = (
        ("calibrated_recheck", None, "mdm15"),
        ("calibrated_step2p5", None, "mdm15"),
        ("calibrated_split_cap", "FX1_3ph", "mdm15"),
        ("split_asym_confirm", "FX1_2ph", "mdm15"),
        ("synchronized_unload", "FX1_3ph", "mdm15syncpost"),
        ("sync_half_step", "FX1_3ph", "mdm15syncpost"),
    )
    for group, fault, profile in accepted:
        source = PRIOR / group / "native.json"
        for case in json.loads(source.read_text(encoding="utf-8-sig"))["cases"]:
            if case["mode"] == "B1" and (fault is None or case["fault"] == fault) and case["profile"] == profile:
                assert case["metrics"]["passes_study_gate"] and not case["nonconvergence_warning"]
                yield group, case


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("pf_root", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--mp", type=float, required=True)
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")

    cases = list(prior_cases())
    assert len(cases) == 9
    apply_b1_droop(support, args.mp)
    previous.HERE = HERE
    folder = HERE / f"mp{args.mp:g}".replace(".", "p")
    folder.mkdir(exist_ok=True)
    data = {"mp": args.mp, "cases": []}
    with previous.engine(args.pf_root.resolve(), args.runtime.resolve(), "s7_b1_regression_") as (app, pf, db):
        data["workspace"] = str(db)
        geometry, motor, motor_type = previous.motor_inputs(args.workspace.resolve())
        previous.unique_projects(geometry)
        stock = previous.template(app)
        for group, baseline in cases:
            report = {key: baseline[key] for key in
                      ("case", "state", "mode", "fault", "profile", "step_s", "smooth_limiter",
                       "share", "exponent", "torque_channels")}
            report["command_cap"] = baseline.get("command_cap", False)
            report["iteration_ceiling"] = baseline.get("iteration_ceiling")
            report.update(native_commands=[], prior_run=group)
            (folder / group).mkdir(exist_ok=True)
            report["trace"] = f"{folder.name}/{group}/{report['case']}.csv.gz"

            def build_block(app):
                return previous.with_continuous_limit(app, report["command_cap"])

            previous.drive.create_block = build_block
            try:
                previous.simulate(app, pf, geometry, motor, motor_type, stock, report)
            except (AssertionError, AttributeError, KeyError, RuntimeError, StopIteration, ValueError) as exc:
                report["error"] = repr(exc)
                if app.GetActiveProject():
                    app.GetActiveProject().Deactivate()
            data["cases"].append(report)
            previous.write_json(folder / "native.json", data)
            print(group, report["case"], report.get("error", report.get("metrics", {}).get("passes_study_gate")),
                  report.get("nonconvergence_warning"), flush=True)
    if any(not entry.get("metrics", {}).get("passes_study_gate") or entry.get("nonconvergence_warning")
           for entry in data["cases"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
