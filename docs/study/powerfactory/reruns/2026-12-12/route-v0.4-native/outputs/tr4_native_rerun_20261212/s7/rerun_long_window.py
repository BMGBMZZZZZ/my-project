"""Replay the 12 pending S7 F2 RMS cases to 3.2 s in a disposable PF library."""

import argparse
import csv
import gzip
from hashlib import sha256
import itertools
import json
import math
from pathlib import Path
import sys
import tempfile


OUTPUTS = Path(__file__).resolve().parents[2]
QUEUE = OUTPUTS / "tr4_finish_20261212/s7/S7_12组延长复验.csv"
REFERENCE = OUTPUTS / "tr4_final_validation_20261211/s7_f2_resistance"
PACKAGE = OUTPUTS / "tr4_s7_f2_hardcap_20261211/S7_F2_1p1In_HardCap.pfd"
PACKAGE_SHA256 = "6e6b043712c741a40b7e1c770fab5ba89fd13d1237dde64956035cef0f7af907"
PHASES = "ABC"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def archive_cases():
    if digest(PACKAGE) != PACKAGE_SHA256:
        raise ValueError("Frozen S7 PFD fingerprint changed")
    with QUEUE.open(encoding="utf-8-sig", newline="") as stream:
        queue = list(csv.DictReader(stream))
    if len(queue) != 12 or [row["优先级"] for row in queue] != ["1"] * 4 + ["2"] * 8:
        raise ValueError("Unexpected S7 queue")
    result = []
    seen = set()
    for row in queue:
        rank, fault, expected = row["优先级"], row["故障"], row["位置"]
        case = fault + {"LF2": "_main", "BC10": "_backup"}[expected]
        resistance, lf, bc = (float(row[k]) for k in ("电阻_ohm", "LF2门_pu", "BC10门_pu"))
        key = (case, resistance, lf, bc)
        if key in seen or (lf, bc) not in ((.40, .37), (.39, .38)):
            raise ValueError(f"Repeated or unexpected S7 case {key}")
        seen.add(key)
        old_path = (REFERENCE / row["原记录"]).resolve()
        if not old_path.is_relative_to(REFERENCE):
            raise ValueError("Reference log is outside original archive")
        old = json.loads(old_path.read_text(encoding="utf-8-sig"))
        readback = old["fault_readback"]
        dt = float(row["步长_ms"]) / 1000
        stop = float(row["建议仿真终点_s"])
        if (old["case"], old["expected"], readback["R_f"], readback["X_f"], readback["code"],
                old["dt_s"], readback["time_s"], readback["target"], stop) != (
                case, expected, resistance, 0, {"LL": 1, "LLG": 3}[fault], dt, .5, "F2", 3.2):
            raise ValueError(f"Reference command mismatch for {key}")
        if (dt != .0005 or not math.isclose(old["last_s"], 2.4, abs_tol=1e-6) or
                (row["LF2退出"] == "1") != (expected == "BC10")):
            raise ValueError(f"Unexpected integration step or relay availability for {key}")
        for relay, gate in (("LF2", lf), ("BC10", bc)):
            old_gate = old["settings"][relay].get("minimum_line_voltage_pu")
            if old_gate is not None and not math.isclose(old_gate, gate, abs_tol=1e-6):
                raise ValueError(f"Voltage threshold mismatch in {relay} for {key}")
        old_wave = old_path.parent / old["trace"]
        if not old_wave.is_file() or not old["qualified_calc"]:
            raise ValueError(f"No qualified archived trace for {key}")
        result.append(dict(rank=int(rank), fault=fault, expected=expected, case=case,
                           resistance=resistance, lf=lf, bc=bc, dt=dt, stop=stop, old_wave=old_wave,
                           old_log=old_path.relative_to(REFERENCE).as_posix(), old_category=old["category"]))
    return result


def save(path, report):
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def trace_evidence(old_trace, new_trace, designation, opened):
    with gzip.open(old_trace, "rt", encoding="utf-8", newline="") as old_stream, \
         gzip.open(new_trace, "rt", encoding="utf-8", newline="") as new_stream:
        old, new = csv.DictReader(old_stream), csv.DictReader(new_stream)
        if old.fieldnames != new.fieldnames:
            raise ValueError("Archived and replayed traces contain different channels")
        replayed_rows = list(new)
        prefix_rows = 0
        max_delta = 0.0
        saved_to = None
        for archived, following in itertools.pairwise(old):
            if (prefix_rows >= len(replayed_rows) or not
                    math.isclose(float(replayed_rows[prefix_rows]["time_s"]), float(archived["time_s"]), abs_tol=1e-8)):
                raise ValueError("Archived and replayed trace clocks diverge")
            replayed = replayed_rows[prefix_rows]
            max_delta = max(max_delta, *(abs(float(replayed[name]) - float(archived[name])) for name in old.fieldnames))
            prefix_rows += 1
            saved_to = float(following["time_s"])
        if saved_to is None:
            raise ValueError("Archived trace does not contain a comparable prefix")

        residual = None
        restored = None
        last_sample = None
        for sample in replayed_rows:
            measured = {k: float(v) for k, v in sample.items()}
            at = measured["time_s"] - .5
            last_sample = at
            past_cut = opened is not None and at >= opened
            if past_cut and measured["U_F2"] < .05:
                residual = at if residual is None else residual
            else:
                residual = None
            good = (past_cut and at >= opened + .025 - 1e-9 and
                    max(abs(measured[designation + "_I" + p]) for p in PHASES) < .00001 and
                    .90 <= measured["U_L1"] <= 1.10 and measured["Motor1_speed"] >= .90 and
                    measured["U_F2"] < .05 and
                    (measured["U_L2"] >= .90 if designation == "LF2" else measured["U_L2"] < .05))
            if good:
                restored = at if restored is None else restored
            else:
                restored = None
    return dict(overlap_rows=prefix_rows, overlap_max_absolute_channel_delta=max_delta,
                archive_end_since_fault_s=saved_to - .5, observed_end_since_fault_s=last_sample,
                sustained_residual_lt_0p05_s=residual, sustained_recovery_s=restored)


def execute(specs, output):
    sys.path.insert(0, str(REFERENCE))
    import run_resistance as original

    print(f"Connecting to PF for S7 in {output}", flush=True)
    results = []
    with original.ns.engine(original.e.PF, output, "db_") as (app, pf, db):
        if str(pf.__version__) != "24.0.2":
            raise RuntimeError(f"Unexpected PF version {pf.__version__}")
        user = app.GetCurrentUser()
        if app.GetActiveProject() or user.GetContents("*.IntPrj", 1):
            raise RuntimeError("PF library is not empty")
        save(output / "connection.json", dict(workspace=str(db), pf_version=str(pf.__version__)))
        imp = user.CreateObject("ComPfdimport", "Load_sealed_F2")
        imp.g_file, imp.g_target, imp.activatePrj = str(PACKAGE), user, 0
        if imp.Execute() != 0:
            raise RuntimeError("Could not import frozen S7 hard-cap PFD")
        projects = {p.loc_name: p for p in user.GetContents("*.IntPrj", 0)}
        if set(projects) != {"S7_F2_" + name.upper() for name in original.CASES}:
            raise RuntimeError("Unexpected projects in S7 hard-cap PFD")
        for case in dict.fromkeys(spec["case"] for spec in specs):
            project = projects["S7_F2_" + case.upper()]
            prepared = original.prepare(app, project, case)
            for i, spec in enumerate(specs, 1):
                if spec["case"] != case:
                    continue
                expected, resistance = spec["expected"], spec["resistance"]
                case_dir = output / f"{i:02d}_{case}"
                print(f"Queue item {i}/{len(specs)}: {case}, Rf={resistance:g} ohm", flush=True)
                original.use_voltage_limits(prepared[6], prepared[8], spec["lf"], spec["bc"])
                report = original.run_point(app, pf, prepared, case, resistance, spec["dt"], case_dir,
                                            "long_window_replay", spec["stop"])
                opened = report.get("opens_s", {}).get(expected)
                metrics = {key: report.get(key) for key in
                           ("category", "qualified_calc", "checks", "opens_s", "trips_s", "ESS2_faulted_peak_A",
                            "last_s", "L1_final_pu", "L2_final_pu", "F2_final_pu", "motor1_final_pu")}
                if report.get("qualified_calc"):
                    try:
                        metrics.update(trace_evidence(spec["old_wave"], case_dir / report["trace"], expected, opened))
                    except ValueError as error:
                        metrics["prefix_comparison_error"] = str(error)
                results.append(dict(path=case_dir.name, reference_log=spec["old_log"], input_case=case,
                                    expected=expected, resistance_ohm=resistance, gates_pu=[spec["lf"], spec["bc"]],
                                    reference_category=spec["old_category"],
                                    first_expected_open_within_2s=(opened is not None and opened <= 2),
                                    first_permission_s=report.get("relays", {}).get(expected, {}).get("first_permission_s"),
                                    **metrics))
                ordered = sorted(results, key=lambda row: row["path"])
                save(output / "summary.json", dict(expected_count=len(specs), completed_count=len(results),
                                                   source_sha256=PACKAGE_SHA256, cases=ordered))
            app.ResetCalculation()
            if project.Deactivate() != 0:
                raise RuntimeError(f"Could not deactivate isolated project {project.loc_name}")
    if digest(PACKAGE) != PACKAGE_SHA256:
        raise RuntimeError("Frozen S7 PFD fingerprint changed")
    print(output, flush=True)
    return all(row["qualified_calc"] and "prefix_comparison_error" not in row for row in results)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--out", type=Path, help="New results directory. Defaults to a fresh directory in TEMP.")
    args.add_argument("--check", action="store_true", help="Validate inputs without importing PowerFactory.")
    options = args.parse_args()
    specs = archive_cases()
    if options.check:
        print(f"Validated {len(specs)} input rows and frozen PFD {PACKAGE_SHA256}")
        return 0
    output = options.out.resolve() if options.out else Path(tempfile.mkdtemp(prefix="tr4_s7_")).resolve()
    if options.out:
        output.mkdir(parents=True, exist_ok=False)
    return 0 if execute(specs, output) else 1


if __name__ == "__main__":
    sys.exit(main())
