"""Mass-inertia and shaft-torque sensitivity of an open-transition ATS on grid S003."""
import csv
import datetime
import math
from pathlib import Path
import sys
import shutil
import subprocess
import types
from run_native import BASE, HERE, replay


def export(path, rows):
    with path.open("w",encoding="utf-8-sig",newline="") as stream:
        w = csv.DictWriter(stream, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def body(ctx):
    from controlled_state import ControlledState,write
    from motor_start_native import record
    app = ctx.app
    close_time = 1.2 if "--extended-gap" in sys.argv else (0.9 if "--mid-gap" in sys.argv else 0.7)
    state = ControlledState(ctx)
    case = app.GetActiveStudyCase()
    inc, sim, events = (app.GetFromStudyCase(c) for c in ("ComInc","ComSim","IntEvt"))
    mode = next(r for r in ctx.read("modes.csv") if r["mode_id"]=="T4-M19")
    section = next(r for r in ctx.read("sections.csv") if r["section_id"]=="S003")
    state.prepare(mode,section)
    motor = state.o["MOTOR_I"]
    typ = motor.typ_id
    switch = state.o["SW_TIE_LOAD_10"]
    incomer = state.o["SW_TR_MAIN_I_LV"]
    buses = [state.o["BUS_LOAD_10_"+s] for s in ("I","II")]
    monitor = [(buses[0],"m:u","receiving_U_pu"),(buses[1],"m:u","healthy_U_pu"),
               (motor,"s:speed","motor_speed_pu"),
               (motor,"m:I:bus1","motor_ka")]
    for side in ("I","II"):
        for oid in ("LOAD_"+side+"_GENERAL","LOAD_"+side+"_IMPORTANT","MOTOR_"+side,"CAP_LOAD_"+side):
            for unit,symbol in (("MW","P"),("Mvar","Q")):
                monitor.append((state.o[oid],"m:"+symbol+":bus1",oid+"_"+unit))
    for unit,symbol in (("MW","P"),("Mvar","Q")):
        monitor.append((state.o["TR_MAIN_II"],"m:"+symbol+":buslv","TR_MAIN_II_LV_"+unit))
    type_fields = ("frequ","anend","i_mode","i_trans","puSI","tag","J","sgn","pgn","ugn","slp","nppol","i_cage","aiazn","aiaznshc","coazn","rs","rstr","xstr","rrtrA","xrtrA","xm","amkzn","amazn","effic","cosn")
    obj_fields = ("mdmex","mdmlp","i_mot","Jme","gratio","iHmcType","pgini")
    folder = Path(ctx.exports)
    diary = {"source":BASE.name,"scenario":"T4-M19 / S003, TR_MAIN_I LV incomer opens, tie restores section I",
             "native_type":{f:record(typ,f) for f in type_fields},"native_machine":{f:record(motor,f) for f in obj_fields},
             "event_targets":[o.GetFullName() for o in (incomer,switch)],"original_events":[o.GetFullName() for o in events.GetContents()],"studies":[]}
    replay.save(folder/"run.json",diary)
    diary.update(open_time_s=.2,close_time_s=close_time)
    if diary["original_events"]:
        raise RuntimeError("Unexpected events in source")
    for name,obj,t,closed in (("Incomer_I_open",incomer,0.20,0),("ATS_10_close",switch,close_time,1)):
        event = events.CreateObject("EvtSwitch",name)
        for field,value in (("p_target",obj),("time",t),("i_switch",closed)):
            write(event,field,value)
    write(inc,"iopt_sim","rms")
    write(inc,"tstart",0.)
    write(inc,"dtgrd",0.005)
    write(inc,"iopt_adapt",0)
    write(sim,"tstop",6.)
    if motor.typ_id==state.o["MOTOR_II"].typ_id:
        raise RuntimeError("Motor sensitivity would alter healthy machine type")
    rows=[]
    # Single-cage equivalent. At locked rotor, select Rr+jXr so input Z has
    # magnitude 1/6 p.u. at power factor 0.2. The split and Xm are assumptions.
    rs,xs,xm = 0.012,0.08,4.0
    z_in = complex(0.2, math.sqrt(1-0.2**2))/6
    zr = 1/(1/(z_in-complex(rs,xs))-1/complex(0,xm))
    write(typ,"nppol",2)  # ETAP motor table lists 1500 rpm at 50 Hz; adopt two pole pairs.
    nominal_rpm = 60.0*50.0/int(typ.nppol)*(1-0.02)
    for f,v in (("frequ",50.),("anend",nominal_rpm),("rstr",rs),("xstr",xs),("xm",xm),("rrtrA",zr.real),("xrtrA",zr.imag)):
        write(typ,f,v)
    diary["rms_equivalent"]={f:record(typ,f) for f in ("frequ","anend","nppol","pgn","slp","puSI","i_cage","i_mode","i_trans","rstr","xstr","xm","rrtrA","xrtrA","aiazn","coazn")}
    replay.save(folder/"run.json",diary)
    if not state.solve():
        # PF calculates a maximum load from the type characteristic. Inspect the
        # inherited zero maximum-torque/slip values against the single-cage circuit.
        torque_base=float(typ.cosn)*float(typ.effic)/100
        def torque_at(slip):
            rotor = complex(zr.real/slip,zr.imag)
            zs = complex(rs,xs)
            parallel = 1/(1/rotor+1/complex(0,xm))
            Irotor = parallel/(zs+parallel)/rotor
            return abs(Irotor)**2*zr.real/slip*(1-0.02)/torque_base
        slip_peak = max([i/10000 for i in range(1,10001)],key=torque_at)
        probe=[]
        for field,value in (("slp",2.),("aslkp",100*slip_peak),("amkzn",torque_at(slip_peak)),("i_trans",1)):
            before=record(typ,field)
            try:
                write(typ,field,value)
            except Exception as exc:
                probe.append(dict(field=field,old=before,requested=value,applied=record(typ,field),valid=False,write_error=str(exc)))
                continue
            valid=state.solve()
            probe.append(dict(field=field,old=before,applied=record(typ,field),valid=valid,messages=state.last["messages"]))
            if valid: break
        if not any(r["valid"] for r in probe):
            # Read the original type to keep electrical parameters and vary inertia only.
            for field in ("i_trans","rstr","xstr","xm","rrtrA","xrtrA"):
                before=record(typ,field)
                write(typ,field,diary["native_type"][field]["value"])
            valid=state.solve()
            probe.append({"field":"archived_circuit","valid":valid,"messages":state.last["messages"]})
        diary["initialisation_repair"]=probe
        diary["effective_type"]={f:record(typ,f) for f in (*type_fields,"aslkp","asstl","slp")}
        replay.save(folder/"run.json",diary)
    for tag,exponent in ([(1.,0.)] if close_time>0.8 else [(1.,0.),(3.,0.),(1.,2.),(3.,2.)]):
        state.prepare(mode,section)
        assert not switch.on_off and incomer.on_off
        write(typ,"tag",tag)
        if not math.isfinite(typ.J) or typ.J<=0: raise RuntimeError(("invalid inertia", typ.tag, typ.J, typ.anend))
        write(motor,"mdmex",exponent)
        write(motor,"Jme",0.)
        if not state.solve():
            replay.save(folder/"failed_loadflow.json",{"diagnostic":state.last,"type":{f:record(typ,f) for f in type_fields}})
            raise RuntimeError("See failed_loadflow.json")
        result = case.CreateObject("ElmRes",f"ATS_T{int(tag)}_N{int(exponent)}")
        write(inc,"p_resvar",result)
        write(inc,"p_event",events)
        opts={f:record(inc,f) for f in ("dtgrd","dtout","iopt_adapt","tstart","iopt_sim","iopt_net","iopt_sample","iopt_show")}
        entry=dict(tag=tag,mdmex=exponent,initial_inputs={"tag":record(typ,"tag"),"J":record(typ,"J"),"Jme":record(motor,"Jme"),"mdmex":record(motor,"mdmex")},options=opts)
        diary["studies"].append(entry)
        for obj,col,_ in monitor:
            result.AddVariable(obj,col)
        window=app.GetOutputWindow()
        window.Clear()
        entry["init_rc"]=inc.Execute()
        entry["init_messages"]=list(window.GetContent() or [])
        replay.save(folder/"run.json",diary)
        if entry["init_rc"]: raise RuntimeError(entry)
        window.Clear()
        entry["sim_rc"]=sim.Execute()
        entry["sim_messages"]=list(window.GetContent() or [])
        replay.save(folder/"run.json",diary)
        if entry["sim_rc"]: raise RuntimeError(entry)
        result.Load()
        try:
            indices=[result.FindColumn(obj,col) for obj,col,_ in monitor]
            entry["columns"]=indices
            entry["trace_units"]={key:result.GetUnit(c) for c,(_o,_v,key) in zip(indices,monitor) if c>=0}
            replay.save(folder/"run.json",diary)
            assert min(indices)>=0 and result.GetNumberOfRows()>500, ([(m[2],ic) for m,ic in zip(monitor,indices)],result.GetNumberOfRows())
            for i in range(result.GetNumberOfRows()):
                row=dict(tag_s=tag,torque_exponent=exponent)
                for idx,label in [(-1,"time_s")]+[(ic,m[2]) for ic,m in zip(indices,monitor)]:
                    rc,val=result.GetValue(i,idx)
                    if rc or not math.isfinite(val): raise RuntimeError((i,label,rc,val))
                    row[label]=val
                # EvtSwitch event records can have two samples at the same time.
                # Choose the energised solution at t=0.7 only when the two-side KCL agrees.
                receiving, healthy = {}, {}
                for unit in ("MW","Mvar"):
                    def total(side):
                        return sum(row[oid+"_"+unit] for oid in ("LOAD_"+side+"_GENERAL","LOAD_"+side+"_IMPORTANT","MOTOR_"+side,"CAP_LOAD_"+side))
                    receiving[unit] = total("I")
                    healthy[unit] = -row["TR_MAIN_II_LV_"+unit]-total("II")
                closed = row["time_s"] > close_time+1e-9 or (abs(row["time_s"]-close_time)<=1e-9 and row["receiving_U_pu"]>0.5 and max(abs(receiving[u]-healthy[u]) for u in receiving)<0.005)
                row["tie_closed"]=int(closed)
                for label,kv,flow in (("receiving","receiving_U_pu",receiving),("healthy","healthy_U_pu",healthy)):
                    row[label+"_tie_ka"] = math.hypot(flow["MW"],flow["Mvar"])/(math.sqrt(3)*10*row[kv]) if closed and row[kv]>1e-4 else 0.
                row["tie_current_residual_ka"]=abs(row["receiving_tie_ka"]-row["healthy_tie_ka"])
                rows.append(row)
        finally:
            result.Release()
        export(folder/"traces.csv",rows)
    state.close()
    replay.save(folder/"run.json",diary)


if __name__=="__main__":
    ledger=replay.load(BASE/"runs.json")
    db=BASE/"import/workdb"
    if sys.argv[1:2]==["--worker"]:
        import faulthandler
        faulthandler.dump_traceback_later(35,repeat=True)
        mod=types.ModuleType("route_ats_rms")
        mod.body=body
        sys.modules[mod.__name__]=mod
        replay.MODULES["pkg2"]=mod.__name__
        replay.work("pkg2",Path(sys.argv[2]),ledger["pf"]["pf_root"],Path(ledger["archive"]))
        raise SystemExit(0)
    assert replay.is_clear(replay.snapshot())
    before=replay.file_hashes(db)
    assert before==ledger["packages"]["import"]["database_sha256"]
    assert replay.digest(Path(ledger["archive"]))==ledger["archive_sha256"]
    folder=HERE/("rms_"+datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    exports=folder/"exports"
    exports.mkdir(parents=True)
    workspace=folder/"workdb"
    shutil.copytree(db,workspace)
    config=replay.load(BASE/"pkg2/interface.json")
    config["paths"].update(workspace=str(workspace),exports=str(exports))
    replay.save(folder/"interface.json",config)
    mod=types.ModuleType("route_ats_rms")
    mod.body=body
    sys.modules[mod.__name__]=mod
    replay.MODULES["pkg2"]=mod.__name__
    print(folder,flush=True)
    subprocess.run([sys.executable,"-B",str(Path(__file__)),"--worker",str(folder/"interface.json"),*sys.argv[1:]],check=True)
    assert before==replay.file_hashes(db)
    replay.save(folder/"execution.json",dict(source_intact=True,archive_sha256=ledger["archive_sha256"],script_sha256=replay.digest(Path(__file__)),outputs=replay.file_hashes(exports)))














