"""Check E2 results against D2 independently of recompute.py. No output files."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_SOURCE = (HERE.parents[1] / "tr4_archive/TR4-PF-v0.11-2026-12-11/docs/study/"
                  "powerfactory/reruns/2026-12-10/route-v0.11/d2_scheme2_single")


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def check(actual, expected):
    assert math.isclose(float(actual), float(expected), rel_tol=1e-10, abs_tol=1e-10), (actual, expected)


def main(src, out):
    hashes = json.loads((out/"verification.json").read_text(encoding="utf-8"))["source_sha256"]
    for name, digest in hashes.items():
        assert hashlib.sha256((src/name).read_bytes()).hexdigest() == digest
    m = dict(enumerate(read(src/"relay_measurements.csv"), 2))
    w0 = dict(enumerate(read(src/"windows.csv"), 2))
    w = read(out/"windows.csv")
    settings = read(out/"settings.csv")
    remote = read(out/"remote.csv")
    paired = read(out/"through_currents.csv")
    chains = read(out/"chains.csv")
    assert list(map(len,(m,w,settings,remote,paired,chains))) == [25344,64,50,50,792,14]
    key = ("state","section","limit_pu","relay")
    for r in w + remote:
        q = m[int(r["source_line"])]
        assert all(q[k] == r[k] for k in key + ("sample","fault")) and r["target_bus"] == q["bus"]
        assert (q["forward"]=="False") == (q["relay"]=="BC35" and q["bus"].endswith("1"))
        check(r["min_ct_a"], q["ct_a"])
        check(r["max_pt_pu"], m[int(r["pt_line"])]["pt_vpp_pu"])
        if "u2_line" in r:
            check(r["independent_u2_upper_pu"],float(m[int(r["u2_line"])]["pt_v2_pu"])/1.5)
            check(r["load_proxy_a"],w0[int(r["d2_window_line"])]["load_proxy_a"])
            if r["applicable"] == "True":
                check(r["upper_a"], float(q["ct_a"])/float(r["required_sensitivity"]))
        else:
            check(r["current_sensitivity"], float(q["ct_a"])/float(r["pickup_a"]))
    for r in paired:
        a, b = (m[int(r[k])] for k in ("bc_line","th_line"))
        assert a["relay"] == "BC35" and b["relay"] == "T"+r["target_bus"][-1]+"H"
        assert all(a[k] == b[k] == r[k] for k in ("state","section","limit_pu","bus","fault","sample"))
        check(r["bc_over_th"], float(a["ct_a"])/float(b["ct_a"]))
    # Infimum on the series path uses the unadjusted TH load floor, not its selected pickup.
    for lim in ("1.5","1.1"):
        subset = [r for r in chains if r["limit_pu"] == lim]
        assert len(subset)==7
        assert sum(r["fixed_candidate_ok"]=="True" for r in subset) == (6 if lim=="1.5" else 0)
        assert sum(r["feasible_with_retuning"]=="True" for r in subset) == (6 if lim=="1.5" else 2)
        series, = [r for r in subset if r["bc_path"] == "SERIES"]
        assert series["state"]=="I01_ES2" and series["side"]=="2"
        check(series["minimum_bc_a"], 306*1.2/.95*1.1)
        amps = min(float(r["ct_a"]) for r in m.values() if r["state"]=="I01_ES2" and
                   r["limit_pu"]==lim and r["relay"]=="BC35" and r["bus"]=="S2")
        check(series["maximum_bc_a"], amps/1.3)
        assert float(series["maximum_bc_a"]) < float(series["minimum_bc_a"])
    for r in settings:
        q = m[int(r["source_line"])]
        check(r["current_sensitivity"],float(q["ct_a"])/float(r["pickup_a"]))
        check(r["allowable_load_a"], float(r["pickup_a"])*.95/(1.8 if r["principle"]=="OC" else 1.2))
        if r["applicable"]=="False":
            assert r["relay"]=="BC35" and r["state"]=="I01_ES2" and r["target_bus"]=="S1"
            assert r["path_ok"]=="False" and not r["local_candidate_a"]
        if r["path_ok"]=="True":
            assert r["element_ok"]=="True"
            if r["coordination_ratio"]:
                assert float(r["coordination_ratio"])>=1.1
    assert sum(r["current_ok"]=="False" for r in remote)==10
    assert all(r["limit_pu"]=="1.1" and r["relay"].endswith("H") for r in remote if r["current_ok"]=="False")
    print("E2 OK: 4 input hashes, 64 windows, 792 CT pairs, 50 pickups, 50 remote checks, 14 paths.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    main(args.source, args.output)
