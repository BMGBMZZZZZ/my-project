"""Plot comparable native B1 motor reacceleration with 1 s and 3 s inertia settings."""

import csv
import gzip
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
CASES = (
    ("I01_ES2_base_J1_N0_B1_FX1_3ph", "1 s inertia time", "#b34f36"),
    ("I01_ES2_base_J3_N0_B1_FX1_3ph", "3 s inertia time", "#157960"),
)


def main():
    fig, axes = plt.subplots(4, 1, figsize=(8.6, 7.6), sharex=True, constrained_layout=True)
    for case, name, color in CASES:
        with gzip.open(HERE / "traces" / f"{case}.csv.gz", "rt", encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        time = [float(row["time_s"]) for row in rows]
        for axis, channel in zip(axes, ("L1_voltage_pu", "motor1_speed_pu",
                                         "motor2_speed_pu", "LF2_current_ka")):
            axis.plot(time, [float(row[channel]) for row in rows], label=name, color=color, lw=1.2)
    axes[0].axhline(0.42, color="#575d66", ls="--", lw=0.9)
    axes[-1].axhline(0.370, color="#575d66", ls="--", lw=0.9)
    axes[0].legend(frameon=False)
    for axis, caption in zip(axes, ("Section I voltage (pu)", "Motor I speed (pu)",
                                  "Motor II speed (pu)", "Healthy LF II current (kA)")):
        axis.axvspan(0.5, 0.761, color="#8a98a0", alpha=0.16)
        axis.grid(axis="y", alpha=0.18)
        axis.spines[["top", "right"]].set_visible(False)
        axis.set_ylabel(caption)
    fig.suptitle("S7 single BESS  |  FX1 end three-phase fault  |  Native B1 RMS")
    axes[-1].set_xlabel("Time (s)")
    fig.savefig(HERE / "reacceleration_comparison.png", dpi=170)


if __name__ == "__main__":
    main()
