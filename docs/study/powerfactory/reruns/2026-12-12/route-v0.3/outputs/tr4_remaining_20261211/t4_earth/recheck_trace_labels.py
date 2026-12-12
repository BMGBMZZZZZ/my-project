"""Replay all formerly labelled LG anchors as actual LG and LLG, and recalculate their switching duty."""
import csv
import json
import os
from pathlib import Path
import sys
import tempfile
from collections import Counter

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
CARDS=ROOT/"outputs/tr4_v03_20261211/t4_module_cards"
STEP6=ROOT/"outputs/tr4_full_closure_20261211/step6"
sys.path.insert(0,str(CARDS))
sys.path.insert(0,str(STEP6))
from relay_check import EVENT_CODE, FaultBank, PF, SOURCE, engine, make_events, restore, setup, sha, trace_point
from trace_audit import switch_confirmed
import branch_duty as duty

EVENT_CODE.update(LG=2, LLG=3)
CASE_FIELDS=("mode","section","pcs_limit","bess_count","location","fault","scenario")


def run(app,pf):
    legacy=duty.rows(CARDS/"t4_trace_verified.csv")
    source_traces=json.loads((CARDS/"t4_trace_commands.json").read_text(encoding="utf-8"))
    anchors=[r for r in source_traces if r["fault"]=="LG"]
    assert len(anchors)==49
    assert all(r["trace"]["initial_event"]==3 for r in anchors)
    settings=json.loads((CARDS/"t2_settings.json").read_text(encoding="utf-8"))
    bank=FaultBank(app)
    config=setup(bank,settings)
    trace,events=make_events(bank)
    verified=[]
    logs=[]
    for record in anchors:
        mode,section,limit,count,loc,_,variant=[record[k] for k in CASE_FIELDS]
        assert variant=="normal"
        for fault in ("LG","LLG"):
            prefault=restore(bank,config,mode,section,limit,count)
            bank.configure("complete",loc,fault,protect=True)
            result=trace_point(bank,pf,config,trace,events,loc,fault)
            warnings=len(result["begin"]["warnings"])+sum(len(step["output"]["warnings"]) for step in result["steps"])
            basis=dict(mode=mode,section=section,pcs_limit=str(limit) if limit else "",bess_count=str(count),
                       location=loc,fault=fault,scenario=variant,prefault_solved=prefault)
            logs.append(dict(**basis,trace=result))
            for tag,stage in config.items():
                name=stage.relay.loc_name
                confirmed=switch_confirmed(result["steps"],name,stage.breaker.loc_name)
                info=result.get("initial",{}).get(name,{})
                time=info.get("device_time_s")
                verified.append(dict(**basis,relay=tag,native_code=result["code"],warnings=warnings,
                                     native_relay_s=time,trace_switch_confirmed_s=confirmed))
    duty.put(HERE/"corrected_ground_trace.csv",verified)
    (HERE/"corrected_ground_trace_log.json").write_text(json.dumps(logs,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    prior={}
    for row in legacy:
        if row["fault"]=="LG":
            k=tuple(row[f] for f in CASE_FIELDS if f!="fault")+(row["relay"],)
            prior[k]=float(row["trace_switch_confirmed_s"]) if row["trace_switch_confirmed_s"] else None
    mismatch=[]
    for row in verified:
        if row["fault"]=="LLG":
            key=tuple(row[f] for f in CASE_FIELDS if f!="fault")+(row["relay"],)
            a,b=prior[key],row["trace_switch_confirmed_s"]
            if (a is None)!=(b is None) or (a is not None and abs(a-b)>1e-6):
                mismatch.append(dict(**row,previous=b,current=a))
    print("Corrected labels",len(logs),"trip changes LLG",len(mismatch),flush=True)
    result=[]
    groups={}
    for row in verified:
        key=tuple(row[f] for f in CASE_FIELDS)
        groups.setdefault(key,[]).append(row)
    for key,group in groups.items():
        for row in group:
            at=row["trace_switch_confirmed_s"]
            if at is not None:
                result.append((key,row,at,duty.prior_devices(at,group)))
    duty.OUT=HERE
    duty.traced_rows=lambda:iter(result)
    fault_log=[]
    actual=duty.run_trace(app,pf,bank,duty.breakers(bank),fault_log)
    (HERE/"revised_branch_duty_log.json").write_text(json.dumps(fault_log,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    old_duty=duty.rows(STEP6/"branch_trace_duties.csv")
    metrics=("ib_screening_upper_ka","idc_screening_45ms_ka","idc_screening_60ms_ka","ith_screening_45ms_ka","thermal_screening_45ms_ka2s")
    old_valid=[r for r in old_duty if r["fault"]!="LG" and r["bess_count"]=="4" and r["original_trace_warnings"]=="0"
               and r["pf_warning_count"]=="0" and r["pf_valid"]=="True"]
    new_valid=[r for r in actual if r["bess_count"]==4 and not r["original_trace_warnings"]
               and not r.get("pf_warning_count") and r["pf_valid"]]
    maxima={}
    for name in metrics:
        current=max((r for r in old_valid+new_valid if r.get(name) not in ("",None)), key=lambda r:float(r[name]))
        maxima[name]={k:current[k] for k in ("mode","section","breaker","fault_location","fault","phase","contact_time_s",name)}
    summary=dict(repeated_anchors=len(anchors), corrected_events=len(logs), llg_original_differences=mismatch,
        corrected_confirmed_openings=Counter(row[1]["fault"] for row in result),
        corrected_phase_records=Counter(row["fault"] for row in actual),
        previous_superseded_records=Counter(r["fault"] for r in old_duty if r["fault"]=="LG"),
        revised_maxima=maxima, revised_quality_rows=len(old_valid)+len(new_valid), source_pfd_hash=sha(SOURCE))
    (HERE/"revised_branch_duty_summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(summary,flush=True)


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    original=sha(SOURCE)
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(Path(tempfile.mkdtemp(prefix="T4_Correct_Ground_Trace_")).resolve())
        run(app,pf)
    assert sha(SOURCE)==original
