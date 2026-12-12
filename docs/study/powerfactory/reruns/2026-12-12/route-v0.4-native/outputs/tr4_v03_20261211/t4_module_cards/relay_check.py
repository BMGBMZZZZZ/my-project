"""Native ComShc and ComShctrace verification. This study runs no RMS."""
import argparse
import math
import os
from pathlib import Path
import sys
import tempfile
sys.path.insert(0,str(Path(__file__).resolve().parent))
from scan import (HERE, PF, SOURCE, FaultBank, FAULTS, FEEDERS, STATION, attributes,
                  engine, save, sha, table, value, write_table)
from relay_setup import RelayModel, fault_readback, trace_readback

EVENT_CODE = {"3PH":0,"LL":1,"LLG":2,"LG":3}
SETTINGS=HERE/"t2_settings.json"

def setup(bank, settings):
    model=RelayModel(bank.app)
    config={}
    for key in FEEDERS:
        data=settings["feeders"][key]
        config[key]=model.overcurrent("50_"+key,bank.breakers["CB_"+key],
            data.get("pickup_a") or data["study_pickup_a"],.30,
            ct_primary=data.get('current_ratio_primary_a',1200.),
            undervoltage_pu=.4 if data.get("principle")=="VCOC" else None)
    s=settings["station"]
    cb={end:bank.breakers["CB_ST35_"+end.upper()] for end in ("new","load")}
    for end in cb:
        other=("load" if end=="new" else "new")
        config["87_"+end]=model.differential("87L_"+end,cb[end],cb[other],
            s.get("diff_pickup_a") or s["study_diff_pickup_a"],.03,ct_primary=s.get('current_ratio_primary_a',1200.),
            slope_one_pct=s["diff_slope"]*100,slope_two_pct=s["diff_slope"]*100,
            unrestrained_a=40000.)
        config["67_"+end]=model.overcurrent("67_"+end,cb[end],
            s.get("backup_"+end+"_pickup_a") or s["study_backup_"+end+"_pickup_a"],.90,
            ct_primary=s.get("current_ratio_primary_a",1200.),direction=1,torque_angle_deg=45.)
    for tag,pr in config.items():
        actual=pr.readback()
        wanted=(settings["feeders"][tag].get("pickup_a") or settings["feeders"][tag]["study_pickup_a"]) if tag in FEEDERS else (
            s.get("diff_pickup_a") or s["study_diff_pickup_a"]) if tag.startswith("87") else (
            s.get("backup_"+tag[3:]+"_pickup_a") or s["study_backup_"+tag[3:]+"_pickup_a"])
        assert abs(actual["setting_primary_a"]-wanted)<.001,(tag,wanted,actual)
    return config

def get_window(app,pf):
    w=app.GetOutputWindow()
    return dict(errors=list(w.GetContent(pf.OutputWindow.MessageType.Error) or []),
                warnings=list(w.GetContent(pf.OutputWindow.MessageType.Warn) or []),
                text=list(w.GetContent() or []))

def get_current_fields(protection):
    r=protection.relay
    data=dict(relay=attributes(r), stage=attributes(protection.current),
              output=attributes(protection.output),ct=attributes(protection.ct))
    data["mapping"]=[(a.loc_name,b.GetFullName() if b else None) for a,b in zip(r.typ_id.pblk,r.pelm)]
    return data

def make_events(bank):
    trace=bank.app.GetFromStudyCase("ComShctrace")
    ev=bank.case.CreateObject("IntEvtshc","Relay fault input")
    trace.p_event=ev
    trace.p_shc=bank.shc
    trace.deltaT=.000001
    return trace,ev

def trace_point(bank,pf,config,trace,events,loc,fault,case="normal"):
    app=bank.app
    window=app.GetOutputWindow()
    for old in events.GetContents("*",0):old.Delete()
    sh=events.CreateObject("EvtShc","AppliedFault")
    sh.p_target=bank.target(loc)
    sh.time=0.
    sh.i_shc=EVENT_CODE[fault]
    sh.R_f=0.
    window.Clear()
    log=dict(code=trace.ExecuteInitialStep(),initial_event=sh.i_shc,steps=[],begin=get_window(app,pf))
    if log["code"]!=0:return log
    log["initial"]=trace_readback(trace,list(config.values()))
    log["event_settings"]={k:[str(sh.GetAttribute(k)),sh.GetAttributeUnit(k),sh.GetAttributeDescription(k)] for k in ("i_shc","R_f","time")}
    if case.startswith("fail_"):
        blocked=bank.breakers[case[5:]]
        log["blocked"]=[blocked.loc_name,trace.BlockSwitch(blocked)]
    for step in range(18):
        if not trace.NextStepAvailable():break
        window.Clear()
        observed=trace.ExecuteNextStep()
        log["steps"].append(dict(rc=observed,at_s=trace.GetCurrentTimeStep(),
            relay=trace_readback(trace,list(config.values())),output=get_window(app,pf)))
        if observed:break
    log["remaining_step"]=bool(trace.NextStepAvailable())
    return log

def short_point(bank,pf,config,loc,fault,method):
    window=bank.app.GetOutputWindow()
    bank.configure(method,loc,fault,protect=True)
    window.Clear()
    code=bank.shc.Execute()
    valid=bool(bank.app.IsShcValid())
    win=get_window(bank.app,pf)
    if code or not valid or win["errors"]:return dict(code=code,valid=valid,**win)
    return dict(code=code,valid=valid,settings={tag:fault_readback(pr) for tag,pr in config.items()},**win)

def restore(bank,config,mode,section,limit,count):
    bank.app.ResetCalculation()
    bank.prepare(mode,section,"complete",limit,count==1)
    for key,p in config.items():
        if key in FEEDERS:p.set_delay(.20 if mode=="M21" else .30)
        if key.startswith("67_"):p.set_delay(.60 if mode=="M21" else .90)
        p.relay.outserv=0
    return bank.solve("complete")

def trial(bank,pf,config):
    trace,events=make_events(bank)
    output={}
    for mode,section,limit,count,loc,fault in [("M19","S003",None,4,FEEDERS[0],"3PH"),
                                         ("M19","S003",None,4,"0.50","3PH"),
                                         ("M19","S003",None,4,"LOAD35","LL"),
                                         ("M21","S006",1.5,4,FEEDERS[0],"3PH"),
                                         ("M21","S006",1.5,4,"0.50","3PH")]:
        key="_".join((mode,loc,fault))
        ok=restore(bank,config,mode,section,limit,count)
        outcome=short_point(bank,pf,config,loc,fault,"complete")
        output[key]=dict(ldf=ok,short=outcome)
        save(HERE/"relay_trial.json",output)
        save(HERE/"relay_attributes.json",{tag:get_current_fields(pr) for tag,pr in config.items()})
        ok=restore(bank,config,mode,section,limit,count)
        bank.configure("complete",loc,fault,protect=True)
        output[key]["trace"]=trace_point(bank,pf,config,trace,events,loc,fault)
        save(HERE/"relay_trial.json",output)
        print(key,"short",outcome["code"],"trace",output[key]["trace"]["code"],flush=True)

def main():
    args=argparse.ArgumentParser(description=__doc__)
    args.add_argument("--trial", action="store_true")
    flags=args.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    default={"feeders":{key:dict(principle="OC",pickup_a=amp) for key,amp in zip(FEEDERS,(330.,770.))},
             "station":dict(study_diff_pickup_a=150.,diff_slope=.2,study_backup_new_pickup_a=570.,study_backup_load_pickup_a=570.)}
    settings=default if flags.trial else json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
    before=sha(SOURCE)
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(Path(tempfile.mkdtemp(prefix="T4_RelayProof_")).resolve())
        bank=FaultBank(app)
        config=setup(bank,settings)
        if flags.trial:trial(bank,pf,config)
    assert sha(SOURCE)==before

if __name__=="__main__":
    main()
