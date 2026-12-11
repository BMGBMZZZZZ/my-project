"""T4-M21 island driving-point impedance at the D4 switched-capacitor states."""

import argparse
import csv
from hashlib import sha256
import gzip
from itertools import product
import json
import os
from pathlib import Path
import sys

os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.signal import find_peaks

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from native_support import WEEK1, load_module, read_csv, write_csv, write_json

CAPS = ("CAP_NEW_I", "CAP_LOAD_I", "CAP_NEW_II", "CAP_LOAD_II")
BOUNDARIES = ("gfm_xv", "open")
RATES = (0.0, 0.06, 0.12)
ORDERS = (3, 5, 7, 11, 13, 17, 19, 23, 25)


def representatives(annual, hourly):
    grouped = {}
    for row in annual:
        state = tuple(int(row[name]) for name in CAPS)
        grouped.setdefault(state, []).append(int(row["hour"]))
    loads = {hour: -sum(float(row[k]) for k in row if k.endswith("_p_mw") and k.startswith(("LOAD", "MOTOR")))
             for hour, row in hourly.items()}
    items = []
    for state, group in sorted(grouped.items()):
        target = np.median([loads[h] for h in group])
        hour = min(group, key=lambda h: (abs(loads[h] - target), h))
        items.append({"hour": hour, "load_mw": loads[hour], "annual_occurrences": len(group),
                      "cap_ids": [name for name, on in zip(CAPS, state) if on]})
    return items


def solve(data, helper, case, h):
    idx, stamp, kv, base = helper.index, helper.stamp, helper.KV, helper.BASE
    y = np.zeros((len(h), len(kv), len(kv)), complex)
    sqrt_h = np.sqrt(h)
    for row in data["line"]:
        i, j = idx(row["from_bus"]), idx(row["to_bus"])
        km, count = float(row["length_km"]), float(row["parallel"])
        z = (sqrt_h * float(row["r_ohm_per_km"]) + 1j * h * float(row["x_ohm_per_km"])) * km / count / (35 ** 2 / base)
        stamp(y, i, j, 1 / z)
        end = 1j * np.pi * 50 * h * float(row["c_nf_per_km"]) * 1e-9 * km * count * (35 ** 2 / base)
        y[:, i, i] += end
        y[:, j, j] += end
    for row in data["transformer"]:
        i, j = idx(row["hv_bus"]), idx(row["lv_bus"])
        r, z = [float(row[key]) * base / (100 * float(row["sn_mva"])) for key in ("ukr_percent", "uk_percent")]
        stamp(y, i, j, 1 / (r * sqrt_h + 1j * np.sqrt(z * z - r * r) * h))
    hour = data["hourly"][case["hour"]]
    for row in data["load"] + data["motor"]:
        motor = "motor_id" in row
        name = row["motor_id"] if motor else row["load_id"]
        p = -float(hour[name + "_p_mw"])
        q = p * (np.tan(np.arccos(float(row["cos_phi"]))) if motor
                 else float(row["q_rated_mvar"]) / float(row["p_rated_mw"]))
        i = idx(row["bus"])
        y[:, i, i] += case["damping"] * (p - 1j * q / h) / base
    for i in (6, 7):
        y[:, i, i] += 1j * h * 2 * np.pi * 50 * 2389.09e-9 * kv[i] ** 2 / base
    if case["boundary"] == "gfm_xv":
        bess = [row for row in data["static_generator"] if row["kind"] == "bess"][:case["pcs_online"]]
        assert len(bess) == case["pcs_online"]
        for row in bess:
            i = idx(row["bus"])
            y[:, i, i] += (float(row["sn_mva"]) / base) / (0.005 * sqrt_h + 1j * 0.10 * h)
    active = {row["cap_id"]: row for row in data["shunt"]}
    for name in case["cap_ids"]:
        row = active[name]
        i = idx(row["bus"])
        xc = base / float(row["q_rated_mvar"]) / (1 - case["series_reactor"])
        xl = xc * case["series_reactor"]
        y[:, i, i] += 1 / (0.002 * xc * sqrt_h + 1j * (h * xl - xc / h))
    rhs = np.broadcast_to(np.eye(len(kv))[:, 4:], (len(h), len(kv), 4))
    voltage = np.linalg.solve(y, rhs)
    residual = float(np.max(np.abs(y @ voltage - rhs)))
    values = np.column_stack([abs(voltage[:, i + 4, i]) * kv[i + 4] ** 2 / base for i in range(4)])
    assert residual < 1e-7 and np.all(np.isfinite(values))
    return values, residual


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    root, out = args.workspace.resolve(), args.output.resolve()
    prior = root / "outputs/tr4_week1/source/verified_route_v02"
    helper = load_module("harmonic_reference", prior / "harmonic/frequency_scan.py")
    hand = root / "TR4_T4_my-project/docs/study/results/pf_handover/T4"
    files = {name: hand / "build" / f"{name}.csv" for name in
             ("line", "transformer", "motor", "load", "static_generator", "shunt")}
    files.update(hourly=hand / "hourly/element_p_y0001.csv", annual=WEEK1 / "d4_cap_rule/annual_strict.csv")
    data = {name: read_csv(path) for name, path in files.items()}
    data["hourly"] = {int(row["hour"]): row for row in data["hourly"]}
    island, = [row for row in read_csv(hand / "modes.csv") if row["mode_id"] == "T4-M21"]
    assert all(int(island[key]) == value for key, value in (
        ("SW_TIE_LOAD_10", 0), ("SW_TIE_LOAD_35", 1), ("SW_TIE_NEW_35", 1),
        ("SW_PCC_MINE_35", 0), ("SW_PCC_NEW_35", 0)))
    operating = representatives(data["annual"], data["hourly"])
    settings = [{**r, "boundary": boundary, "series_reactor": coil, "damping": 0.25, "pcs_online": 4}
                for r, boundary, coil in product(operating, BOUNDARIES, RATES)]
    high = max(operating, key=lambda r: (len(r["cap_ids"]), r["load_mw"]))
    settings.extend({**high, "boundary": boundary, "series_reactor": rate, "damping": damping, "pcs_online": n}
                    for boundary, rate, damping, n in product(BOUNDARIES, RATES, (0.0, 1.0), (3, 4))
                    if boundary == "gfm_xv" or n == 4)
    out.mkdir(parents=True, exist_ok=True)
    h = np.arange(1.0, 50.0001, 0.025)
    peaks, harmonic_orders, verification, curves = [], [], [], {}
    sites = helper.SITES
    with gzip.open(out / "driving_point.csv.gz", "wt", encoding="utf-8-sig", newline="") as text:
        writer = csv.writer(text)
        writer.writerow(("case_id", "harmonic", *[name + "_ohm" for name in sites]))
        for index, case in enumerate(settings, 1):
            case_id = f"I{index:03}"
            z, residual = solve(data, helper, case, h)
            writer.writerows((case_id, round(float(k), 4), *row) for k, row in zip(h, z))
            verification.append({"case_id": case_id, **case, "residual_pu": residual})
            for j, name in enumerate(sites):
                local, _ = find_peaks(z[:, j])
                peaks.extend({"case_id": case_id, "bus": name, "harmonic": float(h[i]), "ohm": z[i, j]}
                             for i in local)
                harmonic_orders.extend({"case_id": case_id, "bus": name, "harmonic": order,
                                        "ohm": np.interp(order, h, z[:, j])} for order in ORDERS)
            if case["hour"] == high["hour"] and case["pcs_online"] == 4 and case["damping"] == 0.25:
                curves[case["boundary"], case["series_reactor"]] = z
    # Refine the displayed high-capacitance case to check the location of the largest peak.
    selected = next(case for case in settings if case["hour"] == high["hour"] and case["boundary"] == "gfm_xv")
    hf = np.arange(1.0, 50.0001, 0.0125)
    z0, _ = solve(data, helper, selected, h)
    z1, residual = solve(data, helper, selected, hf)
    p0 = h[np.argmax(z0, axis=0)]
    p1 = hf[np.argmax(z1, axis=0)]
    assert np.max(abs(p1 - p0)) < 0.051
    write_csv(out / "peaks.csv", peaks)
    write_csv(out / "characteristic_orders.csv", harmonic_orders)
    write_json(out / "verification.json", {
        "mode": "T4-M21", "frequency_hz": [50, 2500], "step_hz": 1.25,
        "representative_operating_points": operating, "cases": verification,
        "input_sha256": {name: sha256(path.read_bytes()).hexdigest() for name, path in files.items()},
        "drive_point_count": len(settings) * len(h) * 4,
        "maximum_equation_residual_pu": max(residual, *(r["residual_pu"] for r in verification)),
        "refined_maximum_peak_order_difference": float(np.max(abs(p0 - p1))),
    })
    fig, axes = plt.subplots(1, 2, figsize=(10.5, 4), sharey=True, constrained_layout=True)
    for ax, boundary in zip(axes, BOUNDARIES):
        for rate, color in zip(RATES, ("#a44128", "#376bac", "#117565")):
            ax.plot(h, curves[boundary, rate][:, 2], color=color, label=f"{rate:.0%} reactor")
        ax.set(xlabel="Harmonic order", title="PCS behind virtual reactance" if boundary == "gfm_xv" else "Open PCS port")
        ax.grid(alpha=0.25)
        ax.legend(frameon=False)
    axes[0].set_ylabel("Load 10 kV I drive-point impedance (ohm)")
    fig.suptitle(f"T4-M21 island  |  Y0001 H{high['hour']:04d}, {len(high['cap_ids'])} capacitor banks")
    fig.savefig(out / "island_impedance.png", dpi=175)
    print(f"{len(operating)} cap states, {len(settings)} island sweeps at 4 buses", flush=True)


if __name__ == "__main__":
    main()
