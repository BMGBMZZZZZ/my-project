"""Apply the requested section 4 decisions from existing TR4 evidence. No PF dependency."""
import argparse
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path

ARCHIVE = Path("outputs/tr4_archive/TR4-PF-v0.11-2026-12-11")
D2 = ARCHIVE / "docs/study/powerfactory/reruns/2026-12-10/route-v0.11/d2_scheme2_single"
ORIGINAL = Path("outputs/tr4_v03_20261211")
RELAYS = Path("relay_measurements.csv")
E2 = ORIGINAL / "e2_scheme2_vcoc/baseline.csv"
E4 = ORIGINAL / "e4_s7_reaccel"
BC_LOAD_A = 185.8
BC_LOAD_MIN_A = 1.2 / .95 * BC_LOAD_A
SECONDARY_STATES = ("I01_2ESS", "I01_ES2")
PHASE_TYPES = {"3ph", "2ph", "2phg"}
COORD_FACTOR = 1.1


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as csvfile:
        return [dict(record, line=line) for line, record in enumerate(csv.DictReader(csvfile), 2)]


def write_csv(path, rows):
    fields = list(dict.fromkeys(name for row in rows for name in row))
    with path.open("w", encoding="utf-8-sig", newline="") as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fault_key(record):
    return tuple(record[key] for key in ("state", "section", "limit_pu", "bus", "fault", "sample"))


def read_currents(root):
    path = root / D2 / RELAYS
    raw = read_csv(path)
    assert len(raw) == 25344
    assert all(record["fault"] in PHASE_TYPES for record in raw)
    bc = [record for record in raw if record["relay"] == "BC35"]
    transformers = {
        (*fault_key(record), record["relay"]): record
        for record in raw if record["relay"] in ("T1H", "T2H")
    }
    return bc, transformers


def nearest_threshold_pair(pairs, threshold):
    """Find an exact pickup point or identify a gap in the archived measurements."""
    eligible = [
        row
        for row in pairs if row["source_path"] != "NO_REMOTE_SOURCE"
        and row["th_pt_vpp_pu"] < 0.4 and row["bc_pt_vpp_pu"] < 0.4
    ]
    exact = [row for row in eligible if abs(row["th_ct_a"] - threshold) < 1e-7]
    if exact:
        return max(exact, key=lambda row: row["bc_ct_a"])["bc_ct_a"], "exact pickup"
    screen = []
    groups = {(row["bus"], row["fault"]) for row in eligible}
    for bus, fault in groups:
        family = sorted(
            (row for row in eligible if row["bus"] == bus and row["fault"] == fault),
            key=lambda row: row["th_ct_a"],
        )
        for before, after in zip(family, family[1:]):
            i0, i1 = before["th_ct_a"], after["th_ct_a"]
            if not i0 < threshold < i1:
                continue
            # Do not interpolate between fault calculations with different sample
            # combinations. No archived setting sweep ties the sample values to a
            # common continuous parameter.
            screen.append((before["th_line"], after["th_line"]))
    if screen:
        return None, f"threshold bracket on discrete samples only: {screen}"
    return None, "no archived sample at downstream pickup boundary"


def bc35(rows_source, transformers, th_setting, bc_setting):
    pairs, windows = [], []
    for limit in ("1.5", "1.1"):
        for state in SECONDARY_STATES:
            for side in ("1", "2"):
                source_path = ("SPLIT_INFEED" if state == "I01_2ESS"
                               else "SERIES" if side == "2" else "NO_REMOTE_SOURCE")
                direction = str(side == "2")
                target = "S" + side
                subset = [
                    b for b in rows_source
                    if b["state"] == state and b["limit_pu"] == limit
                    and b["bus"][-1] == side
                ]
                required = [b for b in subset if b["bus"] == target and b["forward"].lower() == direction.lower()]
                assert len(required) == 33
                weakest = min(required, key=lambda row: float(row["ct_a"]))
                applicable = source_path != "NO_REMOTE_SOURCE"
                state_pairs = []
                for b in subset:
                    if b["bus"][0] not in "LFX":
                        continue
                    th = transformers[(*fault_key(b), "T" + side + "H")]
                    bc_a, th_a = float(b["ct_a"]), float(th["ct_a"])
                    assert th["forward"] == "True" and b["forward"].lower() == direction.lower()
                    if source_path == "SERIES":
                        assert math.isclose(bc_a, th_a, abs_tol=1e-6, rel_tol=1e-5)
                    state_pairs.append(dict(
                        state=state, limit_pu=float(limit), direction_target=target,
                        source_path=source_path, bus=b["bus"], fault=b["fault"], sample=b["sample"],
                        bc_line=b["line"], th_line=th["line"], bc_ct_a=bc_a, th_ct_a=th_a,
                        bc_pt_vpp_pu=float(b["pt_vpp_pu"]), th_pt_vpp_pu=float(th["pt_vpp_pu"]),
                        bc_forward_topological=b["forward"], bc_over_th=bc_a/th_a,
                        th_reference_pickup_a=th_setting,
                        th_above_reference=th_a>=th_setting and float(th["pt_vpp_pu"])<.4,
                    ))
                assert len(state_pairs) == 99
                at_pickup, evidence = nearest_threshold_pair(state_pairs, th_setting)
                assert at_pickup is None
                pairs.extend(state_pairs)
                k = 1.3
                hi = float(weakest["ct_a"]) / k
                below = [row for row in state_pairs if not row["th_above_reference"]]
                first_bc_v = max(required, key=lambda row: float(row["pt_vpp_pu"]))
                windows.append(dict(
                    state=state, limit_pu=float(limit), direction_target=target, source_path=source_path,
                    applicable=applicable,
                    bc_load_a=BC_LOAD_A if applicable else None,
                    bc_load_lower_a=BC_LOAD_MIN_A if applicable else None,
                    bus_min_ct_a=float(weakest["ct_a"]), bus_min_ct_source_line=weakest["line"],
                    bus_min_ct_fault=weakest["fault"], bus_min_ct_sample=weakest["sample"],
                    bus_max_vpp_pu=float(first_bc_v["pt_vpp_pu"]), bus_max_vpp_source_line=first_bc_v["line"],
                    required_bus_sensitivity=k, bc_max_a=hi if applicable else None,
                    bc_window_ok=hi>=BC_LOAD_MIN_A if applicable else None,
                    reference_candidate_a=bc_setting,
                    reference_candidate_pass=BC_LOAD_MIN_A<=bc_setting<=hi if applicable else None,
                    downstream_reference_a=th_setting, pairs=len(state_pairs),
                    downstream_min_a=min(row["th_ct_a"] for row in state_pairs),
                    downstream_max_a=max(row["th_ct_a"] for row in state_pairs),
                    upstream_min_a=min(row["bc_ct_a"] for row in state_pairs),
                    upstream_max_a=max(row["bc_ct_a"] for row in state_pairs),
                    through_current_ratio_min=min(row["bc_over_th"] for row in state_pairs),
                    through_current_ratio_max=max(row["bc_over_th"] for row in state_pairs),
                    downstream_below_candidate_or_uv_blocked=len(below),
                    bc_current_when_th_just_picks_up=at_pickup,
                    critical_current_evidence=evidence,
                    coordination_factor=COORD_FACTOR,
                    coordination_status="待验证，缺临界动作量测" if applicable else "不适用",
                ))
    assert len(pairs)==792 and len(windows)==8
    return windows, pairs


def max_duration(trace, check):
    current_start = None
    duration = 0.0
    for row in trace:
        at = row["time_s"]
        if check(row):
            if current_start is None:
                current_start = at
            duration = max(duration, at - current_start)
        else:
            current_start = None
    return round(duration, 7)


def load_trace(path):
    with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as fp:
        trace = [{key:float(val) for key,val in row.items()} for row in csv.DictReader(fp)]
    assert trace and all(math.isfinite(x) for row in trace for x in row.values())
    assert all(a["time_s"]<=b["time_s"] + 1.e-10 for a,b in zip(trace, trace[1:]))
    return trace


def reaccel(root, start=False):
    path = root / E4 / ("direct_start.csv" if start else "native_cases.csv")
    raw = read_csv(path)
    result = []
    for record in raw:
        row = {name:record[name] for name in ("id","state","mode","event","shaft_MW_per_LF",
                                              "inertia_s","torque_exponent","source","trace","quality")}
        row["csv"] = path.name
        row["csv_line"] = record["line"]
        is_energy_unfed = not start and record["state"]=="Iopen_ES2"
        row["second_section_unfed"] = is_energy_unfed
        row["verdict"] = "证据不足"
        if record["quality"] != "有效":
            row["why"] = record["reason"]
            result.append(row)
            continue
        trace = load_trace(root / E4 / record["trace"])
        event = [t for t in trace if t["time_s"]>=.5-1e-8]
        stop = float(record["requested_stop_s"])
        assert abs(trace[-1]["time_s"]-stop) <= float(record["step_ms"])*.001+1e-8
        healthy = (1,) if start or is_energy_unfed or record["event"]=="LF2_3ph" else (1,2)
        row["healthy_motors"] = "|".join(f"motor{i}" for i in healthy if f"motor{i}_speed_pu" in trace[0])
        speed_keys = [f"motor{i}_speed_pu" for i in healthy if f"motor{i}_speed_pu" in trace[0]]
        tail = [r for r in trace if r["time_s"]>=stop-.5-1e-8]
        row["end_speed_pu"] = min(trace[-1][key] for key in speed_keys)
        row["min_tail_speed_pu"] = min(t[key] for t in tail for key in speed_keys)
        row["speed_ok"] = row["min_tail_speed_pu"]>=0.90
        assert math.isclose(row["min_tail_speed_pu"],float(record["min_tail_speed_pu"]),abs_tol=6e-8)
        trip_keys = [key for key in trace[0] if key.startswith("ESS") and key.endswith("_trip")]
        assert trip_keys
        row["pcs_trip"] = max(t[k] for t in trace for k in trip_keys)
        row["pcs_ok"] = row["pcs_trip"]<.5
        assert row["pcs_trip"]==float(record["pcs_trip"])
        if start:
            row["starting_dip_pct"] = 100*(1-min(t["L1_voltage_pu"] for t in event)/trace[0]["L1_voltage_pu"])
            assert math.isclose(row["starting_dip_pct"],float(record["dip_pct"]),abs_tol=6e-8)
            row["starting_dip_ok"] = row["starting_dip_pct"]<=15
        else:
            result_by_relay={}
            for i in healthy:
                for relay, setting in [(f"LF{i}",.370)]+([("BC10",.410)] if i==2 else []):
                    result_by_relay[relay]=max_duration(
                        event,lambda t:t[f"L{i}_voltage_pu"]<.42 and t[f"{relay}_current_ka"]>=setting,
                    )
            row["max_joint_s"] = max(result_by_relay.values())
            assert math.isclose(row["max_joint_s"],float(record["max_all_joint_s"]),abs_tol=6e-8)
            row["joint_ok"] = row["max_joint_s"]<.4
            for relay, duration in result_by_relay.items():
                row[f"{relay}_joint_s"] = duration
            row["vfd_interruption_observed"] = record["vfd_interruption"]
            for i in healthy:
                for qty in ("drop_s","drop_fraction","restart_s","ramp_end_s"):
                    channel = f"vfd{i}_{qty}"
                    row[channel] = record.get(channel)
        row["verdict"] = "通过" if all(v for key,v in row.items() if key.endswith("_ok")) else "未通过"
        result.append(row)
    assert len(result)==(6 if start else 208)
    return result


def run(root, dest):
    dest.mkdir(exist_ok=True,parents=True)
    original = {row["family"]:float(row["pickup_a"]) for row in read_csv(root/E2)}
    windows, pairs = bc35(*read_currents(root), original["TH"], original["BC35"])
    faults, starts = reaccel(root), reaccel(root, start=True)
    assert sum(row["verdict"]=="通过" for row in faults)==44
    assert sum(row["verdict"]=="通过" for row in starts)==4
    write_csv(dest/"bc35_windows.csv",windows)
    write_csv(dest/"bc35_paired_ct.csv",pairs)
    write_csv(dest/"e4_fault_rejudge.csv",faults)
    write_csv(dest/"e4_start_rejudge.csv",starts)
    p = dict(
        source_hashes={
            path.as_posix():sha256(root/path) for path in (D2/RELAYS,E2,E4/"native_cases.csv",E4/"direct_start.csv")
        },
        paired=len(pairs),
        windows=len(windows),
        fault_valid=44,
        fault_evidence_insufficient=164,
        largest_joint_s=max(row["max_joint_s"] for row in faults if row["verdict"]=="通过"),
        lowest_tail_speed_pu=min(row["min_tail_speed_pu"] for row in faults if row["verdict"]=="通过"),
        fault_pass=44,
        start_pass=4,
        start_fail=1,
        start_evidence_insufficient=1,
    )
    (dest/"verification.json").write_text(json.dumps(p,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path(__file__).resolve().parents[3])
    parser.add_argument("--output",type=Path,default=Path(__file__).resolve().parent)
    options=parser.parse_args()
    run(options.root,options.output)
