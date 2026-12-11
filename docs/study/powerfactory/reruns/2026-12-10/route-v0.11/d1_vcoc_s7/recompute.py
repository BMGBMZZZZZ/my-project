"""用固定版本的 mgflow 复算图 5.2-7，并以附录 C 同样本作回归。"""
import argparse
from collections import defaultdict
from itertools import product
import math
from pathlib import Path
import runpy
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from study_io import read_csv, write_csv, write_json

LAYOUT = "drawing_5_2_7"
PHASE = ("3ph", "2ph", "2phg")
END_PHASE = ("2ph", "2phg")
TRUNK = {"LF1": {"F1", "X1"}, "LF2": {"F2", "X2"}, "FX1": {"X1"},
         "FX2": {"X2"}, "BC10": {"L2", "F2", "X2"}}
DOWNSTREAM = {**TRUNK, **{key: {key} for key in ("PV1", "PV2", "ESS1", "ESS2")}}
ZONES = {
    "区1并网": ("G01",),
    "区2孤岛·多源": ("I01_PV_2ESS", "I01_2ESS", "Iclosed_DG1_2ESS", "Iclosed_DG2_2ESS"),
    "区2孤岛·单源或分段": ("I01_ES2", "Iopen_2ESS", "Iopen_ES2", "Iopen_DG2_sectionII"),
}
ZONES["区2孤岛·全部"] = ZONES["区2孤岛·多源"] + ZONES["区2孤岛·单源或分段"]
KINDS = {"过流": "oc_lower_A", "复压闭锁过流·方向": "vcoc_dir_lower_A",
         "复压闭锁过流·无方向": "vcoc_nd_lower_A"}
PICKUP = {"FX1": 270, "FX2": 270, "LF1": 370, "LF2": 370, "BC10": 410}
C = 1.1


def measure_grid(archive, limit):
    old = runpy.run_path(str(archive / "study_s7.py"))
    args = next(args for args in old["cases"]() if args[:2] == (LAYOUT, "G01"))
    cfg, model, mode, live, relays = old["topology"](*args)
    sc = old["SC"]
    faults, measures = [], []
    for sample in old["samples"](cfg, *args[2:3], *args[4:8]):
        anchor = sample["name"]
        replay = dict(sample, k_pcs=limit)
        net = sc.SeqNet(model, mode, replay, False)
        assert set(net.buses) == live
        pcs = sorted(cv["id"] for cv in net.conv if cv["kind"] == "gfm")
        if anchor == "min":
            assert pcs == ["ESS2"]
        for bus, fault in product(net.buses, sc.FAULTS):
            result = net.solve(bus, fault)
            key = dict(layout=LAYOUT, state="G01", sample=anchor, fault_bus=bus, fault_type=fault)
            faults.append(dict(**key, k_pcs=limit, pcs_online="|".join(pcs),
                               converged=str(bool(result["ok"])), iterations=net.last["iters"],
                               ik_ka=result["ik_ka"] if result["ok"] else ""))
            if not result["ok"]:
                continue
            for relay in relays:
                if relay["id"] not in DOWNSTREAM:
                    continue
                data = old["measure"](net, result["V012"], relay)
                if data is not None:
                    measures.append(dict(**key, relay=relay["id"], ct_bus=relay["bus"],
                                         zone_end=relay["end"], **data))
    return faults, measures


def family(state, sample, stages):
    if state == "G01":
        return "grid"
    stage, sep, strategy = sample.partition("_")
    return strategy if sep and stage in stages and strategy in ("y2", "suppressed") else None


def evaluate(windows, measurements, faults, stages, u, vcoc_window):
    groups, coverage = defaultdict(list), defaultdict(list)
    for r in measurements:
        fam = family(r["state"], r["sample"], stages)
        if fam:
            groups[r["state"], r["relay"], fam].append(r)
    for r in faults:
        fam = family(r["state"], r["sample"], stages)
        if fam and r["fault_type"] in PHASE:
            coverage[r["state"], fam].append(r)
    rows = []
    for w in windows:
        state, relay = w["state"], w["relay"]
        if relay not in DOWNSTREAM:
            continue
        ends = set(w["protected_end"].split("|"))
        for fam in (("grid",) if state == "G01" else ("suppressed", "y2")):
            recs = groups[state, relay, fam]
            zone = [r for r in recs if r["fault_bus"] in ends and r["fault_type"] in PHASE]
            end_phase = [r for r in zone if r["fault_type"] in END_PHASE]
            if not end_phase:
                continue
            upstream = [r for r in recs if r["fault_bus"] not in DOWNSTREAM[relay] and r["fault_type"] in PHASE]
            external = max((r for r in upstream if float(r["local_vpp_pu"]) < u),
                           key=lambda r: float(r["i_A"]), default=None)
            ext_a = float(external["i_A"]) if external else 0.0
            controlling = min(end_phase, key=lambda r: float(r["i_A"]))
            im = float(controlling["i_A"])
            vm = max(float(r["local_vpp_pu"]) for r in zone)
            load, lo_oc = float(w["ILmax_A"]), float(w["lower_A"])
            direct = vcoc_window(load, im, vm, directional=True, voltage_pickup_pu=u)
            nondirect = vcoc_window(load, im, vm, external_current_low_voltage_max_a=ext_a, voltage_pickup_pu=u)
            lo_dir, lo_nd, hi = direct["lo"], nondirect["lo"], direct["hi"]
            far = [r for r in recs if relay == "BC10" and r["fault_bus"] in {"F2", "X2"}
                   and r["fault_type"] in END_PHASE]
            far_min = min((float(r["i_A"]) for r in far), default=None)
            unresolved = [r for r in coverage[state, fam] if r["converged"] != "True"]
            rows.append(dict(
                state=state, relay=relay, formula=w["formula"], family=fam, IL_max_A=round(load, 1),
                upper_A=round(hi, 1), oc_lower_A=round(lo_oc, 1), oc_ok=lo_oc <= hi,
                vcoc_dir_lower_A=round(lo_dir, 1), vcoc_dir_ok=direct["feasible"],
                ext_max_lowV_A=round(ext_a, 1),
                ext_at=f"{external['fault_bus']}/{external['fault_type']}" if external else "",
                vcoc_nd_lower_A=round(lo_nd, 1), vcoc_nd_ok=nondirect["feasible"],
                zone_vpp_max_pu=round(vm, 4), voltage_ok=direct["voltage_feasible"],
                IL_ceiling_vcoc_A=round(hi*0.95/1.2, 1) if w["formula"] in ("F-3", "B-1") else "",
                raw_hi_a=hi, raw_oc_lo_a=lo_oc, raw_dir_lo_a=lo_dir, raw_nd_lo_a=lo_nd,
                min_end_ct_a=im, min_end_sample=controlling["sample"],
                end_fault=controlling["fault_bus"] + "/" + controlling["fault_type"],
                voltage_sensitivity=direct["voltage_sensitivity"], remote_min_bc10_a=far_min,
                unresolved_end_phase=len([r for r in unresolved if r["fault_bus"] in ends]),
                unresolved_external_phase=len([r for r in unresolved if r["fault_bus"] not in DOWNSTREAM[relay]]),
                ext_max_any_voltage_a=max((float(r["i_A"]) for r in upstream), default=0.0),
            ))
    return rows


def intersections(rows, rounded):
    summary = []
    exact = {"oc_lower_A": "raw_oc_lo_a", "vcoc_dir_lower_A": "raw_dir_lo_a",
             "vcoc_nd_lower_A": "raw_nd_lo_a"}
    for relay, (zone, states) in product(TRUNK, ZONES.items()):
        for fam in (("grid",) if zone == "区1并网" else ("y2", "suppressed")):
            block = [r for r in rows if r["state"] in states and r["relay"] == relay and r["family"] == fam]
            if not block:
                continue
            for kind, lo_key in KINDS.items():
                upper = min(r["upper_A" if rounded else "raw_hi_a"] for r in block)
                lower = max(r[lo_key if rounded else exact[lo_key]] for r in block)
                voltage = kind == "过流" or all(r["voltage_ok"] for r in block)
                summary.append(dict(
                    relay=relay, zone=zone, family=fam, principle=kind,
                    states="|".join(r["state"] for r in block), lower_A=lower, upper_A=upper,
                    window="yes" if lower <= upper and voltage else "no",
                    ratio_upper_to_lower=round(upper/lower, 3) if lower else "",
                    end_points_unsolved=sum(r["unresolved_end_phase"] for r in block),
                    external_points_unsolved=sum(r["unresolved_external_phase"] for r in block),
                ))
    return summary


def compare(reference, result, keys, numeric, tag):
    expected = {tuple(r[k] for k in keys): r for r in reference}
    actual = {tuple(str(r[k]) for k in keys): r for r in result}
    if len(expected) != len(reference) or len(actual) != len(result) or expected.keys() != actual.keys():
        raise ValueError(f"Appendix C comparison key mismatch for {tag}")
    out = []
    for key, target in expected.items():
        row = actual[key]
        errors = [abs(float(row[c])-float(target[c])) for c in numeric]
        flags = [c for c in target if c not in {*numeric, *keys} and str(row[c]) != target[c]]
        tolerance = max(errors, default=0.0)
        out.append(dict(profile=tag, key="|".join(key), max_numeric_delta=tolerance,
                        flag_mismatches="|".join(flags), within_tolerance=tolerance <= 0.10000001 and not flags))
    if not all(r["within_tolerance"] for r in out):
        raise ValueError(f"Appendix C numerical mismatch for {tag}: {[r for r in out if not r['within_tolerance']][:3]}")
    return out


def coordinate(rows):
    relevant = [r for r in rows if r["family"] in ("grid", "y2") and r["relay"] in TRUNK]
    intervals = {}
    for name, lo_key in (("FX", "raw_oc_lo_a"), ("LF", "raw_nd_lo_a"), ("BC10", "raw_dir_lo_a")):
        sel = [r for r in relevant if r["relay"].startswith(name)]
        lo = max(r[lo_key] for r in sel)
        limits = [r["raw_hi_a"] for r in sel]
        if name == "BC10":
            limits += [r["remote_min_bc10_a"]/1.2 for r in sel if r["remote_min_bc10_a"] is not None]
        volts = name == "FX" or all(r["voltage_ok"] for r in sel)
        intervals[name] = (lo, min(limits), volts)
    fxlo, fxhi, _ = intervals["FX"]
    lflo, lfhi, lf_v = intervals["LF"]
    bclo, bchi, bc_v = intervals["BC10"]
    lf_min, lf_max = max(lflo, C*fxlo), min(lfhi, bchi/C)
    available = lf_min <= lf_max and lf_v and bc_v
    return dict(feasible_for_converged_samples=available, fx_min_a=fxlo, fx_max_a=min(fxhi, lf_max/C),
                lf_min_a=lf_min, lf_max_a=lf_max, bc10_min_a=max(bclo, C*lf_min), bc10_max_a=bchi,
                lf_load_hard_ceiling_a=lf_max*0.95/1.2 if available else None,
                constraints="LF>=1.1*FX; BC10>=1.1*LF; fixed setting for both feeders")


def validate_pickups(rows):
    settings, pt = [], []
    for r in rows:
        relay = r["relay"]
        if relay not in PICKUP:
            continue
        pickup = PICKUP[relay]
        oc = relay.startswith("FX")
        directional = relay == "BC10"
        lower = r["raw_oc_lo_a" if oc else "raw_dir_lo_a" if directional else "raw_nd_lo_a"]
        far = r["remote_min_bc10_a"]
        current_sensitivity = r["min_end_ct_a"]/pickup
        remote_sensitivity = far/pickup if far is not None else None
        settings.append(dict(state=r["state"], relay=relay, family=r["family"], pickup_a=pickup,
                             lower_a=lower, main_sensitivity=current_sensitivity,
                             bc10_remote_sensitivity=remote_sensitivity, voltage_sensitivity=r["voltage_sensitivity"],
                             adequate_from_solved_samples=lower <= pickup and current_sensitivity >= 1.5
                             and (oc or r["voltage_ok"]) and (far is None or remote_sensitivity >= 1.2),
                             coordination_ratio=370/270 if relay.startswith("LF") else 410/370 if directional else "",
                             allowable_load_a=pickup*0.95/1.2/(1.5 if oc else 1),
                             unresolved_end_phase=r["unresolved_end_phase"],
                             unresolved_external_phase=r["unresolved_external_phase"]))
        if not oc:
            restart_a = 1.5*r["IL_max_A"]
            pt.append(dict(state=r["state"], relay=relay, family=r["family"], pickup_a=pickup,
                           estimated_restart_a=restart_a, raw_restart_headroom_a=pickup-restart_a,
                           return_and_reliability_lower_a=r["raw_oc_lo_a"],
                           below_pure_oc_lower=pickup < r["raw_oc_lo_a"],
                           max_external_all_voltage_a=r["ext_max_any_voltage_a"],
                           external_above_pickup_if_direction_lost=r["ext_max_any_voltage_a"] >= pickup,
                           unresolved_external_phase=r["unresolved_external_phase"]))
    return settings, pt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("cases_project", type=Path)
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    sys.path.insert(0, str(args.cases_project.resolve()))
    from mgflow.protection import vcoc_window

    inputs = HERE.parent / "inputs"
    arc = args.archive / "scheme7"
    windows = [r for r in read_csv(arc / "windows.csv") if r["layout"] == LAYOUT]
    measures = [r for r in read_csv(arc / "relay_measurements.csv") if r["layout"] == LAYOUT]
    faults = [r for r in read_csv(arc / "faults.csv") if r["layout"] == LAYOUT]
    stock_output = args.output / "appendix_c"
    subprocess.run([sys.executable, "-I", "-B", str(inputs / "vcoc_recheck_s7.py"),
                    str(arc), str(stock_output), "short", "0.6"], check=True)
    comparisons = []
    for u, attach in ((0.4, inputs), (0.6, stock_output)):
        tag = "_k15_u40" if u == 0.4 else "_k15"
        rows = evaluate(windows, measures, faults, ("short",), u, vcoc_window)
        zone_rows = intersections(rows, rounded=True)
        comparisons.extend(compare(read_csv(attach / f"vcoc_s7_zones{tag}.csv"), zone_rows,
                                   ("relay", "zone", "family", "principle"),
                                   ("lower_A", "upper_A"), f"zones{tag}"))
        window_ref = read_csv(attach / f"vcoc_s7_windows{tag}.csv")
        # Compare displayed numeric fields with floating formatting normalized for CSV replay.
        window_keys = ("state", "relay", "formula", "family")
        amp_cols = ("IL_max_A", "upper_A", "oc_lower_A", "vcoc_dir_lower_A", "ext_max_lowV_A",
                    "vcoc_nd_lower_A", "zone_vpp_max_pu")
        normalized = [{**r, "IL_ceiling_vcoc_A": str(r["IL_ceiling_vcoc_A"])} for r in rows]
        comparisons.extend(compare(window_ref, normalized, window_keys, amp_cols, f"windows{tag}"))
    write_csv(args.output / "appendix_c_comparison.csv", comparisons)

    audit = {}
    for limit, label, stages in ((1.5, "k15", ("short",)), (1.1, "k11", ("short", "sustained"))):
        grid_faults, grid_measures = measure_grid(arc, limit)
        write_csv(args.output / f"g01_faults_{label}.csv", grid_faults)
        write_csv(args.output / f"g01_relay_measurements_{label}.csv", grid_measures)
        formal_faults = [r for r in faults if r["state"] != "G01"] + grid_faults
        formal_measures = [r for r in measures if r["state"] != "G01"] + grid_measures
        audit[label] = {"grid_total": len(grid_faults), "grid_converged": sum(r["converged"] == "True" for r in grid_faults)}
        for u in (0.4, 0.6):
            tag = f"{label}_u{round(100*u)}"
            result = evaluate(windows, formal_measures, formal_faults, stages, u, vcoc_window)
            write_csv(args.output / f"windows_{tag}.csv", result)
            write_csv(args.output / f"zones_{tag}.csv", intersections(result, rounded=False))
            admission = coordinate(result)
            write_csv(args.output / f"pickup_ranges_{tag}.csv", [admission])
            if u == 0.4:
                settings, pt = validate_pickups(result)
                write_csv(args.output / f"settings_{label}.csv", settings)
                write_csv(args.output / f"pt_failure_{label}.csv", pt)
                write_csv(args.output / f"ess_directional_oc_{label}.csv", [
                    dict(state=r["state"], relay=r["relay"], family=r["family"],
                         lower_a=r["raw_dir_lo_a"], upper_a=r["raw_hi_a"],
                         feasible_for_solved_samples=r["raw_dir_lo_a"] <= r["raw_hi_a"],
                         reverse_external_max_a=r["ext_max_any_voltage_a"],
                         unresolved_end_phase=r["unresolved_end_phase"])
                    for r in result if r["relay"].startswith("ESS")])
                audit[label].update(admission)
    audit["appendix_c_compared_rows"] = len(comparisons)
    write_json(args.output / "verification.json", audit)
    print(audit)


if __name__ == "__main__":
    main()
