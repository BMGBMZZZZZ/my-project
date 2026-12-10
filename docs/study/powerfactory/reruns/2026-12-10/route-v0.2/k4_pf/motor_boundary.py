"""Matched loaded Complete-method run with rotating motors or their actual P/Q on static loads."""
import math
from run_complete import BESS,BUSES,HERE,put,read_channel,replay,rows


def compare(ctx,state,shc,out,original,expected):
    import powerfactory
    from controlled_state import write
    M=["MOTOR_I","MOTOR_II"]
    static=["LOAD_I_GENERAL","LOAD_II_GENERAL"]
    original_m={n:[state.o[n].GetAttribute("m:P:bus1"),state.o[n].GetAttribute("m:Q:bus1")] for n in M}
    original_l={n:[state.o[n].GetAttribute("m:P:bus1"),state.o[n].GetAttribute("m:Q:bus1")] for n in static}
    assert all(v[0]>0 and v[1]>0 for v in original_m.values())
    ref={(r["stage"],r["location"]):r for r in rows(HERE/"native_s006_v2/exports/fault_currents.csv") if r["neg_model"]=="archive" and r["fault"]=="3PH"}
    results=[]
    measurements=[]
    logs=[]
    meta={"original_motors_pq":original_m,"original_substitute_loads_pq":original_l,"runs":{}}
    for variant in ("rotating","static_equal_pq"):
        if variant=="static_equal_pq":
            for m,l in zip(M,static):
                motor,load=state.o[m],state.o[l]
                assert motor.bus1.GetParent()==load.bus1.GetParent() and abs(load.scale0-1)<1e-6
                write(motor,"outserv",1)
                write(load,"plini",load.plini+original_m[m][0])
                write(load,"qlini",load.qlini+original_m[m][1])
        assert state.solve()
        vobs={n:state.o[n].GetAttribute("m:u") for n in expected}
        dv=max(abs(v-expected[n]) for n,v in vobs.items())
        assert dv<2e-6,(variant,dv)
        lm={n:[state.o[n].GetAttribute("m:P:bus1"),state.o[n].GetAttribute("m:Q:bus1")] for n in static}
        for m,l in zip(M,static):
            for j in (0,1):
                need=original_l[l][j] + (original_m[m][j] if variant=="static_equal_pq" else 0)
                assert abs(lm[l][j]-need)<3e-5,(l,need,lm[l])
        meta["runs"][variant]={"load_pq":lm,"motor_outserv":{m:state.o[m].outserv for m in M},
            "pf_vm_max_delta":dv,"voltages":vobs,"BESS_PQ":state.snapshot()["source"],
            "Kfactor":{g:state.o[g].Kfactor for g in BESS}}
        for stage,limit in (("short",1.5),("sustained",1.1)):
            for g in BESS:
                obj=state.o[g]
                rated=obj.sgn/(math.sqrt(3)*.69)
                write(obj,"imax",limit)
                for a in ("Ikss3PF","Ikss2PF","Ikss1PF"):write(obj,a,rated*limit)
            for loc,b in BUSES.items():
                t=state.o[b]
                for a,val in {"iopt_allbus":0,"iopt_asc":0,"Rf":0.,"Xf":0.,"iopt_mde":3,
                    "ildfinit":1,"iiterMethod":1,"cfac_full":1,"iopt_cur":0,"iopt_shc":"3psc","shcobj":t}.items():
                    write(shc,a,val)
                assert state.solve()
                win=ctx.app.GetOutputWindow()
                win.Clear()
                rc=shc.Execute()
                valid=bool(ctx.app.IsShcValid())
                ws=list(win.GetContent(powerfactory.OutputWindow.MessageType.Warn) or [])
                es=list(win.GetContent(powerfactory.OutputWindow.MessageType.Error) or [])
                ok=not rc and valid and not es
                key=dict(motor_model=variant,stage=stage,location=loc)
                logs.append(dict(**key,output=list(win.GetContent() or []),warnings=ws,errors=es))
                k=read_channel(t,"m:Ikss") if ok else None
                if variant=="rotating":assert k is not None and abs(k-float(ref[stage,loc]["ik_min_faulted_kA"]))<1e-6
                py=float(ref[stage,loc]["python_admittance_ka"])
                results.append(dict(**key,rc=rc,valid=int(valid),warnings=len(ws),errors=len(es),ikss_ka=k,
                    python_ka=py,pf_minus_python_ka=k-py if k is not None else None))
                for g in BESS+M+static:
                    obj=state.o[g]
                    enabled=not obj.outserv
                    value=read_channel(obj,"m:Ikss:bus1") if ok and enabled else None
                    info=read_channel(obj,"m:phii:bus1","deg") if ok and enabled else None
                    measurements.append(dict(**key,asset=g,outserv=int(not enabled),ikss_ka=value,phi_deg=info,
                        pcs_pu=value/(obj.sgn/(math.sqrt(3)*.69)) if g in BESS and value is not None else None))
    assert len(results)==16
    put(out/"motor_matched_faults.csv",results)
    put(out/"motor_matched_terminals.csv",measurements)
    replay.save(out/"motor_matched_input_checks.json",meta)
    replay.save(out/"motor_matched_native_logs.json",logs)
