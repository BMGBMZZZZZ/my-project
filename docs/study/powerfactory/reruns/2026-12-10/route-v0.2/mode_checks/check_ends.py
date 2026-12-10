"""MS-08. Compare two physical end currents across the ES2 collector, with ideal CTs."""
import csv
import os
import sys
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scheme2/source_cases/projects/tr4-typical"))
from mgflow import model, sc


def circuit(scheme, distance):
    cfg = model.load_scheme(scheme)
    if scheme == "S2":
        cfg["link35"] = None
    network = model.build(cfg)
    if scheme == "S7":
        for branch in network.branches:
            if branch["role"] in ("col_pv", "col_ess"):
                branch.update(f="L1", section=1)
        next(s for s in network.sources if s["kind"]=="grid").update(bus="L2", section=2)
    line = network.branch("C_ESS2")
    start, end = line["f"], line["t"]
    network.buses["MID"] = network.buses[start]
    network.branches.remove(line)
    for bid, f, t, factor in [("C_ES2_A",start,"MID",distance),("C_ES2_B","MID",end,1-distance)]:
        part = dict(line, id=bid, f=f, t=t)
        for val in ["r","x","len","c_nf"]:
            part[val] *= factor
        network.branches.append(part)
    return network, start, end


def compute():
    records = []
    for scheme in ("S2","S7"):
        states = ["island_all_storage","island_blackstart"] + (["grid"] if scheme=="S7" else [])
        for distance in [0.05,0.5,0.95]:
            net, start, end = circuit(scheme, distance)
            for state in states:
                mode = model.normal_mode(net, "grid" if state=="grid" else "island")
                th = sc.theta_anchor(net.cfg, "min")
                th.update(ess_units="min" if state=="island_blackstart" else "all", pv_on=False, motors=False, dg=False)
                solver = sc.SeqNet(net,mode,th,False)
                for fault in ["3ph","2ph"]:
                    for loc in ["MID",start,end,"X1","X2"]:
                        result = solver.solve(loc,fault)
                        iterations = 1200
                        if not result["ok"]:
                            iterations = 4800
                            result = solver.solve(loc,fault,max_it=iterations)
                        if not result["ok"]:
                            records.append(dict(scheme=scheme,state=state,segment_fraction=distance,location=loc,
                                                internal=int(loc=="MID"),fault=fault,converged=0,iteration_limit=iterations))
                            continue
                        va = result["V012"]
                        left, i = solver.branch_current(va,"C_ES2_A","f")
                        right, j = solver.branch_current(va,"C_ES2_B","t")
                        a = (sc.A @ left) * solver.ibase[i] * 1000
                        b = (sc.A @ right) * solver.ibase[j] * 1000
                        idiff = abs(a+b)
                        irest = (abs(a)+abs(b))/2
                        # Equal CT primary reference, both arrows point into the cable.
                        phase = int(idiff.argmax())
                        records.append(dict(scheme=scheme,state=state,segment_fraction=distance,location=loc,
                                     internal=int(loc=="MID"),fault=fault,converged=1,iteration_limit=iterations,ik_fault_a=result["ik_ka"]*1000,
                                     left_max_a=float(abs(a).max()),right_max_a=float(abs(b).max()),
                                     diff_max_a=float(idiff[phase]),restraint_same_phase_a=float(irest[phase]),
                                     phase="ABC"[phase]))
    assert len(records)==150
    file = HERE/"es2_two_ends.csv"
    with file.open("w",encoding="utf-8-sig",newline="") as f:
        writer = csv.DictWriter(f,fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


if __name__=="__main__":
    compute()
