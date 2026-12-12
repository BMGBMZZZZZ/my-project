"""Batch-native ComStatsim screening of T4 formal annual network N-1 cases."""
import argparse
import csv
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parent))
from step5_native import (HERE, ROOT, PF, SOURCE, REPLAY, FILES, BESS, GEN, GRID, MAIN,
                         EVENTS, Context, Interface, ControlledState, F, activate,
                         engine, profiles, prepared, numeric, read, sha, put, write, Stream, TAN)
from pkg3_qds import checked, install_curves, measure, native_settings

# Ten formal cases exclude healthy NONE. Supplementary collector outages,
# cabinet switching transients and equipment dynamics are different analyses.
CONTROLS=("tap_iteration_method","max_taps_per_iteration","outer_iteration_limit",
          "automatic_transformer_taps","automatic_shunt_steps","reactive_limits","active_balance")

def curves_for(state,rows):
    data={}
    for kind in ("load","motor","static_generator","synchronous_machine"):
        for name,record in state.rows[kind].items():
            obj=state.o[name]
            if obj.outserv or not obj.IsEnergized():continue
            if kind in ("load","motor"):
                p=[-r[name+"_p_mw"] for r in rows]
                ratio=(float(record["q_rated_mvar"])/float(record["p_rated_mw"]) if kind=="load"
                       else math.tan(math.acos(float(record["cos_phi"]))))
                data[name,state.ctx.attr(kind+".p_mw")]=p
                data[name,state.ctx.attr(kind+".q_mvar")]=[v*ratio for v in p]
            else:
                p=[r[name+"_p_mw"] for r in rows]
                data[name,F["generator_active_setpoint"]]=p
                if name in BESS:
                    rated=numeric(obj,"sgn")
                    data[name,"q_max"]=[math.sqrt(max(0,1-(v/rated)**2)) for v in p]
    return data

def capture(state,result):
    fields={}
    def one(name,code,unit):
        obj=state.o[name]
        if obj.outserv or not obj.IsEnergized():return
        rc=result.AddVariable(obj,code)
        if rc!=0:raise RuntimeError(("AddVariable",name,code,rc))
        fields[name,code]=(obj,unit)
    for n in MAIN:one(n,"m:u","p.u.")
    for kind in ("line","transformer"):
        for n in state.ids[kind]:one(n,"c:loading","%")
    for name in (*BESS,*GEN,*GRID):
        one(name,"m:P:bus1","MW")
        one(name,"m:Q:bus1","Mvar")
    return fields

def output_rows(state,rows,values,mode,event,stage,unsupplied):
    branches=state.ids["line"]+state.ids["transformer"]
    def get(name,var,index):
        result=values.get((name,var))
        return None if result is None else result[index]
    for i,raw in enumerate(rows):
        u={n:get(n,"m:u",i) for n in MAIN}
        b={n:get(n,"c:loading",i) for n in branches}
        b_active={n:x for n,x in b.items() if x is not None}
        v=[v for v in u.values() if v is not None]
        p={n:get(n,"m:P:bus1",i) for n in (*BESS,*GEN,*GRID)}
        q={n:get(n,"m:Q:bus1",i) for n in (*BESS,*GEN,*GRID)}
        grid_ids=[n for n in GRID if p[n] is not None]
        pcc_p=sum(p[n] for n in grid_ids) if grid_ids else None
        pcc_q=sum(q[n] for n in grid_ids) if grid_ids else None
        smax=max((math.hypot(p[n],q[n]) for n in BESS if p[n] is not None),default=0.)
        z={n:130. if n in ("TR_MAIN_I","TR_MAIN_II") else 100. for n in branches}
        worst=max(b_active,key=b_active.get,default=None)
        over={n:round(x,6) for n,x in b_active.items() if x>z[n]+1e-6}
        output=dict(series=raw["series"],mode=mode,event=event,hour=raw["hour"],timestamp=raw["timestamp"],
                    native_valid=1,topology_allowed=int(state.last["topology_allowed"]),native_method=stage,
                    references=" ".join(state.last["references"]),
                    min_main_pu=min(v,default=None),max_main_pu=max(v,default=None),dead_main=sum(x is None for x in u.values()),
                    low_main_count=sum(x<.9 for x in v),high_main_count=sum(x>1.1 for x in v),
                    worst_branch=worst,max_branch_load_pct=b_active.get(worst),overloaded_branches=len(over),
                    overloaded_elements=json.dumps(over,ensure_ascii=False,separators=(",",":")),
                    branches_above_nameplate=sum(x>100 for x in b_active.values()),
                    unsupplied_load_mw=sum(-raw[n+"_p_mw"] for n in unsupplied),
                    lost_load_ids=" ".join(unsupplied),pcc_ids=" ".join(grid_ids),pcc_p_mw=pcc_p,pcc_q_mvar=pcc_q,
                    pcc_absorption_excess=(pcc_q>abs(pcc_p)*TAN+.01) if grid_ids else None,
                    pcc_reverse_q=pcc_q<0 if grid_ids else None,bess_max_s_mva=smax,
                    bess_over_s_count=sum(math.hypot(p[n],q[n])>numeric(state.o[n],"sgn")+.001 for n in BESS if p[n] is not None))
        output.update({n+"_pu":x for n,x in u.items()})
        yield output

def execute_chunk(ctx,pf,state,study,qds,rows,native,mode,event,path):
    issue=dict(series=rows[0]["series"],event=event,mode=mode,first=rows[0]["hour"],last=rows[-1]["hour"],outputs=None)
    zone=timezone(timedelta(hours=8))
    epochs=[int(datetime.fromisoformat(r["timestamp"]).replace(tzinfo=zone).timestamp()) for r in rows]
    assert all(b-a==3600 for a,b in zip(epochs,epochs[1:]))
    initial=state.ldf.Execute()
    if initial or not ctx.app.IsLdfValid():
        raise RuntimeError(("initial_load_flow",initial,issue))
    unsupplied=[name for kind in ("load","motor") for name in state.ids[kind]
                if state.o[name].outserv or not state.o[name].IsEnergized()]
    study.SetStudyTime(epochs[0])
    result=study.CreateObject(ctx.cls("result"),"TR4_N1_Chronological")
    vector=study.CreateObject(native["reader_class"],"TR4_N1_Readback")
    created=[]
    try:
        curves=curves_for(state,rows)
        # install_curves builds from Jan 1, so preserve the real annual time axis by
        # initializing an explicit continuous file for chunks starting after hour zero.
        if rows[0]["hour"]!=0:
            install_exact(ctx,curves,rows,created,native)
        else:
            install_curves(ctx,ctx.app.GetProjectFolder(ctx.iface.v("folders.characteristics")),
                           curves,int(rows[0]["timestamp"][:4]),created)
        for k,v in native["result_options"].items():checked(result,k,v)
        fields=capture(state,result)
        settings={**native["qds_options"],ctx.opt("quasi_dynamic.start"):epochs[0],
                  ctx.opt("quasi_dynamic.end"):epochs[-1]+3600,native["result_binding"]:result}
        for k,v in settings.items():checked(qds,k,v)
        win=ctx.app.GetOutputWindow()
        win.Clear()
        rc=qds.Execute()
        warnings=list(win.GetContent(pf.OutputWindow.MessageType.Warn) or [])
        errors=list(win.GetContent(pf.OutputWindow.MessageType.Error) or [])
        issue.update(code=rc,warnings=list(dict.fromkeys(warnings))[:35],n_warnings=len(warnings),
                     errors=list(dict.fromkeys(errors))[:35],n_errors=len(errors))
        result.Load()
        try:
            count=result.GetNumberOfRows()
            issue["n_native_rows"]=count
            if rc or errors or count!=len(rows):raise RuntimeError(("ComStatsim invalid",issue))
            bad=("不收敛","未收敛","no convergence","not converge","潮流失败","did not converge","求解未完成")
            if any(any(key in w.lower() for key in bad) for w in warnings):
                raise RuntimeError(("ComStatsim convergence warning",issue))
            actual=measure(result,vector,-1,count,native["reader_values"])
            assert max(abs(a-b) for a,b in zip(actual,epochs))<=1,issue
            data={}
            for key,(obj,unit) in fields.items():
                code=key[1]
                col=result.FindColumn(obj,code)
                if col<0 or result.GetUnit(col).strip()!=unit:raise RuntimeError(("missing",key,col,unit))
                data[key]=measure(result,vector,col,count,native["reader_values"])
        finally:
            result.Release()
        measured=list(output_rows(state,rows,data,mode,event,"ComStatsim",unsupplied))
        with path.open("w",encoding="utf-8-sig",newline="") as f:
            w=csv.DictWriter(f,fieldnames=list(measured[0]))
            w.writeheader()
            w.writerows(measured)
        issue["outputs"]=path.name
    except Exception as exc:
        issue["exception"]=str(exc)
        raise
    finally:
        for obj in reversed(created):
            obj.Delete()
        result.Delete()
        vector.Delete()
        put(path.with_suffix(".json"),issue)

def install_exact(ctx,curves,rows,created,native):
    folder=ctx.app.GetProjectFolder(ctx.iface.v("folders.characteristics")).CreateObject(ctx.iface.v("folders.folder_class"),"TR4_N1_Curves")
    created.append(folder)
    path=(Path(ctx.exports)/"n1_input.csv").resolve()
    items=list(curves.items())
    with path.open("w",encoding="utf-8",newline="") as f:
        w=csv.writer(f,lineterminator="\n")
        w.writerow(["timestamp",*[a+"_"+b for (a,b),_ in items]])
        for h,r in enumerate(rows):w.writerow([r["timestamp"]+":00",*[s[h] for _,s in items]])
    for col,((name,attr),values) in enumerate(items,2):
        obj=ctx.obj(name)
        ref_class=ctx.attr("characteristic.reference_class")
        assert not obj.GetContents(attr+"."+ref_class),(name,attr)
        cha=folder.CreateObject(ctx.cls("time_characteristic"),name+"_"+attr)
        for k,v in {**native["curve_settings"],ctx.attr("characteristic.file"):str(path),ctx.attr("characteristic.column"):col}.items():
            checked(cha,k,v)
        ref=obj.CreateObject(ref_class,attr)
        created.append(ref)
        checked(ref,ctx.attr("characteristic.reference_target"),cha)

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap=argparse.ArgumentParser()
    ap.add_argument("--years",nargs="+",choices=("Y0001","Y0010"),default=("Y0001","Y0010"))
    ap.add_argument("--events",nargs="+",choices=tuple(EVENTS),default=tuple(EVENTS))
    ap.add_argument("--first",type=int,default=None)
    ap.add_argument("--chunk",type=int,default=1460)
    args=ap.parse_args()
    source={str(p.relative_to(ROOT)):sha(p) for p in FILES}
    data,mapping=profiles()
    out=HERE/("n1_batched" if args.first is None else "n1_batched_pilot")
    out.mkdir(exist_ok=True)
    work=Path(tempfile.mkdtemp(prefix="TR4_N1_QDS_")).resolve()
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(work)
        project,study=activate(app)
        iface=Interface(REPLAY)
        exports=work/"exports"
        exports.mkdir()
        iface.data["paths"]["exports"]=str(exports)
        ctx=Context("pkg3",iface,app)
        modes={r["mode_id"]:r for r in ctx.read("modes.csv")}
        qds=ctx.cmd("quasi_dynamic")
        native=native_settings(ctx,"pkg3")
        interval=[]
        started=time.perf_counter()
        for event in args.events:
            mode=EVENTS[event]
            for y in args.years:
                rows=data[y][:args.first]
                state=ControlledState(ctx)
                for i in range(0,len(rows),args.chunk):
                    chunk=rows[i:i+args.chunk]
                    path=out/f"{y}_{event}_{i:04}_{i+len(chunk)-1:04}.csv"
                    status=path.with_suffix(".json")
                    if path.exists() and status.exists() and len(read(path))==len(chunk):
                        interval.append((y,event,i,len(chunk),"exists"))
                        continue
                    try:
                        prepared(state,modes[mode],chunk[0],event)
                        for child in qds.GetContents("*."+ctx.iface.v("commands.load_flow"),1):
                            for attr in CONTROLS:checked(child,F[attr],state.ldf.GetAttribute(F[attr]))
                        execute_chunk(ctx,pf,state,study,qds,chunk,native,mode,event,path)
                        interval.append((y,event,i,len(chunk),"converged"))
                    except Exception as exc:
                        interval.append((y,event,i,len(chunk),"failed "+str(exc)[:160]))
                    finally:
                        state.close()
                    print(interval[-1],round(time.perf_counter()-started,2),flush=True)
                    put(out/("progress_"+"_".join(args.years)+"_"+args.events[0]+".json"),dict(interval=interval,source=source))
    assert source=={str(p.relative_to(ROOT)):sha(p) for p in FILES}
    print("Source digests maintained.",flush=True)

if __name__=="__main__":
    main()
