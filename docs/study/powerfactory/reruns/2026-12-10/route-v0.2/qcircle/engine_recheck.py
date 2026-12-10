"""Study-only E3 control variant. Recompute selected operating modes without changing repository inputs."""
import csv
import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from collections import Counter
from pathlib import Path

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
REPO=ROOT/"TR4_T4_my-project"
INPUTS=ROOT/"outputs/tr4_t4_20261210_094015/ci_inputs_20261210"
RESULTS=REPO/"docs/study/results"
DATA=RESULTS/"pf_handover/T4"
OUT=HERE/"engine"
BESS=["BESS_"+c for c in "ABCD"]
os.environ.update(OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1",NUMBA_DISABLE_JIT="1")


def rows(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def put(path,data):
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(data[0]))
        w.writeheader()
        w.writerows(data)


def setup(revised):
    global inp,cfg,kernel,judge,events,sections,controlled,read_last
    # Load the checkout's study code and the prior locked native solver wheel.
    # Import perunit before adding python/ so the installed native extension stays in its package.
    sys.path[:] = [s for s in sys.path if s != str(REPO/'python')]
    import perunit
    from perunit import _native
    sys.path.insert(0,str(REPO/"python"))
    from perunit_study import config,control,criteria,e2,solve
    from perunit_study.kernel import Kernel
    from perunit_study.pf.common import load
    cfg=config.load()
    inp=load(INPUTS/"cases",INPUTS/"sections",RESULTS,cfg)
    kernel=Kernel.from_cases(inp.cases)
    events={e.id:e for e in inp.events}
    sections={s.id:s for s in inp.sections}
    if revised:
        native_solve=solve.solve
        native_share=solve.share
        def limited_share(total,members,sn,limits,reference):
            return native_share(total,members,sn,limits,None)
        solve.share=limited_share
        def bounded(network,state,dispatch,contingency,**kwargs):
            ratings={m:network.equipment[m].sn_mva for m in BESS}
            cap=dict(ratings)
            for count in range(18):
                for m,h in cap.items():
                    network.items[m]["q_min_mvar_source"]=-h
                    network.items[m]["q_max_mvar_source"]=h
                r,o=native_solve(network,state,dispatch,contingency,**kwargs)
                if not r.converged:return r,o
                obs={m:r.source_pq[m] for m in BESS if m in r.source_pq}
                if count==0 and all(math.hypot(*pq)<=ratings[m]+1e-5 for m,pq in obs.items()):return r,o
                proposed={m:math.sqrt(max(0,ratings[m]**2-p*p)) for m,(p,q) in obs.items()}
                if all(abs(cap[m]-h)<1e-5 for m,h in proposed.items()):
                    if any(math.hypot(*pq)>ratings[m]+1e-5 for m,pq in obs.items()):r.converged=False
                    return r,o
                cap.update(proposed)
            r.converged=False
            return r,o
        control.solve=bounded
        def grid(network,state,r,out,run,config,log):
            if not r.converged:return state,r,out
            members=control.grid_bess(network,r)
            if not members:return state,r,out
            rule=config["controls"]["grid_bess_compensation"]
            sn={m:network.equipment[m].sn_mva for m in members}
            cap={m:math.sqrt(max(0,sn[m]**2-r.source_pq.get(m,(0,0))[0]**2)) for m in members}
            limits={m:(-h,h) for m,h in cap.items()}
            total=sum(state.converter_q.values())
            mx=sum(cap.values())
            for _ in range(int(rule["max_iterations"])):
                p,q=control._exchange(r)
                difference=q-criteria.pcc_reactive_limit(p,config)
                if abs(difference)<=rule["tolerance_mvar"] or (total<=-mx and difference<0) or (total>=mx and difference>0):break
                total=min(mx,max(-mx,total+difference))
                split,_,_=native_share(total,members,sn,limits,None)
                trial=control._with_converter_q(state,split)
                tested,solved=run(trial)
                if not tested.converged:break
                state,r,out=trial,tested,solved
                log.converter_q_changes+=1
            return state,r,out
        control._bess_grid=grid
    original=control.solve_with_controls
    read_last=[]
    def capture(*args,**kwargs):
        r,st,log=original(*args,**kwargs)
        read_last[:]=[r]
        return r,st,log
    e2.solve_with_controls=capture
    controlled=control.solve_with_controls
    judged=[f for f in criteria.E3_CRITERIA if f not in (criteria.short_circuit,criteria.peak_current)]
    judge=e2.make_judge(inp.network,kernel,cfg,judged=judged)


def run_job(job):
    from perunit_study import e2
    from perunit_study.inputs import Scenario,Section
    from perunit_study.matrix import Verdict,cell_from_verdicts
    if job["kind"]=="hour":
        dispatch=job["dispatch"]
        section=Section("hour "+str(job["hour"]),"G","hourly",dispatch)
    else:section=sections[job["section"]]
    m=inp.modes[job["mode"]]
    event=events[job["event"]]
    if job["kind"]=="hour":
        st=inp.network.initial_state(m.switches,config=cfg)
        r,_,_=controlled(inp.network,st,section.dispatch_mw,event,config=cfg,kernel=kernel,voltage_tier="normal")
        record={}
        verdicts=[]
    else:
        first=job["references"][0]
        scenario=Scenario(section,first["availability"],event)
        cell=judge(scenario,m)
        r=read_last[0]
        record=cell.record
        verdicts=list(cell.verdicts)
    pq=[(k,*r.source_pq[k]) for k in BESS if k in r.source_pq] if r.converged else []
    result=[]
    for ref in job["references"]:
        v=list(verdicts)
        for name in ("short_circuit","peak_current"):
            margin=ref.get("margin_"+name,"")
            if margin!="":
                x=float(margin)
                v.append(Verdict(name,x>=0,x,"archived E3 margin"))
        combined=cell_from_verdicts(v,cfg["binding_order"])
        pcc={f"grid_{field}":sum(x[i] for x in r.grid_pq.values()) if r.grid_pq else "" for i,field in enumerate(("p_mw","q_mvar"))}
        result.append(dict(kind=job["kind"],cell_id=ref["cell_id"],hour=job.get("hour",""),old_adopted=ref.get("stored_text",""),
            revised=e2.cell_text(combined) if job["kind"]!="hour" else "",solved=int(r.converged),
            vm_min_pu=record.get("vm_min_pu",""),vm_max_pu=record.get("vm_max_pu",""),**pcc,
            bess_peak_mva=max((math.hypot(p,q) for k,p,q in pq),default=""),
            bess_pq=json.dumps(pq,separators=(",",":")),dispatch_matches_availability=ref.get("matched",""),
            capacitors_in=record.get("capacitors_in",""),criterion_margins=json.dumps({v.criterion:v.margin for v in combined.verdicts if v.evaluated},separators=(",",":")),failed=";".join(combined.failed),margin_voltage=next((v.margin for v in verdicts if v.criterion=="voltage"),"")))
    return result


def jobs():
    from perunit_study import e2
    from perunit_study.inputs import Scenario,dispatch_matches
    table=rows(DATA/"reference/adopted_margins.csv")
    grouped={}
    physical=set()
    for r in table:
        cell,mid=r["cell_id"].split("@")
        sid,av,eid=cell.split("|")
        scenario=Scenario(sections[sid],av,events[eid])
        match=dispatch_matches(scenario.section,av,cfg)
        tier=e2.voltage_tier(scenario,match,cfg)
        ref=dict(r,availability=av,matched=int(match))
        k=sid,mid,eid,tier
        physical.add((sid,mid,eid))
        grouped.setdefault(k,dict(kind="adopted",section=sid,mode=mid,event=eid,references=[]))["references"].append(ref)
    for r in rows(HERE/"original_24_high_voltage_retest.csv"):
        sid,mid,eid=[r[k] for k in ("section_id","mode_id","event_id")]
        if (sid,mid,eid) not in physical:
            k=sid,mid,eid,"post_contingency"
            grouped[k]=dict(kind="unadopted_high",section=sid,mode=mid,event=eid,
                references=[dict(availability="NONE",cell_id=f"{sid}|diagnostic|{eid}@{mid}")])
    hourly=rows(DATA/"hourly/element_p_y0001.csv")
    for r in rows(HERE/"annual_comparison.csv"):
        if r["old_status"]=="normal":continue
        h=int(r["hour"])
        hr=hourly[h]
        grouped["h",h]=dict(kind="hour",mode=hr["mode_id"],event="NONE",hour=h,
            dispatch={k[:-5]:float(v) for k,v in hr.items() if k.endswith("_p_mw")},
            references=[dict(cell_id="Y0001-hour-"+str(h),availability="BOTH")])
    return list(grouped.values())


def main():
    from time import monotonic
    started=monotonic()
    setup(False)
    work=jobs()
    OUT.mkdir(exist_ok=True)
    # Reproduce archive on five representative pre-change modes before launching the variant.
    modes={}
    for j in work:
        if j["kind"]=="adopted":modes.setdefault(j["mode"],j)
    baseline=[r for j in modes.values() for r in run_job(j)]
    assert all(r["old_adopted"]==r["revised"] for r in baseline),baseline
    put(OUT/"baseline_checks.csv",baseline)
    print("jobs",len(work),"baseline reproducibility",len(baseline),flush=True)
    with ProcessPoolExecutor(max_workers=6,initializer=setup,initargs=(True,)) as pool:
        data=[]
        for i,records in enumerate(pool.map(run_job,work,chunksize=3),1):
            data.extend(records)
            if i%80==0:print(i,round(monotonic()-started,1),flush=True)
    out=[r for r in data if r["kind"]=="adopted"]
    assert len(out)==1848 and len({r["cell_id"] for r in data})==len(data)
    for kind in ("adopted","unadopted_high","hour"):
        part=[r for r in data if r["kind"]==kind]
        if part:put(OUT/(kind+".csv"),part)
    print(Counter(r["kind"] for r in data),flush=True)


if __name__=="__main__":main()
