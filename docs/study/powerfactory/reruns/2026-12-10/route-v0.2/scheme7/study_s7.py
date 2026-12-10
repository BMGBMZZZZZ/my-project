"""S7 three-sequence protection study, including the December 9 primary drawing variant."""
import csv
import hashlib
import json
import math
import os
from collections import defaultdict
from pathlib import Path
import sys

os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"
import networkx as nx
import numpy as np

HERE=Path(__file__).resolve().parent
SOURCE=HERE.parent/"scheme2/source_cases/projects/tr4-typical"
sys.path.insert(0,str(SOURCE))
from mgflow import model as M, sc as SC, modes as MD, protection as PR


def read(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def save(name,rows):
    with (HERE/name).open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cases():
    # modes and feeder identifiers from the actual S7 source; separate grid, GFM, and diesel contributions.
    for layout in ("workflow_S7","drawing_5_2_7"):
        for state,grid,tie,ess,pv,motor,dg,anchor in (
            ("G01",True,True,"all",True,True,"","L1"),
            ("I01_PV_2ESS",False,True,"all",True,False,"","L1"),
            ("I01_2ESS",False,True,"all",False,False,"","L1"),
            ("I01_ES2",False,True,"min",False,False,"","L1")):
            yield layout,state,grid,tie,ess,pv,motor,dg,anchor
    for state,tie,ess,pv,motor,dg,anchor in (
        ("Iopen_2ESS",False,"all",False,False,"","L1"),
        ("Iopen_ES2",False,"min",False,False,"","L1"),
        ("Iclosed_DG1_2ESS",True,"all",False,False,"DG1","L1"),
        ("Iclosed_DG2_2ESS",True,"all",False,False,"DG2","L1"),
        ("Iopen_DG2_sectionII",False,"all",False,False,"DG2","L2")):
        yield "drawing_5_2_7",state,False,tie,ess,pv,motor,dg,anchor


def samples(cfg,grid,ess,pv,motor,dg):
    if grid:
        for side in ("min","max","base"):
            yield SC.theta_anchor(cfg,side)
        return
    # Isolate source availability, limit plateau, and negative sequence. Phase / ground scans are bolted.
    for stage,k in (("short",1.5),("sustained",1.1)):
        for strategy in ("y2","suppressed"):
            th=SC.theta_anchor(cfg,"base")
            th.update(name=f"{stage}_{strategy}",k_pcs=k,k_pv=(1.2 if stage=="short" else 1.1),
                      pv_on=pv,motors=motor,ess_units=ess,neg_pcs=strategy,neg="suppressed",dg=bool(dg))
            yield th


def topology(layout,state,grid,tie,ess,pv,motor,dg,anchor):
    cfg=M.load_scheme("S7")
    cfg["diesel"]["enabled"]=bool(dg)
    m=M.build(cfg)
    for b in m.branches:
        if layout=="drawing_5_2_7" and b["role"].startswith("col_"):
            b.update(f="L1",section=1)
    if dg:
        m.sources=[s for s in m.sources if s["kind"]!="dg" or s["id"]==dg]
    if layout=="drawing_5_2_7":
        for s in m.sources:
            if s["kind"] in ("pv","ess"):
                s["section"]=1
            if s["kind"]=="grid":
                s.update(bus="L2",section=2)
    mode=M.normal_mode(m,"grid" if grid else "island")
    mode.update(BC10=int(tie),GS10_1=1,GS10_2=int(not tie and bool(dg)))
    graph=nx.Graph()
    graph.add_nodes_from(m.buses)
    graph.add_edges_from((a,b) for a,b,_ in m.closed_edges(mode))
    live=set(nx.node_connected_component(graph,anchor))
    # SeqNet uses the component of sbus[1] as its analysis island.
    m.sbus[1]=anchor
    relays=SC.relay_points(m)
    for r in relays:
        if r["id"]=="IN1" and layout=="drawing_5_2_7":
            r["bus"]="L2"
    return cfg,m,mode,live,relays


def measure(net,v,r):
    kind,*parts=r["meas"]
    if kind=="branch":
        i012,idx=net.branch_current(v,*parts)
    elif kind=="source":
        i012,idx=net.source_current(v,*parts)
        if i012 is not None:
            i012=-i012
    else:
        return None
    if i012 is None:
        return None
    q=net.phase_quantities(i012,v[:,idx],idx)
    return dict(i_A=q["i_ka"]*1000,i2_A=abs(i012[2])*net.ibase[idx]*1000,
                three_i0_A=q["i0x3_a"],local_vpp_pu=q["vpp_pu"],local_v2_pu=q["v2_pu"],local_3u0_pu=q["v0x3_pu"])


def main():
    rev=(SOURCE.parents[1]/".tr4-source-revision").read_text(encoding="ascii").strip()
    assert rev=="db74192b72d0fa40a12c8371b75938935f40ec91"
    il=read(SOURCE/"results/S7/03_ilmax.csv")
    drawing_currents={}
    for regime in ("grid","island"):
        for scenario in ("base","stress"):
            for record in read(HERE/f"load_{regime}_{scenario}.csv"):
                key=(regime,record["branch"])
                drawing_currents[key]=max(drawing_currents.get(key,0.0),float(record["i_lmax_a"]))
    frows,measurements,windows,topos,nonconv,replay_check=[],[],[],[],[],[]
    archive={(r["mode"],r["bus"]):r for r in read(SOURCE/"results/S7/06_fault_levels.csv")}
    for args in cases():
        layout,state,grid,tie,ess,pv,motor,dg,anchor=args
        print(layout,state,flush=True)
        cfg,m,mode,live,relays=topology(*args)
        branches=[r for r in relays if r["bus"] in live and (r["meas"][0]=="branch" and r.get("end") in live and (not r["sw"] or mode.get(r["sw"])) or r["id"]=="IN1" and grid)]
        if layout=="workflow_S7" and state=="G01":
            legal,_=MD.enumerate_modes(m)
            assert {x["id"] for x in legal}=={"I01","I02","G01","G02"}
            for mid in ("G01","I01"):
                rec=next(x for x in legal if x["id"]==mid)
                scan=SC.scan_mode(m,rec["switches"],SC.theta_samples(cfg))
                ilm={r["branch"]:float(r["i_lmax_incl_n1_a"]) for r in il if r["mode"]==mid}
                for b in m.branches:
                    if b["role"].startswith("col_"): ilm[b["t"]]=ilm[b["id"]]
                allw=PR.windows_for_mode(m,scan,ilm,rec["regime"])
                for i,b in enumerate(scan["buses"]):
                    for t,fault in enumerate(SC.FAULTS):
                        a=archive[mid,b]
                        for suffix,reducer in (("lo",np.nanmin),("hi",np.nanmax)):
                            result=float(reducer(scan["F"][2:,i,t,0]))
                            want=float(a[f"{fault}_L2_{suffix}_ka"])
                            replay_check.append(dict(mode=mid,bus=b,fault=fault,envelope=suffix,computed_ka=result,archived_ka=want,
                                                     difference_ka=result-want,finite_samples=int(np.isfinite(scan["F"][2:,i,t,0]).sum()),
                                                     samples=len(scan["sample_names"])-2))
                save(f"workflow_{mid}_windows.csv",allw)
        bus_samples=defaultdict(dict)
        relay_samples=defaultdict(dict)
        for th in samples(cfg,grid,ess,pv,motor,dg):
            net=SC.SeqNet(m,mode,th,False)
            assert set(net.buses)==live
            energized=sorted({s[0] for s in net.src_stamps if not s[0].startswith("M")} | {c["id"] for c in net.conv})
            assert energized
            base=dict(layout=layout,state=state,sample=th["name"])
            topos.append(dict(**base,**mode,analyzed_component_anchor=anchor,energized_buses="|".join(sorted(live)),
                              excluded_nodes="|".join(sorted(set(m.buses)-live)),source_ids="|".join(energized),
                              motor_feedback=th["motors"],neg_pcs=th["neg_pcs"],k_pcs=th["k_pcs"],
                              edge_map="|".join(f"{bid}:{b1}-{b2}" for b1,b2,bid in m.closed_edges(mode)),
                              grid_bus=next(s["bus"] for s in m.sources if s["kind"]=="grid")))
            for b in net.buses:
                for fault in SC.FAULTS:
                    out=net.solve(b,fault)
                    sk=dict(**base,fault_bus=b,fault_type=fault)
                    ik=out["ik_ka"] if out["ok"] else None
                    frows.append(dict(**sk,converged=out["ok"],iterations=net.last["iters"],ik_ka=ik,
                                      three_i0_A=out["i0x3_a"] if out["ok"] else None))
                    bus_samples[b,fault][th["name"]]=ik
                    if not out["ok"]:
                        assert th["pv_on"]
                        check=SC.SeqNet(m,mode,dict(th,pv_on=False),False)
                        cf=check.solve(b,fault)
                        nonconv.append(dict(**sk,original_ok=False,original_iterations=net.last["iters"],
                                            changed="PV fault current blocked",paired_ok=bool(cf["ok"]),
                                            paired_iterations=check.last["iters"],paired_ik_ka=cf["ik_ka"] if cf["ok"] else None))
                        continue
                    for r in branches:
                        val=measure(net,out["V012"],r)
                        if val is None:
                            continue
                        row=dict(**sk,relay=r["id"],ct_bus=r["bus"],zone_end=r["end"],**val)
                        measurements.append(row)
                        relay_samples[r["id"],b,fault][th["name"]]=row
        # Remapped case uses separate low-side thresholds when BC10 now supplies all section II loads.
        expected={r["sample"] for r in topos if (r["layout"],r["state"])==(layout,state)}
        history={r["branch"]:float(r["i_lmax_incl_n1_a"]) for r in il if r["mode"]==("G01" if grid else "I01")}
        for r in branches:
            rid=r["id"]
            # Use project archive F-3/C-2/B-1/P-1. The critical quantity is current in this CT.
            branch=r["meas"][1]
            iload=history.get(branch,history.get(rid))
            if iload is None:
                continue
            source="workflow S7 archived connected-mode base/stress, same-regime N-1"
            if layout=="drawing_5_2_7":
                iload=drawing_currents[("grid" if grid else "island",branch if rid!="IN1" else "IN1")]
                source="drawing connected-mode 2x8760h operating envelope"
                if not grid and state!="I01_PV_2ESS":
                    source+="; reference loading assumed for changed source availability or fragment"
            endpoints=sorted(live) if rid=="IN1" else [r["end"]]  # broaden native L/F station range to all energized buses
            values=[v for b in endpoints for v in relay_samples[rid,b,"2ph"].values()]
            if not values: continue
            factor=cfg["protection"]["k_rel_III"]/cfg["protection"]["k_re"]
            sensitivity=1.2 if rid=="IN1" else 1.5
            fid="F-3" if rid.startswith(("LF","FX")) else "C-2" if rid.startswith(("PV","ESS")) else "B-1" if rid=="BC10" else "P-1"
            kss=1.0 if fid=="C-2" else float(M.val(cfg["motor"]["kss"]))
            lo=factor*iload*kss
            k=min(values,key=lambda z:z["i_A"]); hi=k["i_A"]/sensitivity
            valid=len(values)==len(endpoints)*len(expected)
            status="no_window_witness" if lo>hi else "feasible_for_samples" if valid else "coverage_incomplete"
            windows.append(dict(layout=layout,state=state,relay=rid,formula=fid,ct_bus=r["bus"],protected_end="|".join(endpoints),
                                ILmax_A=iload,ILmax_source=source,lower_A=lo,upper_A=hi,status=status,samples_complete=valid,
                                min_current_A=k["i_A"],controlling_sample=k["sample"],controlling_bus=k["fault_bus"],
                                max_local_vpp_pu=max(v["local_vpp_pu"] for v in values),min_local_v2_pu=min(v["local_v2_pu"] for v in values)))
        save("topology.csv",topos);save("faults.csv",frows);save("relay_measurements.csv",measurements);save("windows.csv",windows)
    assert max(abs(x["difference_ka"]) for x in replay_check)<0.00051
    save("workflow_replay.csv",replay_check);save("blocked_pv_counterfactual.csv",nonconv)
    audit={"git_sha":rev,"input_hashes":{f:digest(SOURCE/f) for f in ("schemes/S7.json","schemes/base.json","mgflow/sc.py","mgflow/model.py","mgflow/protection.py","results/S7/03_ilmax.csv","results/S7/06_fault_levels.csv")},
           "cases":len(list(cases())),"samples":len(topos),"attempts":len(frows),"converged":int(sum(x["converged"] for x in frows)),
           "missing":len(nonconv),"paired_PV_block_converged":sum(r["paired_ok"] for r in nonconv),"measurements":len(measurements),"windows":len(windows),"original_replay_entries":len(replay_check),
           "max_archive_delta_ka":max(abs(x["difference_ka"]) for x in replay_check)}
    (HERE/"verification.json").write_text(json.dumps(audit,indent=2),encoding="utf8")

if __name__=="__main__":
    main()



