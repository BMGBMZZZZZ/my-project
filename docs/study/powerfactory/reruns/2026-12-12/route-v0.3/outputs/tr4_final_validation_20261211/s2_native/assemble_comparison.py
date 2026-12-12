"""Build independent, reviewable timing/voltage and analytical-reference tables for Scheme 2."""

import argparse
import csv
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1]
OLD = OUT / "tr4_remaining_20261211/s2_fallback"
TYPE = {"LL": "2ph", "LG": "1ph"}


def source_read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def csv_write(path, rows):
    if not rows:
        raise ValueError("No analysis rows")
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def timings(folder):
    data = []
    for log_path in sorted(folder.glob("*_R*.json")):
        case = source_read(log_path)
        if "opens_s" not in case:
            continue
        ops = {name: time for name, time in case["opens_s"].items() if time is not None}
        trip = {name: time for name, time in case["on_s"].items() if time is not None}
        currents = case["peak_phase_current_A"]
        spot = case["fault_zones"]
        actual = max(ops.values(), default=None)
        nominal = {"main": .09, "bf": .34, "refusal": .29}[case["variant"]]
        expected = nominal if case["point"] in ("S1", "S2") else None
        data.append(dict(
            case=case["name"],
            verified=case.get("qualified", False),
            selective_and_isolated=bool(case["switch_selective"] and case["fault_isolated"]),
            nominal_timing_on_assessed_contacts=case["physical_timing_ok"],
            load_carrying_contacts="|".join(case.get("carrying_paths_1A", [])),
            unloaded_contacts="|".join(case.get("unloaded_paths_1A", [])),
            event_input="|".join(case["input_study_events"]),
            fault=case["fault"],
            bus=case["point"],
            test=case["variant"],
            failed_switch=case["failed"] or "",
            trip_outputs="|".join(f"{name}:{1000*time:.3f}" for name, time in sorted(trip.items())),
            actual_contacts="|".join(f"{name}:{1000*time:.3f}" for name, time in sorted(ops.items())),
            last_open_ms=1000*actual if actual is not None else "",
            design_last_open_ms=1000*expected if expected is not None else "",
            actual_minus_design_ms=1000*(actual-expected) if actual is not None and expected is not None else "",
            S1_final_pu=case["end_bus_u1_pu"]["S1"],
            S2_final_pu=case["end_bus_u1_pu"]["S2"],
            LF1_final_pu=case["end_bus_u1_pu"]["L1"],
            LF2_final_pu=case["end_bus_u1_pu"]["L2"],
            S1_diff_A=max(spot["S1"]["difference_A"]),
            S2_diff_A=max(spot["S2"]["difference_A"]),
            check_zone_diff_A=max(spot["Check"]["difference_A"]),
            ess2_max_phase_A=currents["ESS2"],
            ess2_limit_A=case["limit_A"]["ESS2"],
            numerical_warnings=case["numerical_warnings"],
            source_file=str(log_path.relative_to(HERE))
        ))
    csv_write(folder / "timing_and_actual_contacts.csv", data)


def comparison():
    matrix = OLD / "phase_zone_matrix_half.csv"
    table = {}
    with matrix.open(encoding="utf-8-sig", newline="") as file:
        for line, row in enumerate(csv.DictReader(file), 2):
            if (row["state"], row["sample"], row["limit"], row["resistance_ohm"], row["point"], row["zone"]) == (
                    "I01_ES2", "base", "1.1", "0", "S2", "S2") and row["fault"] in TYPE.values():
                table[row["fault"]] = (float(row["diff_max_A"]), line)
    results = []
    for fault, phase in TYPE.items():
        analytical, source_line = table[phase]
        stock = HERE / "pilot" / ("I01_ES2_S2_"+fault+"_1p1_R0.json")
        correct = HERE / "pilot_archive_Yd" / stock.name
        a, b = source_read(stock), source_read(correct)
        original, revised = (max(run["measurement"]["S2"]["difference_A"]) for run in (a,b))
        results.append(dict(fault=fault, archive_calculation_A=analytical,
            inherited_PF_YNd11_A=original, archive_consistent_PF_Yd11_A=revised,
            corrected_PF_minus_calculation_pct=100*(revised/analytical-1),
            PF_measurement_time_ms=1000*(b["measurement"]["time_s"]-.5),
            corrected_PF_S2_5pct_CT_trip_margin_A=b["measurement"]["S2"]["assured_trip_A"],
            corrected_PF_S1_5pct_CT_hold_margin_A=b["measurement"]["S1"]["assured_hold_A"],
            original_pf=str(stock.relative_to(HERE)), corrected_pf=str(correct.relative_to(HERE)),
            calculations=str(matrix.relative_to(OUT))+f":{source_line}"))
    csv_write(HERE / "grounding_and_analytic_comparison.csv", results)



def clearing_path_comparison():
    """Audit the 35 kV fault-clearing contacts independently of low-current collectors."""
    nominal = HERE / "selective"
    revised = HERE / "one_mechanical_delay"
    if not (revised / "summary.json").is_file():
        return
    rows = []
    for fault in TYPE:
        name = "S2_" + fault + "_main_ok_R0"
        earlier, current = (source_read(folder / (name + ".json")) for folder in (nominal, revised))
        assert earlier["switch_selective"] and current["switch_selective"]
        assert current["fault_isolated"] and current["end_bus_u1_pu"]["S1"] > .9
        assert current["end_s"] >= 1.2 - current["step_s"] and not current["numerical_warnings"]
        assert current["peak_phase_current_A"]["ESS2"] < current["limit_A"]["ESS2"]
        with (revised / (name + ".csv")).open(encoding="utf-8-sig", newline="") as file:
            readback = next(row for row in csv.DictReader(file) if float(row["time_s"]) >= .520)
        for key, time in current["opens_s"].items():
            if time is None:
                continue
            clearing_path = key in ("BC35", "T2H")
            if clearing_path:
                assert abs(time - .090) <= current["step_s"]
            current_A = 1000 * max(float(readback[f"S2_{key}_{ph}_A"]) for ph in "ABC")
            rows.append(dict(fault=fault, contact=key,
                affects_fault_clearance=clearing_path,
                phase_peak_A_at_20ms=current_A,
                old_contact_ms=1000 * earlier["opens_s"][key],
                revised_contact_ms=1000 * time,
                planned_clearance_ms=90. if clearing_path else "",
                revised_minus_plan_ms=1000 * (time - .090) if clearing_path else "",
                strict_timing_flag_all_contacts_above_1A=current["physical_timing_ok"],
                S1_final_pu=current["end_bus_u1_pu"]["S1"],
                L1_final_pu=current["end_bus_u1_pu"]["L1"],
                S2_final_pu=current["end_bus_u1_pu"]["S2"],
                source_file=f"one_mechanical_delay/{name}.json"))
    csv_write(HERE / "fault_clearing_contact_comparison.csv", rows)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="suite")
    args = parser.parse_args()
    comparison()
    clearing_path_comparison()
    if (HERE / args.output).is_dir() and list((HERE / args.output).glob("*_R*.json")):
        timings(HERE / args.output)


if __name__ == "__main__":
    main()
