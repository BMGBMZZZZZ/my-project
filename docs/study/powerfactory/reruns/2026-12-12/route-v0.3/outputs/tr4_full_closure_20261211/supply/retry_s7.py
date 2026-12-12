"""Run same-input fine-step checks for selected archived E4 faults."""
from argparse import ArgumentParser
from pathlib import Path
import csv
import hashlib
import json
import sys
import tempfile
import time
import traceback

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
ORIGINAL = ROOT / "outputs/tr4_v03_20261211/e4_s7_reaccel"
sys.path[:0] = [str(ORIGINAL)]
import resume_e4 as e4
import evaluate as scorer

PFD = e4.D7 / "S7_motor_cases.pfd"
SCORE_INPUT = ORIGINAL / "native_cases.csv"
STATES = ("I01_ES2", "Iopen_ES2", "I01_2ESS")
OUTPUT = HERE / "retry_s7"
TRACES = OUTPUT / "traces"

SAMPLES = (
    "I01_ES2_A1_FX1_3ph_P10_J1_N2",
    "I01_ES2_B1_FX1_3ph_P10_J1_N2",
    "I01_ES2_A1_LF2_3ph_P05_J1_N2",
    "I01_ES2_B1_LF2_3ph_P10_J1_N2",
    "I01_ES2_A1_FX1_2ph_P05_J1_N2",
    "I01_ES2_B1_FX1_2ph_P10_J1_N2",
    "Iopen_ES2_A1_FX1_3ph_P10_J1_N2",
    "Iopen_ES2_B1_FX1_2ph_P10_J1_N2",
    "I01_2ESS_A1_FX1_3ph_P10_J1_N2",
    "I01_2ESS_B1_LF2_3ph_P10_J1_N2",
    "I01_2ESS_B1_FX1_2ph_P10_J1_N2",
)

def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else hashlib.sha256(file.read()).hexdigest()

def parent_result(item, original, case):
    stage = {"id": case["id"], "parent_case": case["parent_case"], "original_quality": original["quality"],
             "step_ms": 1000 * case["dt"], "event": case["event"], "mode": case["mode"],
             "state": case["state"], "warnings": 0, "residual_notes": ""}
    for key in ("quality", "end_s", "max_bus_pu", "min_tail_speed_pu", "max_all_joint_s", "pcs_trip",
                "vfd_timing_check", "vfd_interruption", "reason"):
        stage[key] = item.get(key)
    criterion_ok = (
        item.get("quality") == "有效" and item.get("max_all_joint_s") is not None
        and item["max_all_joint_s"] < .4 and item.get("pcs_trip") == 0
        and (item.get("min_tail_speed_pu") is None or item["min_tail_speed_pu"] >= .90)
    )
    stage["gate"] = "符合原 E4 故障判据" if criterion_ok else (
        "未满足原 E4 故障判据" if item.get("quality") == "有效" else "证据不足"
    )
    warns = []
    for run in case.get("runs", []):
        for cmd in run.get("commands", []):
            if cmd["command"] == "ComSim":
                stage["warnings"] += cmd["warning_count"]
                warns.extend(cmd["warnings"])
    stage["residual_notes"] = (" | ".join(dict.fromkeys(warns))).replace("\n", " ")[:500]
    return stage

def solve_case(app, pf, setup, parent, sample, dt):
    cid = sample + f"_dt{1000 * dt:g}ms"
    record = {k: parent[k] for k in ("state", "mode", "event", "ax", "j", "n", "lf", "vf", "hard", "stop")}
    record.update(id=cid, parent_case=sample, dt=dt, bounded=True)
    try:
        app.ResetCalculation()
        record["demand"] = e4.adjust(setup, record["ax"], record["j"], record["n"], record["lf"], record["vf"], False)
        wave = e4.solve(app, pf, setup, record["event"], record["mode"], dt, record["stop"], record, record["hard"])
        e4.drive.save_wave(TRACES / (cid + ".csv.gz"), wave)
    except Exception as exc:
        record.update(error=str(exc), traceback=traceback.format_exc())
    e4.ns.write_json(OUTPUT / (cid + ".json"), record)
    return record

def inspect_result(path):
    for attempt in range(12):
        try:
            return scorer.evaluate(path)
        except PermissionError:
            if attempt == 11:
                raise
            time.sleep(0.2 * (attempt + 1))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--step", type=float, nargs="+", default=[.0025, .001])
    parser.add_argument("--select", nargs="*", default=None)
    parser.add_argument("--all-invalid", action="store_true")
    args = parser.parse_args()
    TRACES.mkdir(parents=True, exist_ok=True)
    scorer.HERE = HERE
    with SCORE_INPUT.open(encoding="utf-8-sig", newline="") as file:
        reference = {r["id"]: r for r in csv.DictReader(file)}
    samples = tuple(args.select) if args.select else tuple(
        cid for cid, row in reference.items() if row["quality"] != "有效"
    ) if args.all_invalid else SAMPLES
    summary = []
    pfd_hash = digest(PFD)
    started = {"same_documented_inputs": True, "source_pfd_sha256": pfd_hash,
               "e4_input_sha256": digest(SCORE_INPUT), "cases": samples, "steps_s": args.step, "setup": []}
    with e4.ns.engine(e4.PF, Path(tempfile.gettempdir()), "tr4_E4_refine_") as (app, pf, _):
        user = app.GetCurrentUser()
        imp = user.CreateObject("ComPfdimport", "E4_Fine_Input")
        imp.g_file = str(PFD)
        imp.g_target = user
        imp.activatePrj = 0
        assert imp.Execute() == 0
        assert len(user.GetContents("S7_D7_*.IntPrj", 0)) == 12
        started["pf_version"] = pf.__version__
        stock = e4.ns.template(app)
        for index, state in enumerate(STATES):
            chosen = [sample for sample in samples if reference[sample]["state"] == state]
            if not chosen:
                continue
            details = {"mode": state, "commands": []}
            setup = e4.setup(app, pf, stock, state, index, details)
            started["setup"].append(details)
            e4.ns.write_json(OUTPUT / "model.json", started)
            for sample in chosen:
                original = reference[sample]
                parent = json.loads((ORIGINAL / original["source"]).read_text(encoding="utf-8-sig"))
                for step in args.step:
                    path = OUTPUT / f"{sample}_dt{1000 * step:g}ms.json"
                    case = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else solve_case(
                        app, pf, setup, parent, sample, step
                    )
                    stage = parent_result(inspect_result(path), original, case)
                    summary.append(stage)
                    scorer.save("s7_step_refinement.csv", summary)
                    print(stage["id"], stage["quality"], stage["gate"], "peak", stage["max_bus_pu"], flush=True)
            setup[0].Deactivate()
    assert digest(PFD) == pfd_hash
    started["completed"] = len(summary)
    started["approved_refinement_runs"] = sum(x["gate"] == "符合原 E4 故障判据" for x in summary)
    started["source_unchanged"] = True
    e4.ns.write_json(OUTPUT / "model.json", started)

if __name__ == "__main__":
    main()
