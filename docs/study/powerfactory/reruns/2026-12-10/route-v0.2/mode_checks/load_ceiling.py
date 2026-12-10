"""Back-calculate the load ceiling implied by each S7 single-PCS fault-current sample set."""
import csv
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
COEFFICIENT = 1.2 * 1.5 / 0.95


def calculate():
    with (HERE.parent / "scheme7/windows.csv").open(encoding="utf-8-sig", newline="") as file:
        windows = list(csv.DictReader(file))
    rows = []
    for row in windows:
        if row["layout"] != "drawing_5_2_7" or row["state"] not in {"I01_ES2", "Iopen_ES2"}:
            continue
        if row["relay"] not in {"LF1", "FX1", "BC10"}:
            continue
        assert row["samples_complete"] == "True"
        reference = float(row["ILmax_A"])
        upper = float(row["upper_A"])
        assert math.isclose(float(row["lower_A"]), COEFFICIENT * reference)
        assert math.isclose(upper, float(row["min_current_A"]) / 1.5)
        ceiling = upper / COEFFICIENT
        rows.append(dict(state=row["state"], relay=row["relay"], formula=row["formula"],
                         fault_sample=row["controlling_sample"], ct_min_fault_A=row["min_current_A"],
                         reference_peak_load_A=reference, pickup_ceiling_A=upper, load_factor=COEFFICIENT,
                         max_load_at_fixed_fault_A=ceiling, reduction_from_reference_A=max(0,reference-ceiling),
                         reduction_from_reference_pct=100*max(0,reference-ceiling)/reference))
    assert len(rows) == 5
    return rows


if __name__ == "__main__":
    rows = calculate()
    with (HERE / "s7_load_ceiling.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
