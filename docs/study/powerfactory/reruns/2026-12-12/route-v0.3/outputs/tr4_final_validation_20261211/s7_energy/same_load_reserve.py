"""Compare S7 two-hour reserve assumptions against the E4 load magnitude."""
import csv
import hashlib
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUTPUTS = HERE.parents[1]
ARCHIVE = OUTPUTS / "tr4_archive/TR4-PF-v0.11-2026-12-11/inputs/S7/cases_db74192/projects/tr4-typical"
E4 = OUTPUTS / "tr4_v03_20261211/e4_s7_reaccel/direct_start.csv"
FLOOR_RESERVE = .38
SOH = .8
CRITICAL_SHARE = .6


def table(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def assess(powers, peaks, start_soc, et, capacity, loss_rate, mode):
    data = []
    for idx, (left, right) in enumerate(zip(powers, powers[1:])):
        e = (left+right)*(1+loss_rate)/et
        soc = start_soc + e / capacity
        data.append((idx, left, right, e, soc))
    worst = max(data, key=lambda row: row[3])
    assert max(powers) <= peaks
    return dict(mode=mode, losses_proportional=loss_rate, tested_windows=len(data),
                worst_start_hour=worst[0], peak_critical_mw=max(powers),
                max_two_hour_dc_mwh=worst[3], min_required_soc=worst[4],
                reserve_rounded_up_percent=math.ceil(worst[4]*100),
                windows_requiring_more_than_38_percent=sum(soc > FLOOR_RESERVE for *_, soc in data)), data


def main():
    profile = ARCHIVE / "profiles/tr4_shapes_8760.csv"
    base = ARCHIVE / "schemes/base.json"
    scheme = ARCHIVE / "schemes/S7.json"
    src = {str(path.relative_to(OUTPUTS)): hashlib.sha256(path.read_bytes()).hexdigest()
           for path in (profile, base, scheme, E4)}
    pcs = json.loads(base.read_text(encoding="utf-8"))["pcs"]
    model = json.loads(scheme.read_text(encoding="utf-8"))
    assert model["grid_connected"] and model["n_ess"] == 2
    remaining_capacity = model["ess_mwh"] / model["n_ess"] * SOH
    remaining_power = model["ess_mw"] / model["n_ess"]
    original_peak = 2*model["load_mw_per_section"]*CRITICAL_SHARE
    measured_inputs = {float(r["powered_load_mw"]) for r in table(E4) if float(r["lf_fraction"]) == CRITICAL_SHARE}
    rms_peak, = measured_inputs
    series = table(profile)
    shape = [float(row["load_pu"]) for row in series]
    assert len(shape) == 8760 and max(shape) == 1.0 and rms_peak > original_peak
    effective = dict(original_peak=original_peak,
                     e4_peak_reusing_hourly_shape=rms_peak,
                     e4_peak_maintained_for_2h=rms_peak)
    results, checks = [], []
    for basis, peak in effective.items():
        powers = [peak]*2 if basis == "e4_peak_maintained_for_2h" else [peak*p for p in shape]
        for loss_rate in (0., .02):
            row, datapoints = assess(powers, remaining_power, pcs["soc_min"], pcs["eff_discharge"],
                                     remaining_capacity, loss_rate, basis)
            if len(powers) > 2:
                row["worst_start_timestamp"] = series[row["worst_start_hour"]]["timestamp"]
            else:
                row["worst_start_timestamp"] = None
            results.append(row)
            checks.append((basis, loss_rate, datapoints))
    assert results[0]["reserve_rounded_up_percent"] == 38
    assert math.isclose(results[0]["max_two_hour_dc_mwh"],8.81,abs_tol=.01)
    assert all(float(row["max_two_hour_dc_mwh"]) > 0 for row in results)
    with (HERE / "reserve_comparison.csv").open("w",encoding="utf-8-sig",newline="") as handle:
        fields = [*results[0]]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(results)
    with (HERE / "hourly_requirements.csv").open("w",encoding="utf-8-sig",newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("load_basis","added_loss_fraction","window_start_hour","p1_mw","p2_mw","required_dc_mwh","required_soc"))
        for basis, rate, rows in checks:
            if len(rows) > 1:
                writer.writerows((basis, rate, *row) for row in rows)
    (HERE / "verification.json").write_text(json.dumps(dict(source_files_sha256=src,
        no_source_mutations=all(hashlib.sha256((OUTPUTS/name).read_bytes()).hexdigest()==old for name, old in src.items()),
        demand_2h_reference_window_count=8759, one_bess_usable_capacity_at_EOL_mwh=remaining_capacity,
        one_bess_active_power_cap_mw=remaining_power, reserve_from_original_study=FLOOR_RESERVE,
        discharge_efficiency=pcs["eff_discharge"], lower_soc=pcs["soc_min"],
        load_shape_scaling_e4_to_original=rms_peak/original_peak, results=results),
        ensure_ascii=False, indent=2)+"\n",encoding="utf-8")


if __name__ == "__main__":
    main()
