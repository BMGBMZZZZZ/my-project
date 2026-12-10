"""Loaded Complete-method fault study for T4-M21/S006, using a private copy of the verified PFD import."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import shutil
import sys

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
sys.path.insert(0,str(ROOT/"outputs/tr4_t4_followup"))
import pfd_replay as replay
OLD=replay.HERE/"run_20261210_142611_932075"
BUSES={"NEW35":"BUS_NEW_35_I","LOAD35":"BUS_LOAD_35_I","LOAD10_I":"BUS_LOAD_10_I","LOAD10_II":"BUS_LOAD_10_II"}
FAULTS={"3PH":"3psc","LL":"2psc","LLG":"2pgf","LG":"spgf"}
BESS=["BESS_"+x for x in "ABCD"]


def rows(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def put(path,data):
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(data[0]))
        w.writeheader()
        w.writerows(data)


def read_channel(obj,attr,unit="kA"):
    try:
        if not obj.HasAttribute(attr) or obj.GetAttributeUnit(attr)!=unit:return None
        v=obj.GetAttribute(attr)
        return v if isinstance(v,(float,int)) and math.isfinite(v) else None
    except (RuntimeError,AttributeError):
        return None


def study(ctx,out,paired=False):
    import powerfactory
    from controlled_state import ControlledState,write
    from pkg3_qds import native_settings
    state=ControlledState(ctx)
    mode=next(r for r in ctx.read("modes.csv") if r["mode_id"]=="T4-M21")
    section=next(r for r in ctx.read("sections.csv") if r["section_id"]=="S006")
    assert all(float(section[n+"_p_mw"])==0 for n in ("PV_A","PV_B","PV_C","PV_D","GEN_A","GEN_B"))
    state.prepare(mode,section)
    shc=ctx.cmd("short_circuit")
    for name in ("PV_A","PV_B","PV_C","PV_D"):write(state.o[name],"outserv",1)
    # Use the same taps and caps as the independent K4 prefault reconstruction.
    anchors=[r for r in rows(OLD/"pkg2/exports/pkg2_controls.csv") if r["mode_id"]=="T4-M21" and r["section_id"]=="S006" and r["event_id"]=="NONE"]
    for r in anchors:
        if r["value"]=="NA":continue
        obj=state.o[r["element_id"]]
        write(obj,"nntap" if r["quantity"]=="tap_pos" else "ncapa",int(float(r["value"])))
    for ldf in [state.ldf,*shc.GetContents("*.ComLdf",1)]:
        for k,v in (("iopt_at",0),("iopt_asht",0)):
            write(ldf,k,v)
    for row in state.tables["line"]:
        line=state.o[row["line_id"]]
        write(line.typ_id,ctx.iface.v("build.fields.TypLne.end_temperature"),20.)
    assert state.solve(),state.last
    pre=state.snapshot()
    expect={r["bus"]:float(r["pf_vm_pu"]) for r in rows(HERE.parent/"k4/prefault_v.csv") if r["section"]=="S006"}
    residual=max(abs(pre["bus"][bus]-value) for bus,value in expect.items())
    assert residual<2e-6,(residual,pre["bus"],expect)
    service={n:{"outserv":state.o[n].GetAttribute("outserv"),"energized":state.o[n].IsEnergized()} for n in
        BESS+["PV_"+x for x in "ABCD"]+["GRID_35_MINE","GRID_35_NEW","GEN_A","GEN_B","ZIG_I","ZIG_II"]}
    assert all(service[n]["outserv"] for n in ("GRID_35_MINE","GRID_35_NEW","GEN_A","GEN_B","PV_A","PV_B","PV_C","PV_D"))
    assert all(not service[n]["outserv"] and service[n]["energized"] for n in BESS)
    native_coeffs={}
    for g in BESS:
        obj=state.o[g]
        native_coeffs[g]={a:{"value":obj.GetAttribute(a),"unit":obj.GetAttributeUnit(a)}
            for a in ("iShcModel","sgn","imax","Ikss3PF","Ikss2PF","Ikss1PF","Kfactor","r2iec","x2iec","r2shc","x2shc","r0iec","x0iec") if obj.HasAttribute(a)}
    saved={"service":service,"controls":anchors,"solver":state.last,"prefault":pre,"source_readback":native_coeffs,
        "matched_prefault_buses":len(expect),"max_prefault_delta_pu":residual,"switches":state.flags["switches"],
        "short_circuit_command":shc.GetFullName(),"embedded_load_flows":[o.GetFullName() for o in shc.GetContents("*.ComLdf",1)]}
    replay.save(out/"prefault.json",saved)
    if paired:
        from motor_boundary import compare
        compare(ctx,state,shc,out,pre,expect)
        state.close()
        return
    reference={tuple(r[k] for k in ("fault_bus","fault","stage","neg_strategy")):r for r in rows(HERE.parent/"k4/faults.csv") if r["section"]=="S006"}
    common={**native_settings(ctx,"pkg4")["point_options"],**ctx.opt("short_circuit.method_complete"),
            "ildfinit":1,"iiterMethod":1,"cfac_full":1,"iopt_cur":0}
    obs=[]
    currents=[]
    commands=[]
    win=ctx.app.GetOutputWindow()
    for stage,limit in (("short",1.5),("sustained",1.1)):
        for g in BESS:
            obj=state.o[g]
            assert obj.iShcModel==3
            rated=obj.sgn/(math.sqrt(3)*0.69)
            write(obj,"imax",limit)
            for a in ("Ikss3PF","Ikss2PF","Ikss1PF"):write(obj,a,limit*rated)
        for strategy,x2 in (("archive",None),("native_Z2_j0.2",0.2),("native_Z2_j1000",1000.)):
            for g in BESS:
                for a,v in (("r2iec",0.),("x2iec",x2)):
                    point=native_coeffs[g][a]["value"] if x2 is None else v
                    write(state.o[g],a,point)
            for loc,bus in BUSES.items():
                term=state.o[bus]
                for fault,fcode in FAULTS.items():
                    if fault=="3PH" and strategy!="archive":continue
                    cmd=dict(common,iopt_shc=fcode,shcobj=term)
                    for a,v in cmd.items():write(shc,a,v)
                    # Pre-fault is explicitly re-solved before each ComShc; unsuccessful commands
                    # never consume measurements left by the preceding fault.
                    assert state.solve()
                    pf_vm=term.GetAttribute("m:u")
                    win.Clear()
                    rc=shc.Execute()
                    valid=bool(ctx.app.IsShcValid())
                    errors=list(win.GetContent(powerfactory.OutputWindow.MessageType.Error) or [])
                    warnings=list(win.GetContent(powerfactory.OutputWindow.MessageType.Warn) or [])
                    msgs=list(win.GetContent() or [])
                    ok=not rc and valid and not errors
                    meta=dict(stage=stage,k_setting=limit,neg_model=strategy,location=loc,bus=bus,fault=fault)
                    commands.append(dict(**meta,rc=rc,valid=valid,errors=errors,warnings=warnings,messages=msgs,
                        command={a:(v.GetFullName() if a=="shcobj" else v) for a,v in cmd.items()},
                        pcs_settings={g:{a:state.o[g].GetAttribute(a) for a in ("iShcModel","Kfactor","imax","r2iec","x2iec","Ikss3PF","Ikss2PF","Ikss1PF") if state.o[g].HasAttribute(a)} for g in BESS}))
                    phase={p:read_channel(term,"m:Ikss:"+p) if ok else None for p in "ABC"}
                    bal=read_channel(term,"m:Ikss") if ok else None
                    if fault=="3PH":
                        current=bal
                    elif all(x is not None for x in phase.values()):
                        # PF default faulted phases are inferred from terminal fault-current magnitudes
                        # (one for LG, two for LL/LLG). Record all three raw magnitudes as well.
                        current=sorted(phase.values(),reverse=True)[0 if fault=="LG" else 1]
                    else:current=None
                    rec1=reference[loc,fault,stage,"admittance_0.5"]
                    rec2=reference[loc,fault,stage,"suppress"]
                    obs.append(dict(**meta,prefault_vm_pu=pf_vm,rc=rc,valid=int(valid),n_errors=len(errors),n_warnings=len(warnings),
                        ik_min_faulted_kA=current,ia=phase["A"],ib=phase["B"],ic=phase["C"],i0x3_ka=read_channel(term,"m:I0x3") if ok else None,
                        python_admittance_ka=rec1["ik_min_faulted_phase_ka"],python_suppression_ka=rec2["ik_min_faulted_phase_ka"]))
                    for g in BESS:
                        obj=state.o[g]
                        rated=obj.sgn/(math.sqrt(3)*0.69)
                        vals={p:read_channel(obj,"m:Ikss:bus1:"+p) if ok else None for p in "ABC"}
                        balanced=read_channel(obj,"m:Ikss:bus1") if ok else None
                        maximum=balanced if fault=="3PH" else max((v for v in vals.values() if v is not None),default=None)
                        currents.append(dict(**meta,source=g,ia=vals["A"],ib=vals["B"],ic=vals["C"],unsuffixed_ka=balanced,
                            rated_ka=rated,max_phase_ka=maximum,max_phase_pu=maximum/rated if maximum is not None else None))
    assert len(obs)==80 and len(currents)==320
    put(out/"fault_currents.csv",obs)
    put(out/"pcs_terminal_currents.csv",currents)
    replay.save(out/"commands.json",commands)
    state.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",help="unused new directory beneath this script")
    parser.add_argument("--motor-pair",action="store_true")
    args=parser.parse_args()
    destination=HERE/args.folder
    destination.mkdir()
    exported=destination/"exports"
    exported.mkdir()
    ledger=replay.load(OLD/"runs.json")
    source=OLD/"import/workdb"
    assert replay.file_hashes(source)==ledger["packages"]["import"]["database_sha256"]
    assert replay.digest(Path(ledger["archive"]))==ledger["archive_sha256"]
    workspace=destination/"workdb"
    shutil.copytree(source,workspace)
    assert replay.file_hashes(workspace)==ledger["packages"]["import"]["database_sha256"]
    cfg=replay.load(OLD/"pkg4/interface.json")
    cfg["paths"].update(workspace=str(workspace),exports=str(exported))
    replay.save(destination/"interface.json",cfg)
    pfroot=Path(ledger["pf"]["pf_root"])
    with os.add_dll_directory(str(pfroot)):
        os.environ["PATH"]=str(pfroot)+os.pathsep+os.environ["PATH"]
        sys.path[:0]=[str(pfroot/"Python/3.10"),str(replay.SCRIPTS)]
        import powerfactory
        from pf_common import Interface,Context,licensed
        app=powerfactory.GetApplicationExt(None,None,f'/general.workspacedirectory "{workspace}"')
        assert Path(app.GetWorkspaceDirectory()).resolve()==workspace
        replay.active_project(app,cfg)
        iface=Interface(str(destination/"interface.json"))
        assert not licensed(iface,"pkg4")
        study(Context("pkg4",iface,app),exported,args.motor_pair)
    assert replay.file_hashes(source)==ledger["packages"]["import"]["database_sha256"]
    assert replay.digest(Path(ledger["archive"]))==ledger["archive_sha256"]
    replay.save(destination/"checks.json",dict(source_PFD_sha256=ledger["archive_sha256"],intact_source=True,
        exports=replay.file_hashes(exported)))
