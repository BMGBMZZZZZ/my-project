"""Compare native A1 and B1 T4 H7674 unplanned-islanding results."""

import argparse
from bisect import bisect_right
import csv
import json
import math
from pathlib import Path
import re
from statistics import mean


HERE = Path(__file__).resolve().parent
ARCHIVES = HERE.parents[1]
PREVIOUS = ARCHIVES / "route-v0.11-followup" / "system_rms"
PCS = tuple(f"BESS_{tag}" for tag in "ABCD")
STATION_VOLTAGE = tuple(
    f"BUS_{site}_{segment}_u_pu"
    for site in ("NEW_35", "LOAD_35", "LOAD_10")
    for segment in ("I", "II")
)
NAMEPLATE_MVA = 25.2
NAMEPLATE_CURRENT_KA = NAMEPLATE_MVA / (math.sqrt(3) * 0.69)
PCC_OPEN_S = 0.50
END_S = 8.0
ROCOF_WINDOW_S = 0.10
BASE_STEP_S = 0.005
TIMESTAMP = re.compile(r"\bt\s*=\s*(\d+)(?:[.:,](\d+))?\s*(ms|s)\b")
NOT_CONVERGED = re.compile(r"不收敛|迭代最大|not converg|maximum.*iterat", re.I)


def initial_and_final(rows):
    starting = [row for row in rows if 0.10 <= row["time_s"] <= 0.40]
    ending = [row for row in rows if END_S - 0.50 <= row["time_s"] <= END_S + 1e-8]
    return starting, ending


def read_rows(path):
    with path.open(newline="", encoding="utf-8-sig") as source:
        rows = [{key: float(value) for key, value in row.items()} for row in csv.DictReader(source)]
    required = {"time_s", "pcc_p_mw", "pcc_q_mvar", *STATION_VOLTAGE,
                *(f"{unit}_{key}" for unit in PCS
                  for key in ("p_mw", "current_ka", "u_pu", "frequency_hz", "trip"))}
    if not rows or required - rows[0].keys():
        raise ValueError(f"Missing measurement channels in {path}")
    if any(not math.isfinite(value) for row in rows for value in row.values()):
        raise ValueError(f"Non-finite native result in {path}")
    if any(later["time_s"] < earlier["time_s"] - 1e-9 for earlier, later in zip(rows, rows[1:])):
        raise ValueError(f"Native samples are not ordered in {path}")
    return rows


def timestamp(message):
    found = TIMESTAMP.search(message)
    if not found:
        return None
    time = float(found[1] + "." + (found[2] or "0"))
    return time / 1000 if found[3] == "ms" else time


def event_and_solver(audit):
    commands = audit.get("native_commands", [])
    sim = next((entry for entry in reversed(commands) if entry.get("command") == "ComSim"), {})
    events = [line for line in sim.get("output", []) if re.match(r"(事件|event)\s*-", line, re.I)]
    opening = [
        timestamp(line) for line in events
        if "SW_PCC_MINE_35" in line and re.search(r"打开|\bopen(?:ed|ing)?\b", line, re.I)
    ]
    warnings = sim.get("warnings", [])
    audit_warning_count = audit.get("frequency_study", {}).get("nonconvergence_count")
    sampling_count = sum(bool(NOT_CONVERGED.search(line)) for line in warnings)
    return {
        "native_pcc_opening_s": opening[0] if len(opening) == 1 else None,
        "native_single_pcc_switch_event": len(events) == len(opening) == 1,
        "comsim_return_code": sim.get("rc"),
        "comsim_errors": len(sim.get("errors", [])),
        "comsim_warnings": sim.get("warning_count", len(warnings)),
        "comsim_nonconvergence_warnings": sampling_count if audit_warning_count is None else audit_warning_count,
        "comsim_warning_check": "full native readback" if audit_warning_count is not None else "archived log",
    }


def interpolate(times, rows, t, key):
    left = bisect_right(times, t) - 1
    if left < 0:
        return rows[0][key]
    if left + 1 == len(times):
        return rows[left][key]
    proportion = (t - times[left]) / (times[left + 1] - times[left])
    return rows[left][key] + proportion * (rows[left + 1][key] - rows[left][key])


def fixed_window_rocof(rows, after):
    times = [row["time_s"] for row in rows]
    windows = [
        (abs(interpolate(times, rows, row["time_s"] + ROCOF_WINDOW_S, key) - row[key]) / ROCOF_WINDOW_S,
         row["time_s"], unit)
        for unit in PCS
        for key in (f"{unit}_frequency_hz",)
        for row in after
        if row["time_s"] <= END_S - ROCOF_WINDOW_S and row["time_s"] + ROCOF_WINDOW_S <= times[-1]
    ]
    peak, start, unit = max(windows)
    onset_rates = [
        abs(interpolate(times, rows, PCC_OPEN_S + ROCOF_WINDOW_S, key)
            - interpolate(times, rows, PCC_OPEN_S, key)) / ROCOF_WINDOW_S
        for unit in PCS for key in (f"{unit}_frequency_hz",)
    ]
    return peak, start, unit, max(onset_rates)


def same_parameters(audit, original):
    params, prior = audit.get("parameters", {}), original.get("parameters", {})
    if set(params) != set(prior) or set(params) != set(PCS):
        return False, None
    differences = [
        abs(params[key][param] - value)
        for key, settings in prior.items()
        for param, value in settings.items()
        if param != "mp" and param in params[key]
    ]
    keys_match = all(set(params[unit]) == set(prior[unit]) for unit in PCS)
    values_match = keys_match and all(
        math.isclose(params[unit][param], value, rel_tol=1e-6, abs_tol=1e-5)
        for unit in PCS for param, value in prior[unit].items() if param != "mp"
    )
    return values_match, max(differences, default=None)


def mean_field(rows, key):
    return mean(row[key] for row in rows) if rows and key in rows[0] else None


def unit_statistics(early, tail, after, unit):
    key = lambda name: f"{unit}_{name}"
    p, q, u, current = map(key, ("p_mw", "q_mvar", "u_pu", "current_ka"))
    peak_current = max(abs(row[current]) for row in after)
    peak_apparent = max(math.sqrt(3) * 0.69 * row[u] * abs(row[current]) for row in after)
    apparent_pq = max((math.hypot(row[p], row[q]) for row in after if q in row), default=None)
    return {
        "pre_p_mw": mean_field(early, p),
        "pre_q_mvar": mean_field(early, q),
        "tail_p_mw": mean_field(tail, p),
        "tail_q_mvar": mean_field(tail, q),
        "peak_p_mw": max(row[p] for row in after),
        "peak_abs_q_mvar": max((abs(row[q]) for row in after if q in row), default=None),
        "peak_current_pu": peak_current / NAMEPLATE_CURRENT_KA,
        "peak_apparent_mva": peak_apparent,
        "peak_apparent_pq_mva": apparent_pq,
        "apparent_margin_mva": NAMEPLATE_MVA - peak_apparent,
        "p_margin_at_zero_q_mw": NAMEPLATE_MVA - max(row[p] for row in after),
        "minimum_p_margin_at_measured_q_mw": min(
            (math.sqrt(max(0., NAMEPLATE_MVA**2 - row[q]**2)) - row[p] for row in after if q in row),
            default=None,
        ),
    }


def measured_power_balance(audit, early, tail, units):
    channels = audit.get("frequency_study", {}).get("power_balance_channels", {})
    if not channels:
        return None
    devices, missing = {}, []
    for field, info in channels.items():
        if field not in early[0]:
            missing.append(field)
            continue
        devices[info["name"]] = {
            **info, "channel": field, "pre_mw": mean_field(early, field), "tail_mw": mean_field(tail, field),
        }
    for name, value in units.items():
        devices[name] = {"name": name, "category": "pcs", "channel": f"{name}_p_mw",
                         "pre_mw": value["pre_p_mw"], "tail_mw": value["tail_p_mw"]}
    categories = {}
    for device in devices.values():
        device["tail_minus_pre_mw"] = device["tail_mw"] - device["pre_mw"]
        category = categories.setdefault(device["category"], {"device_count": 0, "pre_mw": 0., "tail_mw": 0.})
        category["device_count"] += 1
        category["pre_mw"] += device["pre_mw"]
        category["tail_mw"] += device["tail_mw"]
    for category in categories.values():
        category["tail_minus_pre_mw"] = category["tail_mw"] - category["pre_mw"]
    sources = ("static_generator", "synchronous_machine", "pcs", "external_grid")
    consumers = ("load", "motor")
    remainder = {}
    for field in ("pre_mw", "tail_mw"):
        remainder[field] = (sum(categories[key][field] for key in sources if key in categories)
                            - sum(categories[key][field] for key in consumers if key in categories))
    remainder["tail_minus_pre_mw"] = remainder["tail_mw"] - remainder["pre_mw"]
    return {"categories": categories, "devices": devices, "missing_channels": missing,
            "observed_supply_minus_observed_load": remainder,
            "sign_convention": "Bus measurements, positive for consumption by load/motor and supply by generators.",
            "remainder_scope": "Observed channels only. Network losses and unobserved devices are unallocated."}


def measure(path, label, baseline):
    audit = json.loads(path.read_text(encoding="utf-8-sig"))
    mode = audit["controller"]
    original = baseline[mode]
    params = audit.get("parameters", {})
    droops = {params[unit]["mp"] for unit in PCS} if set(params) == set(PCS) else set()
    mp = next(iter(droops)) if len(droops) == 1 else None
    matching, max_param_delta = same_parameters(audit, original)
    metadata = audit.get("operating_point", {})
    step = audit["integration"]["step_s"]
    row = {
        "source": label, "mode": mode, "droop": mp, "step_s": step,
        "source_json": path.relative_to(ARCHIVES).as_posix(),
        "source_csv": path.with_suffix(".csv").relative_to(ARCHIVES).as_posix(),
        "case_error": audit.get("error", ""),
        "h7674": metadata.get("hour") == 7674 and metadata.get("mode") == "T4-M19",
        "section": metadata.get("section"),
        "source_project_matches_original": audit.get("source_pfd_sha256") == original.get("source_pfd_sha256"),
        "operating_point_matches_original": metadata == original["operating_point"],
        "capacitors_match_original": audit.get("capacitor_steps") == original["capacitor_steps"],
        "shared_parameters_except_droop_match_original": matching,
        "maximum_non_droop_parameter_delta": max_param_delta,
        **event_and_solver(audit),
    }
    if not path.with_suffix(".csv").is_file():
        row["case_error"] = row["case_error"] or "Native waveform not available"
        return row, None
    rows = read_rows(path.with_suffix(".csv"))
    early, tail = initial_and_final(rows)
    after = [r for r in rows if PCC_OPEN_S - 1e-9 <= r["time_s"] <= END_S + 1e-9]
    if not early or not tail or not after:
        row["case_error"] = row["case_error"] or "Incomplete native time windows"
        return row, None
    samples = [(r[f"{unit}_frequency_hz"], r["time_s"], unit) for unit in PCS for r in after]
    nadir, nadir_t, nadir_unit = min(samples)
    zenith, _, _ = max(samples)
    departure, time, tag = max((abs(f - 50), t, unit) for f, t, unit in samples)
    mean_end = mean(r[f"{unit}_frequency_hz"] for unit in PCS for r in tail)
    peak_rocof, rate_start, rate_unit, onset_rocof = fixed_window_rocof(rows, after)
    units = {unit: unit_statistics(early, tail, after, unit) for unit in PCS}
    if mp is not None:
        aggregate_droop = 4 * NAMEPLATE_MVA / (50 * mp)
        p_references = sum(params[unit]["p0"] * NAMEPLATE_MVA for unit in PCS)
        tail_increase = sum(value["tail_p_mw"] for value in units.values()) - p_references
        predicted_balance_hz = 50 - tail_increase / aggregate_droop
    else:
        aggregate_droop = p_references = tail_increase = predicted_balance_hz = None
    outside_voltage = [r["time_s"] for r in after if min(r[field] for field in STATION_VOLTAGE) < 0.90]
    if outside_voltage:
        restored = next((r["time_s"] - PCC_OPEN_S for r in after
                         if r["time_s"] > outside_voltage[-1]), None)
    else:
        restored = 0.0
    pcc_prefault = mean_field(early, "pcc_p_mw")
    qcc_prefault = mean_field(early, "pcc_q_mvar")
    old_pcc, old_qcc = original["metrics"]["prefault_pcc_mw_mvar"]
    initial_pq = abs(pcc_prefault - old_pcc) <= 0.01 and abs(qcc_prefault - old_qcc) <= 0.01
    model_match = (row["h7674"] and row["source_project_matches_original"]
                   and row["operating_point_matches_original"] and row["capacitors_match_original"]
                   and matching and initial_pq and mp is not None and row["native_single_pcc_switch_event"]
                   and row["native_pcc_opening_s"] is not None
                   and math.isclose(row["native_pcc_opening_s"], PCC_OPEN_S, abs_tol=1e-8))
    close_after = [r for r in after if r["time_s"] >= PCC_OPEN_S + 0.02]
    row.update(
        last_sample_s=rows[-1]["time_s"],
        nadir_hz=nadir, nadir_time_s=nadir_t, nadir_pcs=nadir_unit, maximum_hz=zenith,
        maximum_absolute_deviation_hz=departure,
        deviation_peak_time_s=time, deviation_peak_pcs=tag,
        tail_mean_hz=mean_end,
        tail_minimum_hz=min(r[f"{unit}_frequency_hz"] for unit in PCS for r in tail),
        tail_maximum_hz=max(r[f"{unit}_frequency_hz"] for unit in PCS for r in tail),
        tail_maximum_absolute_deviation_hz=max(abs(r[f"{unit}_frequency_hz"] - 50) for unit in PCS for r in tail),
        nadir_below_tail_mean_hz=mean_end - nadir,
        first_100ms_rocof_hz_s=onset_rocof, max_moving_100ms_rocof_hz_s=peak_rocof,
        max_moving_100ms_rocof_window_start_s=rate_start, max_moving_100ms_rocof_pcs=rate_unit,
        peak_current_pu=max(unit["peak_current_pu"] for unit in units.values()),
        peak_apparent_mva=max(unit["peak_apparent_mva"] for unit in units.values()),
        least_apparent_margin_mva=min(unit["apparent_margin_mva"] for unit in units.values()),
        fleet_prefault_p_mw=sum(unit["pre_p_mw"] for unit in units.values()),
        fleet_tail_p_mw=sum(unit["tail_p_mw"] for unit in units.values()),
        fleet_peak_p_mw=max(sum(r[f"{unit}_p_mw"] for unit in PCS) for r in after),
        pcc_prefault_p_mw=pcc_prefault, pcc_prefault_q_mvar=qcc_prefault,
        pcc_prefault_p_difference_mw=pcc_prefault - old_pcc, pcc_prefault_q_difference_mvar=qcc_prefault - old_qcc,
        pcc_prefault_pq_matches_original=initial_pq,
        pcc_post_open_max_abs_p_mw=max(abs(r["pcc_p_mw"]) for r in close_after),
        pcc_post_open_max_abs_q_mvar=max(abs(r["pcc_q_mvar"]) for r in close_after),
        minimum_station_voltage_pu=min(r[field] for r in after for field in STATION_VOLTAGE),
        maximum_station_voltage_pu=max(r[field] for r in after for field in STATION_VOLTAGE),
        station_voltage_recovery_s=restored, pcs_trips=max(r[f"{unit}_trip"] for r in rows for unit in PCS),
        original_operating_case_matches=model_match,
        aggregate_droop_mw_per_hz=aggregate_droop,
        fleet_p_ref_mw=p_references,
        fleet_tail_p_above_ref_mw=tail_increase,
        static_droop_prediction_hz=predicted_balance_hz,
        measured_minus_predicted_tail_hz=(mean_end - predicted_balance_hz
                                          if predicted_balance_hz is not None else None),
        units=units, power_balance=measured_power_balance(audit, early, tail, units),
    )
    row["solver_accepted"] = (
        not row["case_error"] and abs(row["last_sample_s"] - END_S) <= 1e-7
        and row["comsim_return_code"] == row["comsim_errors"] == row["comsim_nonconvergence_warnings"] == 0
    )
    row["route_voltage_and_steady_frequency_pass"] = (
        restored is not None and restored <= 1.0 and row["tail_maximum_absolute_deviation_hz"] <= 0.50
    )
    row["original_case_acceptance"] = (
        row["original_operating_case_matches"] and row["solver_accepted"]
        and row["route_voltage_and_steady_frequency_pass"]
        and row["pcs_trips"] < 0.5 and row["peak_current_pu"] <= 1.001
        and row["peak_apparent_mva"] <= NAMEPLATE_MVA + .0252
        and row["pcc_post_open_max_abs_p_mw"] <= 0.01 and row["pcc_post_open_max_abs_q_mvar"] <= 0.01
    )
    return row, rows


def make_figure(output, key_runs, target, chosen):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MultipleLocator

    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 11, "axes.spines.top": False,
                        "axes.spines.right": False, "savefig.facecolor": "white"})
    fig, grid = plt.subplots(2, 2, figsize=(14, 8.5), layout="constrained")
    (full, zoom), (dispatch, gap) = grid
    colors = ("#a65224", "#345b7c", "#13827c")
    for (run, rows, label), color in zip(key_runs, colors):
        time = [r["time_s"] for r in rows]
        minimum_f = [min(r[f"{unit}_frequency_hz"] for unit in PCS) for r in rows]
        for ax in (full, zoom):
            ax.plot(time, minimum_f, label=label, color=color, linewidth=2)
        gap.scatter(run["maximum_absolute_deviation_hz"] * 1000, label, color=color, s=65, zorder=4)
        gap.plot([run["tail_maximum_absolute_deviation_hz"] * 1000, run["maximum_absolute_deviation_hz"] * 1000],
                 [label, label], color=color, linewidth=2)
        gap.scatter(run["tail_maximum_absolute_deviation_hz"] * 1000, label, s=46, facecolor="white",
                    edgecolor=color, linewidth=1.8, zorder=5)
    full.set(title="Lowest frequency across the four PCS", xlim=(0, END_S), ylabel="Frequency (Hz)")
    zoom.set(title="First second after PCC opening", xlim=(0.44, 1.50), ylabel="Frequency (Hz)")
    zoom.xaxis.set_major_locator(MultipleLocator(.2))
    full.legend(loc="lower right", frameon=False)
    for ax in (full, zoom):
        ax.axvline(PCC_OPEN_S, color="#64748b", linewidth=.8, zorder=0)
        ax.axhline(50 - target, color="#526270", linewidth=1, linestyle=":", zorder=0)
        ax.set_xlabel("RMS time (s)")
        ax.grid(True, color="#e2e8f0", linewidth=.8)
    run, rows, label = chosen or key_runs[-1]
    dispatch.set(title=f"Active power by PCS · {label}", xlim=(0.0, END_S), xlabel="RMS time (s)",
                 ylabel="Active power per PCS (MW)")
    lines = ("-", "--", "-.", ":")
    power_colors = ("#18324b", "#147a79", "#ac5b28", "#625492")
    time = [r["time_s"] for r in rows]
    for unit, style, color in zip(PCS, lines, power_colors):
        dispatch.plot(time, [r[f"{unit}_p_mw"] for r in rows], linestyle=style, color=color,
                      linewidth=1.7, label=unit.replace("_", " "))
    dispatch.axvline(PCC_OPEN_S, color="#64748b", linewidth=.8, zorder=0)
    dispatch.grid(True, color="#e2e8f0", linewidth=.8)
    dispatch.legend(loc="lower right", frameon=False, ncol=2)
    gap.axvline(target * 1000, linewidth=1.2, color="#526270", linestyle=":", zorder=0)
    gap.set(title="Frequency deviation · peak (solid) and tail (open)",
            xlabel="Absolute deviation from 50 Hz (mHz)",
            xlim=(0, max(target, *(entry[0]["maximum_absolute_deviation_hz"] for entry in key_runs)) * 1080),
            ylim=(-.55, len(key_runs) - .45))
    gap.grid(axis="x", color="#e2e8f0", linewidth=.8)
    gap.annotate("30% target", xy=(target * 1000, .96), xycoords=("data", "axes fraction"),
                 xytext=(-5, 0), textcoords="offset points", ha="right", va="top", color="#465663")
    fig.suptitle("T4 M19 · H7674 maximum-import islanding", fontsize=18, fontweight="semibold")
    fig.savefig(output, dpi=220)
    plt.close(fig)


def plot_inputs(entries, a1, selected_mp):
    primary = [(r, w) for r, w in entries if w and r.get("original_case_acceptance")
               and r["source"] == "repeat" and math.isclose(r["step_s"], BASE_STEP_S)]
    stock_b1 = next(((r, w) for r, w in primary if r["mode"] == "B1" and math.isclose(r["droop"], .04)), None)
    if stock_b1 is None:
        stock_b1 = next(((r, w) for r, w in entries if r["source"] == "archived" and r["mode"] == "B1" and w), None)
    chosen = next(((r, w) for r, w in primary
                   if r["mode"] == "B1" and selected_mp is not None and math.isclose(r["droop"], selected_mp)), None)
    rows = [(*a1, "A1 · 4% droop")]
    if stock_b1:
        rows.append((*stock_b1, "B1 · 4% droop"))
    if chosen and not math.isclose(selected_mp, .04):
        rows.append((*chosen, f"B1 · {selected_mp * 100:g}% droop"))
    return rows, rows[-1] if chosen else None


def flat_record(item):
    row = {key: value for key, value in item.items() if key not in ("units", "power_balance")}
    row.update({f"{unit}_{key}": value for unit, values in item.get("units", {}).items()
                for key, value in values.items()})
    balance = item.get("power_balance")
    if balance:
        row.update({
            f"balance_{category}_{field}": value
            for category, values in balance["categories"].items()
            for field, value in values.items()
        })
        row.update({f"balance_{name}_{field}": values[field]
                    for name, values in balance["devices"].items()
                    for field in ("pre_mw", "tail_mw", "tail_minus_pre_mw")})
        row.update({f"balance_observed_remainder_{field}": value
                    for field, value in balance["observed_supply_minus_observed_load"].items()})
        row["balance_missing_channels"] = "; ".join(balance["missing_channels"])
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selected-mp", type=float, help="B1 droop represented in the comparison figure")
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    paths = [("archived", PREVIOUS / f"unplanned_{mode}.json") for mode in ("A1", "B1")]
    paths.extend(("repeat", path) for path in sorted(HERE.glob("mp*_step*/unplanned_*.json")))
    baseline = {mode: json.loads(path.read_text(encoding="utf-8-sig"))
                for mode, (_, path) in zip(("A1", "B1"), paths[:2])}
    entries = [measure(path, label, baseline) for label, path in paths]
    archived_a1 = next(pair for pair in entries if pair[0]["source"] == "archived" and pair[0]["mode"] == "A1")
    denominator = next((pair for pair in entries if pair[1] and pair[0]["source"] == "repeat"
                        and pair[0]["mode"] == "A1" and pair[0].get("original_case_acceptance")
                        and math.isclose(pair[0]["step_s"], BASE_STEP_S)), archived_a1)
    reference_delta = denominator[0]["maximum_absolute_deviation_hz"]
    archived_delta = archived_a1[0]["maximum_absolute_deviation_hz"]
    target = 0.70 * reference_delta
    for item, _ in entries:
        if "maximum_absolute_deviation_hz" not in item:
            continue
        actual = item["maximum_absolute_deviation_hz"]
        item.update(target_maximum_deviation_hz=target,
                    improvement_against_a1_percent=100 * (1 - actual / reference_delta),
                    improvement_against_archived_a1_percent=100 * (1 - actual / archived_delta),
                    meets_30_percent_target=(item["mode"] == "B1" and item["original_case_acceptance"]
                                             and actual <= target + 1e-9))
    rows, chosen = plot_inputs(entries, denominator, args.selected_mp)
    if args.selected_mp is not None and chosen is None:
        parser.error(f"No completed main-step native B1 run at mp={args.selected_mp:g}.")
    args.output.mkdir(parents=True, exist_ok=True)
    all_values = [item for item, _ in entries]
    flat = [flat_record(item) for item in all_values]
    keys = list(dict.fromkeys(key for item in flat for key in item))
    with (args.output / "unplanned_frequency_comparison.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=keys)
        writer.writeheader()
        writer.writerows(flat)
    evidence = {"a1_baseline_source_json": denominator[0]["source_json"], "a1_maximum_deviation_hz": reference_delta,
                "target_deviation_hz": target, "fixed_window_for_rocof_s": ROCOF_WINDOW_S,
                "comparison_time_from_s": PCC_OPEN_S, "comparison_time_through_s": END_S,
                "selected_b1_droop": args.selected_mp, "cases": all_values}
    (args.output / "unplanned_frequency_comparison.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    make_figure(args.output / "unplanned_frequency_comparison.png", rows, target, chosen)
    print(f"Read {len(all_values)} native unplanned-islanding records. 30% maximum-deviation target: {target:.6f} Hz.")


if __name__ == "__main__":
    main()
