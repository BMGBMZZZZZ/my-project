"""TR4 Step 5 native AC load-flow extensions, PowerFactory 24.0.2."""
import argparse
import csv
from collections import defaultdict
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
MODELS = ROOT / "outputs/tr4_v03_20261211/t4_module_cards"
STUDY = ROOT / "TR4_T4_my-project/docs/study"
HANDOVER = STUDY / "results/pf_handover/T4"
REPLAY = ROOT / "outputs/tr4_t4_followup/run_20261210_142611_932075/pkg3/interface.json"
IN = ROOT / "outputs/tr4_t4_20261210_094015/ci_inputs_20261210/sections/projects/tr4"
sys.path[:0] = [str(MODELS), str(STUDY / "powerfactory/scripts")]
from probe import SOURCE, PF, activate, engine, sha
from controlled_state import ControlledState, write
from controlled_interface import PF as F
from pf_common import Context, Interface

CAPS=("CAP_NEW_I","CAP_LOAD_I","CAP_NEW_II","CAP_LOAD_II")
BESS=tuple("BESS_"+key for key in "ABCD")
GEN=("GEN_A","GEN_B")
MAIN=tuple(f"BUS_{station}_{voltage}_{index}"
           for station,voltage in (("NEW","35"),("LOAD","35"),("LOAD","10")) for index in ("I","II"))
TAN = math.tan(math.acos(.95))
WINDOWS = {"ISL_NIGHT_Y0001": (354,379), "ISL_NIGHT_Y0010": (354,379),
           "ISL_DAY_Y0001": (6462,6487), "ISL_DAY_Y0010": (6462,6487),
           "ISL_DAY_CURT_Y0001": (6467,6473)}
FILES=(IN/"input/p_curves.csv", IN/"source/TR4_load_8760_v0_2.csv",
       HANDOVER/"hourly/element_p_y0001.csv", HANDOVER/"modes.csv", HANDOVER/"post_actions.csv",
       HANDOVER/"contingencies.csv",SOURCE)

def read(path):
    with Path(path).open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))

def put(path,data):
    representation=json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)+"\n"
    path.write_text(representation,encoding="utf-8")
    assert path.read_text(encoding="utf-8")==representation

def profiles():
    curve,motor,y1 = [read(path) for path in FILES[:3]]
    assert len(curve)==len(motor)==len(y1)==8760
    output = {}
    mapping_error = {}
    for series in ("Y0001","Y0010",*WINDOWS):
        begin,end = WINDOWS.get(series,(0,8760))
        hourly=[]
        for i in range(begin,end):
            row,load,base=curve[i],motor[i],y1[i]
            assert i==int(row["hour"])==int(base["hour"]) and load["timestamp"]==base["timestamp"]
            prefix=series+"__"
            def value(key):
                return float(row[prefix+key])
            pv,bess,dg,grid,imp,general=(value(key) for key in
                                        ("P_PV","P_BESS","P_DG","P_GRID","P_LOAD_IMP","P_LOAD_NON"))
            total_wind=value("P_WT")
            assert abs(total_wind)<1e-10
            demand1=float(load["P_motor_1_kw"])/1000
            demand2=float(load["P_motor_2_kw"])/1000
            assert imp+demand1+demand2<=1e-7
            assert abs(pv+bess+dg+grid+imp+general)<.0005
            section=dict(hour=i,timestamp=base["timestamp"],section_id=f"{series}-H{i:04}",series=series,
                         state=row[prefix+"STATE"],operation_state=base["operation_state"],
                         source_soc=value("SOC"),source_pcc_mw=grid,source_dg_online=value("ON_DG"),
                         source_bess_online=value("ON_BESS"))
            assert section["state"] in ("G","I") and (series in WINDOWS or section["state"]=="G"),section
            distribution={**{f"PV_{tag}":pv/4 for tag in "ABCD"}, **{f"BESS_{tag}":bess/4 for tag in "ABCD"},
                "GEN_A":dg,"GEN_B":0.,"GRID_35_MINE":grid,"GRID_35_NEW":0.,
                "MOTOR_I":-demand1,"MOTOR_II":-demand2,
                "LOAD_I_IMPORTANT":(imp+demand1+demand2)/2,"LOAD_II_IMPORTANT":(imp+demand1+demand2)/2,
                "LOAD_I_GENERAL":general/2,"LOAD_II_GENERAL":general/2}
            section.update({f"{key}_p_mw":v for key,v in distribution.items()})
            if series=="Y0001":
                for k in distribution:
                    err=abs(distribution[k]-float(base[f"{k}_p_mw"]))
                    mapping_error[k]=max(mapping_error.get(k,0.),err)
            hourly.append(section)
        output[series]=hourly
    assert max(mapping_error.values())<.0005,mapping_error
    return output,mapping_error

def numeric(obj,key):
    result=obj.GetAttribute(key)
    if not isinstance(result,(int,float)) or not math.isfinite(result):
        raise ValueError((key,obj.loc_name,result))
    return float(result)

def correct_qcircle(state):
    for name in BESS:
        obj=state.o[name]
        p=numeric(obj,"pgini")
        sn=numeric(obj,"sgn")
        headroom=math.sqrt(max(0,1-(p/sn)**2))
        write(obj,"q_max",headroom)
        write(obj,"q_min",0. if state.last["references"][0].startswith("GRID_") else -headroom)

def write_dispatch(state,row):
    for kind in ("load","motor","static_generator","synchronous_machine"):
        for name,info in state.rows[kind].items():
            obj=state.o[name]
            p=float(row[name+"_p_mw"])
            if kind in ("load","motor"):
                ratio=(float(info["q_rated_mvar"])/float(info["p_rated_mw"])
                       if kind=="load" else math.tan(math.acos(float(info["cos_phi"]))))
                write(obj,state.ctx.attr(kind+".p_mw"),-p)
                write(obj,state.ctx.attr(kind+".q_mvar"),-p*ratio)
            else:
                write(obj,F["generator_active_setpoint"],p)
    correct_qcircle(state)

def share(total, limits):
    remaining=total
    ids=sorted(limits,key=limits.__getitem__)
    out={}
    for i,name in enumerate(ids):
        give=min(limits[name],remaining/(len(ids)-i))
        out[name]=give
        remaining-=give
    return out

def native_solver(state,pf,issue_file,key):
    win=state.app.GetOutputWindow()
    calls=[]
    def solve(stage):
        win.Clear()
        code=state.ldf.Execute()
        errors=list(win.GetContent(pf.OutputWindow.MessageType.Error) or [])
        warnings=list(win.GetContent(pf.OutputWindow.MessageType.Warn) or [])
        okay=not code and bool(state.app.IsLdfValid()) and not errors
        calls.append(okay)
        if warnings or errors or not okay:
            issue_file.write(json.dumps(dict(**key,stage=stage,rc=code,valid=okay,warnings=warnings,errors=errors),
                                        ensure_ascii=False)+"\n")
        return okay
    return solve,calls

def fixed_control(state,pccs,seed_caps):
    # D4 section 6.2 outer capacitor trials. OLTC remains the native controller.
    write(state.ldf,"iopt_asht",0)
    for control in state.sharing.values():write(control,"outserv",1)
    caps={name:state.o[name] for name in CAPS if not state.o[name].outserv}
    for n,obj in caps.items():write(obj,"ncapa",int(seed_caps.get(n,False)))
    bess={name:state.o[name] for name in BESS if not state.o[name].outserv}
    for obj in bess.values():
        write(obj,"av_mode","constq")
        write(obj,"qgini",0.)
        write(obj,"q_min",0.)
    grid=[state.o[name] for name in pccs if not state.o[name].outserv]
    return caps,bess,grid

def grid_solve(state,solve,seed_caps,pccs):
    caps,bess,grid=fixed_control(state,pccs,seed_caps)
    def grid_rx():
        return [numeric(g,"m:P:bus1") for g in grid],[numeric(g,"m:Q:bus1") for g in grid]
    if not solve("base"):return False,{"accepted_cap_steps":0,"reverted_cap_steps":0},seed_caps
    p,q=grid_rx()
    if not grid:return True,{"accepted_cap_steps":0,"reverted_cap_steps":0},seed_caps
    on={n:bool(obj.ncapa) for n,obj in caps.items()}
    accepted=rejected=0
    for _ in range(2*len(caps)+1):
        on_ids=[n for n,a in on.items() if a]
        off_ids=[n for n,a in on.items() if not a]
        add=any(z>abs(v)*TAN+.01 for v,z in zip(p,q)) and bool(off_ids)
        remove=any(z<0. for z in q) and bool(on_ids)
        if not add and not remove:break
        if remove:add=False
        def voltage(name):
            bus=state.rows["shunt"][name]["bus"]
            return ((1 if add else -1)*round(numeric(state.o[bus],"m:u"),9),name)
        selected=min(off_ids if add else on_ids,key=voltage)
        write(caps[selected],"ncapa",int(add))
        okay=solve("trial_"+selected)
        if okay:pt,qt=grid_rx()
        if not okay or (add and min(qt)<0.):
            write(caps[selected],"ncapa",int(not add))
            if not solve("revert_"+selected):return False,{},on
            p,q=grid_rx()
            rejected+=1
            break
        on[selected]=add
        p,q=pt,qt
        accepted+=1
    # Interconnected official modes always retain at most one PCC.
    if len(p)!=1:return True,dict(accepted_cap_steps=accepted,reverted_cap_steps=rejected),on
    p,q=p[0],q[0]
    limits={n:numeric(o,"sgn")*numeric(o,"q_max") for n,o in bess.items()}
    total=0.
    for _ in range(20):
        exc=q-abs(p)*TAN
        if (abs(exc)<=1e-6 and q>=0) or (exc<=0 and total<=1e-10):break
        target=min(max(total+exc,0.),sum(limits.values()))
        if q<0:target=min(target,max(0.,total+q-1e-6))
        if abs(target-total)<1e-9:break
        total=target
        for n,v in share(total,limits).items():write(bess[n],"qgini",v)
        if not solve("storage_q"):return False,{},on
        p,q=(v[0] for v in grid_rx())
    return True,dict(accepted_cap_steps=accepted,reverted_cap_steps=rejected),on

def measure(state,row,base_ok,grid_pcc,heavy=True):
    def live(o):
        return not o.outserv and bool(o.IsEnergized())
    def value(name,k):
        o=state.o[name]
        if not live(o):return None
        return numeric(o,k)
    demand=sum(max(0.,-row[n+"_p_mw"]) for t in ("load","motor") for n in state.ids[t])
    unavailable=sum(max(0.,-row[n+"_p_mw"]) for t in ("load","motor") for n in state.ids[t]
                    if not live(state.o[n]))
    pcc=[n for n in grid_pcc if live(state.o[n])]
    grid_p=sum(value(n,"m:P:bus1") for n in pcc)
    grid_q=sum(value(n,"m:Q:bus1") for n in pcc)
    bu={n:value(n,"m:u") for n in (state.ids["bus"] if heavy else MAIN)}
    main={n:bu[n] for n in MAIN}
    br={n:value(n,"c:loading") for kind in ("line","transformer") for n in state.ids[kind]}
    inj={n:[value(n,k) for k in ("m:P:bus1","m:Q:bus1")] for n in (*BESS,*GEN)}
    taps={n:int(state.o[n].nntap) for n in ("TR_MAIN_I","TR_MAIN_II")}
    bus_low=min((v for v in main.values() if v is not None),default=None)
    bus_high=max((v for v in main.values() if v is not None),default=None)
    branch_high=max((v for v in br.values() if v is not None),default=None)
    out=dict(pcc_p_mw=grid_p if pcc else None,pcc_q_mvar=grid_q if pcc else None,pcc_ids=" ".join(pcc),
             pcc_absorption_excess=grid_q>abs(grid_p)*TAN+.01 if pcc else None,pcc_reverse_q=grid_q<0 if pcc else None,
             min_main_pu=bus_low,max_main_pu=bus_high,dead_main=sum(v is None for v in main.values()),
             low_main_count=sum(v is not None and v<((.93 if "_10_" in n else .97) if base_ok and pcc else .90) for n,v in main.items()),
             high_main_count=sum(v is not None and v>(1.07 if base_ok and pcc else 1.10) for v in main.values()),
             max_branch_load_pct=branch_high,overloaded_branches=sum(v is not None and v>(130 if not base_ok and n in ("TR_MAIN_I","TR_MAIN_II") else 100) for n,v in br.items()),
             branches_above_nameplate=sum(v is not None and v>100 for v in br.values()),
             unsupplied_load_mw=unavailable,demand_mw=demand,
             bess_max_s_mva=max((math.hypot(*inj[n]) for n in BESS if inj[n][0] is not None),default=0.),
             bess_total_p_mw=sum(inj[n][0] or 0. for n in BESS),bess_total_q_mvar=sum(inj[n][1] or 0. for n in BESS),
             bess_over_s_count=sum(inj[n][0] is not None and math.hypot(*inj[n])>numeric(state.o[n],"sgn")+.001 for n in BESS),
             diesel_total_p_mw=sum(inj[n][0] or 0. for n in GEN),diesel_total_q_mvar=sum(inj[n][1] or 0. for n in GEN),
             diesel_over_p_count=sum(inj[n][0] is not None and inj[n][0]>float(state.rows["synchronous_machine"][n]["p_max_mw"])+.001 for n in GEN),
             diesel_over_s_count=sum(inj[n][0] is not None and math.hypot(*inj[n])>float(state.rows["synchronous_machine"][n]["sn_mva"])+.001 for n in GEN))
    out.update({k+"_tap":v for k,v in taps.items()})
    out.update({k+"_on":int(state.o[k].ncapa) for k in CAPS})
    out.update({k+"_pu":v for k,v in bu.items()})
    out.update({k+"_load_pct":v for k,v in br.items()})
    out.update({k+"_"+term:v for k,q in inj.items() for term,v in zip(("p_mw","q_mvar"),q)})
    return out

GRID=("GRID_35_MINE","GRID_35_NEW")

def prepared(state,mode,row,event,keep_online=True):
    # Reference choice follows the T4 approved table. For a diesel-only hour,
    # the live GEN_A becomes the slack rather than allowing offline BESS injection.
    md=mode["mode_id"]
    actions=state.actions[md,event]
    previous=None
    if md=="T4-M21" and row["source_dg_online"] and (not row["source_bess_online"] or
                                                         row["GEN_A_p_mw"]>1e-6) and event=="NONE":
        previous=actions[0]["references_after"]
        actions[0]["references_after"]="GEN_A"
    try:
        before=state.prepare(mode,row,event)
    finally:
        if previous is not None:actions[0]["references_after"]=previous
    if keep_online and md=="T4-M21":
        if row["source_dg_online"] and not row["GEN_A_p_mw"] and event=="NONE":
            # Online-at-zero input is explicit in the night-window schedule.
            state.o["SW_GEN_A"].SetAttribute(F["switch_closed"],1)
            state.o["GEN_A"].outserv=0
        if not row["source_bess_online"] and "GEN_A" in before["references"]:
            for n in BESS:state.o[n].outserv=1
            for ctrl in state.sharing.values():ctrl.outserv=1
            for ctrl in state.secondary.values():ctrl.outserv=1
    if md in ("T4-M22","T4-M23"):
        for suffix in ("I","II"):
            standard=state.o[f"TR_MAIN_{suffix}"].outserv or not state.o[f"SW_TR_MAIN_{suffix}_HV"].GetAttribute(F["switch_closed"])
            if standard:write(state.o[f"SW_TR_MAIN_{suffix}_LV"],F["switch_closed"],0)
    correct_qcircle(state)
    return before

class Stream:
    def __init__(self,path):
        self.path=path
        self.rows=read(path) if path.exists() else []
        self.file=path.open("a",encoding="utf-8-sig",newline="")
        self.w=None
        self.fields=None
        if self.rows:
            self.fields=list(self.rows[0])
            self.w=csv.DictWriter(self.file,fieldnames=self.fields)
    def add(self,row):
        if self.w is None:
            self.fields=list(row)
            self.w=csv.DictWriter(self.file,fieldnames=self.fields)
            self.w.writeheader()
        self.w.writerow(row)
        self.file.flush()
    def close(self):
        self.file.close()

def blank_measurement(state,heavy):
    # The fixed schema retains failed rows, never substitutes a stale PF value.
    cols=("pcc_p_mw pcc_q_mvar pcc_ids pcc_absorption_excess pcc_reverse_q min_main_pu max_main_pu dead_main "
          "low_main_count high_main_count max_branch_load_pct overloaded_branches branches_above_nameplate unsupplied_load_mw demand_mw "
          "bess_max_s_mva bess_total_p_mw bess_total_q_mvar bess_over_s_count diesel_total_p_mw diesel_total_q_mvar diesel_over_p_count diesel_over_s_count").split()
    cols += [n+"_tap" for n in ("TR_MAIN_I","TR_MAIN_II")]
    cols += [n+"_on" for n in CAPS]
    cols += [n+"_pu" for n in (state.ids["bus"] if heavy else MAIN)]
    cols += [n+"_load_pct" for kind in ("line","transformer") for n in state.ids[kind]]
    cols += [n+"_"+term for n in (*BESS,*GEN) for term in ("p_mw","q_mvar")]
    return dict.fromkeys(cols)

def run_series(ctx,pf,series,rows,mode,event,tag,heavy):
    dest=HERE/f"{tag}.csv"
    state=ControlledState(ctx)
    stream=Stream(dest)
    # If resuming, recover the last converged physical tap/cap state.
    prior=stream.rows
    assert [int(x["hour"]) for x in prior]==[r["hour"] for r in rows[:len(prior)]],tag
    last=next((r for r in reversed(prior) if r["native_valid"]=="1"),None)
    cap_on={n:bool(int(last[n+"_on"])) for n in CAPS} if last else {}
    if len(prior)==len(rows):
        stream.close()
        return
    start=time.perf_counter()
    initialized=False
    header_empty=blank_measurement(state,heavy)
    info=None
    pattern=None
    active_mode_id=None
    fallback=next(r for r in ctx.read("modes.csv") if r["mode_id"]=="T4-M19")
    diagnostic=HERE/f"{tag}.issues.jsonl"
    print("begin",tag,len(prior),len(rows),flush=True)
    try:
        with diagnostic.open("a",encoding="utf-8") as issue:
            for i,row in enumerate(rows[len(prior):],len(prior)):
                selected=fallback if series in WINDOWS and row["state"]=="G" else mode
                key=dict(series=series,mode=selected["mode_id"],event=event,hour=row["hour"],timestamp=row["timestamp"])
                isgrid=selected["pcc"]!="ISLAND" and any(x.startswith("GRID_") for x in state.actions[selected["mode_id"],event][0]["references_after"].split(";"))
                current=(bool(row["GEN_A_p_mw"]),bool(row["source_dg_online"]),bool(row["source_bess_online"]))
                if not initialized or active_mode_id!=selected["mode_id"] or (not isgrid and current!=pattern):
                    info=prepared(state,selected,row,event)
                    if not initialized and last and last["mode"]==selected["mode_id"]:
                        for n in ("TR_MAIN_I","TR_MAIN_II"):write(state.o[n],"nntap",int(last[n+"_tap"]))
                        for n in CAPS:
                            if not state.o[n].outserv:write(state.o[n],"ncapa",int(last[n+"_on"]))
                    initialized=True
                    active_mode_id=selected["mode_id"]
                    pattern=current
                else:write_dispatch(state,row)
                solve,calls=native_solver(state,pf,issue,key)
                if isgrid:
                    ok,changes,cap_on=grid_solve(state,solve,cap_on,GRID)
                else:
                    ok=solve("island")
                    changes={"accepted_cap_steps":None,"reverted_cap_steps":None}
                result=header_empty.copy()
                if ok:result.update(measure(state,row,event=="NONE",GRID,heavy))
                stream.add(dict(**key,source_soc=row["source_soc"],operation_state=row["operation_state"],
                                   source_dg_online=row["source_dg_online"],source_bess_online=row["source_bess_online"],
                                   source_pcc_mw=row["source_pcc_mw"],native_valid=int(ok),native_calls=len(calls),
                                   topology_allowed=int(info["topology_allowed"]),references=" ".join(info["references"]),
                                   accepted_cap_steps=changes.get("accepted_cap_steps"),
                                   reverted_cap_steps=changes.get("reverted_cap_steps"),**result))
                if i==0 or i+1==len(rows) or (i+1)%500==0:
                    print(f"{tag}: {i+1}/{len(rows)} points, last valid={ok}, elapsed {time.perf_counter()-start:.1f}s",flush=True)
    finally:
        stream.close()
        state.close()

EVENTS = {
    "OUT_LINE_STATION_I":"T4-M19", "OUT_LINE_STATION_II":"T4-M19",
    "OUT_TR_MAIN_I":"T4-M22", "OUT_TR_MAIN_II":"T4-M22",
    "BUSFAULT_BUS_NEW_35_I":"T4-M19", "BUSFAULT_BUS_NEW_35_II":"T4-M19",
    "BUSFAULT_BUS_LOAD_35_I":"T4-M23","BUSFAULT_BUS_LOAD_35_II":"T4-M22",
    "BUSFAULT_BUS_LOAD_10_I":"T4-M19","BUSFAULT_BUS_LOAD_10_II":"T4-M19",
}

if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    ap=argparse.ArgumentParser()
    ap.add_argument("job", choices=("base","n1","n1-island","pilot"))
    ap.add_argument("--events",nargs="+",choices=tuple(EVENTS),default=tuple(EVENTS))
    ap.add_argument("--years",nargs="+",choices=("Y0001","Y0010"),default=("Y0001","Y0010"))
    ap.add_argument("--first",type=int,default=None)
    args=ap.parse_args()
    before={str(p.relative_to(ROOT)):sha(p) for p in FILES}
    inputs,error=profiles()
    jobs=[]
    if args.job=="base":
        jobs=[("Y0010","T4-M19","NONE"),*((name,"T4-M21","NONE") for name in WINDOWS)]
    elif args.job=="pilot":
        jobs=[("Y0010","T4-M19","NONE"),*((name,"T4-M21","NONE") for name in WINDOWS)]
    elif args.job=="n1-island":
        jobs=[(y,"T4-M21",event) for event in args.events for y in WINDOWS if y!="ISL_DAY_CURT_Y0001"]
    else:
        jobs=[(y,EVENTS[e],e) for e in args.events for y in args.years]
    put(HERE/f"input_basis_{args.job}.json",dict(source=before,y0001_mapping_abs_max_mw=error,counts={k:len(v) for k,v in inputs.items()},
                                                mode_event_jobs=jobs,options=vars(args)))
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(Path(tempfile.mkdtemp(prefix=f"TR4_Step5_{args.job}_")).resolve())
        project,case=activate(app)
        ctx=Context("pkg3",Interface(REPLAY),app)
        modes={r["mode_id"]:r for r in ctx.read("modes.csv")}
        for n,mode,event in jobs:
            available=[r for r in inputs[n] if r["state"]=="I"] if args.job=="n1-island" else inputs[n]
            rows=available[:args.first] if args.first is not None else available
            tag=f"{args.job}_{n}" + ("" if event=="NONE" else f"_{event}")
            if args.first is not None: tag+=f"_sample{args.first}"
            run_series(ctx,pf,n,rows,modes[mode],event,tag,event=="NONE")
    assert before=={str(p.relative_to(ROOT)):sha(p) for p in FILES}
    print("All scheduled series finished, source digests maintained.",flush=True)
