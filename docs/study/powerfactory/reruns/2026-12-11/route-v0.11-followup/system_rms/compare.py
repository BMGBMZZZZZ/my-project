"""Make the T4 A1/B1 system comparison against the native RMS records."""

import argparse
import json
from pathlib import Path
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from native_support import read_csv, write_csv, write_json
from run_t4 import PCS, SITES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE)
    out = parser.parse_args().output.resolve()
    cases = ("s007", "planned", "unplanned")
    modes = ("A1", "B1")
    results = []
    fig, axes = plt.subplots(2, 3, figsize=(11, 5.8), sharex="col", constrained_layout=True)
    for j, (case, title) in enumerate(zip(cases, ("S007 loss of BESS A", "Planned separation", "Unplanned separation"))):
        for mode, color in zip(modes, ("#bd563c", "#087c68")):
            name = f"{case}_{mode}"
            proof = json.loads((out / f"{name}.json").read_text(encoding="utf-8"))
            assert "error" not in proof and all(c["rc"] == 0 and not c["errors"] for c in proof["native_commands"])
            r = proof["metrics"]
            records = read_csv(out / f"{name}.csv")
            time = np.array([float(row["time_s"]) for row in records])
            live = PCS[1:] if case == "s007" else PCS
            f = np.column_stack([[float(row[device + "_frequency_hz"]) for row in records] for device in live])
            volt = np.column_stack([[float(row[site + "_u_pu"]) for row in records] for site in SITES])
            axes[0, j].plot(time, np.mean(f, axis=1) - 50, color=color, label=mode, lw=1.5)
            axes[1, j].plot(time, np.min(volt, axis=1), color=color, label=mode, lw=1.4)
            # The BESS low-voltage terminals in the handover are rated 0.69 kV.
            tail = [row for row in records if float(row["time_s"]) >= float(records[-1]["time_s"]) - 0.5]
            tails = [3 ** 0.5 * 0.69 * float(row[device + "_u_pu"]) * float(row[device + "_current_ka"])
                     for row in tail for device in live]
            results.append({"case": case, "mode": mode, "peak_abs_frequency_deviation_hz": r["max_frequency_abs_deviation_hz"],
                            "station_min_u_pu": r["all_station_voltage_min_pu"],
                            "voltage_09_recovery_s": r["voltage_recovery_above_09_s"],
                            "frequency_05_recovery_s": r["frequency_recovery_band_05_s"],
                            "tail_frequency_hz_min": r["tail_frequency_hz"][0],
                            "tail_frequency_hz_max": r["tail_frequency_hz"][1],
                            "tail_peak_accepted_pcs_mva": float(max(tails)),
                            "uncommanded_pcs_trips": int(sum(r["pcs_trips"][k] > 0.5 for k in live)),
                            "maximum_sampled_rocof_hz_s": r["max_sampled_rocof_hz_per_s"]})
        axes[0, j].set_title(title, fontsize=10)
        axes[0, j].axhline(0.5, ls=":", color="#66666a", lw=0.7)
        axes[0, j].axhline(-0.5, ls=":", color="#66666a", lw=0.7)
        axes[1, j].axhline(0.9, ls=":", color="#66666a", lw=0.7)
        for axis in axes[:, j]:
            axis.axvline(0.5, ls="--", color="#343941", lw=0.8)
            axis.grid(axis="y", alpha=0.2)
            axis.spines[["top", "right"]].set_visible(False)
        axes[1, j].set_xlabel("Time (s)")
    axes[0, 0].set_ylabel("Mean live PCS frequency deviation (Hz)")
    axes[1, 0].set_ylabel("Minimum station bus voltage (pu)")
    axes[0, 0].legend(loc="lower right", frameon=False)
    fig.savefig(out / "system_comparison.png", dpi=175)
    write_csv(out / "system_comparison.csv", results)
    b1, a1 = (next(row for row in results if row["case"] == "unplanned" and row["mode"] == mode)
              for mode in ("B1", "A1"))
    reduction = 100 * (1 - b1["peak_abs_frequency_deviation_hz"] / a1["peak_abs_frequency_deviation_hz"])
    write_json(out / "system_comparison.json", {"cases": results, "B1_unplanned_peak_reduction_pct": reduction})
    print(f"Native T4 system comparison: {len(results)} cases; B1 peak change {reduction:.2f} %", flush=True)


if __name__ == "__main__":
    main()
