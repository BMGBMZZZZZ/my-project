# -*- coding: utf-8 -*-
"""TR4 T4 IEC 60909:2016 and isolated-neutral single-phase Complete fault scans.

PowerFactory functions: ComShc and IntScenario.
Licence: Scripting and Automation.
"""

import csv
import json
import math
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path

from pf_common import Stop, build_ids, main, scenario
from pkg0_model_check import Case

FAULTS=("3psc","2psc","2pgf","spgf")
KEYS=("mode_id","event_id","bus_id","fault_type","case","method")
METRICS=("ik_ka","ip_ka","i3i0_ka")


def make_plan(ctx):
    choices=ctx.read("sc_generator_choices.csv")
    buses={}
    for case in ("min","max"):
        rows=ctx.read("reference/sc_"+case+".csv")
        grouping=defaultdict(set)
        for r in rows:
            if r["allowed"]=="1" and r["bus_id"]!="-":
                grouping[r["mode_id"],r["event_id"]].add(r["bus_id"])
        buses[case]=grouping
    if buses["min"]!=buses["max"]:
        raise Stop("最大最小短路母线范围不同",[])
    events={e["event_id"]:e for e in ctx.read("contingencies.csv") if e["set"]=="formal"}
    modes={r["mode_id"]:r for r in ctx.read("modes.csv")}
    actions=defaultdict(list)
    for r in ctx.read("post_actions.csv"):
        actions[r["mode_id"],r["event_id"]].append(r)
    grouped=defaultdict(list)
    for r in choices:
        if r["allowed"]!="1":continue
        key=r["mode_id"],r["event_id"]
        if key[1] not in events or not actions[key] or not all(a["allowed"]=="1" for a in actions[key]):
            raise Stop("短路组合与正式事故/动作不一致",[str(key)])
        points=tuple(sorted(buses[r["case"]][key]))
        if not points:
            raise Stop("允许组合缺少需检查的母线",[str(key)])
        grouped[r["mode_id"]].append((r,points))
    return modes,events,actions,grouped


def switch_state(ctx,ids,mode,event,actions,choice):
    table=ctx.read("build/switch.csv")
    states={r["switch_id"]:int(mode[r["switch_id"]]) for r in table}
    out=set()
    for a in actions:
        if a["action"]=="out_of_service":
            out.update(a["switch"].split())
        elif a["action"] in ("open","close"):
            states[a["switch"]]=int(a["action"]=="close")
        elif a["action"]!="none":raise Stop("未知自动动作",[str(a)])
    dead=event["dead_bus"] if event["kind"]=="bus" else None
    if dead:
        out.add(dead)
        # The handover lists directly tripped breakers separately from additional
        # post-fault actions. A breaker on the failed bus must remain open.
        for breaker in event["breakers_tripped_at_fault"].split():
            if states[breaker] and any(r["switch"]==breaker and r["action"]=="close" for r in actions):
                raise Stop("事后动作重合故障母线断路器",[event["event_id"],breaker])
            states[breaker]=0
    chosen=set(choice["generators_in_service"].split())-{"-"}
    for r in ctx.read("build/synchronous_machine.csv"):
        oid=r["gen_id"]
        if oid in chosen and r["bus"]==dead:
            raise Stop("所选柴发接在故障母线",[oid,str(choice)])
        states[r["switch"]]=int(oid in chosen)
        if oid not in chosen:out.add(oid)
    if choice["motors"]=="out":out.update(ids["motor"])
    elif choice["motors"]!="all_in_service":raise Stop("未知电动机短路工况",[str(choice)])
    if choice["converters"]=="out":out.update(ids["static_generator"])
    elif choice["converters"]!="all_in_service":raise Stop("未知变流器短路工况",[str(choice)])
    for r in ctx.read("build/external_grid.csv"):
        if not states[r["pcc_switch"]]:out.add(r["grid_id"])
    # An isolated feeder cannot contribute to a fault in another electrical island.
    # Match the approved post-action references without enabling an unreferenced BESS pocket.
    src={next(iter(r.values())):r["bus"] for k in ("external_grid","synchronous_machine","static_generator") for r in ctx.read("build/"+k+".csv")}
    refs=(set(actions[0]["references_after"].split(";"))|chosen)-{"-"}
    supply=[src[n] for n in refs if n not in out]
    active=grid_connected_points(ctx,states,out,supply,across_transformers=True)
    out.update(n for n,bus in src.items() if bus not in active)
    return states,out


def grid_connected_points(ctx,states,out,source_buses=None,across_transformers=False):
    # 35-kV connected components only. Transformers separate the zero-sequence regions.
    graph=defaultdict(set)
    def join(a,b):
        if a not in out and b not in out:
            graph[a].add(b);graph[b].add(a)
    switches=ctx.read("build/switch.csv")
    for sw in switches:
        if sw["kind"]=="bus_bus" and states[sw["switch_id"]]:
            join(sw["bus"],sw["other_bus"])
    open_elements={sw["element"] for sw in switches if sw["kind"]=="element" and not states[sw["switch_id"]]}
    for ln in ctx.read("build/line.csv"):
        if ln["line_id"] not in open_elements|out:
            join(ln["from_bus"],ln["to_bus"])
    if across_transformers:
        for tr in ctx.read("build/transformer.csv"):
            if tr["tr_id"] not in open_elements|out:
                join(tr["hv_bus"],tr["lv_bus"])
    supply=(list(source_buses) if source_buses is not None else
            [g["bus"] for g in ctx.read("build/external_grid.csv") if g["grid_id"] not in out])
    reached=set(supply)
    while supply:
        origin=supply.pop()
        for bus in graph[origin]-reached:
            reached.add(bus);supply.append(bus)
    return reached


def converter_readback(ctx):
    kv={r["bus_id"]:float(r["vn_kv"]) for r in ctx.read("build/bus.csv")}
    check={}
    for r in ctx.read("build/static_generator.csv"):
        obj=ctx.obj(r["sgen_id"])
        k=float(r["k_sc_pu"])*float(r["sc_contribution_factor"])
        ka=k*float(r["sn_mva"])/(math.sqrt(3)*kv[r["bus"]])
        readings={}
        for field,want in (("sc_model",3),("current_limit",k),("sc_3phase",ka),("sc_2phase",ka),("sc_1phase",ka)):
            attr=ctx.iface.v("build.fields.ElmGenstat."+field)
            value=obj.GetAttribute(attr)
            if not math.isclose(value,want,abs_tol=1e-5,rel_tol=1e-6):
                raise Stop("变流器短路录入与交接不符",[obj.GetFullName(),attr,str(value),str(want)])
            readings[attr]={"value":value,"unit":obj.GetAttributeUnit(attr)}
        check[r["sgen_id"]]=readings
    return check


def check_machine_reactances(ctx,work):
    from pkg3_qds import native_settings
    fields=native_settings(ctx,"pkg4")["iec_machine_reactance"]
    result={}
    for row in ctx.read("build/synchronous_machine.csv"):
        name=row["gen_id"]
        generator=ctx.obj(name)
        typ=generator.typ_id
        wanted=float(row["xdss_pu"])
        declared=ctx.iface.v("build.fields.TypSym.xd_subtransient")
        if not math.isclose(typ.GetAttribute(declared),wanted,rel_tol=1e-6):
            raise Stop("机组交接次暂态电抗与类型不符",[name,declared])
        prior={a:typ.GetAttribute(a) for a in (fields["use_saturated"],fields["saturated_xdss"],declared)}
        work.write(typ,fields["use_saturated"],1)
        work.write(typ,fields["saturated_xdss"],wanted)
        actual={a:typ.GetAttribute(a) for a in prior}
        if not all(math.isclose(actual[a],v,rel_tol=1e-6) for a,v in ((declared,wanted),(fields["saturated_xdss"],wanted),(fields["use_saturated"],1))):
            raise Stop("机组 IEC 有效次暂态电抗未按交接值生效",[name,str(actual)])
        result[name]={"path":typ.GetFullName(),"basis":"own rated voltage and MVA","handover_xdss_pu":wanted,"prior":prior,"actual":actual}
    return result


def apply_state(work,ctx,ids,states,out):
    for key,v in states.items():work.set(key,"switch.closed",v)
    for kind in ("bus","line","transformer","synchronous_machine","external_grid","motor","static_generator"):
        for key in ids[kind]:
            work.set(key,"common.out_of_service",int(key in out))


def quantity(obj,attr):
    if not obj.HasAttribute(attr):
        raise Stop("有效短路缺少母线 kA 结果通道",[obj.GetFullName(),attr])
    unit=obj.GetAttributeUnit(attr)
    v=obj.GetAttribute(attr)
    if unit!="kA" or not isinstance(v,(int,float)) or not math.isfinite(v) or v<0:
        raise Stop("母线短路结果单位/数值不符",[obj.GetFullName(),attr,str(unit),str(v)])
    return v


def warning_boundary(ctx, event, states):
    """Only direct neighbours of an independently proven isolated failed bus are eligible."""
    if event["kind"] != "bus":
        return None
    dead=event["dead_bus"]
    breakers=event["breakers_tripped_at_fault"].split()
    if not ctx.obj(dead).GetAttribute(ctx.attr("common.out_of_service")):
        raise Stop("故障母线未回读为停运",[dead])
    if any(states[b] or ctx.obj(b).GetAttribute(ctx.attr("switch.closed")) for b in breakers):
        raise Stop("故障母线边界断路器未全部断开",[dead,*breakers])
    points={}
    for kind,ends in (("line",("from_bus","to_bus")),("transformer",("hv_bus","lv_bus")),
                      ("load",("bus",)),("motor",("bus",)),("shunt",("bus",)),("earthing_transformer",("bus",))):
        for row in ctx.read("build/"+kind+".csv"):
            if any(row[key]==dead for key in ends):
                name=next(iter(row.values()))
                obj=ctx.obj(name)
                points[name+"."+obj.GetClassName()]=obj.GetFullName()
    return {"bus":dead,"breakers":breakers,"attached":points}


def review_warnings(messages,boundary,point):
    if not messages:return []
    if boundary is None or point==boundary["bus"]:return None
    dead=boundary["bus"]
    terminal_text="连接的终端'"+dead+"'与计算无关。"
    component_text="未找到连接或连接的终端与计算无关。 元件未被纳入计算中。"
    audit=[]
    for message in messages:
        head,sep,detail=message.partition("\n")
        name=head.rsplit("\\",1)[-1].removesuffix(":").strip()
        if not sep or name not in boundary["attached"] or detail.strip() not in (terminal_text,component_text):
            return None
        audit.append({"path":boundary["attached"][name],"failed_bus":dead,"verified_open_breakers":boundary["breakers"]})
    return audit


def measurements(read,fault,chosen):
    values=dict.fromkeys(METRICS,"NA")
    phases={}
    for field,attr in read.items():
        if field=="i3i0_ka":
            if fault in ("spgf","2pgf"):
                values[field]=quantity(chosen,attr)
        elif fault=="3psc":
            values[field]=quantity(chosen,attr)
        else:
            # PF24's unsuffixed current is phase A, also when only B/C are faulted.
            phase={p:quantity(chosen,attr+":"+p) for p in "ABC"}
            phases[field]=phase
            values[field]=max(phase.values())
    return values,phases


def solve_one(ctx,work,shc,window,read,fault,bus,boundary):
    import powerfactory
    chosen=ctx.obj(bus)
    work.write(shc,ctx.opt("short_circuit.location_attr"),chosen)
    def solve():
        window.Clear()
        rc=shc.Execute()
        valid=bool(ctx.app.IsShcValid())
        warn=list(window.GetContent(powerfactory.OutputWindow.MessageType.Warn) or [])
        errors=list(window.GetContent(powerfactory.OutputWindow.MessageType.Error) or [])
        gate={"rc":rc,"valid":valid,"warnings":warn,"errors":errors}
        reviewed=review_warnings(warn,boundary,bus)
        if rc or not valid or errors or reviewed is None:
            return dict.fromkeys(METRICS,"NA"),gate
        if reviewed:gate["reviewed_boundary"]=reviewed
        values,phases=measurements(read,fault,chosen)
        if phases:gate["phases_ka"]=phases
        return values,gate
    values,gate=solve()
    if gate.get("reviewed_boundary"):
        # Repeat the same native fault and require numerical agreement; preserve both acquisitions.
        verify,second=solve()
        gate["repeat_gate"]=second
        gate["repeat_ka"]=verify
        equal=all(a==b or (isinstance(a,(int,float)) and isinstance(b,(int,float))
                             and math.isclose(a,b,rel_tol=1e-9,abs_tol=1e-9))
                  for a,b in zip(values.values(),verify.values()))
        if not equal:return dict.fromkeys(METRICS,"NA"),gate
    return values,gate


def method_options(work,ctx,shc,method,case,fault):
    from pkg3_qds import native_settings
    native=native_settings(ctx,"pkg4")
    values=dict(native["point_options"])
    for key in (("method_iec","iec_edition_2016","kappa_method_c") if method=="IEC60909-2016" else ("method_complete",)):
        values.update(ctx.opt("short_circuit."+key))
    values.update(ctx.opt("short_circuit.case_"+case))
    values[ctx.opt("short_circuit.fault_type_attr")]=ctx.opt("short_circuit.fault_types")[fault]
    if method!="IEC60909-2016":
        # This is explicitly the nominal-voltage/no-prefault-load-flow variant.
        # No operating snapshot for a loaded Complete-method scan is specified.
        values.update(native["complete_nominal"])
    for attr,value in values.items():work.write(shc,attr,value)
    return values


def close_group(env,counts,ctx):
    with ExitStack() as stack:
        fs,we=ctx.writer("pkg4_envelope.csv");stack.enter_context(fs)
        for key,choices in sorted(env.items()):
            case=key[4]
            row=dict(zip(KEYS,key))
            for field in METRICS:
                vals=[r[field] for r in choices]
                if len(choices)!=counts[key]:raise Stop("故障组合样本缺失",[str(key)])
                row[field]=(max(vals) if case=="max" else min(vals)) if all(isinstance(v,(float,int)) for v in vals) else "NA"
            we.writerow(row)


def body(ctx):
    from pkg3_qds import find_grid
    ids=build_ids(ctx)
    grid=find_grid(ctx)
    ctx.require(ids,grid)
    modes,events,actions,groups=make_plan(ctx)
    if getattr(ctx,"sc_probe",False):
        groups={m:[(r,tuple(b for b in points if b in {"BUS_NEW_35_I","BUS_LOAD_10_I"}))
                   for r,points in records if r["event_id"]=="NONE" and r["choice"]=="1"] for m,records in groups.items() if m in ("T4-M19","T4-M21")}
    read={"ik_ka":ctx.opt("short_circuit.result_ik_ka"),"ip_ka":ctx.opt("short_circuit.result_ip_ka"),
          "i3i0_ka":ctx.opt("short_circuit.result_3i0_ka")}
    kv={r["bus_id"]:float(r["vn_kv"]) for r in ctx.read("build/bus.csv")}
    outside=Path(ctx.exports);outside.mkdir(parents=True,exist_ok=True)
    evidence={"converter_readback":converter_readback(ctx),"complete_initialisation":"nominal voltage, no prefault load flow (ildfinit=0); 10 kV cable C0 unavailable",
              "methods":{},"choices":[],"planned":0,"attempted":0,"solved":0,"not_evaluated":0,"scope":"native pilot" if getattr(ctx,"sc_probe",False) else "11 formal events and 5 modes, only post-action reference bus keys"}
    plan={}
    for mid,choices in groups.items():
        for info,points in choices:
            eid=info["event_id"];case=info["case"]
            states,out=switch_state(ctx,ids,modes[mid],events[eid],actions[mid,eid],info)
            grid_area=grid_connected_points(ctx,states,out)
            complete=[b for b in points if kv[b]==10 or b in grid_area]
            plan[mid,eid,case,info["choice"]]=(states,out,complete)
            evidence["planned"]+=4*len(points)+len(complete)
    shc=ctx.cmd("short_circuit")
    window=ctx.app.GetOutputWindow()
    env=defaultdict(list);counts=defaultdict(int)
    if ctx.app.GetActiveScenario() is not None:
        raise Stop("需要无活动场景的独立短路工作副本",[])
    machine_settings=Case(ctx,shc,"IEC machine inputs")
    try:
        evidence["synchronous_machine_effective_inputs"]=check_machine_reactances(ctx,machine_settings)
        with ExitStack() as stack:
            target,writer=ctx.writer("pkg4_sc.csv");stack.enter_context(target)
            audit=stack.enter_context((outside/"pkg4_fault_evidence.jsonl").open("w",encoding="utf-8"))
            for mid,choices in groups.items():
                active=scenario(ctx,mid)
                if active.Activate()!=0 or ctx.app.GetActiveScenario()!=active:
                    raise Stop("不能激活短路运行场景",[mid])
                try:
                    for info,points in choices:
                        eid,case=info["event_id"],info["case"]
                        work=Case(ctx,shc,mid+"/"+eid+"/"+case+"/"+info["choice"])
                        states,out,complete=plan[mid,eid,case,info["choice"]]
                        record={"mode":mid,"event":eid,"case":case,"choice":info["choice"],"generators":info["generators_in_service"],
                                "switches":states,"out_of_service":sorted(out),"iec_fault_buses":list(points),
                                "complete_fault_buses":complete}
                        evidence["choices"].append(record)
                        try:
                            apply_state(work,ctx,ids,states,out)
                            boundary=warning_boundary(ctx,events[eid],states)
                            for method in ("IEC60909-2016","complete_nominal_prefault"):
                                for fault in (FAULTS if method=="IEC60909-2016" else ("spgf",)):
                                    opt=method_options(work,ctx,shc,method,case,fault)
                                    evidence["methods"][method+"/"+case+"/"+fault]=opt
                                    for bus in (points if method=="IEC60909-2016" else record["complete_fault_buses"]):
                                        key=(mid,eid,bus,fault,case,method)
                                        counts[key]+=1;evidence["attempted"]+=1
                                        values,gate=solve_one(ctx,work,shc,window,read,fault,bus,boundary)
                                        row=dict(zip(KEYS,key),generator_choice=info["generators_in_service"],**values)
                                        writer.writerow(row);env[key].append(values)
                                        audit.write(json.dumps(dict(**row,choice=info["choice"],bus_path=ctx.obj(bus).GetFullName(),gate=gate),ensure_ascii=False,allow_nan=False)+"\n")
                                        evidence["solved" if values["ik_ka"]!="NA" else "not_evaluated"]+=1
                            audit.flush();target.flush()
                        finally:
                            work.restore()
                            record["restoration_count"]=work.record.get("restore_checked")
                            record["restoration_failures"]=work.record.get("restore_failures")
                            (outside/"pkg4_run.json").write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding="utf-8")
                finally:
                    active.Deactivate(0)
                    if ctx.app.GetActiveScenario() is not None:raise Stop("短路工作场景未释放",[mid])
        if evidence["attempted"]!=evidence["planned"]:
            raise Stop("短路故障覆盖计数不符",[str(evidence["attempted"]),str(evidence["planned"])])
        close_group(env,counts,ctx)
        evidence["envelope_keys"]=len(env)
    finally:
        machine_settings.restore()
        evidence["machine_settings_restored"]=not machine_settings.record["restore_failures"]
        (outside/"pkg4_run.json").write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding="utf-8")


if __name__=="__main__":
    raise SystemExit(main("pkg4",body))
