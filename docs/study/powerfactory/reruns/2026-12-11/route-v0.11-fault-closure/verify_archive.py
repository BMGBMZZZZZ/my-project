"""Verify the recorded native fault closure and its SHA-256 archive inventory."""

import argparse
import csv
import gzip
import hashlib
from itertools import product
import json
import math
from pathlib import Path
import re
import statistics


ROOT = Path(__file__).resolve().parent
PRIOR = ROOT.parent / "route-v0.11-followup"
PRIOR_MANIFEST_SHA256 = "e5d8cd312e9938e89cab5b3cca8ee3f16ee845d848d614b14ae1b942bbf79042"
ORIGINAL_T4_PFD_SHA256 = "ea67f4a2588096d494061e5941ead5b247b4709b61f8628c4fe2b70c5321f2c4"
SITES = (
    "BUS_NEW_35_I", "BUS_NEW_35_II", "BUS_LOAD_35_I", "BUS_LOAD_35_II",
    "BUS_LOAD_10_I", "BUS_LOAD_10_II",
)
PCS = ("BESS_A", "BESS_B", "BESS_C", "BESS_D")


def sha(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_trace(path):
    open_file = gzip.open if path.suffix == ".gz" else Path.open
    with open_file(path, "rt" if path.suffix == ".gz" else "r",
                   encoding="utf-8-sig", newline="") as file:
        return [{name: float(value) for name, value in row.items()} for row in csv.DictReader(file)]


def s7_checks():
    nominal = load(ROOT / "s7/calibrated_recheck/native.json")["cases"]
    assert {(row["mode"], row["fault"]) for row in nominal} == set(
        product(("A1", "B1"), ("FX1_3ph", "FX1_2ph", "LF2_3ph")))
    refined = load(ROOT / "s7/calibrated_step2p5/native.json")["cases"]
    assert len(nominal) == 6 and len(refined) == 2
    split_path = ROOT / "s7/calibrated_split_cap/native.json"
    split = [run for run in load(split_path)["cases"] if run["fault"] == "FX1_3ph"]
    split += load(ROOT / "s7/split_asym_confirm/native.json")["cases"]
    assert {(row["mode"], row["fault"]) for row in split} == set(product(("A1", "B1"), ("FX1_3ph", "FX1_2ph")))
    split_fine = [run for run in split if run["fault"] == "FX1_2ph"]
    assert all(run["step_s"] == 0.00125 for run in split_fine)
    sync = [run for run in load(ROOT / "s7/synchronized_unload/native.json")["cases"]
            if run["profile"] == "mdm15syncpost"]
    sync += load(ROOT / "s7/sync_half_step/native.json")["cases"]
    assert {(row["mode"], row["step_s"]) for row in sync} == set(product(("A1", "B1"), (0.005, 0.0025)))
    assert len(split) == len(sync) == 4
    for run in [*nominal, *refined, *split, *sync]:
        assert run["profile"] in ("mdm15", "mdm15syncpost")
        assert not run.get("error") and not run["nonconvergence_warning"]
        assert math.isclose(run["fault_duration_s"], 0.66 if run["fault"] == "LF2_3ph" else 0.26)
        if run["profile"] == "mdm15syncpost":
            assert all(math.isclose(setting["unload_s"], run["open_s"] + 0.02)
                       for setting in run["torque_actions"].values())
        assert run["metrics"]["passes_study_gate"] and run["metrics"]["pcs_trip"] == 0
        assert all(value < 0.4 for value in run["metrics"]["post_clear_joint_voltage_current_endurance_s"].values())
        rows = read_trace(ROOT / "s7" / run["trace"])
        assert math.isclose(rows[-1]["time_s"], 8, abs_tol=0.006)
        for side in run["healthy"]:
            initial = run["mechanical_calibration"][str(side)]["preload_torque_pu"]
            torque = f"motor{side}_shaft_load_torque_pu"
            assert math.isclose(rows[0][torque], initial, abs_tol=2e-7)
            assert math.isclose(rows[-1][torque], initial, abs_tol=2e-7)
            assert rows[-1][f"motor{side}_active_mw"] > 2.0
            assert min(row[f"motor{side}_speed_pu"] for row in rows if row["time_s"] >= 7.5) >= 0.90
        if run["fault"] == "LF2_3ph":
            assert abs(rows[-1]["BC10_current_ka"]) < 1e-4
            assert abs(rows[-1]["motor2_current_ka"]) < 1e-4


def t4_checks():
    cases = [("command_cap_accepted", mode, duration) for mode, duration in
             product(("A1", "B1"), (0.26, 0.66))]
    cases += [("command_cap_step2p5", mode, 0.66) for mode in ("A1", "B1")]
    cases.append(("command_cap_ratings", "B1", 0.66))
    base_current = 25.2 / (math.sqrt(3) * 0.69)
    for folder, mode, duration in cases:
        path = ROOT / "t4" / folder / f"grid_fault_{mode}_BUS_LOAD_10_II_{duration}.json"
        audit = load(path)
        assert audit["source_pfd_sha256"] == ORIGINAL_T4_PFD_SHA256
        if folder == "command_cap_ratings":
            settings = audit["converter_and_solver"]["source_rating_readback"]
            assert set(settings) == set(PCS)
            assert all(math.isclose(unit["Pmax_uc"]["applied"], 25.2, abs_tol=1e-5)
                       for unit in settings.values())
            assert all(row["warning_count"] == 0 for row in audit["native_commands"]
                       if row["command"] in ("ComLdf", "ComInc"))
        assert audit["fault"]["bus"] == "BUS_LOAD_10_II"
        assert math.isclose(audit["fault"]["on_s"], 0.5)
        clear = audit["fault"]["off_s"]
        assert math.isclose(clear - 0.5, duration)
        final = next(row for row in audit["native_commands"] if row["command"] == "ComSim")
        assert final["rc"] == final["warning_count"] == audit["converter_and_solver"]["nonconvergence_count"] == 0
        trace = read_trace(path.with_suffix(".csv"))
        assert math.isclose(trace[-1]["time_s"], 8, abs_tol=0.006)
        fault_rows = [row for row in trace if 0.54 <= row["time_s"] < clear - 0.01]
        assert fault_rows and max(row["BUS_LOAD_10_II_u_pu"] for row in fault_rows) < 0.01
        for unit in PCS:
            median = statistics.median(row[f"{unit}_current_ka"] / base_current for row in fault_rows)
            assert math.isclose(median, 1.5, abs_tol=0.02), (mode, duration, unit, median)
            assert max(row[f"{unit}_trip"] for row in trace) < 0.5
            assert max(row[f"{unit}_current_ka"] / base_current for row in trace) <= 1.52
            assert max(math.hypot(row[f"{unit}_u1r_in_dsl"], row[f"{unit}_u1i_in_dsl"]) for row in trace) <= 1.15 + 1e-6
        tail = [row for row in trace if row["time_s"] >= 7.5]
        assert all(0.9 <= row[f"{site}_u_pu"] <= 1.1 for row in tail for site in SITES)
        assert all(abs(row[f"{unit}_frequency_hz"] - 50) <= 0.5 for row in tail for unit in PCS)


def local_links():
    for path in ROOT.rglob("*.md"):
        text = path.read_text(encoding="utf-8-sig")
        assert not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text), path
        for target in re.findall(r"\]\(([^)]+)\)", text):
            if not target.startswith(("https://", "http://", "#")):
                assert (path.parent / target.strip("<>").split("#", 1)[0]).is_file(), (path.name, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", action="store_true")
    args = parser.parse_args()
    assert sha(PRIOR / "manifest.json") == PRIOR_MANIFEST_SHA256
    s7_checks()
    t4_checks()
    manifest_path = ROOT / "manifest.json"
    inventory = []
    for path in sorted(ROOT.rglob("*")):
        if path.is_file() and path != manifest_path:
            assert path.suffix not in (".tmp", ".pyc"), path
            inventory.append({"path": path.relative_to(ROOT).as_posix(),
                              "size": path.stat().st_size, "sha256": sha(path)})
    manifest = {"date": "2026-12-11", "baseline_manifest_sha256": PRIOR_MANIFEST_SHA256,
                "files": inventory}
    if args.freeze:
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")
    local_links()
    assert load(manifest_path) == manifest
    print(f"Verified {len(inventory)} files, 16 S7 calibration tests and 7 T4 recovery tests.")


if __name__ == "__main__":
    main()
