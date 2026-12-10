"""Plot two of the four measured ports for the documented four-bank scenario."""
import csv
import gzip
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

here = Path(__file__).resolve().parent
cases = {
    "M19_h443_actual_switches": ("0%", "#a03b30"),
    "T4-M19_min_all_r06": ("6%", "#166c75"),
    "T4-M19_min_all_r12": ("12%", "#604d9a"),
}
ports = {"LOAD10_I": "10 kV · 负荷站Ⅰ段", "NEW35": "35 kV · 新能源站"}
data = {(port, case): ([], []) for port in ports for case in cases}
with gzip.open(here/"curves.csv.gz","rt",encoding="utf-8-sig",newline="") as f:
    for row in csv.DictReader(f):
        key = row["site"], row["case"]
        if key in data:
            data[key][0].append(float(row["h"]))
            data[key][1].append(float(row["z_ohm"]))
plt.rcParams["font.family"] = ["Microsoft YaHei", "DejaVu Sans"]
fig, axes = plt.subplots(2,1,figsize=(9.1,6.6),sharex=True,layout="constrained")
for ax, (port,title) in zip(axes,ports.items()):
    for case,(label,color) in cases.items():
        ax.plot(*data[port,case],label=label,c=color,lw=1.7)
    for h in (5,7,11,13):
        ax.axvline(h,c="#c3c8ca",lw=0.7,ls="--",zorder=0)
    ax.set_xlim(1,35)
    ax.set_ylim(bottom=0)
    ax.set_ylabel("驱动点阻抗幅值 (Ω)")
    ax.set_title(title,loc="left",fontsize=12)
    ax.grid(axis="y",linestyle=":",alpha=0.4)
axes[0].legend(title="串联电抗率",frameon=False,ncol=3,loc="upper left")
axes[-1].set_xlabel("频率 / 50 Hz")
fig.suptitle("T4-M19 四组电容投入时的母线阻抗",x=0.10,ha="left",fontsize=16)
fig.savefig(here/"M19_四组电容_阻抗频扫.png",dpi=180)
