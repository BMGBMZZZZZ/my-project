"""在 PF 2024 的 ElmGenstat 与电压／电流量测框架中试接共享 DSL。"""
import argparse
import math
import os
from pathlib import Path
import sys
import tempfile

HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parent)]
from check_native_dsl import create_block
from study_io import write_csv, write_json

SB, KV, XL = 100.8, 35., 0.1


def signal(frame, name, source, target, source_index, target_index):
    item=frame.CreateObject("BlkSig",name)
    assert item
    for key,value in (("pnodfrom",source),("pnodto",target),("iconfrom",2),("iconto",1),
                      ("inodfrom",source_index),("inodto",target_index),("indep",1)):
        rc=item.SetAttribute(key,value)
        assert rc in (0,None) and item.GetAttribute(key)==value, (key,rc)
    return item


def network(app, template, name):
    project=app.CreateProject(name,name)
    assert project and app.ActivateProject(name)==0
    grid,=[g for g in app.GetCalcRelevantObjects("*.ElmNet") if g.loc_name==name]
    to_paste=[obj for obj in template.GetContents("*",0) if obj.GetClassName() in {"ElmComp","ElmGenstat","ElmTerm"}]
    rc=grid.PasteCopy(to_paste)
    assert rc in (0,None), f"PasteCopy: {rc}"
    comp,=grid.GetContents("*.ElmComp",0)
    converter,=grid.GetContents("*.ElmGenstat",0)
    terminal,=grid.GetContents("*.ElmTerm",0)
    terminal.uknom=KV
    ac_grid=grid.CreateObject("ElmTerm","Bench_grid")
    ac_grid.uknom=KV
    segment=grid.CreateObject("ElmLne","Bench_grid_impedance")
    typ=app.GetProjectFolder("equip").CreateObject("TypLne","Bench_grid_impedance_type")
    typ.uline=KV
    typ.sline=2
    typ.rline=0.001*KV**2/SB
    typ.xline=0.025*KV**2/SB
    typ.cline=0
    segment.typ_id=typ
    segment.dline=1
    segment.bus1=terminal.CreateObject("StaCubic","Remote_grid")
    segment.bus2=ac_grid.CreateObject("StaCubic","coupling")
    reference=grid.CreateObject("ElmXnet","External_grid")
    reference.bus1=ac_grid.CreateObject("StaCubic","reference")
    reference.bustp="SL"
    converter.sgn=SB
    converter.pgini=0.1*SB
    converter.qgini=0
    converter.ip_ctrl=0
    converter.av_mode="constq"
    converter.iSimModel=2
    return project,comp,converter,terminal


def wire(app,comp,block):
    original_frame=comp.typ_id
    original_assignments=list(comp.pelm)
    models=app.GetProjectFolder("blk")
    frame=models.AddCopy(original_frame,"TR4_REGFM_frame")
    assert frame and frame != original_frame
    frame.sInput=[]
    frame.sOutput=[]
    slots={s.loc_name:s for s in frame.GetContents("*.BlkSlot",0)}
    controller=slots["Grid-forming control"]
    # The PF voltage-measurement slot groups the positive-sequence u_r and u_i as a pair.
    controller.sInput=["ur;ui,p_meas,q_meas"]
    controller.sOutput=block.sOutput
    for link in frame.GetContents("*.BlkSig",0):
        assert link.Delete() in (0,None)
    current=slots["Current measurement"]
    voltage=slots["Voltage measurement"]
    power=slots["Power calculation"]
    conv=slots["Converter"]
    for name,out_slot,in_slot,j,k in (
            ("ur;ui",voltage,power,3,0),("ir",current,power,0,1),("ii",current,power,1,2),
            ("p_mea",power,controller,0,1),("q_mea",power,controller,1,2),
            ("ur;ui(1)",voltage,controller,3,0),("u1r_in",controller,conv,0,0),
            ("u1i_in",controller,conv,1,1)):
        signal(frame,name,out_slot,in_slot,j,k)
    control_index=next(i for i,obj in enumerate(original_assignments)
                       if obj is not None and obj.loc_name=="Droop Control")
    instance=original_assignments[control_index]
    instance.typ_id=block
    for i,obj in enumerate(original_assignments):
        if obj and obj.loc_name in {"Virtual Impedance","Output Voltage Calculation","Voltage control"}:
            obj.outserv=1
            original_assignments[i]=None
    comp.typ_id=frame
    comp.SlotUpdate()
    comp.pelm=original_assignments
    return frame,instance


def results(result, channels, mode, event):
    result.Load()
    indices=[result.FindColumn(o,v) for o,v,_ in channels]
    assert min(indices)>=0
    rows=[]
    for i in range(result.GetNumberOfRows()):
        row=dict(mode=mode,scenario=event)
        for j,key in [(-1,"time_s")]+list(zip(indices,[c[2] for c in channels])):
            rc,v=result.GetValue(i,j)
            assert rc==0 and math.isfinite(v)
            row[key]=v
        rows.append(row)
    result.Release()
    return rows


def study(app,pf,template,mode,evidence,scenario=None,imax=1.5,h=2.):
    name="TR4_REGFM_"+mode if scenario is None else "TR4_REGFM_"+mode+"_"+scenario
    project,comp,converter,terminal=network(app,template,name)
    block=create_block(app)
    frame,controller=wire(app,comp,block)
    stepped_load_switch=None
    if scenario=="load_step":
        net=terminal.GetParent()
        external,=net.GetContents("External_grid.ElmXnet",0)
        external.outserv=1
        converter.ip_ctrl=1
        converter.av_mode="constv"
        converter.usetp=1.
        load_bus=net.CreateObject("ElmTerm","Step_load_bus")
        load_bus.uknom=KV
        branch=net.CreateObject("ElmCoup","Isolated_load_step")
        branch.bus1=terminal.CreateObject("StaCubic","Base_section")
        branch.bus2=load_bus.CreateObject("StaCubic","Step_section")
        branch.on_off=0
        for name,bus,mw in (("Base_load",terminal,0.10*SB),("Step_load",load_bus,0.02*SB)):
            load=net.CreateObject("ElmLod",name)
            load.bus1=bus.CreateObject("StaCubic",name)
            load.plini=mw
            load.qlini=0.
        stepped_load_switch=branch
        # An ideal power step at the swing equation input isolates the 2H calculation.
        block.sAddEquat=[row.replace("p0-pp","p0-p_meas") if row.startswith("wraw =") else row
                         for row in block.sAddEquat]
        evidence["rocof_benchmark"]="isolated load step; unfiltered P input to swing equation"
    reactor_switch=None
    if scenario=="sustained_limit":
        net=terminal.GetParent()
        branch=net.CreateObject("ElmCoup","Reactive_load_switch")
        receiver=net.CreateObject("ElmTerm","Inductive_load_bus")
        receiver.uknom=KV
        branch.bus1=terminal.CreateObject("StaCubic","Reactive_load_switch")
        branch.bus2=receiver.CreateObject("StaCubic","Reactive_load_switch")
        branch.on_off=0
        reactor=net.CreateObject("ElmShnt","Inductive_load")
        reactor.bus1=receiver.CreateObject("StaCubic","Inductive_load")
        reactor.ushnm=KV
        reactor.shtype=1
        expected_x=KV**2/(32*SB)
        for key,value in (("xrea",expected_x),("qrean",32*SB),("qtotn",32*SB),("qtotn",-32*SB)):
            if reactor.HasAttribute(key):
                try:
                    reactor.SetAttribute(key,value)
                except (TypeError,AttributeError):
                    continue
            if abs(reactor.GetAttribute("xrea")/expected_x-1)<1e-4:
                break
        else:
            raise RuntimeError(f"Inductive load reactance readback is {reactor.GetAttribute('xrea')}")
        if reactor.HasAttribute("qfrea"):
            reactor.SetAttribute("qfrea",0.)
        reactor_switch=branch
        evidence["inductive_load_mvar_nominal"]=reactor.qtotn
    evidence["connections"]=[{"name":l.loc_name,"source":l.pnodfrom.loc_name,"target":l.pnodto.loc_name,
                              "output":l.inodfrom,"input":l.inodto} for l in frame.GetContents("*.BlkSig",0)]
    win=app.GetOutputWindow()
    stage=[("Check controller",block.Check),("Check frame",frame.Check)]
    ldf,inc,sim,events=(app.GetFromStudyCase(k) for k in ("ComLdf","ComInc","ComSim","IntEvt"))
    stage.append(("ComLdf",ldf.Execute))

    def run(label,call,strict=True):
        win.Clear()
        rc=call()
        messages=list(win.GetContent() or [])
        errors=list(win.GetContent(pf.OutputWindow.MessageType.Error) or [])
        evidence.setdefault("native_commands",[]).append(dict(command=label,rc=rc,errors=errors,output=messages))
        if strict and (rc or errors):
            raise RuntimeError(f"{label}: {rc}, see native_commands")
        return not rc and not errors

    for label,call in stage:
        run(label,call,strict=label!="Check frame")
    assert app.IsLdfValid()
    u=terminal.GetAttribute("m:u")
    phi=math.radians(terminal.GetAttribute("m:phiu"))
    p=converter.GetAttribute("m:P:bus1")/SB
    q=converter.GetAttribute("m:Q:bus1")/SB
    v=u*complex(math.cos(phi),math.sin(phi))
    e=v+1j*XL*(complex(p,q)/v).conjugate()
    controller.params=[float(mode=="B1"),p,q,abs(e),math.atan2(e.imag,e.real),XL,0.04,0.05,
                       h,0.,100.,50.,50.,0.02,0.02,1.,imax,0.3,2.]
    evidence["initial"]={"u_pu":u,"p_pu":p,"q_pu":q,"parameters":controller.params}
    inc.iopt_sim="rms"
    inc.iopt_net="sym"
    inc.tstart=0.
    inc.dtgrd=0.001
    inc.iopt_adapt=0
    inc.p_event=events
    all_rows=[]
    for event in (("no_event","cleared_fault") if scenario is None else (scenario,)):
        if event.startswith("cleared_fault"):
            begin=events.CreateObject("EvtShc","Terminal_3ph")
            begin.p_target,begin.time,begin.i_shc=terminal,0.5,0
            clear=events.CreateObject("EvtShc","Clear_terminal_fault")
            clear.p_target,clear.time,clear.i_shc=terminal,2.,4
        if event=="sustained_limit":
            for name,t,on in (("Apply_inductive_load",0.5,1),("Remove_inductive_load",3.1,0)):
                changed=events.CreateObject("EvtSwitch",name)
                changed.p_target=reactor_switch
                changed.time=t
                changed.i_switch=on
        if event=="load_step":
            changed=events.CreateObject("EvtSwitch","Raise_active_load")
            changed.p_target=stepped_load_switch
            changed.time=0.5
            changed.i_switch=1
        monitor=app.GetActiveStudyCase().CreateObject("ElmRes","Bench_"+event)
        inc.p_resvar=monitor
        sim.tstop=4. if event in ("sustained_limit","load_step") else 10.
        channels=[(terminal,"m:u","voltage_pu"),(converter,"m:I:bus1","current_ka"),
                  (converter,"m:P:bus1","active_mw"),(controller,"s:f_hz","frequency_hz"),(controller,"s:trip","trip")]
        for obj,var,_ in channels:
            rc=monitor.AddVariable(obj,var)
            assert rc in (0,None), (obj.loc_name,var,rc)
        if not run(f"{event}:ComInc",inc.Execute,False) or not run(f"{event}:ComSim",sim.Execute,False):
            break
        wave=results(monitor,channels,mode,event)
        if not wave:
            break
        evidence.setdefault("completed_scenarios",[]).append(event)
        all_rows.extend(wave)
    app.CommitTransaction()
    project.Deactivate()
    return all_rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pf_root",type=Path)
    parser.add_argument("runtime",type=Path)
    subset=parser.add_mutually_exclusive_group()
    subset.add_argument("--sensitivity",action="store_true")
    subset.add_argument("--load-limit",action="store_true")
    subset.add_argument("--load-step",action="store_true")
    args=parser.parse_args()
    root=args.pf_root.resolve()
    database=Path(tempfile.mkdtemp(prefix="d3_bench_",dir=args.runtime.resolve()))
    os.environ["PATH"]=str(root)+os.pathsep+os.environ["PATH"]
    audit=[]
    rows=[]
    with os.add_dll_directory(str(root)):
        sys.path.insert(0,str(root/"Python/3.10"))
        import powerfactory as pf
        app=pf.GetApplicationExt(None,None,f'/general.workspacedirectory "{database}"')
        assert app and Path(app.GetWorkspaceDirectory()).resolve()==database.resolve()
        library=app.GetGlobalLibrary()
        template,=[o for o in library.GetContents("*.IntTemplate",1) if o.loc_name=="Droop Controlled Converter"]
        cases=[(mode,None,1.5,2.) for mode in ("A1","B1")]
        if args.sensitivity:
            cases=[(mode,"cleared_fault_k11",1.1,2.) for mode in ("A1","B1")]
            cases += [("B1","cleared_fault_h05",1.5,0.5),("B1","cleared_fault_h5",1.5,5.)]
        if args.load_limit:
            cases = [(mode,"sustained_limit",1.5,2.) for mode in ("A1","B1")]
        if args.load_step:
            cases=[("B1","load_step",1.5,2.)]
        for mode,event,imax,h in cases:
            entry={"mode":mode,"scenario":event,"limit":imax,"h_s":h}
            try:
                rows.extend(study(app,pf,template,mode,entry,event,imax,h))
            except (RuntimeError,AssertionError,AttributeError,TypeError,StopIteration,ValueError) as exc:
                entry["error"]=repr(exc)
                if app.GetActiveProject():
                    app.GetActiveProject().Deactivate()
            finally:
                audit.append(entry)
                print(mode,entry.get("completed_scenarios",[]),entry.get("error",""),flush=True)
    suffix="_load_step" if args.load_step else "_load_limit" if args.load_limit else "_sensitivity" if args.sensitivity else ""
    write_json(HERE/f"native_bench{suffix}.json",dict(workspace=str(database),modes=audit))
    if rows:
        write_csv(HERE/f"native_bench_traces{suffix}.csv",rows)


if __name__=="__main__":
    main()
