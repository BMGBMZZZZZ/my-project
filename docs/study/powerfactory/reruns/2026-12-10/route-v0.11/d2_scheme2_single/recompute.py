"""图 5.2-2 的单源与分段保护窗口，保留原始 I01 回归和未收敛点。"""
import argparse
from collections import defaultdict
from itertools import product
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from study_io import read_csv, write_csv, write_json

CASE_STATES = {
    "I01_2ESS": (("ESS2", "ESS4"), False),
    "I01_ES2": (("ESS2",), False),
    "Iopen_ES2_ES4": (("ESS2", "ESS4"), True),
    "Iopen_ES2": (("ESS2",), True),
}
PHASE = ("3ph", "2ph", "2phg")
CURRENT_TEST = ("2ph", "2phg")
ELEMENTS = ("FX1", "FX2", "LF1", "LF2", "T1L", "T2L", "T1H", "T2H", "BC35")
BACKUP_PAIRS = (("FX1", "LF1"), ("FX2", "LF2"), ("LF1", "T1L"), ("LF2", "T2L"),
                ("T1L", "T1H"), ("T2L", "T2H"))


def check_i01(archive, model, sc):
    cfg = model.load_scheme("S2", {"link35": None})
    system = model.build(cfg)
    samples = sc.theta_samples(cfg)
    scan = sc.scan_mode(system, model.normal_mode(system, "island"), samples)
    expected = {(r["bus"], r["fault"], r["sample"]): r for r in read_csv(archive / "scheme2/sample_results.csv")
                if r["variant"] == "drawing2_direct"}
    checks = []
    for bi, ti, si in product(range(len(scan["buses"])), range(len(sc.FAULTS)), range(len(samples))):
        key = scan["buses"][bi], sc.FAULTS[ti], samples[si]["name"]
        row = expected[key]
        observed = float(scan["F"][2 + si, bi, ti, 0])
        ok = math.isfinite(observed)
        want_ok = row["converged"] == "True"
        error = abs(observed-float(row["ik_ka"])) if ok and want_ok else None
        checks.append(dict(bus=key[0], fault=key[1], sample=key[2], archived_converged=want_ok,
                           replay_converged=ok, delta_ka=error,
                           within_tolerance=ok == want_ok and (error is None or error <= 0.0001)))
    assert len(checks) == len(expected) and all(r["within_tolerance"] for r in checks)
    return checks


def archive_loads(cases_project):
    rows = read_csv(cases_project / "results/S2/03_ilmax.csv")
    return {r["branch"]: float(r["i_lmax_incl_n1_a"]) for r in rows if r["mode"] == "I01"}


def new_scan(model, sc, cfg, names, split, side, k_pcs):
    system = model.build(cfg)
    system.sources = [s for s in system.sources if s["kind"] != "ess" or s["id"] in names]
    mode = model.normal_mode(system, "island")
    if split:
        mode.update(BC35=0, BC10=0, GS35_2=int("ESS4" in names), GS10_2=int("ESS4" in names))
    system.sbus[1] = f"S{side}"
    original = sc.theta_samples(cfg)
    samples = [dict(t, k_pcs=k_pcs, neg_pcs="y2", ess_units="all",
                    pv_on=False, dg=False, motors=False)
               for t in original if "|k_pcs=" not in t["name"] and "|neg=" not in t["name"]]
    probe = sc.SeqNet(system, mode, samples[0], False)
    assert sorted(cv["id"] for cv in probe.conv if cv["kind"] == "gfm") == (
        sorted(names) if not split else [f"ESS{side*2}"])
    scan = sc.scan_mode(system, mode, samples)
    return mode, scan, samples


def quantities(state, side, limit, scan, samples, sc, pr, loads):
    fault_rows, window_rows, measured = [], [], []
    sample_names = [t["name"] for t in samples]
    bus_ids = {bus: i for i, bus in enumerate(scan["buses"])}
    relay_ids = {r["id"]: i for i, r in enumerate(scan["relays"])}
    type_ids = {fault: i for i, fault in enumerate(sc.FAULTS)}
    base = dict(state=state, section=side, limit_pu=limit)
    for bus, fault, si in product(bus_ids, type_ids, range(len(samples))):
        value = float(scan["F"][2+si, bus_ids[bus], type_ids[fault], 0])
        ok = math.isfinite(value)
        fault_rows.append(dict(**base, bus=bus, fault=fault, sample=sample_names[si],
                               converged=ok, ik_ka=value if ok else None))

    for name in ELEMENTS:
        if name not in relay_ids or not scan["active"][relay_ids[name]]:
            continue
        ri = relay_ids[name]
        relay = scan["relays"][ri]
        branch = relay["meas"][1]
        load = loads[branch]
        if name.startswith("T") and name.endswith("L"):
            load *= 35/10.5
        pt = relay_ids[name[:-1]+"L"] if name.startswith("T") and name.endswith("H") else ri
        pt_name = scan["relays"][pt]["bus"]
        reverse_ct = name in ("T1L", "T2L")
        records = []
        for bus, fault, si in product(bus_ids, PHASE, range(len(samples))):
            bi, ti = bus_ids[bus], type_ids[fault]
            q = scan["Q"][2+si, bi, ti]
            amps = float(q[ri, pr.QI])*1000
            if not math.isfinite(amps):
                continue
            rec = dict(**base, relay=name, bus=bus, fault=fault, sample=sample_names[si],
                       ct_a=amps, ct_bus=relay["bus"], pt_bus=pt_name, pt_vpp_pu=float(q[pt, pr.QVPP]),
                       pt_v2_pu=float(q[pt, pr.QV2]), local_vpp_pu=float(q[ri, pr.QVPP]),
                       forward=bool((scan["fwd"][ri, bi] != reverse_ct) or bus == relay["end"]))
            records.append(rec)
            measured.append(rec)
        endpoint = relay["end"]
        end = [r for r in records if r["bus"] == endpoint]
        current = [r for r in end if r["fault"] in CURRENT_TEST]
        if not current:
            continue
        end_min = min(current, key=lambda r: r["ct_a"])
        min_a = end_min["ct_a"]
        max_v = max(r["pt_vpp_pu"] for r in end)
        max_local_v = max(r["local_vpp_pu"] for r in end)
        ext = [r for r in records if not r["forward"] and r["pt_vpp_pu"] < 0.4]
        ext_a = max((r["ct_a"] for r in ext), default=0.0)
        k_sen = 1.3 if name in ("T1H", "T2H") else 1.5
        vcoc = pr.vcoc_window(load, min_a, max_v, external_current_low_voltage_max_a=ext_a,
                              current_sensitivity=k_sen)
        oc_lo = 1.2*1.5/0.95*load
        v2_min = min(r["pt_v2_pu"] for r in current if r["fault"] == "2ph")
        unavailable = [r for r in fault_rows if r["bus"] == endpoint and r["fault"] in PHASE
                       and not r["converged"]]
        window_rows.append(dict(
            **base, relay=name, end_bus=endpoint, pt_bus=pt_name, current_sensitivity_required=k_sen,
            load_proxy_a=load, min_ct_a=min_a, controlling_sample=end_min["sample"],
            controlling_fault=end_min["fault"], oc_lower_a=oc_lo, current_upper_a=vcoc["hi"],
            oc_within_window=oc_lo <= vcoc["hi"], vcoc_lower_a=vcoc["lo"], vcoc_within_window=vcoc["feasible"],
            external_low_v_ct_a=ext_a, end_max_pt_vpp_pu=max_v, end_max_local_vpp_pu=max_local_v,
            pt_sensitivity=vcoc["voltage_sensitivity"], local_pt_sensitivity=0.4/max_local_v if max_local_v else math.inf,
            independent_u2_min_pu=v2_min, independent_u2_upper_pu=v2_min/1.5,
            independent_u2_lower_pu=0.06, independent_u2_feasible=v2_min/1.5 >= 0.06,
            unresolved_end_phase=len(unavailable),
            unresolved_phase_in_island=sum(not r["converged"] for r in fault_rows if r["fault"] in PHASE),
        ))
    return fault_rows, window_rows, measured


def intersections(rows):
    out = []
    for limit, relay in product((1.5, 1.1), ELEMENTS):
        matches = [r for r in rows if r["limit_pu"] == limit and r["relay"] == relay]
        if not matches:
            continue
        hi = min(r["current_upper_a"] for r in matches)
        oc_lo = max(r["oc_lower_a"] for r in matches)
        vcoc_lo = max(r["vcoc_lower_a"] for r in matches)
        v_ok = min(r["pt_sensitivity"] for r in matches) >= 1.3
        hi_v2 = min(r["independent_u2_upper_pu"] for r in matches)
        out.append(dict(limit_pu=limit, relay=relay, states="|".join(r["state"] for r in matches),
                        oc_lower_a=oc_lo, vcoc_lower_a=vcoc_lo, upper_a=hi,
                        oc_window=oc_lo <= hi, vcoc_window=vcoc_lo <= hi and v_ok,
                        independent_u2_lower_pu=0.06, independent_u2_upper_pu=hi_v2,
                        independent_u2_window=hi_v2 >= 0.06,
                        missing_end_points=sum(r["unresolved_end_phase"] for r in matches)))
    return out


def coordinated(intersections):
    by_relay = {r["relay"]: r for r in intersections if r["limit_pu"] == 1.5}
    result = []
    for side in (1, 2):
        chain = (f"FX{side}", f"LF{side}", f"T{side}L", f"T{side}H")
        selected = [by_relay[r] for r in chain]
        current_scale = [1, 1, 1, 35/10.5]
        principles = ["OC" if r["oc_window"] else "VCOC" for r in selected]
        lower = [r["oc_lower_a" if p == "OC" else "vcoc_lower_a"]*s
                 for r, p, s in zip(selected, principles, current_scale)]
        upper = [r["upper_a"]*s for r, s in zip(selected, current_scale)]
        for i in range(1, len(chain)):
            lower[i] = max(lower[i], 1.1*lower[i-1])
        for i in range(len(chain)-2, -1, -1):
            upper[i] = min(upper[i], upper[i+1]/1.1)
        feasible = all(l <= h for l, h in zip(lower, upper)) and all(
            r["oc_window" if p == "OC" else "vcoc_window"] for r, p in zip(selected, principles))
        preferred = math.sqrt(lower[0]*upper[0]) if feasible else None
        for relay, p, l, h, scale in zip(chain, principles, lower, upper, current_scale):
            if feasible:
                preferred = max(math.sqrt(l*h), preferred if relay == chain[0] else 1.1*preferred)
            result.append(dict(relay=relay, principle=p, coordinated_lower_a=l/scale,
                               coordinated_upper_a=h/scale, pickup_candidate_a=preferred/scale if feasible else None,
                               full_chain_feasible=feasible))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("cases_project", type=Path)
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    sys.path.insert(0, str(args.cases_project.resolve()))
    from mgflow import model, sc, protection as pr

    regression = check_i01(args.archive, model, sc)
    write_csv(args.output / "i01_regression.csv", regression)
    loads = archive_loads(args.cases_project)
    cfg = model.load_scheme("S2", {"link35": None, "diesel": {"enabled": False}})
    faults, windows, measurements, topology = [], [], [], []
    for limit, (state, (sources, split)) in product((1.5, 1.1), CASE_STATES.items()):
        for side in ((1, 2) if split and "ESS4" in sources else (1,)):
            mode, scan, samples = new_scan(model, sc, cfg, sources, split, side, limit)
            topology.append(dict(state=state, section=side, limit_pu=limit, ess_online="|".join(sources),
                                 bc35=mode["BC35"], bc10=mode["BC10"], buses="|".join(scan["buses"]),
                                 gs35_2=mode["GS35_2"], gs10_2=mode["GS10_2"]))
            raw, win, measures = quantities(state, side, limit, scan, samples, sc, pr, loads)
            faults.extend(raw)
            windows.extend(win)
            measurements.extend(measures)
    summary = intersections(windows)
    write_csv(args.output / "faults.csv", faults)
    write_csv(args.output / "relay_measurements.csv", measurements)
    write_csv(args.output / "state_topology.csv", topology)
    write_csv(args.output / "windows.csv", windows)
    write_csv(args.output / "island_intersection.csv", summary)
    write_csv(args.output / "pickup_ranges.csv", coordinated(summary))
    audit = dict(regression_points=len(regression), regression_failures_retained=sum(not r["replay_converged"] for r in regression),
                 max_regression_delta_ka=max(r["delta_ka"] for r in regression if r["delta_ka"] is not None),
                 cases=len(topology), simulated_faults=len(faults), unsolved=sum(not r["converged"] for r in faults),
                 window_rows=len(windows), independent_negative_sequence_failures_1p5=[
                     r["relay"] for r in summary if r["limit_pu"] == 1.5 and not r["independent_u2_window"]])
    write_json(args.output / "verification.json", audit)
    print(audit)


if __name__ == "__main__":
    main()
