"""Read S7 native RMS archives, recompute study gates and plot time-domain traces."""

import argparse
import csv
import gzip
import json
import math
from pathlib import Path


HERE = Path(__file__).resolve().parent
LOW_VOLTAGE_PU = 0.42
RELAY_HOLD_S = 0.4
MIN_RECOVERED_SPEED_PU = 0.90
CURRENT_PICKUP_KA = {"LF1": 0.370, "LF2": 0.370, "BC10": 0.410}
CONTINUOUS_CURRENT_PU = 1.0
FAULT_CURRENT_PU = 1.5
REQUEST_FIELD = "ESS2_requested_current_pu"
ACTUAL_FIELD = "ESS2_actual_current_pu"
ACTIVE_FIELD = "ESS2_active_mw"
REACTIVE_FIELD = "ESS2_reactive_mvar"


def relative(path):
    return path.relative_to(HERE).as_posix() if path.is_relative_to(HERE) else str(path)


def trace_path(index, case):
    if not case.get("trace"):
        return None
    name = Path(case["trace"])
    for candidate in (index.parent / name.name, HERE / name, index.parent / name):
        if candidate.is_file():
            return candidate.resolve()
    return None


def load_wave(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as stream:
        return [{key: float(value) for key, value in row.items()} for row in csv.DictReader(stream)]


def longest_duration(rows, predicate):
    start = None
    duration = 0.0
    for row in rows:
        if predicate(row):
            time = row["time_s"]
            if start is None:
                start = time
            duration = max(duration, time - start)
        else:
            start = None
    return duration


def metric(rows, field, operation):
    return operation((row[field] for row in rows if math.isfinite(row.get(field, math.nan))), default=None)


def summarized(index, case):
    native = case.get("native_commands", [])
    sim = next((command for command in reversed(native) if command["command"] == "ComSim"), {})
    inc = next((command for command in reversed(native) if command["command"] == "ComInc"), {})
    ldf = next((command for command in reversed(native) if command["command"] == "ComLdf"), {})
    path = trace_path(index, case)
    derived = {
        "case": case["case"], "state": case.get("state"), "mode": case.get("mode"),
        "fault": case.get("fault"), "profile": case.get("profile"),
        "power_channels": ("Three-phase totals m:Psum/m:Qsum" if case.get("network") == "unsym"
                           else "Legacy m:P/m:Q channels, one-third in balanced conditions"
                           if case.get("fault") == "FX1_2ph" else "Balanced total m:P/m:Q"),
        "step_s": case.get("step_s"), "fault_applied_s": case.get("on_s"),
        "breaker_open_s": case.get("open_s"), "fault_cleared_s": case.get("clear_s"),
        "duration_to_open_s": case.get("fault_duration_s"), "healthy_motor_sides": ",".join(map(str, case.get("healthy", []))),
        "shed_static_mw": case.get("shed_static_mw"),
        "motor_actions": json.dumps(case.get("motor_actions", []), ensure_ascii=False),
        "torque_actions": json.dumps(case.get("torque_actions", {}), ensure_ascii=False),
        "native_index": relative(index), "native_waveform": relative(path) if path else None,
        "ComLdf_rc": ldf.get("rc"), "ComInc_rc": inc.get("rc"), "ComSim_rc": sim.get("rc"),
        "ComLdf_warning_count": ldf.get("warning_count"), "ComInc_warning_count": inc.get("warning_count"),
        "ComSim_warning_count": sim.get("warning_count"),
        "native_warnings": " | ".join(f"{cmd['command']} {' '.join(warning.split())}"
                                     for cmd in native for warning in cmd.get("warnings", [])),
        "native_errors": " | ".join(" ".join(error.split()) for error in sim.get("errors", [])),
        "reported_error": case.get("error"), "result_read_error": case.get("result_error"),
    }
    rows = load_wave(path) if path else []
    if rows and any(next_row["time_s"] < row["time_s"] for row, next_row in zip(rows, rows[1:])):
        raise ValueError(f"Time decreases in {path}")
    end = rows[-1]["time_s"] if rows else case.get("end_s")
    derived["actual_end_s"] = end
    if sim and (sim.get("rc") != 0 or sim.get("errors")):
        derived["status"] = "native RMS interrupted"
    elif case.get("error") or case.get("result_error"):
        derived["status"] = "case or result error"
    elif not rows or sim.get("rc") != 0 or end < 8 - case.get("step_s", 0) - 1e-8:
        derived["status"] = "missing or incomplete native result"
    else:
        derived["status"] = "native RMS complete"
    if derived["status"] != "native RMS complete":
        return derived, rows

    healthy = case["healthy"]
    off = case["open_s"]
    post = [row for row in rows if row["time_s"] >= off]
    tail = [row for row in rows if row["time_s"] >= end - 0.5]
    at_open = min(rows, key=lambda row: abs(row["time_s"] - off))
    duration = {}
    for side in healthy:
        voltage = f"L{side}_voltage_pu"
        relay = f"LF{side}"
        derived[f"L{side}_low_voltage_max_s"] = longest_duration(post, lambda row: row[voltage] < LOW_VOLTAGE_PU)
        duration[relay] = longest_duration(
            post, lambda row: row[voltage] < LOW_VOLTAGE_PU and row[f"{relay}_current_ka"] >= CURRENT_PICKUP_KA[relay]
        )
        derived[f"motor{side}_speed_at_open_pu"] = at_open[f"motor{side}_speed_pu"]
        derived[f"motor{side}_min_tail_speed_pu"] = min(row[f"motor{side}_speed_pu"] for row in tail)
        derived[f"motor{side}_tail_active_mw"] = metric(tail, f"motor{side}_active_mw", max)
    if 2 in healthy and "BC10_current_ka" in rows[0]:
        duration["BC10"] = longest_duration(
            post, lambda row: row["L2_voltage_pu"] < LOW_VOLTAGE_PU
            and row["BC10_current_ka"] >= CURRENT_PICKUP_KA["BC10"]
        )
    for relay, hold in duration.items():
        derived[f"{relay}_joint_low_voltage_pickup_max_s"] = hold
    trip = max(row["ESS2_trip"] for row in rows)
    relay_gate = trip == 0 and all(hold < RELAY_HOLD_S for hold in duration.values())
    min_speed = min(derived[f"motor{side}_min_tail_speed_pu"] for side in healthy)
    derived.update({
        "pcs_trip": trip, "original_protection_gate_pass": relay_gate,
        "minimum_healthy_motor_tail_speed_pu": min_speed,
        "study_gate_pass": relay_gate and min_speed >= MIN_RECOVERED_SPEED_PU,
        "healthy_bus_max_post_clear_pu": max(row[f"L{side}_voltage_pu"] for row in post for side in healthy),
        "healthy_bus_min_tail_pu": min(row[f"L{side}_voltage_pu"] for row in tail for side in healthy),
        "pcs_current_actual_basis": "max phase" if case["fault"].endswith("2ph") else "positive sequence",
        "pcs_actual_peak_post_clear_pu": metric(post, ACTUAL_FIELD, max),
        "pcs_requested_peak_post_clear_pu": metric(post, REQUEST_FIELD, max),
        "pcs_actual_min_tail_pu": metric(tail, ACTUAL_FIELD, min),
        "pcs_actual_max_tail_pu": metric(tail, ACTUAL_FIELD, max),
        "pcs_requested_max_tail_pu": metric(tail, REQUEST_FIELD, max),
        "pcs_active_min_post_clear_mw": metric(post, ACTIVE_FIELD, min),
        "pcs_active_max_post_clear_mw": metric(post, ACTIVE_FIELD, max),
        "pcs_active_min_tail_mw": metric(tail, ACTIVE_FIELD, min),
        "pcs_active_max_tail_mw": metric(tail, ACTIVE_FIELD, max),
        "pcs_reactive_min_tail_mvar": metric(tail, REACTIVE_FIELD, min),
        "pcs_reactive_max_tail_mvar": metric(tail, REACTIVE_FIELD, max),
    })
    recorded = case.get("metrics", {}).get("passes_study_gate")
    if recorded is not None and recorded != derived["study_gate_pass"]:
        raise ValueError(f"Recomputed gate differs from native screening in {case['case']}")
    return derived, rows


def write_screen(path, rows):
    fields = list(dict.fromkeys(field for row in rows for field in row))
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fields)
        writer.writeheader()
        writer.writerows(rows)


def caption(case):
    trials = {"base": "1 s inertia, no unloading", "highJ": "3 s inertia",
              "mdm15": "15% torque during fault", "mdm15syncpost": "15% torque after opening"}
    trial = trials.get(case["profile"], case["profile"])
    fault = {"FX1_3ph": "FX1 3-phase", "FX1_2ph": "FX1 2-phase", "LF2_3ph": "LF2 3-phase"}.get(
        case["fault"], case["fault"]
    )
    state = {"I01_ES2": "tie closed", "Iopen_ES2": "tie open"}.get(case["state"], case["state"])
    return f"{case['mode']}  {fault}  {trial}  ({state})"


def plot(path, cases):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D

    palette = ["#283C64", "#2A8278", "#BB542B", "#674A96", "#B48125", "#3681A6"]
    fig, axes = plt.subplots(3, 1, figsize=(11, 8.1), sharex=True)
    fig.subplots_adjust(left=0.13, right=0.96, top=0.77, bottom=0.09, hspace=0.13)
    fig.suptitle("S7 single-source fault clearing and motor reacceleration", x=0.13, y=0.972, ha="left",
                 fontsize=16, fontweight="semibold", color="#182840")
    fig.text(0.13, 0.925, "Native PowerFactory RMS  |  Vertical lines mark breaker opening by case",
             ha="left", color="#46566D", fontsize=9.5)
    series = [("motor1_speed_pu", "motor2_speed_pu"), ("L1_voltage_pu", "L2_voltage_pu"),
              (ACTUAL_FIELD, REQUEST_FIELD)]
    labels = ["Rotor speed [p.u.]", "10 kV bus voltage [p.u.]", "ESS2 current [p.u.]"]
    handles = []
    for i, (case, points) in enumerate(cases):
        color = palette[i % len(palette)]
        handles.append(Line2D([], [], color=color, lw=2.1, label=caption(case)))
        times = [row["time_s"] for row in points]
        for ax, (first, second) in zip(axes, series):
            ax.axvline(case["breaker_open_s"], lw=0.85, color=color, alpha=0.36, zorder=0)
            for field, style in ((first, "-"), (second, "--")):
                if field in points[0]:
                    ax.plot(times, [row[field] for row in points], style, lw=1.55, color=color)
    fig.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.12, 0.898), ncol=2,
               frameon=False, fontsize=9, handlelength=1.8, columnspacing=1.4)
    styles = [Line2D([], [], color="#46566D", lw=1.4, label="Section I or actual current"),
              Line2D([], [], color="#46566D", lw=1.4, linestyle="--", label="Section II or requested current")]
    fig.legend(handles=styles, loc="upper left", bbox_to_anchor=(0.12, 0.81), ncol=2, frameon=False, fontsize=8)
    for ax, label in zip(axes, labels):
        ax.set_ylabel(label, fontsize=10)
        ax.grid(axis="y", color="#D7DFE8", lw=0.6, zorder=0)
        ax.spines[["top", "right"]].set_visible(False)
        ax.spines[["left", "bottom"]].set_color("#8A96A6")
        ax.tick_params(colors="#40516A", labelsize=9)
    for ax, level in ((axes[0], MIN_RECOVERED_SPEED_PU), (axes[1], LOW_VOLTAGE_PU),
                      (axes[2], CONTINUOUS_CURRENT_PU), (axes[2], FAULT_CURRENT_PU)):
        ax.axhline(level, color="#8492A4", lw=0.85, linestyle=":", zorder=0)
    axes[-1].set_xlabel("RMS time [s]")
    axes[-1].set_xlim(0, max(points[-1]["time_s"] for _, points in cases))
    fig.savefig(path, dpi=210)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native_indices", nargs="+", type=Path, help="One or more original native.json files")
    parser.add_argument("--case", action="append", help="Exact case ID to plot, in displayed order (repeatable)")
    args = parser.parse_args()
    summaries = []
    eligible = {}
    for source in args.native_indices:
        index = source.resolve()
        report = json.loads(index.read_text(encoding="utf-8-sig"))
        for case in report["cases"]:
            summary, rows = summarized(index, case)
            summaries.append(summary)
            if summary["status"] == "native RMS complete":
                eligible[case["case"]] = (summary, rows)
    if not summaries:
        parser.error("no case entries in native indices")
    write_screen(HERE / "s7_native_screen.csv", summaries)
    selected = args.case or [
        key for key, (summary, _) in eligible.items()
        if summary["mode"] == "B1" and summary["fault"] == "FX1_3ph" and summary["profile"] in ("base", "highJ")
    ][:2]
    if not selected and eligible:
        selected = [next(iter(eligible))]
    if len(selected) > 6:
        parser.error("select at most six cases per comparison figure")
    unknown = [key for key in selected if key not in eligible]
    if unknown:
        parser.error(f"selected cases have no completed native trace: {', '.join(unknown)}")
    if selected:
        plot(HERE / "s7_native_waveforms.png", [eligible[key] for key in selected])
    print(f"Read {len(summaries)} native records, including {len(eligible)} distinct completed cases.")


if __name__ == "__main__":
    main()
