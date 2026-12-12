"""Evaluate the actual upstream CT current at the downstream pickup boundary."""
import json
import math
import os
from pathlib import Path
import sys
import tempfile
sys.path.insert(0,str(Path(__file__).resolve().parent))
from scan import (HERE, PF, SOURCE, FaultBank, FEEDERS, IEC, engine, save, sha, write_table)

def evaluate(app,pf,bank,settings):
    values=[]
    # For islanded LL, use the compliant K4 engine. Native LL cases cannot
    # establish the specified positive/negative-sequence combined current cap.
    cases=[(mode,"S003",None) for mode in IEC]
    cases.extend(("M21",section,limit) for section in ("S005","S006","S007","S035","S036","S038","S039","S042") for limit in (1.5,1.1))
    raw_logs=[]
    for mode,section,limit in cases:
        app.ResetCalculation()
        event=bank.prepare(mode,section,"complete",limit)
        if not bank.solve("complete"):
            raw_logs.append(dict(mode=mode,section=section,limit=limit,ldf=bank.state.last))
            continue
        for loc in FEEDERS:
            raw=settings["feeders"][loc]
            want=raw.get("pickup_a") or raw["study_pickup_a"]
            if raw["principle"]!="OC":raise ValueError("This continuation assumes ungated overcurrent")
            for fault in (("3PH",) if mode=="M21" else ("3PH","LL")):
                count=0
                def sample(r):
                    nonlocal count
                    bank.configure("complete",loc,fault,resistance=r)
                    win=app.GetOutputWindow()
                    win.Clear()
                    rc=bank.shc.Execute()
                    if rc or not app.IsShcValid() or win.GetContent(pf.OutputWindow.MessageType.Error):
                        raise RuntimeError(f"PowerFactory short circuit failed at R={r}")
                    rec=bank.relay_measurements(fault)
                    count+=1
                    return rec
                key=dict(mode=mode,section=section,event=event,pcs_limit=limit,feeder=loc,fault=fault,
                         downstream_pickup_a=want,method="PF complete",control="metallic point and fault resistance continuation")
                upstream=["tie10","tr_II_lv"] if mode in ("M22","M23") else ["tr_I_lv"]
                try:
                    low=0.
                    high=40.
                    base=sample(low)
                    ka=lambda row,col:float(row[col+"_max_ka"])*1000.
                    if ka(base,loc)<want:raise ValueError("Pickup not reached at zero fault resistance.")
                    top=sample(high)
                    while ka(top,loc)>want and high<5120.:
                        high*=2.
                        top=sample(high)
                    if ka(top,loc)>want:raise ValueError("Cannot bracket pickup.")
                    for _ in range(22):
                        middle=(low+high)/2.
                        reading=sample(middle)
                        if ka(reading,loc)>=want:low=middle
                        else:high=middle
                    row=sample((low+high)/2)
                    assert abs(ka(row,loc)-want)<.01
                    for tag in upstream:
                        actual=ka(row,tag)
                        values.append(dict(**key,status="boundary_solved",calculations=count,rf_ohm=(low+high)/2.,
                            downstream_actual_a=ka(row,loc),upper_ct=tag,upper_actual_a=actual,
                            upper_min_for_coord_a=1.1*actual,upper_bolted_a=ka(base,tag),
                            upper_max_near_a=ka(base,tag)/1.3,upper_max_far_a=ka(base,tag)/1.2,error=""))
                except (TypeError,AssertionError,ValueError,RuntimeError) as exc:
                    values.append(dict(**key,status="missing_evidence",calculations=count,error=str(exc)))
        write_table(HERE/"coordination_boundary.csv",values)
    save(HERE/"coordination_log.json",raw_logs)
    print("Coordination boundaries",len(values),sum(r["status"]=="boundary_solved" for r in values),flush=True)

if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    before=sha(SOURCE)
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(Path(tempfile.mkdtemp(prefix="T4_Coordination_")).resolve())
        bank=FaultBank(app)
        settings=json.loads((HERE/"t2_settings.json").read_text(encoding="utf-8-sig"))
        evaluate(app,pf,bank,settings)
    assert sha(SOURCE)==before
