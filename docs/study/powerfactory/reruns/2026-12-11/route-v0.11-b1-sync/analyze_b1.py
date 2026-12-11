"""Quantify recovery and compare the linearized B1 loop with native RMS."""

import argparse
import json
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.signal import find_peaks

from run_b1_rms import BASELINE, CASES, FAULT_OFF, FAULT_ON, HERE, KV, SB, write_json
from study_io import read_csv


CHANNELS = (
    "time_s", "voltage_pu", "current_ka", "active_mw", "frequency_hz", "trip",
    "angle_rad", "filtered_active_pu", "damping_filter_pu",
)
F_BAND, P_BAND, ANGLE_BAND = 0.5, 0.02 * SB, 2.0
MIN_HOLD = 0.5
I_BASE = SB / (math.sqrt(3) * KV)
STYLES = (
    ("H = 2 s, Tp = 20 ms", "#b34432"),
    ("H = 0.5 s, Tp = 20 ms", "#3568a1"),
    ("H = 2 s, Tp = 10 ms", "#087c68"),
)


def values(path, mode=None, scenario=None):
    rows = read_csv(path)
    if mode is not None:
        rows = [row for row in rows if (row["mode"], row["scenario"]) == (mode, scenario)]
    columns = {name: np.array([float(row[name]) for row in rows]) for name in CHANNELS if name in rows[0]}
    assert np.all(np.diff(columns["time_s"]) >= -1e-9)
    if "angle_rad" in columns:
        angle = np.unwrap(columns["angle_rad"])
        columns["angle_deg"] = np.rad2deg(angle - np.median(angle[columns["time_s"] < 0.45]))
    return columns


def signed_range(x):
    return [float(np.min(x)), float(np.max(x))]


def recovery_time(time, within):
    post = time >= FAULT_OFF
    outside = np.flatnonzero(post & ~within)
    first = int(outside[-1] + 1) if len(outside) else int(np.flatnonzero(post)[0])
    if first >= len(time) or time[-1] - time[first] < MIN_HOLD:
        return None
    return float(time[first] - FAULT_OFF)


def fault_metrics(data):
    t, v, i, p, f, trip = [data[name] for name in CHANNELS[:6]]
    dt = float(np.median(np.diff(t)))
    pre_p = float(np.median(p[(t >= 0.1) & (t < 0.45)]))
    fp_inside = (abs(f - 50.0) <= F_BAND) & (abs(p - pre_p) <= P_BAND)
    zero_v = v <= 1e-4
    assert np.any(zero_v) and not np.any(zero_v & ((t < FAULT_ON - 2 * dt) | (t > FAULT_OFF + 2 * dt)))
    assert t[zero_v][0] <= FAULT_ON + 2 * dt and t[zero_v][-1] >= FAULT_OFF - 2 * dt
    during_fault = (t >= FAULT_ON + 0.01) & (t <= FAULT_OFF - 0.01)
    assert np.all(zero_v[during_fault])
    plateau = signed_range(i[during_fault])
    assert all(abs(amp / (1.5 * I_BASE) - 1) < 0.005 for amp in plateau)
    assert np.max(trip) == 0.0
    assert np.min(v[t >= FAULT_OFF + 0.01]) > 0.85
    tail = t >= 8.0
    result = {
        "prefault_active_mw": pre_p,
        "zero_voltage_sample_span_s": signed_range(t[zero_v]),
        "fault_voltage_max_pu": float(np.max(v[during_fault])),
        "fault_current_ka": plateau,
        "trip_signal_max": float(np.max(trip)),
        "frequency_and_active_recovery_after_clear_s": recovery_time(t, fp_inside),
        "tail_8_to_10s_frequency_hz": signed_range(f[tail]),
        "tail_8_to_10s_active_mw": signed_range(p[tail]),
        "tail_8_to_10s_at_steady_current_limit_fraction": float(np.mean(i[tail] >= 0.999 * I_BASE)),
        "last_sample": {name: float(data[name][-1]) for name in CHANNELS if name in data},
    }
    if "angle_deg" in data:
        angle = data["angle_deg"]
        result.update(
            frequency_active_and_angle_recovery_after_clear_s=recovery_time(
                t, fp_inside & (abs(angle) <= ANGLE_BAND)
            ),
            angle_just_before_clear_deg=float(angle[t < FAULT_OFF][-1]),
            postclear_angle_deg=signed_range(angle[t >= FAULT_OFF]),
            tail_8_to_10s_angle_deg=signed_range(angle[tail]),
        )
    return result


def compare_baseline(data, old_name, old_scenario):
    old = values(BASELINE / old_name, "B1", old_scenario)
    assert len(old["time_s"]) == len(data["time_s"])
    differences = {
        k: float(np.max(abs(old[k] - data[k]))) for k in CHANNELS[:6]
    }
    assert max(differences.values()) < 1e-5, differences
    return differences


def dominant_mode(matrix):
    poles = sorted(np.linalg.eigvals(matrix), key=lambda x: (x.real, x.imag), reverse=True)
    mode = next(pole for pole in poles if pole.imag > 0)
    return {
        "poles_re_im_per_s": [[float(pole.real), float(pole.imag)] for pole in poles],
        "dominant_oscillation_rate_per_s": float(mode.real),
        "dominant_oscillation_frequency_hz": float(mode.imag / (2 * np.pi)),
    }


def eigenanalysis(p, native_p_theta):
    # Near the load-flow point, neither current nor speed is clipped, and D1=0.
    # The plotted phase is relative to the synchronous external-grid reference.
    z_grid = 0.001 + 0.025j

    def terminal_pq(angle, emf):
        current = (emf * np.exp(1j * angle) - 1.0) / (z_grid + 1j * p["xl"])
        terminal_voltage = 1.0 + z_grid * current
        return terminal_voltage * current.conjugate()

    theta, emf = p["th0"], p["e0"]
    at_base = terminal_pq(theta, emf)
    assert abs(at_base - complex(p["p0"], p["q0"])) < 1e-5
    epsilon = 1e-6
    angle_slope = (terminal_pq(theta + epsilon, emf) - terminal_pq(theta - epsilon, emf)) / (2 * epsilon)
    emf_slope = (terminal_pq(theta, emf + epsilon) - terminal_pq(theta, emf - epsilon)) / (2 * epsilon)
    assert abs(p["D1"]) < 1e-12
    h2, d2, wd = 2 * p["H"], p["D2"], p["wd"]
    tau_p, tau_q, mq = p["Tp"], p["Tq"], p["mq"]
    d0, omega0 = 1 / p["mp"], 2 * np.pi * p["fn"]
    a = np.array([
        [0, omega0, 0, 0, 0],
        [0, -(d0 + d2) / h2, d2 / h2, -1 / h2, 0],
        [0, wd, -wd, 0, 0],
        [angle_slope.real / tau_p, 0, 0, -1 / tau_p, -mq * emf_slope.real / tau_p],
        [angle_slope.imag / tau_q, 0, 0, 0, (-1 - mq * emf_slope.imag) / tau_q],
    ])
    with_native_p_theta = a.copy()
    with_native_p_theta[3, 0] = native_p_theta / tau_p
    return {
        "p_theta_pu_per_rad": float(angle_slope.real),
        "q_theta_pu_per_rad": float(angle_slope.imag),
        "p_emf_pu_per_pu": float(emf_slope.real),
        "q_emf_pu_per_pu": float(emf_slope.imag),
        "state_order": ["angle_rad", "delta_speed_pu", "damping_filter_pu", "filtered_p_pu", "filtered_q_pu"],
        "state_matrix_per_s": a.tolist(),
        **dominant_mode(a),
        "with_native_p_theta": dominant_mode(with_native_p_theta),
    }


def native_small_step(data):
    t = data["time_s"]
    f = data["frequency_hz"] - 50.0
    # Fit positive maxima of the same channel in the three live RMS cases.
    # The amplitude threshold rejects late solver noise in the decaying cases.
    maxima, _ = find_peaks(f, height=1e-6)
    maxima = maxima[(t[maxima] >= 0.60) & (t[maxima] <= 2.0)]
    assert len(maxima) >= 3
    peak_t, peak_f = t[maxima], f[maxima]
    slope, intercept = np.polyfit(peak_t, np.log(peak_f), 1)
    max_i = float(np.max(data["current_ka"]) / I_BASE)
    assert max_i < 0.9 and np.min(data["voltage_pu"]) > 0.85 and np.max(data["trip"]) == 0.0
    # The intercept accounts for the shifted operating point after load connection.
    fit_window = (t >= 0.60) & (t <= 2.0)
    angle = data["angle_rad"][fit_window]
    active = data["active_mw"][fit_window] / SB
    p_theta, p_intercept = np.polyfit(angle, active, 1)
    r_squared = 1 - np.sum((active - (p_theta * angle + p_intercept)) ** 2) / np.sum(
        (active - np.mean(active)) ** 2
    )
    return {
        "positive_frequency_peaks_time_s": peak_t.tolist(),
        "positive_frequency_peaks_amplitude_hz": peak_f.tolist(),
        "fitted_rate_per_s": float(slope),
        "fit_log_amplitude_intercept": float(intercept),
        "median_frequency_hz": float(1 / np.median(np.diff(peak_t))),
        "maximum_current_pu": max_i,
        "measured_p_theta_pu_per_rad": float(p_theta),
        "p_theta_fit_r_squared": float(r_squared),
    }


def figure_fault(data, output):
    keys = ("voltage_pu", "current_ka", "frequency_hz", "active_mw", "angle_deg")
    labels = ("Terminal voltage (pu)", "PCS current (kA)", "B1 frequency (Hz)",
              "Active power (MW)", "VSM angle change (°)")
    cases = ("fault_h2_20ms", "fault_h05_20ms", "fault_h2_10ms")
    fig, axes = plt.subplots(5, 2, figsize=(11.0, 9.0), sharex="col",
                             gridspec_kw={"width_ratios": [1.55, 1]})
    fig.subplots_adjust(left=0.12, right=0.975, bottom=0.08, top=0.88, hspace=0.20, wspace=0.21)
    fig.suptitle("B1  |  PowerFactory native RMS", fontweight="bold", x=0.12, y=0.98, ha="left")
    handles = []
    for row, (key, label) in enumerate(zip(keys, labels)):
        for col, ax in enumerate(axes[row]):
            ax.axvspan(FAULT_ON, FAULT_OFF, color="#e7e8eb", zorder=0)
            ax.axvline(FAULT_OFF, color="#555f68", lw=0.8, ls=":")
            for case, (style, color) in zip(cases, STYLES):
                line, = ax.plot(data[case]["time_s"], data[case][key], label=style, color=color,
                                lw=1.15, alpha=0.86)
                if row == col == 0:
                    handles.append(line)
            ax.grid(axis="y", color="#b9c1c6", alpha=0.35)
            ax.spines[["top", "right"]].set_visible(False)
        axes[row, 0].set_ylabel(label)
    axes[0, 0].set_title("Full 1.5 s zero-voltage fault and recovery", loc="left", fontsize=11)
    axes[0, 1].set_title("Fault clearing at t = 2.0 s", loc="left", fontsize=11)
    for ax, span in zip(axes[-1], ((0, 10), (1.85, 4.0))):
        ax.set(xlabel="Time (s)", xlim=span)
    fig.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.108, 0.953), ncol=3, frameon=False)
    fig.savefig(output / "fault_comparison.png", dpi=175)
    plt.close(fig)


def figure_small_step(data, fit, output):
    fig, axes = plt.subplots(1, 2, figsize=(10.6, 3.8), constrained_layout=True)
    cases = ("step_h2_20ms", "step_h05_20ms", "step_h2_10ms")
    for case, (label, color) in zip(cases, STYLES):
        t = data[case]["time_s"]
        f_mhz = 1000 * (data[case]["frequency_hz"] - 50.0)
        axes[0].plot(t, f_mhz, color=color, lw=1.05, label=label)
        peak_t = np.array(fit[case]["positive_frequency_peaks_time_s"])
        peak_f = np.array(fit[case]["positive_frequency_peaks_amplitude_hz"])
        axes[1].scatter(peak_t, peak_f * 1000, color=color, s=15)
        fit_log_y = fit[case]["fit_log_amplitude_intercept"] + fit[case]["fitted_rate_per_s"] * peak_t
        axes[1].plot(peak_t, np.exp(fit_log_y) * 1000, color=color, lw=1.1)
    axes[0].set(xlabel="Time (s)", ylabel="Frequency deviation (mHz)", xlim=(0.48, 2.0),
                title="Native 1.008 MW connected load step")
    axes[1].set(xlabel="Time (s)", ylabel="Positive peak amplitude (mHz)", yscale="log",
                title="Small-signal frequency envelope")
    axes[1].set_yticks([0.1, 0.2, 0.5, 1, 2], labels=["0.1", "0.2", "0.5", "1.0", "2.0"])
    for ax in axes:
        ax.grid(axis="y", color="#b9c1c6", alpha=0.4)
        ax.spines[["top", "right"]].set_visible(False)
    axes[0].legend(loc="upper left", frameon=False, fontsize=8)
    fig.savefig(output / "small_disturbance.png", dpi=175)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    output = args.output.resolve()
    audit = json.loads((output / "native_audit.json").read_text(encoding="utf-8"))
    entries = {item["case"]: item for item in audit["cases"]}
    assert set(entries) == set(CASES)
    data, faults, fits, poles = {}, {}, {}, {}
    for case_id, (h, tau_p, dt, kind) in CASES.items():
        entry = entries[case_id]
        assert "error" not in entry and all(c["rc"] == 0 and not c["errors"] for c in entry["native_commands"])
        params = entry["initial"]["controller_parameters"]
        assert math.isclose(params["H"], h, rel_tol=1e-6)
        assert math.isclose(params["Tp"], tau_p, rel_tol=1e-6)
        assert math.isclose(entry["integration"]["step_s"], dt, rel_tol=1e-6)
        data[case_id] = values(output / f"{case_id}.csv")
        assert len(data[case_id]["time_s"]) == entry["rows"]
        if kind == "fault":
            faults[case_id] = fault_metrics(data[case_id])
        else:
            fits[case_id] = native_small_step(data[case_id])
            poles[case_id] = eigenanalysis(params, fits[case_id]["measured_p_theta_pu_per_rad"])
    compared = {
        "fault_h2_20ms": compare_baseline(data["fault_h2_20ms"], "native_bench_traces.csv", "cleared_fault"),
        "fault_h05_20ms": compare_baseline(
            data["fault_h05_20ms"], "native_bench_traces_sensitivity.csv", "cleared_fault_h05"
        ),
    }
    fixed_times = {
        case_id: row["frequency_active_and_angle_recovery_after_clear_s"]
        for case_id, row in faults.items()
    }
    assert fixed_times["fault_h2_20ms"] is None and fixed_times["fault_h05_20ms"] is not None
    assert fixed_times["fault_h2_10ms"] is not None and fixed_times["fault_h2_10ms_dt05"] is not None
    convergence = abs(fixed_times["fault_h2_10ms"] - fixed_times["fault_h2_10ms_dt05"])
    assert convergence < 0.05
    for case_id in fits:
        expected = 1 if case_id == "step_h2_20ms" else -1
        measured = fits[case_id]
        predicted = poles[case_id]["with_native_p_theta"]
        assert measured["p_theta_fit_r_squared"] > 0.99
        assert measured["fitted_rate_per_s"] * expected > 0
        assert poles[case_id]["dominant_oscillation_rate_per_s"] * expected > 0
        assert abs(predicted["dominant_oscillation_rate_per_s"] - measured["fitted_rate_per_s"]) < 0.05
        assert abs(predicted["dominant_oscillation_frequency_hz"] - measured["median_frequency_hz"]) < 0.05
    write_json(output / "b1_metrics.json", {
        "criteria": {
            "frequency_band_hz_around_50": F_BAND, "active_band_mw_around_prefault": P_BAND,
            "angle_band_deg_around_prefault_unwrapped": ANGLE_BAND, "minimum_hold_s": MIN_HOLD,
            "one_pu_current_ka": I_BASE,
        },
        "fault_cases": faults,
        "baseline_sample_max_absolute_differences": compared,
        "fixed_step_size_resettling_difference_s": convergence,
        "small_step_native": fits,
        "small_step_linearization": poles,
    })
    figure_fault(data, output)
    figure_small_step(data, fits, output)
    print(f"RMS synchronism after fault clearing (s): {fixed_times}")
    print(f"Native small-step rates (/s): " +
          str({name: row["fitted_rate_per_s"] for name, row in fits.items()}))


if __name__ == "__main__":
    main()
