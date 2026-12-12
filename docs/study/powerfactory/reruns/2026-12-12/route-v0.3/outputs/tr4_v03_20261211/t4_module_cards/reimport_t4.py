"""Open the delivered projects in an empty temporary library and reproduce the two anchor traces."""
import json
import os
from pathlib import Path
import sys
import tempfile
sys.path.insert(0,str(Path(__file__).resolve().parent))
from probe import HERE, PF, engine, sha

def replay(app,pf,file):
    data=json.loads((HERE/"t4_pfd_export.json").read_text(encoding="utf-8"))
    assert sha(file)==data["sha256"]
    user=app.GetCurrentUser()
    cmd=user.CreateObject("ComPfdimport","Reimport_T4")
    cmd.g_file=str(file)
    cmd.g_target=user
    cmd.activatePrj=0
    assert cmd.Execute()==0
    projects={o.loc_name:o for o in user.GetContents("*.IntPrj",0)}
    assert set(projects)==set(data["references"])
    records={}
    for label,project in projects.items():
        assert project.Activate()==0
        kind=data["references"][label]
        scenario=next(o for o in project.GetContents("*.IntScenario",1) if o.loc_name=="T4_T4-"+kind["mode"])
        if app.GetActiveScenario()!=scenario:
            assert scenario.Activate() in (0,None)
        trace=app.GetFromStudyCase("ComShctrace")
        assert trace.p_shc and trace.p_event
        assert not project.GetContents("*.EvtSwitch",1)
        assert len(trace.p_event.GetContents("*.EvtShc",0))==1
        installed=[o.loc_name for o in project.GetContents("*.ElmRelay",1) if o.GetParent().GetClassName()=="StaCubic"]
        assert len(installed)==6,installed
        shc=trace.p_shc
        ldf=app.GetFromStudyCase("ComLdf")
        print("ready",label,scenario.loc_name,installed,flush=True)
        ldf_rc=ldf.Execute()
        code=trace.ExecuteInitialStep()
        initial={}
        for relay in trace.GetStartedDevices():
            initial[relay.loc_name]=dict(command_s=trace.GetDeviceTime(relay),
                switch_s={cb.loc_name:trace.GetSwitchTime(relay,cb) for cb in trace.GetDeviceSwitches(relay)})
        steps=[]
        while code==0 and trace.NextStepAvailable() and len(steps)<10:
            code=trace.ExecuteNextStep()
            steps.append(dict(at_s=trace.GetCurrentTimeStep(),tripped=[o.loc_name for o in trace.GetTrippedDevices()]))
        fault=trace.p_event.GetContents("*.EvtShc",0)[0].p_target.loc_name
        expected=(["50_LOAD_I_IMPORTANT"] if kind["mode"]=="M21" else ["87L_load","87L_new"])
        end=steps[-1]["tripped"] if steps else []
        entry=dict(scenario=scenario.loc_name,short_circuit=shc.iopt_mde,fault=fault,ldf_rc=ldf_rc,trace_rc=code,
                   started=initial,steps=steps,verified=(ldf_rc==0 and code==0 and sorted(end)==expected))
        print(label,entry,flush=True)
        records[label]=entry
        app.ResetCalculation()
        assert project.Deactivate()==0
    (HERE/"t4_pfd_reimport.json").write_text(json.dumps(records,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    assert all(r["verified"] for r in records.values())

if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(Path(tempfile.mkdtemp(prefix="T4_Verify_Pfd_")).resolve())
        replay(app,pf,HERE/"T4_Module_Relays.pfd")
