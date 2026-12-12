"""T4 protective-device scan, static switching trace and engineering model export."""
import json
import math
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from relay_check import (HERE, PF, SOURCE, FEEDERS, FaultBank, engine, make_events,
                         restore, save, setup, sha, table, trace_point, write_table)
from scan import value
from trace_audit import switch_confirmed

def optional_time(obj):
    reading=value(obj,"c:yout")
    return reading if reading is not None and 0<=reading<100. else None

def analytical_delay(tag, mode):
    if tag in FEEDERS:return .20 if mode=="M21" else .30
    if tag.startswith("87"):return .03
    return .60 if mode=="M21" else .90

def enumerate_batches(data):
    batches={}
    for number,row in enumerate(data,2):
        key=(row["mode"],row["section"],row["method"],float(row["pcs_limit"]) if row["pcs_limit"] else None,int(row["bess_count"]))
        batches.setdefault(key,[]).append((number,row))
    return batches

def native_scan(bank,pf,config):
    app=bank.app
    win=app.GetOutputWindow()
    rows,logs=[],[]
    for key,group in enumerate_batches(table(HERE/"t1_pf_faults.csv")).items():
        mode,section,method,limit,count=key
        app.ResetCalculation()
        bank.prepare(mode,section,method,limit,count==1)
        ok=bank.solve(method)
        for tag,pr in config.items():
            pr.set_delay(analytical_delay(tag,mode))
            pr.relay.outserv=0
        for lineno,point in group:
            loc,fault=point["location"],point["fault"]
            bank.configure(method,loc,fault,protect=True)
            win.Clear()
            command=bank.shc.Execute()
            good=not command and bool(app.IsShcValid()) and not win.GetContent(pf.OutputWindow.MessageType.Error)
            warnings=list(win.GetContent(pf.OutputWindow.MessageType.Warn) or [])
            logs.append(dict(t1_line=lineno,command=command,warnings=warnings,
                            errors=list(win.GetContent(pf.OutputWindow.MessageType.Error) or [])))
            for tag,pr in config.items():
                y=optional_time(pr.relay) if good else None
                current=value(pr.relay,"c:Imax") if good else None
                trips=y is not None
                expected_class=("main" if ((tag in FEEDERS and tag==loc and fault!="LG")
                                  or (tag.startswith("87") and point["zone"]=="internal" and fault!="LG"))
                                else "diff_external" if tag.startswith("87") and point["zone"]!="internal"
                                else "feeder_earth_alarm" if tag==loc and fault=="LG" else "coordination")
                timed_outside_basis=(mode=="M21" and (fault!="3PH" or count==1 or bool(warnings)))
                delta=1000*(y-analytical_delay(tag,mode)) if trips else None
                assessment=("native_failed" if not good else "reference_only_model_limits" if timed_outside_basis
                            else "unexpected_output" if expected_class in ("diff_external","feeder_earth_alarm") and trips
                            else "no_required_output" if expected_class=="main" and not trips
                            else "no_output" if not trips else "timed_output")
                rows.append(dict(t1_line=lineno,mode=mode,section=section,method=method,pcs_limit=limit,bess_count=count,
                    zone=point["zone"],location=loc,fault=fault,relay=tag,expected_class=expected_class,
                    study_zone=2 if mode=="M21" else 1,pf_valid=int(good),prefault_solved=int(ok),warnings=len(warnings),
                    relay_primary_ka=current,started=int(trips) if good else None,
                    nominal_relay_s=analytical_delay(tag,mode),native_relay_s=y,
                    nominal_switch_s=analytical_delay(tag,mode)+.06,
                    native_prospective_switch_s=y+float(pr.output.Tbrkopen) if trips else None,
                    delta_relay_ms=delta,dir_decision_time_s=optional_time(pr.direction) if pr.direction and good else None,
                    assessment=assessment))
        print("protection scan",key,len(rows),flush=True)
        write_table(HERE/"t4_native_scan.csv",rows)
        save(HERE/"t4_native_commands.json",logs)
    return rows

def selected_trace(bank,pf,config):
    trace,ev=make_events(bank)
    details=[]
    points=[]
    for mode in ("M19","M20","M21","M22","M23"):
        if mode=="M21":
            anchors=[("S006",1.5,4),("S006",1.1,4),("S006",1.5,1)]
        else:
            anchors=[("S003",None,4)]
        for sec,limit,count in anchors:
            for location in (*FEEDERS,"0.05","0.50","0.95","NEW35","LOAD35"):
                for fault in ("3PH","LL","LG"):
                    points.append((mode,sec,limit,count,location,fault,"normal"))
    points.extend((mode,"S006" if mode=="M21" else "S003",1.5 if mode=="M21" else None,4,location,"3PH",scenario)
                  for mode in ("M19","M21") for location in (FEEDERS[0],"0.50")
                  for scenario in ("main_refused","fail_CB_"+(location if location in FEEDERS else "ST35_LOAD"),
                                   *(() if location in FEEDERS else ("fail_CB_ST35_NEW",))))
    flat=[]
    for mode,sec,limit,count,loc,fault,scenario in points:
        ok=restore(bank,config,mode,sec,limit,count)
        bank.configure("complete",loc,fault,protect=True)
        if scenario=="main_refused":
            for tag in ((loc,) if loc in FEEDERS else ("87_new","87_load")):
                config[tag].relay.outserv=1
        row=dict(mode=mode,section=sec,pcs_limit=limit,bess_count=count,location=loc,fault=fault,scenario=scenario,prefault_solved=bool(ok))
        try:
            raw=trace_point(bank,pf,config,trace,ev,loc,fault,scenario)
        except (ValueError,RuntimeError,AttributeError) as err:
            raw=dict(code=-1,error=str(err),steps=[])
        raw["event_settings"]={k:v for k,v in raw.get("event_settings",{}).items() if k in ("i_shc","R_f","time")}
        details.append(dict(**row,trace=raw))
        initial=raw.get("initial",{})
        steps=raw.get("steps",[])
        final=steps[-1].get("relay",{}) if steps else {}
        for tag,prot in config.items():
            breaker_name=prot.breaker.loc_name
            attributed=switch_confirmed(steps,prot.relay.loc_name,breaker_name)
            operated=next((s.get("at_s") for s in steps if s.get("relay",{}).get(prot.relay.loc_name,{}).get("tripped")),None)
            if raw.get("blocked",[])==[breaker_name,1]:
                assert attributed is None,(breaker_name,attributed)
            prior=initial.get(prot.relay.loc_name,{})
            wanted=analytical_delay(tag,mode)
            planned_cb=prior.get("switches",{}).get(prot.breaker.loc_name)
            flat.append(dict(**row,relay=tag,native_code=raw.get("code"),
                warnings=len(raw.get("begin",{}).get("warnings",[]))+sum(len(s["output"]["warnings"]) for s in steps),
                started=int(prior.get("started",False)),native_relay_s=prior.get("device_time_s"),
                native_prospective_switch_s=planned_cb,observed_trace_switch_s=attributed,
                relay_reported_trip_step_s=operated,
                final_tripped=int(final.get(prot.relay.loc_name,{}).get("tripped",False)),
                breaker_blocked=raw.get("blocked",[])[-1] if raw.get("blocked") and raw["blocked"][0]==prot.breaker.loc_name else None,
                t3_relay_s=wanted,t3_open_s=wanted+.06,
                delta_open_ms=(attributed-wanted-.06)*1000 if attributed is not None else None))
    save(HERE/"t4_trace_commands.json",details)
    write_table(HERE/"t4_trace.csv",flat)
    print("trace",len(details),"good",sum(r["trace"].get("code")==0 for r in details),flush=True)
    return flat

def deliver(bank,config):
    app=bank.app
    user=app.GetCurrentUser()
    packaged=[]
    info={}
    for label,mode,sec,loc in [("T4_Zone2_island_default","M21","S006",FEEDERS[0]),("T4_Zone1_grid","M19","S003","0.50")]:
        assert restore(bank,config,mode,sec,1.5 if mode=="M21" else None,4)
        bank.configure("complete",loc,"3PH",protect=True)
        trace=app.GetFromStudyCase("ComShctrace")
        old=trace.p_event
        if old:
            for ev in old.GetContents("*",0):ev.Delete()
        else:
            trace,old=make_events(bank)
        trace.p_shc=bank.shc
        ev=old.CreateObject("EvtShc","VerificationFault")
        ev.p_target=bank.target(loc)
        ev.i_shc=0
        ev.time=0.
        active=app.GetActiveScenario()
        if active:active.Save()
        app.WriteChangesToDb()
        assert bank.project.Deactivate()==0
        clone=user.AddCopy(bank.project,label)
        assert clone and clone.Activate()==0
        assert not clone.GetContents("*.EvtSwitch",1)
        if clone.HasExternalReferences(1,1):
            options=user.CreateObject("SetExtref","Pack_"+label)
            for attr in ("consConfig","consGlobalLib","consUserLib","consOtherGlobal","consUser","consOtherUsers","consOtherProject","remVariants"):
                options.SetAttribute(attr,1)
            options.typesOnly=0
            assert clone.PackExternalReferences(options)==0
            assert not clone.HasExternalReferences(1,1)
        assert clone.Deactivate()==0
        assert bank.project.Activate()==0
        bank.state.mode=None
        packaged.append(clone)
        info[label]=dict(mode=mode,section=sec,initial_fault=loc)
    bank.project.Deactivate()
    delivery=user.CreateObject("ComPfdexport","T4_Relay_Export")
    file=HERE/"T4_Module_Relays.pfd"
    delivery.g_file=str(file)
    delivery.g_objects=packaged
    delivery.exportCurrentState=1
    delivery.exportExternalFiles=1
    assert delivery.Execute()==0 and file.stat().st_size
    save(HERE/"t4_pfd_export.json",dict(file=file.name,sha256=sha(file),references=info,source_sha256=sha(SOURCE)))
    print("exported",file.name,file.stat().st_size,flush=True)

def run(pf,app):
    bank=FaultBank(app)
    settings=json.loads((HERE/"t2_settings.json").read_text(encoding="utf-8-sig"))
    config=setup(bank,settings)
    save(HERE/"t4_relay_readback.json",{k:v.readback() for k,v in config.items()})
    if "--trace-only" in sys.argv:
        selected_trace(bank,pf,config)
        return
    if "--only-export" not in sys.argv:
        native_scan(bank,pf,config)
        selected_trace(bank,pf,config)
    deliver(bank,config)

if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    before=sha(SOURCE)
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        instance,pf=engine(Path(tempfile.mkdtemp(prefix="T4_Module_Protection_")).resolve())
        run(pf,instance)
    assert sha(SOURCE)==before
