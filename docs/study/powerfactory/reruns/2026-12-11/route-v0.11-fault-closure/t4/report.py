"""Compare the archived T4 three-phase fault runs without starting PowerFactory."""

import argparse
import csv
import json
import math
from pathlib import Path
import re
import statistics


HERE = Path(__file__).resolve().parent
RUN_DATE = HERE.parents[1]
BASELINE = RUN_DATE / "route-v0.11-followup"
PCS = ("BESS_A", "BESS_B", "BESS_C", "BESS_D")
STATIONS = (
    "BUS_NEW_35_I_u_pu", "BUS_NEW_35_II_u_pu",
    "BUS_LOAD_35_I_u_pu", "BUS_LOAD_35_II_u_pu",
    "BUS_LOAD_10_I_u_pu", "BUS_LOAD_10_II_u_pu",
)
RATING_MVA = 25.2
I_BASE_KA = RATING_MVA / (math.sqrt(3) * 0.69)
DURATIONS_S = (0.26, 0.66)
VOLTAGE_BAND_PU = (0.90, 1.10)
FREQUENCY_BAND_HZ = (49.5, 50.5)
RECOVERY_HOLD_S = 0.50
PLATFORM_PU = 1.50
NATIVE_STAMP = re.compile(r"\bt\s*=\s*(\d+)(?:[.:,](\d+))?\s*(ms|s)\b")
CONVERGENCE = re.compile(r"不收敛|迭代最大|convergence fail|non.?convergen|did not converge|not converg|maximum.*iterat", re.I)
CASE_NAME = re.compile(r"grid_fault_(A1|B1)_(.+?)_(\d+\.\d+)(?:_(.*))?$")


def datasets():
    with (BASELINE / "lvrt" / "system_fault_review.csv").open(encoding="utf-8-sig", newline="") as stream:
        legacy = list(csv.DictReader(stream))
    for row in legacy:
        path = BASELINE / "system_rms" / (row["case"] + ".json")
        suffix = CASE_NAME.fullmatch(path.stem).group(4)
        yield "legacy_" + (suffix or "original"), path
    for path in sorted(HERE.glob("*/grid_fault_*.json")):
        yield path.parent.name, path


def window_time(message):
    match = NATIVE_STAMP.search(message)
    if match is None:
        return None
    value = float(match[1] + "." + (match[2] or "0"))
    return value / 1000 if match[3] == "ms" else value


def native_diagnostics(audit, clear_s):
    commands = audit.get("native_commands", [])
    sim = next((row for row in reversed(commands) if row["command"] == "ComSim"), {})
    warnings = sim.get("warnings", [])
    retained = [message for message in warnings if CONVERGENCE.search(message)]
    times = [t for line in retained if (t := window_time(line)) is not None]
    tail = audit.get("integration", {}).get("stop_s", 8.0) - RECOVERY_HOLD_S
    n_warnings = sim.get("warning_count", sim.get("warnings_line_count", len(warnings)))
    return {
        "comsim_rc": sim.get("rc"),
        "comsim_warning_count": n_warnings,
        "retained_convergence_warning_count": len(retained),
        "retained_post_clear_warning_count": sum(t >= clear_s - 1e-8 for t in times),
        "retained_tail_warning_count": sum(t >= tail - 1e-8 for t in times),
        "first_retained_convergence_warning_s": min(times, default=None),
        "last_retained_convergence_warning_s": max(times, default=None),
        "convergence_warning_log_excerpt": retained[0] if retained else "",
        "warning_log_sampled": n_warnings > len(warnings) or any("omitted" in s or "snapshot" in s for s in warnings),
    }


def read_trace(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = [{field: float(value) for field, value in row.items()} for row in csv.DictReader(stream)]
    required = {"time_s", *STATIONS}
    for name in PCS:
        required.update(f"{name}_{field}" for field in ("current_ka", "u_pu", "frequency_hz", "p_mw", "trip"))
    if not rows or required.difference(rows[0]):
        raise ValueError("Required PowerFactory result channels are missing")
    if any(not math.isfinite(value) for row in rows for value in row.values()):
        raise ValueError("Non-finite PowerFactory result")
    if any(current["time_s"] + 1e-9 < previous["time_s"] for previous, current in zip(rows, rows[1:])):
        raise ValueError("RMS time samples are out of order")
    return rows


def i_pu(row, name):
    return abs(row[name + "_current_ka"]) / I_BASE_KA


def p_pu(row, name):
    return abs(row[name + "_p_mw"]) / RATING_MVA


def s_pu(row, name):
    if name + "_q_mvar" in row:
        return math.hypot(row[name + "_p_mw"], row[name + "_q_mvar"]) / RATING_MVA
    # Balanced RMS apparent power from the measured terminal voltage and current.
    return row[name + "_u_pu"] * i_pu(row, name)


def dsl_magnitude(row, name, real, imag):
    key_r = f"{name}_{real}_dsl"
    key_i = f"{name}_{imag}_dsl"
    if key_r in row and key_i in row:
        return math.hypot(row[key_r], row[key_i])
    return None


def fleet_peak(rows, measure):
    values = (measure(row, name) for row in rows for name in PCS)
    return max((value for value in values if value is not None), default=None)


def waveform_gate(row):
    return all(VOLTAGE_BAND_PU[0] <= row[k] <= VOLTAGE_BAND_PU[1] for k in STATIONS) and all(
        FREQUENCY_BAND_HZ[0] <= row[name + "_frequency_hz"] <= FREQUENCY_BAND_HZ[1] for name in PCS
    )


def recovery_since_clear(post, clear_s):
    last_violation = max((i for i, row in enumerate(post) if not waveform_gate(row)), default=-1)
    if last_violation + 1 >= len(post):
        return None
    first = post[last_violation + 1]["time_s"]
    if post[-1]["time_s"] - first + 1e-9 < RECOVERY_HOLD_S:
        return None
    return max(0.0, first - clear_s)


def evaluate(law, path, tolerance):
    audit = json.loads(path.read_text(encoding="utf-8-sig"))
    match = CASE_NAME.fullmatch(path.stem)
    if match is None:
        raise ValueError(f"Unrecognized native fault filename: {path}")
    mode, bus, duration, _ = match.groups()
    duration = float(duration)
    fault_info = audit.get("fault", {})
    on_s = fault_info.get("on_s", 0.5)
    off_s = fault_info.get("off_s", on_s + duration)
    waveform = path.with_suffix(".csv")
    result = {
        "law": law, "controller": audit.get("controller", mode), "case": path.stem,
        "fault_bus": fault_info.get("bus", bus), "fault_on_s": on_s, "fault_clear_s": off_s,
        "fault_duration_s": off_s - on_s, "step_s": audit.get("integration", {}).get("step_s"),
        "source_json": path.relative_to(RUN_DATE).as_posix(),
        "source_csv": waveform.relative_to(RUN_DATE).as_posix() if waveform.is_file() else "",
        "platform_tolerance_pu": tolerance,
        **native_diagnostics(audit, off_s),
    }
    errors = [
        detail
        for command in audit.get("native_commands", [])
        for detail in command.get("errors", [])
    ]
    error = audit.get("error") or (" / ".join(errors[:2]) if errors else "")
    if error or not waveform.is_file() or result["comsim_rc"] != 0:
        result.update(
            native_complete=False, original_study_gate_pass=False, clean_study_gate_pass=False,
            error=error or "Native results or successful ComSim return code unavailable",
        )
        return result, []
    try:
        rows = read_trace(waveform)
    except (OSError, ValueError, TypeError) as exc:
        result.update(native_complete=False, original_study_gate_pass=False,
                      clean_study_gate_pass=False, error=str(exc))
        return result, []

    # Keep the original archived 40 ms/20 ms exclusion around the fault edges.
    fault = [row for row in rows if on_s + 0.04 <= row["time_s"] <= off_s - 0.02]
    post = [row for row in rows if row["time_s"] >= off_s - 1e-9]
    post_20ms = [row for row in post if row["time_s"] > off_s + 0.02]
    integration = audit.get("integration", {})
    stop_s = integration.get("stop_s", 8.0)
    step_s = integration.get("step_s") or 0.005
    tail = [row for row in post if row["time_s"] >= stop_s - RECOVERY_HOLD_S - 1e-8]
    before = [row for row in rows if row["time_s"] < on_s - 1e-9]
    if not all((fault, post_20ms, tail, before)) or abs(rows[-1]["time_s"] - stop_s) > step_s + 1e-8:
        result.update(native_complete=False, original_study_gate_pass=False,
                      clean_study_gate_pass=False, error="Waveform does not cover the full fault and recovery windows")
        return result, []

    medians = {name: statistics.median(i_pu(row, name) for row in fault) for name in PCS}
    in_band = {name: sum(abs(i_pu(row, name) - PLATFORM_PU) <= tolerance for row in fault) / len(fault) for name in PCS}
    valid_platform = all(abs(value - PLATFORM_PU) <= tolerance for value in medians.values())
    correct_duration = duration in DURATIONS_S and math.isclose(off_s - on_s, duration, abs_tol=1e-8)
    target_voltage = result["fault_bus"] + "_u_pu"
    fault_voltage = max((row[target_voltage] for row in fault), default=None) if target_voltage in STATIONS else None
    recovered = recovery_since_clear(post, off_s)
    trips = max(row[name + "_trip"] for row in rows for name in PCS)
    peak, peak_time, peak_bus = max((row[v], row["time_s"], v) for row in post for v in STATIONS)
    original_fault = (
        correct_duration and fault_info.get("bus") == "BUS_LOAD_10_II"
        and math.isclose(on_s, 0.5, abs_tol=1e-8)
        and fault_voltage is not None and fault_voltage <= 0.01
    )
    engineering_gate = original_fault and valid_platform and recovered is not None and trips <= 0.5
    result.update(
        native_complete=True, error="", planned_fault_duration_ok=correct_duration,
        original_fault_conditions_pass=original_fault, fault_bus_max_voltage_during_plateau_pu=fault_voltage,
        median_pcs_fault_current_pu=statistics.median(i_pu(row, name) for row in fault for name in PCS),
        min_pcs_fault_current_pu=min(i_pu(row, name) for row in fault for name in PCS),
        max_pcs_fault_current_pu=fleet_peak(fault, i_pu), pcs_fault_platform_pass=valid_platform,
        min_fault_platform_sample_fraction=min(in_band.values()),
        min_pcs_residual_voltage_pu=min(row[name + "_u_pu"] for row in fault for name in PCS),
        max_prefault_pcs_current_pu=fleet_peak(before[-1:], i_pu),
        max_first_20ms_post_clear_pcs_current_pu=fleet_peak([row for row in post if row["time_s"] <= off_s + 0.02], i_pu),
        last_max_pcs_current_pu=fleet_peak(rows[-1:], i_pu),
        max_post_clear_pcs_current_pu=fleet_peak(post, i_pu),
        max_tail_pcs_current_pu=fleet_peak(tail, i_pu),
        max_post_clear_station_voltage_pu=peak, peak_station_voltage_time_s=peak_time,
        peak_station_voltage_channel=peak_bus,
        max_post_clear_plus_20ms_station_voltage_pu=max(row[k] for row in post_20ms for k in STATIONS),
        min_tail_station_voltage_pu=min(row[k] for row in tail for k in STATIONS),
        max_tail_station_voltage_pu=max(row[k] for row in tail for k in STATIONS),
        min_tail_frequency_hz=min(row[name + "_frequency_hz"] for row in tail for name in PCS),
        max_tail_frequency_hz=max(row[name + "_frequency_hz"] for row in tail for name in PCS),
        max_post_clear_dsl_current_request_pu=fleet_peak(post, lambda row, name: dsl_magnitude(row, name, "id_req", "iq_req")),
        max_post_clear_dsl_current_output_pu=fleet_peak(post, lambda row, name: dsl_magnitude(row, name, "io_r", "io_i")),
        max_post_clear_modulation_output_pu=fleet_peak(post, lambda row, name: dsl_magnitude(row, name, "u1r_in", "u1i_in")),
        last_max_modulation_output_pu=fleet_peak(rows[-1:], lambda row, name: dsl_magnitude(row, name, "u1r_in", "u1i_in")),
        max_post_clear_pcs_active_pu=fleet_peak(post, p_pu),
        max_tail_pcs_active_pu=fleet_peak(tail, p_pu),
        max_post_clear_pcs_apparent_pu=fleet_peak(post, s_pu),
        max_tail_pcs_apparent_pu=fleet_peak(tail, s_pu),
        apparent_power_source="P,Q" if all(name + "_q_mvar" in rows[0] for name in PCS) else "terminal U,I",
        station_frequency_and_voltage_recovery_s=recovered,
        pcs_trip=int(trips > 0.5), last_time_s=rows[-1]["time_s"],
        original_study_gate_pass=engineering_gate,
        clean_study_gate_pass=engineering_gate and result["retained_convergence_warning_count"] == 0
        and not result["warning_log_sampled"],
    )
    for name, median in medians.items():
        result[f"{name}_fault_median_current_pu"] = median
        result[f"{name}_fault_platform_sample_fraction"] = in_band[name]
        result[f"{name}_last_current_pu"] = i_pu(rows[-1], name)
    return result, rows


def draw_waveforms(path, law, traces):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D

    cases = [(mode, duration) for mode in ("A1", "B1") for duration in DURATIONS_S]
    headings = ("Station voltage (p.u.)", "Max |f − 50| (Hz)", "Max PCS current (p.u.)",
                "Max PCS |P| / S (p.u.)", "Max output command (p.u.)")
    fig, axes = plt.subplots(len(cases), len(headings), figsize=(17.5, 11), sharex=True)
    colors = {"legacy_original": "#b45727", law: "#14698e"}
    for (mode, duration), grid in zip(cases, axes):
        grid[0].set_ylabel(f"{mode}  /  {duration:.2f} s")
        for j, ax in enumerate(grid):
            ax.axvspan(-duration, 0, color="#d9dfe5", alpha=0.65, lw=0)
            ax.axvline(0, color="#696969", lw=0.85)
            ax.grid(axis="y", alpha=0.22)
            ax.set_xlim(-0.70, 7.56)
        for band in VOLTAGE_BAND_PU:
            grid[0].axhline(band, color="#808080", ls=":", lw=0.85)
        grid[1].axhline(0.5, color="#808080", ls=":", lw=0.85)
        grid[2].axhline(PLATFORM_PU, color="#808080", ls=":", lw=0.85)
        for label in ("legacy_original", law):
            record = traces.get((label, mode, duration))
            if record is None:
                continue
            result, wave = record
            times = [row["time_s"] - result["fault_clear_s"] for row in wave]
            umin = [min(row[k] for k in STATIONS) for row in wave]
            umax = [max(row[k] for k in STATIONS) for row in wave]
            color = colors[label]
            grid[0].fill_between(times, umin, umax, color=color, alpha=0.14)
            grid[0].plot(times, umax, color=color, lw=1)
            grid[0].plot(times, umin, color=color, lw=0.85, ls="--")
            grid[1].plot(times, [max(abs(row[f"{name}_frequency_hz"] - 50) for name in PCS) for row in wave], color=color, lw=1.1)
            grid[2].plot(times, [fleet_peak([row], i_pu) for row in wave], color=color, lw=1.1)
            grid[3].plot(times, [fleet_peak([row], p_pu) for row in wave], color=color, lw=1.1)
            grid[3].plot(times, [fleet_peak([row], s_pu) for row in wave], color=color, lw=0.9, ls="--")
            modulation = [fleet_peak([row], lambda item, name: dsl_magnitude(item, name, "u1r_in", "u1i_in")) for row in wave]
            if any(value is not None for value in modulation):
                grid[4].plot(times, modulation, color=color, lw=1.1)
        if (law, mode, duration) not in traces:
            grid[4].text(0.5, 0.5, "No completed trial", ha="center", va="center", transform=grid[4].transAxes)
    for ax, heading in zip(axes[0], headings):
        ax.set_title(heading, fontsize=11)
    for ax in axes[-1]:
        ax.set_xlabel("Time from fault clear (s)")
    fig.suptitle("T4 M21  •  10 kV section II three-phase fault", fontsize=15)
    fig.legend(handles=[
        Line2D([0], [0], color=colors["legacy_original"], label="Original, non-converged after clearing"),
        Line2D([0], [0], color=colors[law], label=law.replace("command_cap_accepted", "With modulation voltage limit")),
        Line2D([0], [0], color="#4d4d4d", ls="--", label="Min voltage or apparent power"),
    ], loc="upper center", bbox_to_anchor=(0.5, 0.95), ncol=3, frameon=False)
    fig.tight_layout(rect=(0, 0, 1, 0.91))
    fig.savefig(path, dpi=175)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--law", help="trial subdirectory to plot against the archived original")
    parser.add_argument("--output", type=Path, default=HERE)
    parser.add_argument("--platform-tolerance", type=float, default=0.02,
                        help="absolute p.u. numerical tolerance for each PCS fault-current median")
    args = parser.parse_args()
    if not 0 < args.platform_tolerance < 0.1:
        parser.error("--platform-tolerance must be positive and below 0.1 p.u.")
    sources = list(datasets())
    if args.law and (args.law.startswith("legacy_") or args.law not in {law for law, _ in sources}):
        parser.error("--law must match a trial subdirectory containing native fault JSON")
    args.output.mkdir(parents=True, exist_ok=True)
    results, traces = [], {}
    for law, path in sources:
        result, wave = evaluate(law, path, args.platform_tolerance)
        results.append(result)
        if wave and args.law and law in (args.law, "legacy_original"):
            duration = min(DURATIONS_S, key=lambda value: abs(value - result["fault_duration_s"]))
            traces[law, result["controller"], duration] = result, wave
    columns = list(dict.fromkeys(field for result in results for field in result))
    with (args.output / "fault_comparison.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(results)
    if args.law:
        draw_waveforms(args.output / "fault_waveforms.png", args.law, traces)
    print(f"Reviewed {len(results)} native T4 fault cases.")


if __name__ == "__main__":
    main()

