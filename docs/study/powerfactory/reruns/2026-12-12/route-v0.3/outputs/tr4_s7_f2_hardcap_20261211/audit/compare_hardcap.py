"""Audit fault-window phase currents, native actions and recovery without interpolation."""
from argparse import ArgumentParser
from cmath import rect
from collections import Counter
import csv
from dataclasses import dataclass
import gzip
import json
import math
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
OLD_RUNS = HERE.parents[1] / "tr4_s7_f2_closure_20261211" / "final"
NEW_RUNS = HERE.parent / "final"
LIMIT_A = 1.1 * 10000 / (math.sqrt(3) * 10.5)
PHASES = "ABC"
BREAKERS = ("FX1", "LF1", "LF2", "BC10")
TIME_EPS_S = 1e-8
FAULT_U_EPS_PU = .005
CASE_SPECS = {
    "LL_main": ("2ph", 1, "LF2"),
    "LL_backup": ("2ph", 1, "BC10"),
    "LLG_main": ("2phg", 3, "LF2"),
    "LLG_backup": ("2phg", 3, "BC10"),
}
NONCONVERGENCE = re.compile(
    "不收敛|未收敛|无法收敛|达到.{0,12}迭代上限|not converg|no convergence|"
    "failed to converg|did not converg|max(?:imum)?[. ]+iterations?|"
    "iteration limit|convergence failure|singular matrix|矩阵奇异",
    re.IGNORECASE,
)
REFERENCE_NAME = re.compile(r"[‘'\"“]([^’'\"”]+)[’'\"”].*?(?:本地参考|local reference)", re.IGNORECASE)


@dataclass(frozen=True)
class Sample:
    t: float
    currents_A: tuple
    f2_abc_pu: tuple
    f2_ll_pu: tuple
    closed: tuple
    trip: tuple
    ess2_trip: float
    cut_phase_peak_A: float
    l1_pu: float
    l2_pu: float
    f2_pu: float
    motor1_pu: float


def value(row, col):
    try:
        number = float(row[col])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Missing or invalid numerical channel {col}") from error
    if not math.isfinite(number):
        raise ValueError(f"Nonfinite value in channel {col}")
    return number


def read_json(file):
    return json.loads(file.read_text(encoding="utf-8-sig"))


def source_fingerprint(directory, log):
    case_hash = log.get("source_sha256")
    manifest = directory / "verification.json"
    if not manifest.is_file():
        return case_hash
    result = read_json(manifest)
    recorded_hash = result.get("source_sha256")
    if result.get("source_unchanged") is False:
        raise ValueError("Run manifest reports that the source PFD changed")
    if case_hash and recorded_hash and case_hash != recorded_hash:
        raise ValueError("Case source SHA-256 disagrees with the run manifest")
    return case_hash or (recorded_hash if result.get("source_unchanged") is True else None)


def chosen_wave(directory, label):
    normal = directory / f"{label}.csv"
    compressed = directory / f"{label}.csv.gz"
    if normal.is_file():
        return normal
    if compressed.is_file():
        return compressed
    raise ValueError(f"Missing waveform for {label} in {directory}")


def scan_native_messages(log):
    commands = log.get("commands")
    if not isinstance(commands, list) or not commands:
        raise ValueError("Missing native command logs")
    simulation = []
    errors = []
    numerical = []
    warnings = []
    reference_names = set()
    for entry in commands:
        name = str(entry.get("command", ""))
        output = entry.get("output", [])
        issues = entry.get("warnings", [])
        command_errors = entry.get("errors", [])
        if entry.get("rc") != 0:
            errors.append(f"{name}: return status {entry.get('rc')}")
        errors.extend(command_errors)
        if entry.get("warning_count", len(issues)) != len(issues):
            errors.append(f"{name}: warning_count does not match recorded warning list")
        warnings.extend(issues)
        numerical.extend(message for message in {*command_errors, *issues, *output}
                         if NONCONVERGENCE.search(message))
        if name.strip().startswith("ComSim"):
            simulation.append(name)
        if name.strip().startswith("ComInc"):
            for message in output:
                reference_names.update(REFERENCE_NAME.findall(message))
    if log.get("numerical_warnings", 0) or log.get("numerical_by_stage"):
        numerical.append("Native summary records numerical warnings")
    for key in ("error", "sim_error", "phase_check_error", "early_stop_s"):
        if log.get(key):
            errors.append(f"{key}: {log[key]}")
    if not simulation:
        errors.append("No native ComSim segment logged")
    return dict(errors=errors, numerical_warnings=numerical,
                warning_messages=sorted(set(warnings)), warning_entries=len(warnings),
                native_inc_reference_names=sorted(reference_names),
                native_simulation_segments=simulation)


def reference_basis(log, native):
    declaration = log.get("phase_current_measurement")
    recognized_only_ess2 = set(native["native_inc_reference_names"]) == {"GFM_ESS2"}
    recorded = log.get("reference")
    if declaration is None and isinstance(recorded, dict) and recorded.get("phase_current_columns"):
        declaration = {
            **recorded, "columns": recorded["phase_current_columns"],
            "unit": recorded.get("units"), "total_at_boundary": recognized_only_ess2
            and recorded.get("sole_source") is True and recorded.get("active_auxiliary") is False,
            "names": native["native_inc_reference_names"],
        }
    if declaration is None:
        if not recognized_only_ess2 or log.get("reference"):
            raise ValueError("No measured total-current declaration for an unrecognized or auxiliary reference")
        return dict(kind="native GFM_ESS2 reference", sole_source=True, active_auxiliary=False,
                    names=["GFM_ESS2"], columns=[f"ESS2_{p}_i" for p in PHASES],
                    unit="kA", total_at_boundary=True)
    if not isinstance(declaration, dict):
        raise ValueError("phase_current_measurement must be a JSON object")
    columns = declaration.get("columns")
    if isinstance(columns, dict):
        columns = [columns.get(p) for p in PHASES]
    if not isinstance(columns, list) or len(columns) != 3 or len(set(columns)) != 3 or not all(columns):
        raise ValueError("Declare exactly one independent native current channel per A/B/C phase")
    if declaration.get("unit") not in ("kA", "A"):
        raise ValueError("Declare the measured terminal-current unit as kA or A")
    if declaration.get("total_at_boundary") is not True:
        raise ValueError("Provide native measured total ES2 terminal phase currents")
    if not isinstance(declaration.get("active_auxiliary"), bool):
        raise ValueError("Declare whether there is an auxiliary reference")
    if not isinstance(declaration.get("sole_source"), bool):
        raise ValueError("Declare whether ES2 is the sole source")
    return {**declaration, "columns": columns}


def read_wave(path, wanted, measurement, log):
    opener = gzip.open if path.suffix == ".gz" else open
    phase_names = measurement["columns"]
    scale = 1000. if measurement["unit"] == "kA" else 1.
    with opener(path, "rt", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            magnitudes = tuple(value(row, f"F2_{p}_u") for p in PHASES)
            phasors = [rect(mag, math.radians(value(row, f"F2_{p}_angle")))
                       for mag, p in zip(magnitudes, PHASES)]
            phase_difference = tuple(abs(a - b) / math.sqrt(3)
                                     for a, b in zip(phasors, phasors[1:] + phasors[:1]))
            yield Sample(
                t=value(row, "time_s"),
                currents_A=tuple(abs(value(row, column)) * scale for column in phase_names),
                f2_abc_pu=magnitudes,
                f2_ll_pu=phase_difference,
                closed=tuple(value(row, f"{tag}_closed") > .5 for tag in BREAKERS),
                trip=tuple(None if (log.get("disabled") == tag and f"{tag}_trip" not in row)
                           else value(row, f"{tag}_trip") > .5 for tag in BREAKERS),
                ess2_trip=value(row, "ESS2_trip"),
                cut_phase_peak_A=max(abs(value(row, f"{wanted}_{p}_i")) * 1000 for p in PHASES),
                l1_pu=value(row, "L1_voltage_pu"), l2_pu=value(row, "L2_voltage_pu"),
                f2_pu=value(row, "F2_voltage_pu"), motor1_pu=value(row, "motor1_speed_pu"),
            )


def grounded(sample, cond):
    if cond == "2ph":
        return sample.f2_ll_pu[0] <= FAULT_U_EPS_PU and min(sample.f2_abc_pu[:2]) > FAULT_U_EPS_PU
    return max(sample.f2_abc_pu[:2]) <= FAULT_U_EPS_PU and sample.f2_abc_pu[2] > FAULT_U_EPS_PU


def peak(rows, index):
    row = max(rows, key=lambda item: item.currents_A[index])
    return dict(phase=PHASES[index], peak_A=row.currents_A[index], t_s=row.t)


def sample_at_origin(sample, origin):
    return abs(sample.t - origin) <= TIME_EPS_S


def event_list_matches(log, fault_s, code, disabled):
    settings = log.get("settings", {})
    event = log.get("fault_event", {})
    inputs = log.get("input_events", [])
    faults = [entry for entry in inputs if entry.get("cls") == "EvtShc"]
    loads = [entry["target"] for entry in inputs if entry.get("cls") == "EvtLod"]
    allow_loads = {"E4_VFD_1", "E4_VFD_2"}
    if event.get("target") != "F2" or event.get("code") != code:
        return False
    if len(faults) != 1 or faults[0].get("target") != "F2" or abs(faults[0]["time_s"] - fault_s) > TIME_EPS_S:
        return False
    if any(entry.get("cls") not in ("EvtShc", "EvtLod") for entry in inputs):
        return False
    if len(loads) != len(set(loads)) or not set(loads) <= allow_loads:
        return False
    return (log.get("disabled", "") == disabled
            and all(settings.get(tag, {}).get("enabled") is (tag != disabled) for tag in BREAKERS)
            and abs(log.get("rf_ohm", math.inf)) < 1e-9)


def observations(directory, label, limit, args):
    phase, fault_code, wanted = CASE_SPECS[label]
    other = "LF2" if wanted == "BC10" else ""
    log_path = directory / f"{label}.json"
    log = read_json(log_path)
    origin = float(log["fault_event"]["start"])
    dt = float(log["dt"])
    if dt <= 0 or not math.isfinite(dt) or not math.isfinite(origin):
        raise ValueError("Missing valid integration step and fault time")
    time_tolerance = dt + 2 * TIME_EPS_S
    native = scan_native_messages(log)
    reference = reference_basis(log, native)
    wave = chosen_wave(directory, label)
    rows = list(read_wave(wave, wanted, reference, log))
    if not rows:
        raise ValueError("Empty PF waveform")
    if any(b.t < a.t - TIME_EPS_S for a, b in zip(rows, rows[1:])):
        raise ValueError("Out-of-order PF waveform")
    positives = [row for row in rows if row.t >= origin - TIME_EPS_S]
    prefault = [row for row in rows if row.t < origin - TIME_EPS_S]
    if not positives or not prefault:
        raise ValueError("Missing PF waveform on at least one side of the fault")
    physical_opens = {}
    asserted_trips = {}
    reclosed = []
    for index, tag in enumerate(BREAKERS):
        open_index = next((i for i, sample in enumerate(rows) if not sample.closed[index]), None)
        if open_index is not None:
            physical_opens[tag] = rows[open_index].t
            if any(sample.closed[index] for sample in rows[open_index+1:]):
                reclosed.append(tag)
        trip_sample = next((sample for sample in rows if sample.trip[index] is True), None)
        if trip_sample is not None:
            asserted_trips[tag] = trip_sample.t
    idx = BREAKERS.index(wanted)
    opened_at = physical_opens.get(wanted)
    tripped_at = asserted_trips.get(wanted)
    if opened_at is None:
        raise ValueError(f"No native {wanted} opening appears in the waveform")
    candidates = [row for row in positives if row.t <= opened_at + TIME_EPS_S and row.closed[idx]]
    unswitched = [
        row for row in candidates
        if row.t > origin + TIME_EPS_S or grounded(row, phase)
    ]
    if not unswitched:
        raise ValueError("No sample on the faulted side of the event")
    first = unswitched[0]
    first_no_fault_rows = [row for row in candidates
                           if sample_at_origin(row, origin) and not grounded(row, phase)]
    meaning = ("positive-time integration sample" if first.t > origin + TIME_EPS_S
               else "fault-side output at the event timestamp")
    gaps = [b - a for a, b in zip([origin, *[row.t for row in unswitched]],
                                 [*[row.t for row in unswitched], opened_at])]
    finite_samples_with_bad_fault_witness = sum(not grounded(row, phase) for row in unswitched)
    post = [row for row in rows if row.t >= opened_at+.025-TIME_EPS_S]
    if not post:
        raise ValueError("No waveform ≥25 ms after breaker opening")
    phase_peaks = {p: peak(unswitched, n) for n, p in enumerate(PHASES)}
    peak_total = max(phase_peaks.values(), key=lambda item: item["peak_A"])
    generated = log.get("generated_switches", [])
    expected_names = {"LF2", "LF2_cut"} if wanted == "LF2" else {"BC10"}
    generated_time = (generated[0].get("t", generated[0].get("time_s"))
                      if len(generated) == 1 and generated[0].get("target") in expected_names else None)
    window_after_50 = [row for row in unswitched if row.t >= origin+.05-TIME_EPS_S]
    tail = rows[-1]
    conditions = {
        "same_f2_metallic_fault_and_main_disabled_policy": (
            log.get("phase") == phase and event_list_matches(log, origin, fault_code, other)),
        "native_commands_present_and_no_numerical_failures": not native["errors"] and not native["numerical_warnings"],
        "measured_ES2_is_sole_source": reference["sole_source"] and not reference["active_auxiliary"],
        "prefault_closed_and_every_fault_sample_confirmed": (
            all(prefault[-1].closed)
            and origin-prefault[-1].t <= time_tolerance
            and max(gaps) <= time_tolerance
            and finite_samples_with_bad_fault_witness == 0
        ),
        "all_three_phases_below_limit_through_fault_window": peak_total["peak_A"] <= limit+args.current_tolerance_a,
        "native_selective_trip_and_open_no_reclose": (
            list(physical_opens) == [wanted] and list(asserted_trips) == [wanted] and not reclosed
            and tripped_at is not None and tripped_at >= first.t-TIME_EPS_S
            and abs(opened_at-tripped_at-.060) <= time_tolerance
            and generated_time is not None
            and abs(float(generated_time)-tripped_at) <= time_tolerance
        ),
        "target_cut_current_depleted": max(row.cut_phase_peak_A for row in post) < .01,
        "healthy_section_recovers_and_fault_remains_isolated": (
            all(row.ess2_trip < .5 for row in rows)
            and tail.t >= args.end_s-TIME_EPS_S
            and abs(float(log["end_s"])-tail.t) <= TIME_EPS_S
            and max(row.f2_pu for row in post)<.05
            and .9<=tail.l1_pu<=1.1
            and ((wanted=="LF2" and .9<=tail.l2_pu<=1.1) or (wanted=="BC10" and tail.l2_pu<.05))
            and tail.motor1_pu>=.90
        ),
    }
    report = dict(
        case=label, expected_breaker=wanted, log=str(log_path.resolve()), trace=str(wave.resolve()),
        source_sha256=source_fingerprint(directory, log), study_model=log.get("rms_variant"),
        events=log.get("input_events"), fault_code=fault_code, fault_at_s=origin,
        initial_topology=log.get("proof_geometry"), settings=log.get("settings"),
        declared_step_s=dt, timestamp_comparison_tolerance_s=TIME_EPS_S,
        largest_gap_in_fault_window_s=max(gaps), fault_side_sample_count=len(unswitched),
        full_wave_samples=len(rows),
        event_left_or_prefault_sample_s=(first_no_fault_rows[-1].t if first_no_fault_rows else prefault[-1].t),
        at_event_left_sample_count=len(first_no_fault_rows),
        first_fault_side_sample={
            "s":first.t, "offset_ms":1000*(first.t-origin), "meaning":meaning,
            "abc_current_A":dict(zip(PHASES,first.currents_A)),
            "F2_abc_u_pu":dict(zip(PHASES,first.f2_abc_pu)),
            "F2_AB_BC_CA_u_pu":dict(zip(("AB","BC","CA"),first.f2_ll_pu))
        },
        phase_measurement=reference, accepted_numerical_current_tolerance_A=args.current_tolerance_a,
        phase_limit_A=limit, per_phase_peaks_during_fault=phase_peaks,
        largest_fault_phase_current=peak_total,
        largest_fault_phase_minus_limit_A=peak_total["peak_A"]-limit,
        largest_phase_current_from_50ms_A=max((max(row.currents_A) for row in window_after_50),default=None),
        phase_limit_exceeding_sample_count=sum(max(row.currents_A)>limit+args.current_tolerance_a for row in unswitched),
        breaker_open_samples_s=physical_opens, relay_trip_samples_s=asserted_trips,
        generated_command_s=generated_time, opened_at_s=opened_at, tripped_at_s=tripped_at,
        observed_open_offset_ms=1000*(opened_at-origin), observed_trip_offset_ms=(
            1000*(tripped_at-origin) if tripped_at is not None else None),
        breaker_operating_delay_ms=1000*(opened_at-tripped_at) if tripped_at is not None else None,
        topology_final_closed=dict(zip(BREAKERS,tail.closed)), any_reclose=reclosed,
        max_cut_current_at_least_25ms_after_open_A=max(row.cut_phase_peak_A for row in post),
        final_l1_pu=tail.l1_pu, final_l2_pu=tail.l2_pu, final_f2_pu=tail.f2_pu,
        max_post25_f2_pu=max(row.f2_pu for row in post), final_motor1_pu=tail.motor1_pu,
        pcs_tripped=any(row.ess2_trip>=.5 for row in rows), reached_s=tail.t,
        qualification=conditions, native=native,
    )
    return report, rows, unswitched


def source_case_matches(old, new):
    return (
        bool(old["source_sha256"]) and old["source_sha256"]==new["source_sha256"]
        and old["events"]==new["events"] and old["fault_code"]==new["fault_code"]
        and abs(old["fault_at_s"]-new["fault_at_s"])<=TIME_EPS_S
        and bool(old["initial_topology"]) and old["initial_topology"]==new["initial_topology"]
        and bool(old["settings"]) and old["settings"]==new["settings"]
    )


def compare(case, old_data, new_data):
    old, _, _ = old_data
    new, _, _ = new_data
    trip_delta=(new["observed_trip_offset_ms"]-old["observed_trip_offset_ms"]
                if old["observed_trip_offset_ms"] is not None and new["observed_trip_offset_ms"] is not None else None)
    open_delta=new["observed_open_offset_ms"]-old["observed_open_offset_ms"]
    timing_tolerance_ms=1000*(max(old["declared_step_s"],new["declared_step_s"])+TIME_EPS_S)
    matching=source_case_matches(old,new)
    allowed_timing_delta=(trip_delta is not None and abs(trip_delta)<=timing_tolerance_ms
                          and abs(open_delta)<=timing_tolerance_ms)
    paired_checks={"same_source_model_fault_events_topology_settings":matching,
                   "time_difference_within_worse_native_step":allowed_timing_delta}
    return dict(
        case=case,
        same_source_model_fault_events_topology_settings=matching,
        first_fault_side_sample_old_ms=old["first_fault_side_sample"]["offset_ms"],
        first_fault_side_sample_new_ms=new["first_fault_side_sample"]["offset_ms"],
        first_fault_side_sample_old_peak_A=max(old["first_fault_side_sample"]["abc_current_A"].values()),
        first_fault_side_sample_new_peak_A=max(new["first_fault_side_sample"]["abc_current_A"].values()),
        whole_fault_max_old_A=old["largest_fault_phase_current"]["peak_A"],
        whole_fault_max_new_A=new["largest_fault_phase_current"]["peak_A"],
        worst_new_minus_limit_A=new["largest_fault_phase_minus_limit_A"],
        peak_new_phase=new["largest_fault_phase_current"]["phase"],
        peak_new_offset_ms=1000*(new["largest_fault_phase_current"]["t_s"]-new["fault_at_s"]),
        previous_trip_after_fault_ms=old["observed_trip_offset_ms"],
        corrected_trip_after_fault_ms=new["observed_trip_offset_ms"],
        delta_trip_ms=trip_delta,
        previous_open_after_fault_ms=old["observed_open_offset_ms"],
        corrected_open_after_fault_ms=new["observed_open_offset_ms"],
        delta_open_ms=open_delta,
        time_difference_within_worse_native_step=allowed_timing_delta,
        waveform_timing_comparison_tolerance_ms=timing_tolerance_ms,
        only_opened_breaker=",".join(new["breaker_open_samples_s"]),
        max_cut_current_post25ms_A=new["max_cut_current_at_least_25ms_after_open_A"],
        final_l1_pu=new["final_l1_pu"], final_l2_pu=new["final_l2_pu"], final_f2_pu=new["final_f2_pu"],
        final_motor1_pu=new["final_motor1_pu"], pcs_tripped=new["pcs_tripped"],
        native_numerical_warnings=len(new["native"]["numerical_warnings"]),
        paired_checks=paired_checks, passed=all(new["qualification"].values()) and all(paired_checks.values()),
    )


def write_csv(path, rows):
    keys = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)


def fault_csv_rows(case, run, data):
    report, _, samples = data
    t0=report["fault_at_s"]
    for sample in samples:
        yield dict(case=case, run=run, absolute_time_s=sample.t, time_from_fault_ms=1000*(sample.t-t0),
                   ES2_A_A=sample.currents_A[0], ES2_B_A=sample.currents_A[1], ES2_C_A=sample.currents_A[2],
                   F2_AB_pu=sample.f2_ll_pu[0], F2_BC_pu=sample.f2_ll_pu[1], F2_CA_pu=sample.f2_ll_pu[2],
                   F2_A_ground_pu=sample.f2_abc_pu[0], F2_B_ground_pu=sample.f2_abc_pu[1], F2_C_ground_pu=sample.f2_abc_pu[2],
                   LF2_closed=sample.closed[BREAKERS.index("LF2")], BC10_closed=sample.closed[BREAKERS.index("BC10")])


def dynamic_order(result, pair):
    if any(tag not in result for tag in pair):
        return None
    return result[pair[1]]["corrected_open_after_fault_ms"]>result[pair[0]]["corrected_open_after_fault_ms"]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--baseline",type=Path,default=OLD_RUNS)
    parser.add_argument("--new",type=Path,default=NEW_RUNS)
    parser.add_argument("--out",type=Path,default=HERE)
    parser.add_argument("--case",choices=CASE_SPECS,action="append")
    parser.add_argument("--limit-a",type=float,default=LIMIT_A)
    parser.add_argument("--current-tolerance-a",type=float,default=.01)
    parser.add_argument("--end-s",type=float,default=2.4)
    parser.add_argument("--strict",action="store_true",help="Return status 1 unless the full four-case suite passes.")
    parser.add_argument("--plot",action="store_true")
    args=parser.parse_args()
    if args.current_tolerance_a<0 or args.limit_a<=0:
        parser.error("Use a positive limit and a nonnegative numerical tolerance")
    cases=list(dict.fromkeys(args.case or CASE_SPECS))
    blobs={}
    data={}
    result={}
    failures={}
    samples=[]
    for case in cases:
        try:
            before=observations(args.baseline,case,args.limit_a,args)
            after=observations(args.new,case,args.limit_a,args)
            comparison=compare(case,before,after)
            blobs[case]={"old":before[0],"corrected":after[0],"comparison":comparison}
            result[case]=comparison
            data[case]=(before,after)
            for label,dataset in (("old",before),("corrected",after)):
                samples.extend(fault_csv_rows(case,label,dataset))
            print(f'{case} peak {comparison["whole_fault_max_old_A"]:.3f} → {comparison["whole_fault_max_new_A"]:.3f} A; passed={comparison["passed"]}')
        except (OSError, KeyError, TypeError, ValueError) as error:
            failures[case]=str(error)
            print(f"{case}: {error}")
    args.out.mkdir(parents=True,exist_ok=True)
    orders={key:dynamic_order(result,(key+"_main",key+"_backup")) for key in ("LL","LLG")}
    trace_pass=(set(result)==set(CASE_SPECS) and all(x["passed"] for x in result.values())
                and all(orders.values()) and not failures)
    integrated={
        "all_four_sampled_fault_windows_pass":trace_pass,"fault_limit_A":args.limit_a,
        "numerical_current_tolerance_A":args.current_tolerance_a,
        "expected_end_s":args.end_s,"primary_before_backup":orders,
        "scope":"Observed native PF RMS sample points from fault-side onset to commanded breaker opening; not an inter-sample or EMT assertion.",
        "cases":blobs,"unread_cases":failures
    }
    (args.out/"comparison_details.json").write_text(json.dumps(integrated,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    write_csv(args.out/"before_after_summary.csv",[
        {k:v for k,v in row.items() if k!="paired_checks"} for row in result.values()
    ]+[dict(case=case,passed=False,read_failure=err) for case,err in failures.items()])
    write_csv(args.out/"fault_phase_samples.csv",samples)
    if args.plot and data:
        sys.path.insert(0, str(HERE))
        from plot_comparison import draw
        draw(args.out,args.limit_a,data)
    if args.strict and not trace_pass:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
