"""Recalculate installation-point U2 solely from the ten archived S7 waveforms."""
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUTPUTS = HERE.parents[1] / "route-v0.4-native/outputs"
AUDIT = OUTPUTS / "tr4_refinement_20261212/audit/S7_64组更新分类与观察时长.csv"
AMENDMENT = OUTPUTS / "tr4_refinement_20261212/s7_followup/S7_两组分类修订.csv"
ORIGINAL = OUTPUTS / "tr4_final_validation_20261211/s7_f2_resistance"
GATE = 0.06
WINDOW = 0.2


def listed_cases():
    """Apply the archived two revisions before selecting the 6 + 4 population."""
    with AMENDMENT.open(encoding="utf-8-sig", newline="") as source:
        revisions = {(r["fault"], r["relay"], float(r["resistance_ohm"])): (i, r)
                     for i, r in enumerate(csv.DictReader(source), 2)}
    with AUDIT.open(encoding="utf-8-sig", newline="") as source:
        for line, row in enumerate(csv.DictReader(source), 2):
            key = row["fault"], row["relay"], float(row["resistance_ohm"])
            if key in revisions:
                rev_line, revised = revisions[key]
                status = revised["revised_class"]
                log, = (AMENDMENT.parent / "results").glob("*/" + Path(row["source_log"]).name)
                ref = f"{AMENDMENT.relative_to(OUTPUTS).as_posix()}:{rev_line}"
            else:
                status = row["final_class"]
                rel = Path(row["source_log"])
                log = (OUTPUTS if rel.parts[0].startswith("tr4_") else ORIGINAL) / rel
                ref = ""
            if status not in ("晚于2s分位_窗口内恢复", "未分位_未出现欠压许可"):
                continue
            data = json.loads(log.read_text(encoding="utf-8-sig"))
            wave = log.parent / data["trace"]
            yield dict(fault=key[0], relay=key[1], resistance=key[2], status=status,
                       log=log, wave=wave, fault_time=data["fault_readback"]["time_s"],
                       observe=data["last_s"] - data["fault_readback"]["time_s"],
                       manifest=f"{AUDIT.relative_to(OUTPUTS).as_posix()}:{line}", revision=ref)


def sequence_roots(row, relay):
    # Line-line RMS base is 100 V; sequence phase base is 100/sqrt(3) V.
    x, y, z = [(float(row[f"{relay}_Ull_{phase}_secondary_V"]) / 100.0) ** 2 for phase in "ABC"]
    squared_sum = (x + y + z) / 3
    product = math.sqrt(((x - y) ** 2 + (y - z) ** 2 + (z - x) ** 2) / 18)
    disc = squared_sum ** 2 - 4 * product ** 2
    if disc < -1e-10:
        raise ValueError("Recorded line voltages do not form a phasor triangle")
    larger = math.sqrt((squared_sum + math.sqrt(max(0, disc))) / 2)
    return larger, product / larger if larger else 0.0


def extract(case):
    trace, relay = case["wave"], case["relay"]
    measurements = []
    bus = "L1" if relay == "BC10" else "L2"
    with gzip.open(trace, "rt", encoding="utf-8-sig", newline="") as source:
        for line, row in enumerate(csv.DictReader(source), 2):
            elapsed = float(row["time_s"]) - case["fault_time"]
            if elapsed < -1e-9 or elapsed > WINDOW + 1e-9:
                continue
            larger, smaller = sequence_roots(row, relay)
            bus_positive = float(row["U_" + bus])
            # Use the independent installation-bus positive-sequence channel
            # to resolve the line-voltage magnitude ambiguity at each sample.
            if abs(bus_positive - larger) >= abs(bus_positive - smaller):
                raise ValueError(f"Indeterminate sequence assignment: {trace}, line {line}")
            measurements.append((elapsed, smaller, line, larger, bus_positive))
    if not measurements or abs(measurements[0][0]) > 1e-8 or abs(measurements[-1][0]-WINDOW) > 1e-8:
        raise ValueError(f"Window incomplete: {trace}")
    maximum = max(measurements, key=lambda v: v[1])
    first = next((v for v in measurements if v[1] >= GATE), None)
    return {"故障": case["fault"], "保护": relay, "安装母线": bus, "电阻_Ω": case["resistance"],
            "原结果": case["status"], "原观察_s": round(case["observe"], 6),
            "U2最大_pu": f"{maximum[1]:.9f}", "最大值时刻_s": f"{maximum[0]:.9f}",
            "首次达门_s": "" if first is None else f"{first[0]:.9f}",
            "窗内达门": "是" if first else "否", "样本数": len(measurements),
            "最小正负序幅值间距_pu": f"{min(v[3]-v[1] for v in measurements):.9f}",
            "最大正序参照偏差_pu": f"{max(abs(v[3]-v[4]) for v in measurements):.9f}",
            "录波_相对outputs": trace.relative_to(OUTPUTS).as_posix(), "峰值行": maximum[2],
            "首次达门行": first[2] if first else "", "窗首行": measurements[0][2],
            "窗末行": measurements[-1][2], "归档清单行": case["manifest"], "修订行": case["revision"],
            "录波_SHA256": hashlib.sha256(trace.read_bytes()).hexdigest()}


if __name__ == "__main__":
    records = [extract(case) for case in listed_cases()]
    if len(records) != 10 or sum(r["原结果"].startswith("未分位") for r in records) != 6:
        raise ValueError("Archive selection differs from the 6 + 4 study population")
    with (HERE / "U2_10组.csv").open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
