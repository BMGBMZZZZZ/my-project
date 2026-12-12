"""Reimport the transfer project and solve locked-rotor screening in a new workspace."""
import math
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from transfer import (
    BESS, BUS, EVENTS, GRID, LENGTHS, LOADS, PF, REPLAY, SIDES, Context, ControlledState,
    Interface, Transfer, adjust_pcc, current_a, engine, live, native_solver, numeric, other,
    power, prepared, profiles, put, read, scenario_data, sha, FILES, activate,
)


def pick(project, name, kind):
    found, = project.GetContents(f"{name}.{kind}", 1)
    return found


def reimport():
    workspace=Path(tempfile.mkdtemp(prefix="TR4_Critical_Reimport_")).resolve()
    app, _=engine(workspace)
    user=app.GetCurrentUser()
    cmd=user.CreateObject("ComPfdimport","Candidate_T4_readback")
    cmd.g_target=user
    cmd.g_file=str(HERE/"T4_Critical_Transfer_Study.pfd")
    cmd.activatePrj=0
    assert cmd.Execute()==0
    project,=user.GetContents("*.IntPrj",0)
    assert project.Activate()==0
    expected=next(r for r in read(HERE/"transfer_results.csv") if r["mode"]=="T4-M21"
                  and r["hour"]=="7675" and r["fault"]=="II" and r["length_km"]=="2.0")
    sc=pick(project,"T4_T4-M21","IntScenario")
    if app.GetActiveScenario()!=sc:
        assert sc.Activate() in (0,None)
    command=app.GetFromStudyCase("ComLdf")
    assert command.Execute()==0 and app.IsLdfValid()
    board={s:pick(project,"Review_Critical_Board_"+s,"ElmTerm") for s in SIDES}
    normal={s:pick(project,"Review_Normal_"+s,"ElmCoup") for s in SIDES}
    link={s:pick(project,"Review_Tie_Breaker_"+s,"ElmCoup") for s in SIDES}
    cable=pick(project,"Review_Critical_Load_Tie","ElmLne")
    main={s:pick(project,BUS[s],"ElmTerm") for s in SIDES}
    assert live(main["I"]) and not live(main["II"])
    assert normal["I"].on_off==1 and normal["II"].on_off==0
    assert all(obj.on_off==1 for obj in link.values())
    min_v=min(numeric(obj,"m:u") for obj in board.values())
    actual_a=max(current_a(cable,"bus1"),current_a(cable,"bus2"))
    assert abs(min_v-float(expected["min_board_pu"]))<1e-7
    assert abs(actual_a-float(expected["tie_current_a"]))<1e-3
    return dict(project=project.loc_name,scenario=sc.loc_name,voltage_pu=min_v,cable_current_a=actual_a,
                file_sha256=sha(HERE/"T4_Critical_Transfer_Study.pfd"),existing_dead_bus=main["II"].loc_name)


def restart():
    app,pf=engine(Path(tempfile.mkdtemp(prefix="TR4_Restart_")).resolve())
    activate(app)
    ctx=Context("pkg3", Interface(REPLAY), app)
    state=ControlledState(ctx)
    modes={d["mode_id"]:d for d in ctx.read("modes.csv")}
    model=Transfer(state)
    source,_=profiles()
    cases=[(mode,r) for mode,r in scenario_data(source,FILES[2])
           if (mode=="T4-M19" and r["hour"]==4303 and r["series"]=="Y0010")
           or (mode=="T4-M21" and r["hour"]==7674)]
    response=[]
    with (HERE/"restart_native_issues.jsonl").open("w",encoding="utf-8") as issues:
        for mode,row in cases:
            for fault in SIDES:
                for count,current_multiplier in ((1,6.),(2,6.),(1,2.5),(1,3.),(1,3.5),(1,4.)):
                    ident=dict(mode=mode,year=row["series"],hour=row["hour"],fault=fault,motors_starting=count,assumed_rotor_current_in=current_multiplier)
                    app.ResetCalculation()
                    prepared(state,modes[mode],row,EVENTS[fault])
                    model.cable.dline=2.
                    model.local(fault)
                    solve,calls=native_solver(state,pf,issues,ident)
                    assert solve("candidate tie open")
                    model.connect(fault)
                    margin=adjust_pcc(state,solve) if mode=="T4-M19" else None
                    if mode=="T4-M21":
                        assert solve("running after transfer")
                    # Freeze the post-transfer OLTC, capacitor and grid/PCS dispatch for the moment of start.
                    state.ldf.iopt_at=0
                    state.ldf.iopt_asht=0
                    base={s:numeric(model.board[s],"m:u") for s in SIDES}
                    affected=SIDES if count==2 else (fault,)
                    locked={}
                    try:
                        for s in affected:
                            name="MOTOR_"+s
                            device=state.rows["motor"][name]
                            state.o[name].outserv=1
                            load=state.grid.CreateObject("ElmLod","Locked_"+s)
                            load.bus1=model.board[s].CreateObject("StaCubic","Locked_"+s)
                            apparent=float(device["s_rated_mva"])*current_multiplier
                            pfactor=float(device["start_cos_phi"])
                            nom=(apparent*pfactor, apparent*math.sqrt(1-pfactor**2))
                            locked[s]=(load,nom)
                        estimates=base.copy()
                        converged=False
                        for run in range(30):
                            for side,(obj,(p,q)) in locked.items():
                                obj.plini=p*estimates[side]**2
                                obj.qlini=q*estimates[side]**2
                            if not solve("locked rotor at stressed voltage"):
                                break
                            volts={s:numeric(model.board[s],"m:u") for s in SIDES}
                            if max(abs(volts[s]-estimates[s]) for s in SIDES)<1e-6:
                                converged=True
                                break
                            estimates={s:(estimates[s]+volts[s])/2 for s in SIDES}
                        entry=dict(**ident,converged=converged,calls=len(calls),initial_pu=base,
                                   locked_rated_pq={s:v for s,(_,v) in locked.items()})
                        if converged:
                            drop=100*max(1.-volts[s]/base[s] for s in SIDES)
                            readings={n:math.hypot(*power(state.o[n])) for n in BESS if live(state.o[n])}
                            entry.update(dip_pct=drop,volts_pu=volts,
                                         dip_screen_15pct=(drop<=15.),
                                         healthy_trafo_loading_pct=numeric(state.o["TR_MAIN_"+other(fault)],"c:loading"),
                                         normal_incomer_A=current_a(model.normal[other(fault)],"bus1"),
                                         tie_A=max(current_a(model.cable,"bus1"),current_a(model.cable,"bus2")),
                                         max_pcs_mva=max(readings.values()),
                                         fault_isolated=not live(state.o[BUS[fault]]) and not model.normal[fault].on_off)
                        print({n:v for n,v in entry.items() if n not in ("locked_rated_pq", "initial_pu")},flush=True)
                        response.append(entry)
                    finally:
                        for obj,_ in locked.values():
                            cubicle=obj.bus1
                            obj.Delete()
                            cubicle.Delete()
    return response


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        if "--reimport" in sys.argv:
            check=reimport()
            put(HERE/"candidate_reimport.json",check)
            print(check,flush=True)
        else:
            put(HERE/"restart_screen.json",restart())
