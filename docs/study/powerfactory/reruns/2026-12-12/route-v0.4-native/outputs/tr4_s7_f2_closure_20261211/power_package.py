"""Pack and independently replay the four S7 F2 native relay cases."""
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"tr4_s7_relay_20261211"))
from s7base import e,ns

EXPECTED={"S7_F2_LL_MAIN":("LL_main","LF2",1),
          "S7_F2_LL_BACKUP":("LL_backup","BC10",1),
          "S7_F2_LLG_MAIN":("LLG_main","LF2",3),
          "S7_F2_LLG_BACKUP":("LLG_backup","BC10",3)}
PACKAGE=HERE/"S7_F2_1p1In_Relays.pfd"


def clone(app, project, name):
    assert name in EXPECTED
    assert not project.GetContents("*.EvtSwitch",1)
    app.ResetCalculation()
    app.WriteChangesToDb()
    assert project.Deactivate()==0
    user=app.GetCurrentUser()
    duplicate=user.AddCopy(project,name)
    assert duplicate and duplicate.loc_name==name and duplicate.Activate()==0
    if duplicate.HasExternalReferences(1,1):
        options=user.CreateObject("SetExtref","Pack_"+name)
        for key in ("consConfig","consGlobalLib","consUserLib","consOtherGlobal","consUser","consOtherUsers","consOtherProject","remVariants"):
            options.SetAttribute(key,1)
        options.typesOnly=0
        assert duplicate.PackExternalReferences(options)==0
        assert not duplicate.HasExternalReferences(1,1)
    assert not duplicate.GetContents("*.EvtSwitch",1)
    assert duplicate.Deactivate()==0 and project.Activate()==0
    return duplicate


def export(app,project,copies,destination):
    assert {p.loc_name for p in copies}==EXPECTED.keys()
    assert project.Deactivate()==0
    user=app.GetCurrentUser()
    op=user.CreateObject("ComPfdexport","Export_S7_F2_Research")
    interim=destination.with_suffix(".new.pfd")
    op.g_objects=copies
    op.g_file=str(interim)
    op.exportCurrentState=1
    op.exportExternalFiles=1
    assert op.Execute()==0 and interim.stat().st_size>0
    interim.replace(destination)
    print("PF Package",destination.name,destination.stat().st_size,flush=True)


def verify(app,pf):
    user=app.GetCurrentUser()
    op=user.CreateObject("ComPfdimport","Verify_S7_F2")
    op.g_target=user
    op.g_file=str(PACKAGE)
    op.activatePrj=0
    assert op.Execute()==0
    found={p.loc_name:p for p in user.GetContents("*.IntPrj",0)}
    assert found.keys()==EXPECTED.keys()
    result={}
    for name,(label,wanted,code) in EXPECTED.items():
        project=found[name]
        assert project.Activate()==0
        app.ResetCalculation()
        inc,sim,ldf=[app.GetFromStudyCase(k) for k in ("ComInc","ComSim","ComLdf")]
        events=inc.p_event
        fault,=events.GetContents("*.EvtShc",0)
        assert fault.i_shc==code and abs(fault.time-.5)<1e-9 and fault.p_target.loc_name=="F2"
        assert not events.GetContents("*.EvtSwitch",1)
        relays={r.loc_name[2:]:r for r in project.GetContents("R_*.ElmRelay",1) if r.GetParent().GetClassName()=="StaCubic"}
        assert set(relays)=={"FX1","LF1","LF2","BC10"}
        channels=[]
        for tag,relay in relays.items():
            outputs,=relay.GetContents("Output Logic.RelLogdip",1)
            channels.append((outputs.pBreaker,"m:closed",tag+"_closed"))
            if not relay.outserv:
                channels.append((relay,"s:yout",tag+"_trip"))
        sheet=ns.monitor(app,inc,"F2_Reimport_"+label,channels)

        baseline=json.loads((HERE/"final"/(label+".json")).read_text(encoding="utf-8"))
        log=[]
        for title,cmd in (("ComLdf",ldf),("ComInc",inc)):
            ns.execute(app,pf,title,cmd.Execute,log)
        for end in (.535,.92,1.26,baseline["end_s"]):
            sim.tstop=end
            ns.execute(app,pf,f"ComSim {end:g}",sim.Execute,log)
        vector=app.GetActiveStudyCase().CreateObject("IntVec","F2_reimport_vec")
        wave=ns.read_wave(sheet,channels,vector)
        vector.Delete()
        reclose={tag:t for tag in relays if (t:=next((r["time_s"]-0.5 for r in wave if r[tag+"_closed"]<.5),None)) is not None}
        assert len(reclose)==1 and wanted in reclose

        t=next(r["time_s"]-.5 for r in wave if r[wanted+"_trip"]>.5)
        open_difference=reclose[wanted]-baseline["observed_open_s"][wanted]
        output_difference=t-baseline["observed_trip_s"][wanted]
        print(label,"actual and reference",reclose[wanted],baseline["observed_open_s"][wanted],t,baseline["observed_trip_s"][wanted],flush=True)
        assert abs(open_difference)<=inc.dtgrd+1e-6 and abs(output_difference)<=inc.dtgrd+1e-6,(label,open_difference,output_difference)
        assert abs(wave[-1]["time_s"]-baseline["end_s"])<1e-6
        assert not any(any(key in w.lower() for key in ("不收敛","not converg","no convergence")) for c in log for w in c["warnings"])
        auto=[dict(target=x.p_target.loc_name,absolute_s=x.time) for x in events.GetContents("*.EvtSwitch",1)]
        assert len(auto)==1
        result[label]=dict(project=name,event_type=code,output_s=t,physical_open_s=reclose,
                           switch_delta_ms=1000*open_difference, output_delta_ms=1000*output_difference,
                           stop=wave[-1]["time_s"],generated_switches=auto,commands=log)
        print(label,reclose,flush=True)
        app.ResetCalculation()
        assert project.Deactivate()==0
    ns.write_json(HERE/"pfd_reimport.json",dict(sha256=sha256(PACKAGE.read_bytes()).hexdigest(),cases=result))


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    with ns.engine(e.PF,HERE.parents[1]/"tmp/tr4_s7_f2_pf","S7_F2_Package_Verification_") as (app,pf,_):
        verify(app,pf)
