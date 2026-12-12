"""Rebuild E2 from the unmodified D2 phase measurements. Python 3.10+, stdlib."""
import argparse
import csv
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
D2 = (HERE.parents[1] / "tr4_archive/TR4-PF-v0.11-2026-12-11/docs/study/"
      "powerfactory/reruns/2026-12-10/route-v0.11/d2_scheme2_single")
RATIO = 10.5 / 35 * 2 / math.sqrt(3)
K = 1.1
PHASE = {"3ph", "2ph", "2phg"}
KEY = ("state", "section", "limit_pu")


def ctx(r):
    return tuple(r[f] for f in KEY)


def read(src, file):
    with (src / file).open(encoding="utf-8-sig", newline="") as f:
        return [dict(r, line=i) for i, r in enumerate(csv.DictReader(f), 2)]


def write(out, name, rows):
    with (out / name).open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)


def index(rows, key):
    result = {key(r): r for r in rows}
    assert len(result) == len(rows), "duplicate D2 key"
    return result


def point(r):
    return ctx(r) + (r["bus"], r["fault"], r["sample"])


def load(src):
    topology = index(read(src, "state_topology.csv"), ctx)
    assert len(topology) == 10 and all(t["bc10"] == "0" for t in topology.values())
    faults = index(read(src, "faults.csv"), point)
    assert len(faults) == 4928 and all(r["converged"] == "True" for r in faults.values())
    old = index(read(src, "windows.csv"), lambda r: ctx(r) + (r["relay"],))
    data = read(src, "relay_measurements.csv")
    assert len(data) == 25344
    keyed = index(data, lambda r: point(r) + (r["relay"],))
    grouped = defaultdict(list)
    for r in data:
        for col in ("ct_a", "pt_vpp_pu", "pt_v2_pu", "local_vpp_pu"):
            r[col] = float(r[col])
            assert math.isfinite(r[col]) and r[col] >= 0
        assert point(r) in faults and r["fault"] in PHASE
        assert r["forward"] in ("True", "False")
        grouped[ctx(r) + (r["relay"], r["bus"])].append(r)
    for t, top in topology.items():
        for relay in (k[-1] for k in old if k[:3] == t):
            for bus in top["buses"].split("|"):
                rows = grouped[t + (relay, bus)]
                assert len(rows) == 33 and {r["fault"] for r in rows} == PHASE
    return topology, old, keyed, grouped


def window(t, relay, bus, applicable, old, group):
    w = old[t + (relay,)]
    rows = group[t + (relay, bus)]
    forward = not (relay == "BC35" and bus == "S1")
    assert all((r["forward"] == "True") == forward for r in rows)
    assert all(r["pt_bus"] == w["pt_bus"] for r in rows)
    if relay.endswith("H"):
        assert all(r["ct_bus"] == "S"+bus[-1] and r["pt_bus"] == bus for r in rows)
    # Reproduce D2 on 2ph/2phg and guard against a lower 3ph current.
    weak = min((r for r in rows if r["fault"] != "3ph"), key=lambda r: r["ct_a"])
    lowest = min(rows, key=lambda r: r["ct_a"])
    vmax = max(rows, key=lambda r: r["pt_vpp_pu"])
    u2 = min((r for r in rows if r["fault"] == "2ph"), key=lambda r: r["pt_v2_pu"])
    if relay != "BC35" or bus == "S2":
        assert math.isclose(weak["ct_a"], float(w["min_ct_a"]), rel_tol=1e-10)
    if applicable:
        assert lowest["ct_a"] == weak["ct_a"], (t, relay, bus)
    load = float(w["load_proxy_a"])
    oc = 1.2 * 1.5 / .95 * load
    vc = 1.2 / .95 * load
    if relay != "BC35":
        vc = max(vc, 1.2 * float(w["external_low_v_ct_a"]))
        assert math.isclose(vc, float(w["vcoc_lower_a"]), rel_tol=1e-10)
    principle = ("DIR_VCOC" if relay == "BC35" else "VCOC" if relay.startswith("T") else "OC")
    sensitivity = 1.3 if relay == "BC35" or relay.endswith("H") else 1.5
    vsen = .4 / vmax["pt_vpp_pu"] if vmax["pt_vpp_pu"] else math.inf
    lower = oc if principle == "OC" else vc
    upper = weak["ct_a"] / sensitivity
    return dict(**dict(zip(KEY, t)), relay=relay, target_bus=bus,
                applicable=applicable, principle=principle,
                expected_forward=forward, ct_bus=weak["ct_bus"], pt_bus=weak["pt_bus"],
                load_proxy_a=load, d2_window_line=w["line"], oc_lower_a=oc, vcoc_lower_a=vc,
                lower_a=lower, required_sensitivity=sensitivity, upper_a=upper if applicable else None,
                upper_at_k15_a=weak["ct_a"]/1.5 if applicable else None,
                window_ok=applicable and upper >= lower and (principle == "OC" or vsen >= 1.3),
                min_ct_a=weak["ct_a"], source_line=weak["line"], fault=weak["fault"], sample=weak["sample"],
                min_all_phase_a=lowest["ct_a"], all_phase_line=lowest["line"],
                max_pt_pu=vmax["pt_vpp_pu"], pt_line=vmax["line"], pt_sensitivity=vsen,
                independent_u2_upper_pu=u2["pt_v2_pu"]/1.5, u2_line=u2["line"],
                independent_u2_window_ok=applicable and u2["pt_v2_pu"]/1.5 >= .06,
                independent_u2_enabled=False)


def settings_base(windows):
    """Use shared settings across equivalent sides. The BC value is isolated if the chain fails."""
    base = [r for r in windows if r["limit_pu"] == "1.5" and r["applicable"] and not r["relay"].endswith("L")]
    groups = defaultdict(list)
    for r in base:
        groups[family(r)].append(r)
    lo = {k: max(r["lower_a"] for r in g) for k, g in groups.items()}
    hi = {k: min(r["upper_a"] for r in g) for k, g in groups.items()}
    # D6 LF first, FX subject to LF. Exclude only the demonstrably infeasible BC edge.
    lf = math.sqrt(max(lo["LF"], K*lo["FX"]) * min(hi["LF"], hi["TH"]/(K*RATIO)))
    picks = dict(FX=math.sqrt(lo["FX"]*min(hi["FX"], lf/K)), LF=lf,
                 TH=max(math.sqrt(lo["TH"]*hi["TH"]), K*RATIO*lf),
                 BC35=math.sqrt(lo["BC35"]*hi["BC35"]))
    bounds = []
    for k, g in groups.items():
        a = min(g, key=lambda r: r["upper_a"])
        b = max(g, key=lambda r: r["lower_a"])
        bounds.append(dict(family=k, independent_lower_a=lo[k], independent_upper_a=hi[k],
                           d2_window_line=b["d2_window_line"], source_line=a["source_line"],
                           controlling_state=a["state"], controlling_relay=a["relay"], target_bus=a["target_bus"],
                           pickup_a=picks[k], restricted_by="LF/1.1" if k == "FX" else "",
                           applied_upper_a=min(hi[k],lf/K) if k == "FX" else hi[k],
                           load_margin_ratio=picks[k]/lo[k], sensitivity_margin_ratio=hi[k]/picks[k]))
    return picks, bounds


def family(w):
    return "BC35" if w["relay"] == "BC35" else "TH" if w["relay"].endswith("H") else w["relay"][:2]


def tie_path(t, side, top, grouped, keyed, pairs):
    """A closed tie only supplies the transformer from sources on its opposite side."""
    if top["bc35"] == "0":
        return "OPEN", None, None, None
    src = set(top["ess_online"].split("|"))
    local = "ESS"+str(2*int(side)) in src
    other = "ESS"+str(6-2*int(side)) in src
    mode = "SPLIT_INFEED" if local and other else "SERIES" if other else "NO_REMOTE_SOURCE"
    observations = []
    for prefix in "LFX":
        for b in grouped[t + ("BC35", prefix+side)]:
            tr = keyed[point(b) + ("T"+side+"H",)]
            assert tr["forward"] == "True" and (b["forward"] == "True") == (side == "2")
            ratio = b["ct_a"]/tr["ct_a"]
            rec = dict(**dict(zip(KEY, t)), target_bus="S"+side, path=mode,
                       bus=b["bus"], fault=b["fault"], sample=b["sample"],
                       bc_line=b["line"], th_line=tr["line"], bc_a=b["ct_a"], th_a=tr["ct_a"],
                       bc_forward=b["forward"], th_forward=tr["forward"], bc_over_th=ratio)
            observations.append(rec)
            pairs.append(rec)
    assert len(observations) == 99
    high = max(observations, key=lambda r: r["bc_over_th"])
    low = min(r["bc_over_th"] for r in observations)
    if mode == "SERIES":
        assert low >= .99999 and high["bc_over_th"] <= 1.00001
    elif mode == "SPLIT_INFEED":
        assert 0 < low <= high["bc_over_th"] < 1
    else:
        assert high["bc_over_th"] < .1
    return mode, low, high, 1.0 if mode == "SERIES" else high["bc_over_th"] if other else None


def calculate(src, out):
    topology, old, keyed, group = load(src)
    windows, pairs, paths = [], [], {}
    for t, top in topology.items():
        for side in ("1", "2"):
            if "L"+side not in top["buses"].split("|"):
                continue
            mode, low, high, factor = tie_path(t, side, top, group, keyed, pairs)
            nodes = [window(t, relay, end+side, True, old, group) for relay, end in
                     (("FX"+side, "X"), ("LF"+side, "F"), ("T"+side+"H", "L"))]
            windows.extend(nodes)
            windows.append(window(t, "T"+side+"L", "L"+side, True, old, group))
            if top["bc35"] == "1":
                bc = window(t, "BC35", "S"+side, factor is not None, old, group)
                windows.append(bc)
                nodes.append(bc)
            paths[t + (side,)] = mode, low, high, factor, nodes
    picks, bounds = settings_base(windows)
    settings, coordination, chains, remote = [], [], [], []
    for key, (mode, low, high, factor, nodes) in paths.items():
        t, side = key[:3], key[3]
        label = dict(**dict(zip(KEY, t)), side=side, bc_path=mode)
        scale = [None, 1., RATIO, factor]
        active = [r for r in nodes if r["applicable"]]
        lower = [r["lower_a"] for r in active]
        upper = [r["upper_a"] for r in active]
        for i in range(1, len(active)):
            lower[i] = max(lower[i], K*scale[i]*lower[i-1])
        for i in range(len(active)-2, -1, -1):
            upper[i] = min(upper[i], upper[i+1]/(K*scale[i+1]))
        feasible = all(l <= u for l, u in zip(lower, upper)) and all(r["window_ok"] for r in active)
        local = []
        if feasible:
            for i, (l, u) in enumerate(zip(lower, upper)):
                local.append(max(math.sqrt(l*u), K*scale[i]*local[-1] if i else 0.))
                assert l <= local[-1] <= u+1e-9
        path_ok = True
        for i, w in enumerate(nodes):
            p = picks[family(w)]
            is_bc = w["relay"] == "BC35"
            applicable = w["applicable"]
            elem_ok = applicable and w["window_ok"] and w["lower_a"] <= p <= w["upper_a"]
            ratio = p/(picks[family(nodes[i-1])]*scale[i]) if i and applicable else None
            edge_ok = ratio >= K if ratio is not None else None
            path_ok = path_ok and elem_ok and edge_ok is not False
            if i:
                coordination.append(dict(**label, downstream=nodes[i-1]["relay"], upstream=w["relay"],
                    target_bus=w["target_bus"], applicable=applicable, scale=scale[i],
                    min_observed_bc_over_th=low if is_bc else None,
                    max_observed_bc_over_th=high["bc_over_th"] if is_bc else None,
                    bc_line=high["bc_line"] if is_bc else None, th_line=high["th_line"] if is_bc else None,
                    downstream_a=picks[family(nodes[i-1])], upstream_a=p,
                    required_at_candidate_a=K*picks[family(nodes[i-1])]*scale[i] if applicable else None,
                    coordination_ratio=ratio, ratio_ok=edge_ok, min_required_a=lower[i] if applicable else None,
                    independent_upper_a=w["upper_a"], chain_upper_a=upper[i] if applicable else None,
                    chain_feasible=feasible if applicable else None))
            if family(w) in ("TH", "BC35", "LF"):
                for prefix in {"TH":"FX", "BC35":"L", "LF":"X"}[family(w)]:
                    rows = group[t+(w["relay"], prefix+side)]
                    assert all((r["forward"] == "True") == w["expected_forward"] for r in rows)
                    weak = min(rows, key=lambda r: r["ct_a"])
                    vmax = max(rows, key=lambda r: r["pt_vpp_pu"])
                    remote.append(dict(**label, relay=w["relay"], target_bus=prefix+side, applicable=applicable,
                        pickup_a=p, min_ct_a=weak["ct_a"], source_line=weak["line"], sample=weak["sample"],
                        fault=weak["fault"], current_sensitivity=weak["ct_a"]/p,
                        current_ok=weak["ct_a"]/p >= 1.2 if applicable else None,
                        max_pt_pu=vmax["pt_vpp_pu"], pt_line=vmax["line"],
                        voltage_ok=vmax["pt_vpp_pu"]*1.3 <= .4 if applicable and w["principle"]!="OC" else None))
            settings.append(dict(**label, relay=w["relay"], target_bus=w["target_bus"], pickup_a=p,
                principle=w["principle"], applicable=applicable, element_ok=elem_ok, path_ok=path_ok,
                expected_forward=w["expected_forward"], source_line=w["source_line"], ct_bus=w["ct_bus"],
                pt_bus=w["pt_bus"], current_sensitivity=w["min_ct_a"]/p, required_sensitivity=w["required_sensitivity"],
                allowable_load_a=p*.95/1.2/(1.5 if w["principle"] == "OC" else 1),
                coordination_ratio=ratio, independent_lower_a=w["lower_a"], independent_upper_a=w["upper_a"],
                chain_lower_a=lower[i] if applicable else None, chain_upper_a=upper[i] if applicable else None,
                local_candidate_a=local[i] if feasible and applicable else None,
                full_chain_feasible=feasible if applicable else None))
        chains.append(dict(**label, active_chain=">".join(r["relay"] for r in active),
            feasible_with_retuning=feasible, fixed_candidate_ok=next(r["path_ok"] for r in reversed(settings) if r["applicable"]),
            minimum_bc_a=lower[3] if factor else None, maximum_bc_a=upper[3] if factor else None,
            infeasible_elements="|".join(r["relay"] for r in active if not r["window_ok"]),
            binding_conflicts="|".join(r["relay"] for j,r in enumerate(active) if lower[j] > r["upper_a"])))
    assert len(settings) == 50 and len(windows) == 64 and len(chains) == 14
    assert len(pairs) == 792 and len(remote) == 50
    write(out, "windows.csv", windows)
    write(out, "baseline.csv", bounds)
    write(out, "settings.csv", settings)
    write(out, "coordination.csv", coordination)
    write(out, "through_currents.csv", pairs)
    write(out, "remote.csv", remote)
    write(out, "chains.csv", chains)
    audit = dict(source_sha256={f:hashlib.sha256((src/f).read_bytes()).hexdigest() for f in
                 ("relay_measurements.csv","faults.csv","windows.csv","state_topology.csv")},
                 d2_phase_records=len(keyed), d2_converged_faults=4928, checked_pairs=len(pairs),
                 fixed_pickup_a=picks, paths=len(chains), fixed_paths_ok=sum(r["fixed_candidate_ok"] for r in chains),
                 paths_feasible_with_retuning=sum(r["feasible_with_retuning"] for r in chains))
    (out/"verification.json").write_text(json.dumps(audit, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(audit, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=D2)
    parser.add_argument("--output", type=Path, default=HERE)
    opt = parser.parse_args()
    opt.output.mkdir(parents=True, exist_ok=True)
    calculate(opt.source, opt.output)
