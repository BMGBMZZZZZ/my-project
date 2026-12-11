"""逐故障登记静态保护时序，按 CT/残压可用证据标记名义时间的适用性。"""
import argparse
from collections import defaultdict
from itertools import product
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from study_io import read_csv, write_csv, write_json

PCS_TRIP_S = 2.0
BREAKER_S = 0.06
FAILURE_S = 0.25
PHASE = {"3ph", "2ph", "2phg"}
S7_PICKUP = {"FX1": 270, "FX2": 270, "LF1": 370, "LF2": 370, "BC10": 410}


def load_scheme7(archive, d1):
    original = read_csv(archive / "scheme7/faults.csv")
    faults = [r for r in original if (r["layout"], r["sample"]) == ("drawing_5_2_7", "short_y2")]
    faults += read_csv(d1 / "g01_faults_k15.csv")
    original = read_csv(archive / "scheme7/relay_measurements.csv")
    measurements = [r for r in original if (r["layout"], r["sample"]) == ("drawing_5_2_7", "short_y2")]
    measurements += read_csv(d1 / "g01_relay_measurements_k15.csv")
    for r in faults:
        r.update(bus=r["fault_bus"], fault=r["fault_type"], section="")
    for r in measurements:
        r.update(bus=r["fault_bus"], fault=r["fault_type"], section="", ct_a=r["i_A"], pt_vpp_pu=r["local_vpp_pu"])
    pickups = {k: (v, 1.5, "OC" if k.startswith("FX") else "VCOC") for k, v in S7_PICKUP.items()}
    return faults, measurements, pickups


def load_scheme2(archive, d2):
    faults = [r for r in read_csv(d2 / "faults.csv") if r["limit_pu"] == "1.5"]
    measurements = [r for r in read_csv(d2 / "relay_measurements.csv") if r["limit_pu"] == "1.5"]
    for r in read_csv(archive / "scheme2/mode_faults.csv"):
        # Prior N-1 / DG mode scans did not retain CT values on the phase-backup path.
        faults.append(dict(state=r["state"], bus=r["bus"], fault=r["fault"], section="", sample="v0.2_envelope",
                           converged=str(int(r["n_solved"]) == int(r["n_samples"]))))
    zone = {r["relay"]: r for r in read_csv(d2 / "island_intersection.csv") if r["limit_pu"] == "1.5"}
    pickups = {}
    for side in ("1", "2"):
        f, x = zone[f"LF{side}"], zone[f"FX{side}"]
        if f["oc_window"] != "True" or x["oc_window"] != "True":
            continue
        lf = math.sqrt(float(f["oc_lower_a"])*float(f["upper_a"]))
        fx_upper = min(float(x["upper_a"]), lf/1.1)
        if fx_upper >= float(x["oc_lower_a"]):
            pickups[f"LF{side}"] = (lf, 1.5, "OC")
            pickups[f"FX{side}"] = (math.sqrt(float(x["oc_lower_a"])*fx_upper), 1.5, "OC")
    for r in read_csv(d2 / "pickup_ranges.csv"):
        if r["pickup_candidate_a"]:
            relay = r["relay"]
            pickups[relay] = (float(r["pickup_candidate_a"]), 1.3 if relay.endswith("H") else 1.5, r["principle"])
    return faults, measurements, pickups


def chain(scheme, state, bus, fault):
    if fault not in PHASE:
        return (), ()
    if scheme == "7":
        tie = not state.startswith("Iopen")
        names = {
            "X1": (("FX1", 1), ("LF1", 2)), "X2": (("FX2", 1), ("LF2", 2)),
            "F1": (("LF1", 2),), "F2": (("LF2", 2),),
            "L1": (("BUS_L1", 0),), "L2": (("BUS_L2", 0),),
        }
        path = names.get(bus, ((f"DIFF_{bus}", 0),))
        if tie and bus in {"X2", "F2", "L2"}:
            path += (("BC10", 3),)
        # In G01 the PCC is on section II. Opening BC10 alone leaves that supply connected.
        sources_to_open = ("PCC/Ⅱ段电源",) if state == "G01" and bus == "L2" else ()
        if state in {"Iclosed_DG2_2ESS", "Iopen_DG2_sectionII"} and bus == "L2":
            sources_to_open = ("DG2",)
        return path, sources_to_open
    side = bus[-1]
    if bus in {"S1", "S2"}:
        path = ((f"BUS_{bus}", 0),)
        if not state.startswith("Iopen"):
            path += (("BC35", 5),)
        return path, ("故障段本地电源",)
    if bus not in {"L1", "L2", "F1", "F2", "X1", "X2"}:
        return ((f"DIFF_{bus}", 0),), ()
    if state.startswith(("I05", "I09")):
        # T1 or T2 feeds both sections through BC10. Its trip delay needs separate coordination.
        path = ((f"FX{side}", 1), (f"LF{side}", 2)) if bus.startswith("X") else ((f"LF{side}", 2),)
        return path, ("转供路径 BC10 与在运主变",)
    lateral = ((f"T{side}L", 3), (f"T{side}H", 4))
    if bus.startswith("X"):
        return ((f"FX{side}", 1), (f"LF{side}", 2)) + lateral, ()
    if bus.startswith("F"):
        return ((f"LF{side}", 2),) + lateral, ()
    return ((f"BUS_{bus}", 0),) + lateral, ()


def classify(relay, is_primary, rows, valid_count, pickups):
    if not relay or relay not in pickups:
        return "", "", "缺同口径整定" if relay else "无已定义级别"
    if not rows or len(rows) != valid_count:
        return "", "", "缺该故障继保量"
    pickup, minimum, principle = pickups[relay]
    current = min(float(r["ct_a"]) for r in rows)
    ratio = current/pickup
    max_v = max(float(r["pt_vpp_pu"]) for r in rows)
    voltage_ok = principle != "VCOC" or max_v <= 0.4/1.3
    adequate = ratio >= (minimum if is_primary else 1.2) and voltage_ok
    return ratio, max_v, "满足相量校核" if adequate else "电流或电压灵敏度不足"


def calculate(scheme, faults, measurements, pickups):
    index, observations = defaultdict(list), defaultdict(list)
    for r in faults:
        index[r["state"], r["section"], r["bus"], r["fault"]].append(r)
    for r in measurements:
        observations[r["state"], r["section"], r["bus"], r["fault"], r["relay"]].append(r)
    details, margins = [], []
    for key, (zone, dt) in product(index, (("并网时序", 0.3), ("孤岛时序", 0.2))):
        state, section, bus, fault = key
        pts = index[key]
        converged = sum(r["converged"] == "True" for r in pts)
        path, further_sources = chain(scheme, state, bus, fault)
        applicable = zone == ("并网时序" if state == "G01" else "孤岛时序")
        tag = dict(scheme=scheme, state=state, section=section, fault_bus=bus, fault=fault,
                   timing_zone=zone, normal_zone_for_state=applicable, solved_samples=converged,
                   samples=len(pts), additional_trip_path="|".join(further_sources))
        if not path:
            details.append(dict(**tag, role="", relay="", timing_stage="", trip_s="", nominal_clear_s="",
                                ctsen="", pt_vpp_pu="", evidence="接地故障缺分项切除时序"))
            continue
        for i, (relay, step) in enumerate(path):
            primary = i == 0
            is_local_backup = scheme == "7" and relay == "BC10" and bus == "L2"
            ctsen, v, status = classify(relay, primary or is_local_backup,
                                        observations[key + (relay,)], converged, pickups)
            if converged < len(pts) and status == "满足相量校核":
                status = "仅已收敛样本满足"
            if further_sources and relay in {"BC35", "BC10"}:
                status += "；另需切除本地电源"
            delay = round(step*dt if step else 0.03, 3)
            clearing = round(delay+BREAKER_S, 3)
            details.append(dict(**tag, role="主保护" if primary else "后备"+str(i), relay=relay,
                                timing_stage=step, trip_s=delay, nominal_clear_s=clearing,
                                ctsen=ctsen, pt_vpp_pu=v, evidence=status))
            if state != "G01":
                for event, increment in (("按该级切除", 0), ("叠加断路器失灵预算", FAILURE_S)):
                    time = round(clearing+increment, 3)
                    margins.append(dict(**tag, relay=relay, role="主保护" if primary else "后备"+str(i),
                                        event=event, nominal_clear_s=time,
                                        pcs_margin_to_2s=round(PCS_TRIP_S-time, 3),
                                        evidence=status if increment == 0 else status+"；失灵联跳路径待验"))
    return details, margins


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    details, margins = [], []
    for scheme, loader, folder in (("7", load_scheme7, "d1_vcoc_s7"), ("2", load_scheme2, "d2_scheme2_single")):
        inputs = loader(args.archive, HERE.parent / folder)
        timing, pcs = calculate(scheme, *inputs)
        details.extend(timing)
        margins.extend(pcs)
    write_csv(args.output / "fault_clearance_times.csv", details)
    write_csv(args.output / "pcs_2s_margins.csv", margins)
    nominal = [r for r in margins if r["normal_zone_for_state"]]
    confirmed = [r for r in nominal if r["evidence"] == "满足相量校核" and not r["additional_trip_path"]]
    audit = dict(timing_rows=len(details), pcs_rows=len(margins),
                 nominal_worst_with_failure=min(nominal, key=lambda r: r["pcs_margin_to_2s"]),
                 lowest_margin_with_static_evidence=min(confirmed, key=lambda r: r["pcs_margin_to_2s"]),
                 rows_lacking_pickup_or_data=sum("缺" in r["evidence"] for r in details))
    write_json(args.output / "verification.json", audit)
    print(audit)


if __name__ == "__main__":
    main()
