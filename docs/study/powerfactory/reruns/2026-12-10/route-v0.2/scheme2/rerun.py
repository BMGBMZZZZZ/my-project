"""Rebuild drawing 2 with transformer HV terminals at S1/S2; retain upstream case as regression."""
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import sys

os.environ["OPENBLAS_NUM_THREADS"]="1"
os.environ["MKL_NUM_THREADS"]="1"
import numpy as np

HERE=Path(__file__).resolve().parent
SRC=HERE/"source_cases/projects/tr4-typical"
WF=HERE/"source_workflow/cases/tr4-typical"
sys.path.insert(0,str(SRC))
from mgflow import model as M, sc as SC, protection as PR


def read(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def save(path,rows):
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def finite(v):
    return float(v) if v is not None and math.isfinite(v) else ""


def drawing_model():
    cfg=M.load_scheme("S2",{"link35":None})
    return cfg,M.build(cfg)


def run():
    compare={r["bus"]:r for r in read(SRC/"results/S2/06_fault_levels.csv") if r["mode"]=="I01"}
    reference=json.loads((WF/"asym/tr4-S2-I01.json").read_text(encoding="utf-8"))
    windows0={(r["relay"],r["formula"],r["function"]):r for r in reference["windows"]}
    faults,raw,windows,topology,stats=[],[],[],[],[]
    for variant,over in [("source_R2",{}),("drawing2_direct",{"link35":None})]:
        cfg=M.load_scheme("S2",over)
        if variant=="drawing2_direct":
            cfg,model=drawing_model()
        else:
            model=M.build(cfg)
        mode=M.normal_mode(model,"island")
        samples=SC.theta_samples(cfg)
        assert cfg["drawing"]==2 and cfg["grid_connected"] is False
        assert mode["BC35"] and not mode["BC10"] and not cfg["diesel"]["enabled"]
        assert {key:int(v) for key,v in reference["switches"].items() if key in mode}==mode
        if variant=="drawing2_direct":
            assert "H1" not in model.buses and model.branch("T1")["f"]=="S1" and model.branch("T2")["f"]=="S2"
        for b in model.branches:
            topology.append(dict(variant=variant,branch=b["id"],kind=b["kind"],from_bus=b["f"],to_bus=b["t"],role=b["role"]))
        result=SC.scan_mode(model,mode,samples)
        print(variant,len(result["buses"]),result["nonconv"],flush=True)
        f=result["F"]
        diffs=[]
        for j,bus in enumerate(result["buses"]):
            for t,typ in enumerate(SC.FAULTS):
                vals=f[2:,j,t,0]
                lo,hi=np.nanmin(vals),np.nanmax(vals)
                faults.append(dict(variant=variant,bus=bus,kv=model.buses[bus],fault=typ,min_ka=float(lo),max_ka=float(hi),
                                   min_sample=samples[np.nanargmin(vals)]["name"],max_sample=samples[np.nanargmax(vals)]["name"],
                                   solved=int(np.isfinite(vals).sum()),samples=len(samples),min_3i0_a=float(np.nanmin(f[2:,j,t,1])),
                                   max_3i0_a=float(np.nanmax(f[2:,j,t,1]))))
                if variant=="source_R2":
                    diffs.extend([abs(float(lo)-float(compare[bus][typ+"_L2_lo_ka"])),abs(float(hi)-float(compare[bus][typ+"_L2_hi_ka"]))])
                for sn,s in enumerate(samples):
                    raw.append(dict(variant=variant,bus=bus,fault=typ,sample=s["name"],ik_ka=finite(vals[sn]),
                                    earth_current_a=finite(f[2+sn,j,t,1]),converged=bool(np.isfinite(vals[sn]))))
        # These voltage/earth/differential functions do not use load maxima.
        # Do not import historical full-load currents into the direct topology.
        win=PR.windows_for_mode(model,result,{}, "island")
        wr=[]
        for row in win:
            if row["formula"] not in ("V-1","V-2","F-5","C-5","L35-7","F-6","GS-3","GS-4","BUS-1","F-7","L35-1","T-1"):
                continue
            windows.append(dict(variant=variant,relay=row["relay"],bay=row["bay"],formula=row["formula"],function=row["function"],
                                unit=row["unit"],lo=finite(row["lo"]),hi=finite(row["hi"]),within_window=row["feasible"],
                                basis_lo=row["basis_lo"],basis_hi=row["basis_hi"]))
            key=(row["relay"],row["formula"],row["function"])
            if variant=="source_R2" and key in windows0:
                old=windows0[key]
                for side in ("lo","hi"):
                    if old[side] is not None:
                        wr.append(abs(old[side]-row[side]))
                assert row["feasible"]==old["feasible"]
        stats.append(dict(variant=variant,n_nodes=len(result["buses"]),n_fault_types=len(SC.FAULTS),n_samples=len(samples),
                          attempts=f[2:,:,:,0].size,converged=int(np.isfinite(f[2:,:,:,0]).sum()),unconverged=result["nonconv"],
                          regression_ik_paired=len(diffs),regression_ik_max_err_ka=max(diffs,default=None),
                          regression_window_values=len(wr),regression_window_abs_max_err=max(wr,default=None)))
        if diffs:
            assert max(diffs)<0.00051 and max(wr)<0.1
    for name,rows in [("fault_envelopes",faults),("sample_results",raw),("windows",windows),("branches",topology)]:
        save(HERE/(name+".csv"),rows)
    src=[SRC/"schemes/S2.json",SRC/"schemes/base.json",SRC/"mgflow/model.py",SRC/"mgflow/sc.py",SRC/"mgflow/protection.py",
         SRC/"results/S2/06_fault_levels.csv",WF/"asym/tr4-S2-I01.json"]
    v=dict(cases_commit="db74192b72d0fa40a12c8371b75938935f40ec91",workflow_commit="231e9ff8233d857c4ac8e23a7eea54b49a4c62de",
           variants=stats,inputs_sha256={p.relative_to(HERE).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in src})
    (HERE/"verification.json").write_text(json.dumps(v,indent=2),encoding="utf-8")


if __name__=="__main__":
    run()
