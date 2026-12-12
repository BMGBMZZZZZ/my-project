"""Read existing PF and K4 phasors against separate communication hypotheses."""
from collections import Counter
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
MODULE = ROOT / "outputs/tr4_v03_20261211/t4_module_cards"
EXPANDED = ROOT / "outputs/tr4_full_closure_20261211/step78"
import csv


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(enumerate(csv.DictReader(handle), 2))


def write(file, data):
    columns = list(dict.fromkeys(k for row in data for k in row))
    with (HERE / file).open("w", encoding="utf-8-sig", newline="") as stream:
        sink = csv.DictWriter(stream, columns)
        sink.writeheader()
        sink.writerows(data)


def equivalent_directional_scan():
    groups = {}
    for line, row in rows(EXPANDED / "t4_mode_scan.csv"):
        if row["mode_class"] != "cover" or row["plan_signal"] != "verified_mode":
            continue
        if row["fault"] not in ("3PH", "LL", "LLG"):
            continue
        if row["mode"] == "M21" and row["fault"] != "3PH":
            continue
        if row["location"] not in ("0.05", "0.50", "0.95", "II_0.05", "II_0.50", "II_0.95"):
            continue
        circuit = "II" if row["location"].startswith("II_") else "I"
        devices = [f"{function}_{circuit}_{side}"
                   for function in ("87", "67") for side in ("NEW", "LOAD")]
        if row["relay"] not in devices:
            continue
        key = tuple(row[key] for key in ("mode", "method", "pcs_limit", "fault", "location"))
        groups.setdefault(key, {})[row["relay"]] = line, row

    checks = []
    for key, devices in sorted(groups.items()):
        mode, method, limit, fault, loc = key
        circ = "II" if loc.startswith("II_") else "I"
        assert len(devices) == 4, (key, devices.keys())
        direct = []
        final = dict(mode=mode, method=method, limit_in=limit, fault=fault, loc=loc)
        final["clean_pf"] = all(r["rc"] == "0" and r["warning_count"] == "0" and r["pre_valid"] == "1"
                                for _, r in devices.values())
        for side in ("NEW", "LOAD"):
            d_line, diff = devices[f"87_{circ}_{side}"]
            o_line, oc = devices[f"67_{circ}_{side}"]
            final.update({
                f"{side}_87_line": d_line, f"{side}_67_line": o_line,
                f"{side}_87_time_s": diff["command_s"], f"{side}_67_time_s": oc["command_s"],
                f"{side}_67_amps": oc["phase_CT_primary_A"],
            })
            direct += [bool(oc["command_s"])]
        final["directional_ends"] = sum(direct)
        final["differential_ends"] = sum(bool(final[f"{side}_87_time_s"]) for side in ("NEW", "LOAD"))
        final["weak_67_amp"] = min(float(final[f"{side}_67_amps"]) for side in ("NEW", "LOAD"))
        final["weak_67_under_860_A"] = final["weak_67_amp"] < 860.0
        final["weak_67_under_K1p3"] = final["weak_67_amp"] < 1118.0
        checks.append(final)
    return checks


def error_bounded_phasor_check():
    checks = []
    for line, r in rows(MODULE / "t2_station_diff_points.csv"):
        if r["origin"] != "K4" or r["zone"] != "internal" or r["fault"] not in ("3PH", "LL", "LLG"):
            continue
        if r["role"] == "noncompliant_neg_suppression":
            continue
        phase_floor = [float(r[f"{ph}_biased_internal_sensitivity"])
                       for ph in "ABC" if r[f"{ph}_biased_internal_sensitivity"]]
        if not phase_floor:
            continue
        local = {side:float(r[f"{side}_end_max_a"]) for side in ("new", "load")}
        checks.append(dict(csv_line=line, data_line=r["source_line"], method=r["method"],
                           section=r["section"], fault=r["fault"], position=r["location"],
                           bess_count=r["bess_count"], limit_in=r["pcs_limit"], role=r["role"],
                           weak_end=min(local,key=local.get), weak_ct_max_a=min(local.values()),
                           strong_ct_max_a=max(local.values()), biased_Kmin_worst_ct=max(phase_floor),
                           allowed=max(phase_floor) >= 1.5))
    return checks


def external_phasor_check():
    checks = []
    for line, r in rows(MODULE / "t2_station_diff_points.csv"):
        if r["origin"] != "K4" or r["zone"] != "external" or r["fault_group"] != "phase":
            continue
        if r["role"] == "noncompliant_neg_suppression":
            continue
        security = float(r["biased_external_security"])
        checks.append(dict(csv_line=line,data_line=r["source_line"],section=r["section"],
                           fault=r["fault"],location=r["location"],limit_in=r["pcs_limit"],
                           bess_count=r["bess_count"],role=r["role"],security=security,stable=security>=1.1))
    return checks


def pilot_logic():
    """An external logic truth table, independent of the native relay engine."""
    data = []
    for fault_class, origin_valid in (("internal", True), ("external", False),
                                      ("normal", False), ("stale_origin_output", False)):
        for channel_A in (False, True):
            for channel_B in (False, True):
                for ack in (False, True):
                    for weak_ready in (False, True):
                        # B is a dedicated supervised transfer-trip channel; when A is down,
                        # the assumed originating 87L pickup has no verified remote CT input.
                        can_validate_87 = origin_valid and channel_A
                        transfer_order = bool(can_validate_87 and channel_B and weak_ready)
                        data.append(dict(fault_class=fault_class, differential_link=channel_A,
                                         dtt_link=channel_B, weak_breaker_in_service=weak_ready,
                                         contact_open_ack=ack, strong_87_valid=can_validate_87,
                                         weak_breaker_command=transfer_order,
                                         weak_open_confirmed=transfer_order and ack))
    assert sum(row["weak_breaker_command"] for row in data) == 2
    assert sum(row["weak_open_confirmed"] for row in data) == 1
    return data


def main():
    native = equivalent_directional_scan()
    k4 = error_bounded_phasor_check()
    assert len(native) > 100 and k4
    pilot = pilot_logic()
    external = external_phasor_check()
    write("weak_feed_native_readbacks.csv", native)
    write("weak_feed_K4_phasors.csv", k4)
    write("transfer_trip_truth_table.csv", pilot)
    write("weak_feed_K4_external.csv", external)
    clean = [row for row in native if row["clean_pf"]]
    report = dict(native_points=len(native), native_clean_points=len(clean),
                  native_clean_differential_ends=Counter(row["differential_ends"] for row in clean),
                  native_clean_directional_ends=Counter(row["directional_ends"] for row in clean),
                  native_clean_weak_below_860=sum(row["weak_67_under_860_A"] for row in clean),
                  native_clean_weak_below_K1p3=sum(row["weak_67_under_K1p3"] for row in clean),
                  native_clean_witness_low=min(clean,key=lambda row:row["weak_67_amp"]),
                  k4_fault_points=len(k4), k4_pass_ct_margin=sum(row["allowed"] for row in k4),
                  k4_minimum_CT_witness=min(k4,key=lambda row:row["weak_ct_max_a"]),
                  k4_minimum_differential_witness=min(k4,key=lambda row:row["biased_Kmin_worst_ct"]),
                  truth_table_cases=len(pilot),k4_external_points=len(external),
                  k4_external_stable=sum(r["stable"] for r in external),
                  k4_external_worst=min(external,key=lambda r:r["security"]))
    (HERE / "weak_feed_summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
