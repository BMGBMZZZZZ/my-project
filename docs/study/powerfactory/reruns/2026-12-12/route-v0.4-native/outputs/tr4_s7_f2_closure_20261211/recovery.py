"""Check numerical recovery of S7 F2 unbalanced faults in a temporary PowerFactory database."""
from argparse import ArgumentParser
from collections import Counter
import cmath
import csv
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import sys
import traceback

HERE=Path(__file__).resolve().parent
OUTPUTS=HERE.parent
sys.path.insert(0,str(HERE))
sys.path.insert(0,str(OUTPUTS/"tr4_s7_relay_20261211"))
import study
from s7base import attrs,begin,e,fresh,ns

spec=importlib.util.spec_from_file_location("prior_rms",OUTPUTS/"tr4_full_closure_20261211/supply/s7_native_extension.py")
prior=importlib.util.module_from_spec(spec)
spec.loader.exec_module(prior)
ON=.5
IN_A=10000./(math.sqrt(3.)*10.5)
PICKUP={"FX1":270.,"LF1":330.,"LF2":330.,"BC10":332.}
ROOT=HERE/"recovery"


def alter_controller(block, variant):
    lines=list(block.sAddEquat)
    if variant.startswith("lag"):
        tf=float(variant[3:])/1000.
        block.sStates=[block.sStates[0]+",cmd_r,cmd_i"]
        lines=[line.replace("u1r_in =", "voltage_request_r =").replace("u1i_in =", "voltage_request_i =") for line in lines]
        lines+=["inc(cmd_r) = e0*cos(th0)","inc(cmd_i) = e0*sin(th0)",
                f"cmd_r. = (voltage_request_r-cmd_r)/{tf:g}",f"cmd_i. = (voltage_request_i-cmd_i)/{tf:g}",
                "u1r_in = cmd_r","u1i_in = cmd_i"]
    elif variant.startswith("blend"):
        mix=float(variant[5:])/100.
        # Keep a positive internal-voltage showing virtual impedance during
        # limiting. Record actual current rather than assuming the bound.
        lines=[line.replace("u1r_in = select(trip>0.5,ur,cmd_gain*er_cmd)",
                            f"u1r_in = select(trip>0.5,ur,(1-{mix:g})*cmd_gain*er_cmd+{mix:g}*e*cos(th))")
                    .replace("u1i_in = select(trip>0.5,ui,cmd_gain*ei_cmd)",
                            f"u1i_in = select(trip>0.5,ui,(1-{mix:g})*cmd_gain*ei_cmd+{mix:g}*e*sin(th))")
                for line in lines]
    elif variant!="legacy":
        raise ValueError(variant)
    block.sAddEquat=lines


def snapshot(st):
    _,b,l,m,loads,vd,devs,br=st
    return dict(motors={str(i):a.bus1.GetParent().loc_name for i,a in m.items()},
                load_nodes={a.loc_name:a.bus1.GetParent().loc_name for a in [*loads.values(),*vd.values()]},
                geography={i:[cb.bus1.GetParent().loc_name,cb.bus2.GetParent().loc_name] for i,cb in br.items()})


def fault_signature(rows, location):
    for row in rows:
        if row["time_s"] >= .510-1e-9:
            phase=[cmath.rect(row[f"{location}_{p}_u"],math.radians(row[f"{location}_{p}_angle"])) for p in "ABC"]
            line=[abs(a-b)/math.sqrt(3.) for a,b in zip(phase,phase[1:]+phase[:1])]
            return dict(time_s=row["time_s"],phase_pu=list(map(abs,phase)),line_pu=line,
                        grounded_phases=sum(abs(v)<.005 for v in phase))
    return None


def station_summary(rows,opened,expected):
    window=[r for r in rows if .55<=r["time_s"]<ON+opened-.005] if opened is not None else [r for r in rows if r["time_s"]>=.55]
    after=[r for r in rows if opened is not None and r["time_s"]>=ON+opened+.025]
    def current(r,key):
        return max(r[f"{key}_{p}_i"] for p in "ABC")*1000.
    return dict(phase_current_max_A=max((current(r,"ESS2") for r in window),default=None),
        phase_current_max_all_A=max((current(r,"ESS2") for r in rows if r["time_s"]>=ON),default=None),
        protected_path_after_25ms_A=max((current(r,expected) for r in after),default=None) if expected else None,
        healthy_min_pu=min(r["L1_voltage_pu"] for r in rows),
        healthy_peak_pu=max(r["L1_voltage_pu"] for r in rows),
        healthy_post_peak_pu=max((r["L1_voltage_pu"] for r in after),default=None),
        healthy_post_final_pu=rows[-1]["L1_voltage_pu"],
        fault_final_pu=rows[-1]["F2_voltage_pu"],
        motor1_final_pu=rows[-1]["motor1_speed_pu"],
        pcs_tripped=any(r["ESS2_trip"]>.5 for r in rows))


def numerical(line):
    return any(s in line.lower() for s in ("不收敛","not converg","no convergence","maximum iteration"))


def simulate(app,pf,st,relays,opts,phase,refused,short):
    tag=getattr(opts,"case_label",None) or f"{opts.variant}_{phase}_{'refused' if refused else 'main'}"
    folder=getattr(opts,"result_dir",ROOT/opts.batch)
    folder.mkdir(parents=True,exist_ok=True)
    file=folder/(tag+".json")
    wanted="BC10" if refused else "LF2"
    _,b,_,motors,loads,vfds,devs,breakers=st
    conv,port,ctrl,_=devs["ESS2"]
    log=dict(case=tag,location="F2",phase=phase,disabled="LF2" if refused else "",refused=refused,expected=wanted,variant=opts.variant,dt=opts.dt,fault_s=ON,commands=[],settings={},
             dynamic_motor_count=len(motors),vfd=opts.vfd,rf_ohm=opts.rf,proof_geometry=snapshot(st))
    try:
        app.ResetCalculation()
        for old in app.GetActiveStudyCase().GetContents("F2_Study_*.ElmRes",0):
            old.Delete()
        e.adjust(st,1.,3 if opts.controller=="A1" else 1,2,.6,.5,False)
        for name,(relay,oc,blocks) in relays.items():
            relay.outserv=int(refused and name=="LF2")
            oc.Ipsetr=PICKUP[name]/500.
            uv=blocks.get("U< (I>)")

            if uv:
                normal = opts.bc_gate if name=="BC10" else opts.lf_gate
                effective = opts.uv if opts.uv is not None else normal
                uv.Usetr=100*effective/(1. if opts.native_delta else math.sqrt(3.))
            breakers[name].on_off=1
            log["settings"][name]=dict(primary_pickup_A=oc.Ipsetr*relay.cctprim/relay.cctsec,
                enabled=not bool(relay.outserv),minimum_line_permission_pu=uv.Uset if uv and opts.native_delta else None,
                apparent_reference_ratio=relay.cctprim/relay.cctsec,
                modeled_voltage_selection="minimum line-line" if opts.native_delta else "positive sequence")
        ev=app.GetFromStudyCase("IntEvt")
        ns.reset_events(ev)
        applied=ns.fault(ev,"F2_Short",b["F2"],ON,prior.PHASE_TYPES[phase])
        applied.R_f=opts.rf
        if opts.vfd:
            for i,load in vfds.items():
                evl=ev.CreateObject("EvtLod",f"VFD{i}_drop")
                evl.time,evl.p_target,evl.dP,evl.dQ=.5075,load,-100.,-100.
        if getattr(opts,"anchor",None):
            import current_source
            log["reference"]=current_source.initialize(app,pf,devs["ESS2"],opts.anchor,log["commands"],ns.execute)
        else:
            ns.execute(app,pf,"prefault ComLdf",app.GetFromStudyCase("ComLdf").Execute,log["commands"])
        params=ns.parameter_set(devs["ESS2"],opts.controller,limit=opts.limit)
        params[6]=.025
        ctrl.params=params
        log["controller_requested"]=dict(zip(ns.PARAMS.split(","),params))
        assert not ev.GetContents("*.EvtSwitch",1)
        log["input_events"]=[dict(cls=x.GetClassName(),target=x.p_target.loc_name,time_s=x.time) for x in ev.GetContents("*",0)]
        log["fault_event"]=dict(code=applied.i_shc,target=applied.p_target.loc_name,start=applied.time)
        inc,sim=app.GetFromStudyCase("ComInc"),app.GetFromStudyCase("ComSim")
        inc.iopt_sim,inc.iopt_net="rms","unsym"
        inc.tstart,inc.dtgrd,inc.iopt_adapt=0.,opts.dt,0
        inc.p_event=ev
        for k in ("itrlx","itrmx","itrmxint"):
            inc.SetAttribute(k,max(inc.GetAttribute(k),40))

        ch=prior.signal_trace(st,relays,"LF2" if refused else "",True)
        if opts.native_delta:
            import native_voltage
            ch += native_voltage.channels(relays,"LF2" if refused else "")
        if getattr(opts,"anchor",None):
            ref,path,_=opts.anchor
            ch += [(path,"m:I:bus1:"+p,f"reference_{p}_i") for p in "ABC"]
            ch += [(ref,"m:Psum:bus1","reference_P_MW")]
        sheet=ns.monitor(app,inc,"F2_Study_"+tag,ch)
        sim.tstop=opts.stop
        saved_project=getattr(opts,"package_case",None)
        if saved_project is not None:
            saved_project(st[0],tag,log)
            ns.execute(app,pf,"ComLdf after PFD copy",app.GetFromStudyCase("ComLdf").Execute,log["commands"])

        ns.execute(app,pf,"ComInc",inc.Execute,log["commands"])
        try:
            for end in ([.535] if short else [.535,.92,1.26,opts.stop]):
                sim.tstop=end
                ns.execute(app,pf,f"ComSim {end:g}",sim.Execute,log["commands"])
                alarms=log["commands"][-1]
                print(tag,"reached",end,"warnings",alarms["warning_count"],flush=True)
                if opts.early and alarms["warning_count"]>80 and any(numerical(x) for x in alarms["warnings"]):
                    log["early_stop_s"]=end
                    break
        except RuntimeError as error:
            log["sim_error"]=str(error)
        vec=app.GetActiveStudyCase().CreateObject("IntVec","F2_study_readings")
        rows=ns.read_wave(sheet,ch,vec)
        vec.Delete()
        try:
            prior.report(log,rows,relays,True)
        except AssertionError as error:
            log["phase_check_error"]=str(error)
        log["end_s"]=rows[-1]["time_s"]
        log["signature"]=fault_signature(rows,"F2")
        log["confirmed_switches"]={name:when for name in breakers
             if (when:=next((r["time_s"]-ON for r in rows if r[name+"_closed"]<.5),None)) is not None}
        log["generated_switches"]=[dict(target=x.p_target.loc_name,t=x.time) for x in ev.GetContents("*.EvtSwitch",1)]
        log["checks"]=station_summary(rows,log["confirmed_switches"].get(wanted),wanted)
        if getattr(opts,"anchor",None):
            log["checks"]["reference_current_peak_A"]=max(abs(r[f"reference_{p}_i"]) for p in "ABC" for r in rows)*1000.
            log["checks"]["reference_active_peak_MW"]=max(abs(r["reference_P_MW"]) for r in rows)

        log["numerical_by_stage"]={a["command"]:a["warning_count"] for a in log["commands"] if any(numerical(x) for x in a["warnings"])}
        log["selectivity_ok"]=list(log["confirmed_switches"])==[wanted]

        log["observed_dir_phases_s"] = {
            p: next((r["time_s"]-ON for r in rows if r["time_s"]>=ON and r.get("BC10_fwd_"+p,0)>.5),None)
            for p in "BC"
        }
        candidate_dir=[v for v in log["observed_dir_phases_s"].values() if v is not None]
        if candidate_dir:
            log.setdefault("observed_dir_s",{})["BC10"]=min(candidate_dir)
        history=[r for r in rows if r["time_s"]>=ON]
        for marker in (.001,.005,.020,.050):
            values=[(max(r[f"ESS2_{p}_i"] for p in "ABC")*1000.,r["time_s"]-ON)
               for r in history if r["time_s"]>=ON+marker-1e-9 and (
                    wanted not in log["confirmed_switches"] or r["time_s"]<ON+log["confirmed_switches"][wanted])]
            if values:
                peak=max(values)
                log["checks"][f"phase_peak_after_{int(1000*marker)}ms_before_open"]={"A":peak[0],"s_after_fault":peak[1]}
        sustained=log["checks"].get("phase_peak_after_50ms_before_open",{}).get("A")
        log["checks"]["rated_phase_current_A"]=IN_A
        log["checks"]["configured_fault_limit_A"]=opts.limit*IN_A
        log["checks"]["sustained_limit_pass"]=sustained is not None and sustained <= opts.limit*IN_A+1e-6
        log["checks"]["instantaneous_limit_pass"]=log["checks"]["phase_current_max_all_A"]<=opts.limit*IN_A+1e-6
        decay=log["checks"]["protected_path_after_25ms_A"]
        log["qualified_selective_case"]=(not short and log.get("quality")=="有效" and not log["numerical_by_stage"]
            and not log.get("sim_error") and log["end_s"]>=opts.stop-1e-6 and log["selectivity_ok"]
            and not log["checks"]["pcs_tripped"] and not log.get("phase_check_error") and decay is not None and decay<.01
            and .9<=log["checks"]["healthy_post_final_pu"]<=1.1 and log["checks"]["fault_final_pu"]<.05
            and log["checks"]["motor1_final_pu"]>=.90)
        study.write_trace(folder/(tag+".csv"),rows)
    except Exception as error:
        log["error"]=str(error)
        log["traceback"]=traceback.format_exc()
    finally:
        ns.write_json(file,log)
        print(tag,log.get("end_s"),log.get("confirmed_switches"),log.get("numerical_by_stage"),
              log.get("checks"),log.get("error"),flush=True)
    return log


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument("--batch",default="pilot")
    p.add_argument("--variants",nargs="+",default=["legacy","lag1","lag5","lag20","blend3","blend10"])
    p.add_argument("--phases",nargs="+",default=["2ph"])
    p.add_argument("--controller",default="A1")
    p.add_argument("--dt",type=float,default=.0005)
    p.add_argument("--rf",type=float,default=0.)

    p.add_argument("--uv",type=float,help="Diagnostic equal U1 pickup")
    p.add_argument("--native-delta",action="store_true")
    p.add_argument("--lf-gate",type=float,default=.40)
    p.add_argument("--bc-gate",type=float,default=.37)
    p.add_argument("--stop",type=float,default=1.8)
    p.add_argument("--all",action="store_true")
    p.add_argument("--limit",type=float,default=1.1)
    p.add_argument("--refused",action="store_true")
    p.add_argument("--short",action="store_true")
    p.add_argument("--early",action="store_true")
    p.add_argument("--vfd",action="store_true")
    opts=p.parse_args()
    src=e.D7/"S7_motor_cases.pfd"
    signature=lambda:hashlib.sha256(src.read_bytes()).hexdigest()
    before=signature()
    with ns.engine(e.PF,HERE.parents[1]/"tmp/tr4_s7_f2_pf","S7_F2_Recovery_") as (app,pf,_):
        records=[]

        st,record=fresh(app,pf)
        model=st[6]["ESS2"][2].typ_id
        original_states,original_lines=list(model.sStates),list(model.sAddEquat)

        rels=study.build(app,st)
        if opts.native_delta:
            sys.path.insert(0,str(HERE/"voltage"))
            import native_voltage
            rels=native_voltage.apply(app,rels,mode="delta")
        if "norton" in opts.variants:
            assert opts.variants==["norton"]
            import current_source
            opts.anchor=current_source.install(app,st[6]["ESS2"])
        for variant in opts.variants:
            app.ResetCalculation()
            opts.variant=variant
            if variant!="norton":
                model.sStates,model.sAddEquat=original_states,original_lines
                alter_controller(model,variant)
            ns.execute(app,pf,"DSL check",model.Check,record["commands"])

            for phase in opts.phases:
                for refused in (False,True) if opts.all else (opts.refused,):
                    records.append(simulate(app,pf,st,rels,opts,phase,refused,opts.short))

        app.ResetCalculation()
        st[0].Deactivate()
        ns.write_json(ROOT/opts.batch/"suite.json",dict(basis=before,variants=opts.variants,
            status=[{k:r[k] for k in ("case","end_s","confirmed_switches","checks","numerical_by_stage","error") if k in r} for r in records]))
    assert signature()==before


if __name__=="__main__":
    main()
