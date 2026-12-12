"""Replay the sealed hard-cap PFD in a clean PF workspace and check ABC samples."""
import hashlib
import json
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from run_projection import RUNTIME, e, ns
from recovery import IN_A, numerical

PACKAGE=HERE/"S7_F2_1p1In_HardCap.pfd"
CASES={"LL_main":("LF2",1),"LL_backup":("BC10",1),"LLG_main":("LF2",3),"LLG_backup":("BC10",3)}


def read_result(app,pf,project,case,wanted,code):
    assert project.Activate()==0
    inc,sim,ldf=(app.GetFromStudyCase(k) for k in ("ComInc","ComSim","ComLdf"))
    ev=inc.p_event
    fault,=ev.GetContents("*.EvtShc",0)
    assert (fault.i_shc,fault.p_target.loc_name)==(code,"F2") and abs(fault.time-.5)<1e-9
    assert not ev.GetContents("*.EvtSwitch",1)
    sources=[q for q in app.GetCalcRelevantObjects("*.ElmGenstat") if not q.outserv and q.IsEnergized()]
    assert {q.loc_name for q in sources}=={"GFM_ESS2"}
    assert not [q for q in app.GetCalcRelevantObjects("*.ElmXnet") if not q.outserv and q.IsEnergized()]
    gfm,=sources
    ctl,=gfm.GetParent().GetContents("GFM_frame_ESS2.ElmComp",0)
    controls=[q for q in ctl.pelm if q and q.GetClassName()=="ElmDsl" and q.loc_name=="Droop Control"]
    controller,=controls
    relays={r.loc_name[2:]:r for r in project.GetContents("R_*.ElmRelay",1) if r.GetParent().GetClassName()=="StaCubic"}
    assert set(relays)=={"FX1","LF1","LF2","BC10"}
    channels=[(gfm,"m:I:bus1:"+phase,"I_"+phase) for phase in "ABC"]
    channels.append((controller,"s:trip","pcs_trip"))
    buses={q.loc_name:q for q in app.GetCalcRelevantObjects("*.ElmTerm") if q.loc_name in ("F2","L1","L2")}
    for name,bus in buses.items():
        channels.append((bus,"m:u1","U_"+name))
    for label,relay in relays.items():
        output,=relay.GetContents("Output Logic.RelLogdip",1)
        channels.append((output.pBreaker,"m:closed","closed_"+label))
        if not relay.outserv:
            channels.append((relay,"s:yout","trip_"+label))
    sheet=ns.monitor(app,inc,"Hardcap_Reimport_"+case,channels)
    timeline=[]
    for kind,command in (("ComLdf",ldf),("ComInc",inc)):
        ns.execute(app,pf,kind,command.Execute,timeline)
    for end in (.535,.92,1.26,2.4):
        sim.tstop=end
        ns.execute(app,pf,"ComSim "+str(end),sim.Execute,timeline)
    vec=app.GetActiveStudyCase().CreateObject("IntVec","Hardcap_Wave")
    rows=ns.read_wave(sheet,channels,vec)
    vec.Delete()
    assert abs(rows[-1]["time_s"]-2.4)<1e-8
    picked=[(r["time_s"]-.5,label) for label in relays
        if (r:=next((p for p in rows if p["closed_"+label]<.5),None)) is not None]
    assert len(picked)==1 and picked[0][1]==wanted, picked
    opened=picked[0][0]
    commanded=next(r["time_s"]-.5 for r in rows if r["trip_"+wanted]>.5)
    baseline=json.loads((HERE/"final"/(case+".json")).read_text(encoding="utf-8"))
    assert abs(opened-baseline["observed_open_s"][wanted])<1e-6
    assert abs(commanded-baseline["observed_trip_s"][wanted])<1e-6
    post=[r for r in rows if r["time_s"]>=.5]
    winner=max((1000*abs(r["I_"+p]),r["time_s"]-.5,p) for r in post for p in "ABC")
    assert winner[0]<=1.1*IN_A+1e-6, winner
    assert all(r["pcs_trip"]<.5 for r in post)
    assert all(not numerical(w) for c in timeline for w in c["warnings"])
    generated=[dict(breaker=x.p_target.loc_name,time_s=x.time) for x in ev.GetContents("*.EvtSwitch",1)]
    assert len(generated)==1
    assert rows[-1]["U_L1"]>=.90 and rows[-1]["U_F2"]<.05
    assert rows[-1]["U_L2"]>=.9 if wanted=="LF2" else rows[-1]["U_L2"]<.05
    info=dict(sole_active_source=gfm.loc_name,pf_fault_code=code,trip_s=commanded,open_s=opened,
        opened=wanted,abc_peak_A=winner[0],peak_time_s=winner[1],peak_phase=winner[2],
        end_s=rows[-1]["time_s"],pf_generated_events=generated,commands=timeline)
    print(case,info["opened"],opened,winner,flush=True)
    app.ResetCalculation()
    assert project.Deactivate()==0
    return info


def main():
    with ns.engine(e.PF,RUNTIME,"S7_hardcap_readback_") as (app,pf,_):
        user=app.GetCurrentUser()
        command=user.CreateObject("ComPfdimport","Load_S7_F2_Hardcap")
        command.g_file=str(PACKAGE)
        command.g_target=user
        command.activatePrj=0
        assert command.Execute()==0
        projects={p.loc_name:p for p in user.GetContents("*.IntPrj",0)}
        assert set(projects)=={"S7_F2_"+case.upper() for case in CASES}
        observed={case:read_result(app,pf,projects["S7_F2_"+case.upper()],case,*criteria) for case,criteria in CASES.items()}
    ns.write_json(HERE/"pfd_reimport.json",dict(sha256=hashlib.sha256(PACKAGE.read_bytes()).hexdigest(),
        cap_A=1.1*IN_A, all_four_replayed=True, cases=observed))


if __name__=="__main__":
    main()
