"""Calculate CT performance needed by a dedicated 35 kV residual differential input."""
from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1] / "tr4_remaining_20261211/t4_earth/native_earth_points.csv"
RESISTANCES = (0., 10., 25., 50., 100., 200., 500., 1000.)
SETTINGS = ((0.0, 0.0), (.05, 0.), (.05, .1), (.05, .5), (.05, 1.), (.05, 2.))
SECURITY = 1.2
SENSITIVITY = 1.5


def usable(row):
    return row["valid"] == "True" and row["warnings"] == "0" and row["errors"] == "0"


def bounds(row, relative):
    residual = float(row["residual_diff_a"])
    relative_error = relative * (float(row["new_residual_a"]) + float(row["load_residual_a"]))
    return residual - relative_error, residual + relative_error


def window(inside, outside, max_rf, relative, offset):
    relevant = [(n, r) for n, r in inside if float(r["rf_ohm"]) <= max_rf]
    outward = max((bounds(r, relative)[1], n) for n, r in outside)
    inward = min((bounds(r, relative)[0], n) for n, r in relevant)
    lower = SECURITY * (outward[0] + 2*offset)
    upper = max(inward[0] - 2*offset, 0.) / SENSITIVITY
    # A positive setting interval requires 1.2*(E + 2a) < (I - 2a)/1.5.
    max_offset = (inward[0] - SECURITY*SENSITIVITY*outward[0]) / (2*(1 + SECURITY*SENSITIVITY))
    return dict(rf_max_ohm=max_rf, residual_relative_error=relative, absolute_error_per_CT_A=offset,
                minimum_pickup_A=lower, maximum_pickup_A=upper, viable=lower < upper,
                external_control_source_line=outward[1], internal_control_source_line=inward[1],
                counted_internal=len(relevant), counted_external=len(outside),
                max_absolute_CT_error_per_end_for_positive_window_A=max(0., max_offset))


def main():
    source_hash = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    with SOURCE.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(enumerate(csv.DictReader(handle), 2))
    groups = defaultdict(list)
    for idx, row in rows:
        groups[("island" if row["mode"] == "M21" else "grid", row["neutral"])].append((idx, row))
    grid, notes = [], []
    for (mode, neutral), data in sorted(groups.items()):
        valid = [(idx, row) for idx, row in data if usable(row)]
        inside = [(idx, row) for idx, row in valid if row["classed"] == "internal" and row["fault"] == "LG"]
        outside = [(idx, row) for idx, row in valid if row["classed"] == "external"]
        notes.append(dict(regime=mode, neutral=neutral, all=len(data), clean=len(valid),
                          clean_internal_lg=len(inside), clean_external=len(outside)))
        if not inside or not outside:
            continue
        for relative, offset in SETTINGS:
            grid.extend(dict(regime=mode, neutral=neutral, **window(inside, outside, rf, relative, offset))
                        for rf in RESISTANCES)
    assert len(rows) == 7200 and grid
    for row in grid:
        assert row["external_control_source_line"] >= 2 and row["internal_control_source_line"] >= 2
        assert row["viable"] == (row["minimum_pickup_A"] < row["maximum_pickup_A"])
    with (HERE / "residual_windows.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(grid[0]))
        writer.writeheader()
        writer.writerows(grid)
    (HERE / "verification.json").write_text(json.dumps(dict(source_sha256=source_hash,
        counted_total=len(rows), notes=notes, windows=len(grid), security=SECURITY, sensitivity=SENSITIVITY,
        study_values=SETTINGS), ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    assert hashlib.sha256(SOURCE.read_bytes()).hexdigest() == source_hash


if __name__ == "__main__":
    main()
