"""Verify the B1 RMS archive and the files it reuses from the original D3 run."""

import argparse
import hashlib
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
BASELINE = HERE.parents[1] / "2026-12-10" / "route-v0.11"
BASELINE_MANIFEST_SHA = "ab74351df7fc272133768744c41f118f53ad378f91523af04a63863e28720a88"
BASELINE_FILES = {
    "d3_regfm/check_native_dsl.py",
    "d3_regfm/native_bench_traces.csv",
    "d3_regfm/native_bench_traces_sensitivity.csv",
    "d3_regfm/regfm_common.dsl",
    "d3_regfm/run_native_bench.py",
    "study_io.py",
}


def record(path, root):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"path": path.relative_to(root).as_posix(), "bytes": path.stat().st_size,
            "sha256": digest.hexdigest()}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def inventory():
    baseline_manifest = BASELINE / "manifest.json"
    source = record(baseline_manifest, BASELINE)
    assert source["sha256"] == BASELINE_MANIFEST_SHA
    old = {row["path"]: row for row in load(baseline_manifest)["files"]}
    reference = [record(BASELINE / name, BASELINE) for name in sorted(BASELINE_FILES)]
    assert all(row == old[row["path"]] for row in reference)
    paths = sorted(p for p in HERE.rglob("*") if p.is_file() and p != HERE / "manifest.json")
    return {
        "format_version": 1,
        "archive_date": "2026-12-11",
        "study": "TR4-PF route v0.11 D3 B1 native RMS resynchronization",
        "baseline": {"directory": "../../2026-12-10/route-v0.11",
                     "manifest": source, "used_files": reference},
        "files": [record(path, HERE) for path in paths],
    }


def check_evidence():
    metrics = load(HERE / "b1_metrics.json")
    cases = metrics["fault_cases"]
    key = "frequency_active_and_angle_recovery_after_clear_s"
    assert cases["fault_h2_20ms"][key] is None
    assert abs(cases["fault_h05_20ms"][key] - 3.121) < 0.002
    assert abs(cases["fault_h2_10ms"][key] - 3.884) < 0.002
    assert abs(cases["fault_h2_10ms_dt05"][key] - cases["fault_h2_10ms"][key]) < 0.001
    assert all(case["trip_signal_max"] == 0 for case in cases.values())
    assert all(value == 0.0 for row in metrics["baseline_sample_max_absolute_differences"].values()
               for value in row.values())
    steps = metrics["small_step_native"]
    assert steps["step_h2_20ms"]["fitted_rate_per_s"] > 0
    assert all(steps[name]["fitted_rate_per_s"] < 0 for name in ("step_h05_20ms", "step_h2_10ms"))
    assert all(row["maximum_current_pu"] < 0.105 for row in steps.values())
    native = load(HERE / "native_audit.json")
    assert len(native["cases"]) == 7 and all("rows" in r and "error" not in r for r in native["cases"])
    commands = [command for case in native["cases"] for command in case["native_commands"]]
    commands += native["export"]["native_commands"]
    pfd = load(HERE / "pfd_readback.json")
    commands += pfd["native_commands"]
    assert all(c["rc"] == 0 and not c["errors"] for c in commands)
    assert pfd["matched_rows"] == 10003
    assert max(pfd["max_abs_sample_difference_by_channel"].values()) == 0.0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", action="store_true", help="write a new checksum manifest")
    args = parser.parse_args()
    check_evidence()
    current = inventory()
    path = HERE / "manifest.json"
    if args.freeze:
        path.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert load(path) == current
    print(f"Verified {len(current['files'])} archive files, {len(BASELINE_FILES)} D3 inputs, and native RMS evidence.")


if __name__ == "__main__":
    main()
