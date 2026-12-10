# -*- coding: utf-8 -*-
"""TR4 T4 package 3. Native chronological simulation with hourly active/reactive inputs.

PowerFactory functions: ComStatsim, ChaTime, ElmRes and independent ComLdf checks.
Licences: Scripting and Automation, Quasi-Dynamic Simulation.
"""

import csv
import json
import math
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pf_common import Stop, build_ids, main, scenario


SHANGHAI = timezone(timedelta(hours=8))


def checked(obj, attribute, requested):
    returned = obj.SetAttribute(attribute, requested)
    actual = obj.GetAttribute(attribute)
    if returned not in (0, None) or actual != requested:
        raise Stop("准动态输入回读不同", [obj.GetFullName(), attribute, str(requested)[:120], str(actual)[:120]])


def native_settings(ctx, package):
    # The optional main-interface section overrides the package's versioned input profile.
    registered=ctx.iface.data.get("pkg34_native")
    if registered is None:
        registered=json.loads(Path(__file__).with_name("pkg34_native_interface.json").read_text(encoding="utf-8"))
    return {key:value["value"] for key,value in registered[package].items()}


def profiles(ctx):
    rows = ctx.read("hourly/element_p_y0001.csv")
    if len(rows) != 8760:
        raise Stop("全年逐时输入不满 8760 点", [str(len(rows))])
    modes = {row["mode_id"] for row in rows}
    if len(modes) != 1:
        raise Stop("全年输入涉及多个运行方式", sorted(modes))
    epochs = [int(datetime.fromisoformat(r["timestamp"]).replace(tzinfo=SHANGHAI).timestamp()) for r in rows]
    if any(int(r["hour"]) != h or epochs[h] != epochs[0]+3600*h for h,r in enumerate(rows)):
        raise Stop("交接时轴非连续整点", [])
    ids = build_ids(ctx)
    load_qp = {r["load_id"]:float(r["q_rated_mvar"])/float(r["p_rated_mw"]) for r in ctx.read("build/load.csv")}
    motor_qp = {r["motor_id"]: math.tan(math.acos(float(r["cos_phi"]))) for r in ctx.read("build/motor.csv")}
    curves = {}
    for kind in ("load","motor","static_generator","synchronous_machine"):
        for name in ids[kind]:
            sign = -1 if kind in ("load","motor") else 1
            values = [sign*float(r[name+"_p_mw"]) for r in rows]
            attr = ctx.attr(kind+".p_mw" if kind in ("load","motor") else "source.p_set_mw")
            curves[name,attr] = values
            if name in load_qp or name in motor_qp:
                ratio = load_qp.get(name, motor_qp.get(name))
                curves[name,ctx.attr(kind+".q_mvar")] = [v*ratio for v in values]
    return ids, rows, modes.pop(), epochs, curves


def install_curves(ctx, project_folder, curves, year, created):
    native=native_settings(ctx,"pkg3")
    folder = project_folder.CreateObject(ctx.iface.v("folders.folder_class"), "TR4_Pkg3_Year_"+str(year))
    if not folder:
        raise Stop("无法建立逐时特性专用目录", [])
    created.append(folder)
    path=(Path(ctx.exports)/"pkg3_hourly_input_pf.csv").resolve()
    items=list(curves.items())
    first=datetime(year,1,1,tzinfo=SHANGHAI)
    with path.open("w",encoding="utf-8",newline="") as stream:
        writer=csv.writer(stream,lineterminator="\n")
        writer.writerow(["timestamp",*[name+"_"+attribute for (name,attribute),series in items]])
        for hour in range(len(items[0][1])):
            timestamp=(first+timedelta(hours=hour)).strftime("%Y-%m-%d %H:%M:%S")
            writer.writerow([timestamp,*[series[hour] for key,series in items]])
    for column,((name,attr),values) in enumerate(items,start=2):
        obj = ctx.obj(name)
        if obj.GetContents(attr+"."+ctx.attr("characteristic.reference_class")):
            raise Stop("原对象参数已绑定特性", [obj.GetFullName(),attr])
        cha = folder.CreateObject(ctx.cls("time_characteristic"),name+"_"+attr)
        for key,value in {**native["curve_settings"],ctx.attr("characteristic.file"):str(path),
                          ctx.attr("characteristic.column"):column}.items():
            checked(cha,key,value)
        ref = obj.CreateObject(ctx.attr("characteristic.reference_class"),attr)
        if not ref:
            raise Stop("无法建立逐时参数引用",[name,attr])
        created.append(ref)
        checked(ref,ctx.attr("characteristic.reference_target"),cha)


def measure(res, vector, col, count, attr):
    # GetColumnValues transfers an entire ElmRes channel in one native call.
    rc = res.GetColumnValues(vector,col)
    if rc not in (0,None):
        raise Stop("原生结果列读取失败",[str(col),str(rc)])
    values = vector.GetAttribute(attr)
    if len(values)!=count or any(not math.isfinite(v) for v in values):
        raise Stop("原生结果列长度或数值无效",[str(col),str(len(values)),str(count)])
    return values


def find_grid(ctx):
    network = ctx.iface.v("build.classes.network")
    folder = ctx.app.GetProjectFolder(ctx.iface.v("build.folders.network"))
    grid = [g for g in folder.GetContents("*."+network,1) if g.loc_name==ctx.iface.v("project.name")]
    if len(grid)!=1 or grid[0] not in ctx.app.GetCalcRelevantObjects("*."+network):
        raise Stop("需要唯一活动的 T4 电网",[str(grid)])
    return grid[0]


def save(path,data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")


def run(ctx,study,ids,rows,mode,epochs,curves,report,created):
    ldf = ctx.cmd("load_flow")
    qds = ctx.cmd("quasi_dynamic")
    controlled=setup_grid_controls(ctx,mode,rows[0],ldf,report)
    if not controlled.solve():
        raise Stop("首个逐时断面的独立带控潮流无效",[str(controlled.last)])
    report["initial_solve"]=controlled.last
    from controlled_interface import PF
    controls={PF[k]:ldf.GetAttribute(PF[k]) for k in ("tap_iteration_method","max_taps_per_iteration","outer_iteration_limit","automatic_transformer_taps","automatic_shunt_steps")}
    qds_load_flows=qds.GetContents("*."+ctx.iface.v("commands.load_flow"),1)
    for child in qds_load_flows:
        for field,value in controls.items():checked(child,field,value)
    report["load_flow_settings"]={"study_case_command":ldf.GetFullName(),"embedded_commands":[c.GetFullName() for c in qds_load_flows],"values":controls}
    status={name:ctx.obj(name).IsEnergized() for name in ids["bus"]+ids["line"]+ids["transformer"]}
    if any(v not in (0,1) for v in status.values()):
        raise Stop("首断面设备带电状态未知",[str(status)])
    disconnected={name for name,v in status.items() if v==0}
    report["unenergized_entire_fixed_topology"]=sorted(disconnected)
    # Use the working copy's scenario and preserve the source database by isolation.
    study.SetStudyTime(epochs[0])
    year = int(rows[0]["timestamp"][:4])
    install_curves(ctx,ctx.app.GetProjectFolder(ctx.iface.v("folders.characteristics")),curves,year,created)
    native=native_settings(ctx,"pkg3")
    result = study.CreateObject(ctx.cls("result"),"TR4_pkg3_8760h")
    vector = study.CreateObject(native["reader_class"],"TR4_pkg3_column_reader")
    if not result or not vector:
        raise Stop("无法建立独立的 QDS 结果和列读取器",[])
    for attr,value in native["result_options"].items():
        checked(result,attr,value)
    native_controls = {r["tr_id"] for r in ctx.read("build/transformer.csv") if r["oltc"]=="1"}
    channels = []
    for kind,ids_,key,raw,units in [
        ("bus",ids["bus"],"vm_pu",[ctx.attr("bus.vm_pu")],["p.u."]),
        ("line",ids["line"],"loading_percent",[ctx.attr("line.loading_percent")],["%"]),
        ("transformer",ids["transformer"],"loading_percent",[ctx.attr("transformer.loading_percent")],["%"]),
        ("tap",native_controls,"tap_pos",native["result_controls"]["tap"],["","-"]),
        ("shunt",ids["shunt"],"steps",native["result_controls"]["shunt"],["","-"]),
    ]:
        for name in sorted(ids_):
            if name in disconnected:
                continue
            obj = ctx.obj(name)
            candidates=[]
            for code in raw:
                if result.AddVariable(obj,code)==0:
                    candidates.append(code)
            if not candidates:
                raise Stop("无法登记必需的 QDS 观测列",[kind,name,str(raw)])
            channels.append((kind,name,key,candidates,units))
    # Additional channel registration allows an independent audit of the actual hourly injection.
    for kind in ("load","motor","static_generator"):
        for name in ids[kind]:
            for key,att,unit in (("p","p_meas_mw","MW"),("q","q_meas_mvar","Mvar")):
                code=ctx.attr(kind+"."+att if kind in ("load","motor") else ("source.p_mw" if key=="p" else "source.q_mvar"))
                if result.AddVariable(ctx.obj(name),code)!=0:
                    raise Stop("无法登记实际逐时注入列",[name,code])
                channels.append((kind,name,key,[code],[unit]))
    command_inputs={**native["qds_options"],ctx.opt("quasi_dynamic.start"):epochs[0],
                    ctx.opt("quasi_dynamic.end"):epochs[-1]+3600,native["result_binding"]:result}
    report["command_inputs"]={}
    for name in ids["external_grid"]:
        obj=ctx.obj(name)
        if obj.GetAttribute(ctx.attr("common.out_of_service")) or not obj.IsEnergized():continue
        for key,attr_key,unit in (("p","p_mw","MW"),("q","q_mvar","Mvar")):
            code=ctx.attr("external_grid."+attr_key)
            if result.AddVariable(obj,code)!=0:
                raise Stop("无法登记并网点交换功率",[name,code])
            channels.append(("external_grid",name,key,[code],[unit]))
    for key,value in command_inputs.items():
        checked(qds,key,value)
        actual=qds.GetAttribute(key)
        report["command_inputs"][key]=actual.GetFullName() if hasattr(actual,"GetFullName") else actual
    report["command"]=qds.GetFullName()
    report["result"]=result.GetFullName()
    report["input_curve_count"]=len(curves)
    save(Path(ctx.exports)/"pkg3_run.json",report)
    window=ctx.app.GetOutputWindow()
    window.Clear()
    rc=qds.Execute()
    report["return_code"]=rc
    import powerfactory
    warnings=list(window.GetContent(powerfactory.OutputWindow.MessageType.Warn) or [])
    errors=list(window.GetContent(powerfactory.OutputWindow.MessageType.Error) or [])
    report["output_tail"]=list(window.GetContent() or [])[-20:]
    report["warnings"]=sorted(set(warnings))
    report["errors"]=sorted(set(errors))
    failure_terms=("not converge","no convergence","failed to converge","failed for","not complete","不收敛","未收敛","未完成","不完整","潮流失败")
    bad_warnings=[w for w in warnings if any(term in w.lower() for term in failure_terms)]
    if rc!=0 or errors or bad_warnings:
        raise Stop("原生准动态未完成或存在当次求解失败",[str(rc),*errors[:4],*bad_warnings[:4]])
    result.Load()
    try:
        count=result.GetNumberOfRows()
        report["native_rows"]=count
        if count!=len(rows):
            raise Stop("原生准动态时间点数不符",[str(count),str(len(rows))])
        axis=measure(result,vector,-1,count,native["reader_values"])
        if any(abs(a-b)>1 for a,b in zip(axis,epochs)):
            raise Stop("原生时间轴与逐时交接数据不符",[str(axis[:2]),str(epochs[:2])])
        data={}
        report["channels"]=[]
        for kind,name,key,candidates,units in channels:
            obj=ctx.obj(name)
            cols=[(result.FindColumn(obj,c),c) for c in candidates]
            valid=[(col,c) for col,c in cols if col>=0]
            if not valid:
                raise Stop("缺少已注册的 QDS 结果变量",[name,str(candidates)])
            col,code=valid[0]
            unit=result.GetUnit(col).strip()
            if unit not in units:
                raise Stop("QDS 结果列单位不符",[name,code,str(unit),str(units)])
            series=measure(result,vector,col,count,native["reader_values"])
            data[kind,name,key]=series
            report["channels"].append(dict(element=name,path=obj.GetFullName(),variable=code,column=col,unit=unit))
    finally:
        result.Release()
    for kind,key in (("bus","vm_pu"),("line","loading_percent"),("transformer","loading_percent")):
        for name in set(ids[kind])&disconnected:
            data[kind,name,key]=[None]*count
    # Fixed-ratio transformers have no controllable tap. Their physical position is read back once.
    for name in set(ids["transformer"])-native_controls:
        fixed=ctx.obj(name).GetAttribute(ctx.attr("transformer.tap_pos"))
        data["tap",name,"tap_pos"]=[fixed]*count
    deviations={}
    for (kind,name,key),series in data.items():
        if kind not in ("static_generator","load","motor") or (kind=="static_generator" and key=="q"):
            continue
        attr=ctx.attr((kind+(".p_mw" if key=="p" else ".q_mvar")) if kind in ("load","motor") else "source.p_set_mw")
        target=curves[name,attr]
        h=max(range(count),key=lambda i:abs(series[i]-target[i]))
        deviations[name+"."+key]={"hour":h,"timestamp":rows[h]["timestamp"],"expected":target[h],
                                  "actual":series[h],"absolute_difference":abs(series[h]-target[h])}
    for name in ids["external_grid"]:
        if ("external_grid",name,"p") not in data:continue
        ps=data["external_grid",name,"p"];qs=data["external_grid",name,"q"]
        with (Path(ctx.exports)/("native_qds_pcc_"+name+".csv")).open("w",encoding="utf-8",newline="") as stream:
            writer=csv.writer(stream,lineterminator="\n")
            writer.writerow(["hour","timestamp","grid_p_injection_mw","grid_q_injection_mvar","absolute_power_factor"])
            for h,(p,q) in enumerate(zip(ps,qs)):
                writer.writerow([h,rows[h]["timestamp"],p,q,abs(p)/math.hypot(p,q) if math.hypot(p,q)>0 else "NA"])
        report.setdefault("pcc_ranges",{})[name]={"p_mw":[min(ps),max(ps)],"q_mvar":[min(qs),max(qs)]}
    report["actual_injection_checks_all_hours"]=deviations
    for name,delta in deviations.items():
        if not math.isclose(delta["expected"],delta["actual"],rel_tol=1e-4,abs_tol=1e-4):
            raise Stop("逐时实际注入未重现交接曲线",[name,str(delta)])
    report["independent_anchor_numerical_tolerance"]={"absolute":1e-4,"relative":1e-4}
    save(Path(ctx.exports)/"pkg3_run.json",report)
    verify_anchors(ctx,ldf,study,curves,rows,epochs,data,report,created,controlled)
    export(ctx,ids,data,count)
    report["complete"]=True


def verify_anchors(ctx,ldf,study,curves,rows,epochs,data,report,created,controlled):
    for ref in created[1:]:
        checked(ref,ctx.attr("characteristic.reference_target"),None)
    checks=[]
    controlled_checks=[]
    # First and last points of this continuous single-mode segment, plus max PV and largest charge.
    indices={0,len(rows)-1}
    for name in ("PV_A","BESS_A"):
        v=curves[name,ctx.attr("source.p_set_mw")][:len(rows)]
        indices.update((v.index(max(v)),v.index(min(v))))
    for h in sorted(indices):
        study.SetStudyTime(epochs[h])
        for (name,attr),values in curves.items():
            ctx.obj(name).SetAttribute(attr,values[h])
        # Re-run with automatic controls. Seed the previous hour's actual discrete state
        # (hour zero uses the handover initial condition supplied by ControlledState).
        previous=max(0,h-1)
        for (kind,name,key),values in data.items():
            if kind in ("tap","shunt"):
                initial_value=0 if h==0 else int(round(values[previous]))
                target=ctx.attr("transformer.tap_pos" if kind=="tap" else "shunt.steps")
                ctx.obj(name).SetAttribute(target,initial_value)
        for ctrl in controlled.sharing.values():
            ctrl.SetAttribute(ctx.attr("common.out_of_service"),0)
        for setting in ("auto_tap_on","auto_shunt_on"):
            ctx.set_options(ldf,"load_flow."+setting)
        rc=ldf.Execute()
        if rc or not ctx.app.IsLdfValid():
            raise Stop("独立带控逐时潮流无效",[str(h),str(rc)])
        differences={}
        selectors=native_settings(ctx,"pkg3")["result_controls"]
        for (kind,name,key),values in data.items():
            if kind in ("tap","shunt"):
                obj=ctx.obj(name)
                var=next((c for c in selectors[kind] if obj.HasAttribute(c)),None)
                # A fixed-ratio transformer has no active tap controller.
                value=obj.GetAttribute(var) if var else obj.GetAttribute(ctx.attr("transformer.tap_pos"))
                if abs(value-values[h])>1e-6:
                    differences[name]={"native_qds":values[h],"independent_ldf":value}
        source_q={name:{"native_mvar":series[h],"auto_ldf_mvar":ctx.obj(name).GetAttribute(ctx.attr("source.q_mvar"))}
                  for (kind,name,key),series in data.items() if kind=="static_generator" and key=="q"}
        pcc={name+"."+key:{"native":series[h],"auto_ldf":ctx.obj(name).GetAttribute(ctx.attr("external_grid."+("p_mw" if key=="p" else "q_mvar")))}
             for (kind,name,key),series in data.items() if kind=="external_grid"}
        step_state={name:series[h] for (kind,name,key),series in data.items() if kind in ("tap","shunt")}
        controlled_checks.append({"hour":h,"discrete_control_differences":differences,"actual_controls":step_state,"pcc":pcc,"source_q":source_q})
        # Replay the observed discrete controls. This verifies the electrical operating point,
        # irrespective of the different initial tap positions of a standalone load flow.
        for (kind,name,key),values in data.items():
            if kind in ("tap","shunt"):
                ctx.obj(name).SetAttribute(ctx.attr("transformer.tap_pos" if kind=="tap" else "shunt.steps"),int(round(values[h])))
        for ctrl in controlled.sharing.values():
            ctrl.SetAttribute(ctx.attr("common.out_of_service"),1)
        for name,comparison in source_q.items():
            ctx.obj(name).SetAttribute(ctx.attr("source.q_set_mvar"),comparison["native_mvar"])
        for setting in ("auto_tap_off","auto_shunt_off"):
            ctx.set_options(ldf,"load_flow."+setting)
        rc=ldf.Execute()
        if rc or not ctx.app.IsLdfValid():
            raise Stop("独立逐时潮流无效",[str(h),str(rc)])
        metrics={}
        for (kind,name,key),values in data.items():
            if kind not in ("bus","line","transformer","load","motor","static_generator") or values[h] is None:continue
            if kind=="bus":attr=ctx.attr("bus.vm_pu")
            elif kind in ("line","transformer"):attr=ctx.attr(kind+".loading_percent")
            elif kind in ("load","motor"):attr=ctx.attr(kind+(".p_meas_mw" if key=="p" else ".q_meas_mvar"))
            else:attr=ctx.attr("source.p_mw" if key=="p" else "source.q_mvar")
            actual=ctx.obj(name).GetAttribute(attr)
            delta=abs(actual-values[h])
            previous=metrics.get(kind)
            if not previous or delta>previous["abs_diff"]:
                metrics[kind]=dict(element=name,channel=attr,native_value=values[h],ldf_value=actual,abs_diff=delta)
            # Native values in the chronological result are float32; allow solver and representation roundoff.
            if not math.isclose(actual,values[h],rel_tol=1e-4,abs_tol=1e-4):
                raise Stop("QDS 与独立逐时潮流不能重现同一断面",[str(h),name,attr,str(values[h]),str(actual)])
        for name,comparison in source_q.items():
            comparison["fixed_ldf_mvar"]=ctx.obj(name).GetAttribute(ctx.attr("source.q_mvar"))
        checks.append(dict(hour=h,timestamp=rows[h]["timestamp"],max_absolute_differences=metrics))
    report["independent_anchor_checks"]=checks
    report["independent_automatic_control_checks"]=controlled_checks


def export(ctx,ids,data,count):
    buses=ctx.read("build/bus.csv")
    station={r["bus_id"]:float(r["vn_kv"]) for r in buses if r["role"]=="station_main"}
    limits=ctx.read("limits.csv")
    band={float(r["config_key"].split(".")[2]):(float(r["lower"]),float(r["upper"])) for r in limits if r["config_key"].startswith("voltage.normal.")}
    line_limit=next(float(r["upper"]) for r in limits if r["criterion"]=="line_loading")
    tr_limit=next(float(r["upper"]) for r in limits if r["criterion"]=="trafo_loading" and r["condition"]=="无事故")
    with ExitStack() as stack:
        w={}
        for tag,name in (("hourly_bus","pkg3_hourly_bus.csv"),("hourly_branch","pkg3_hourly_branch.csv"),
                         ("hourly_controls","pkg3_hourly_controls.csv"),("summary","pkg3_summary.csv")):
            stream,writer=ctx.writer(name);stack.enter_context(stream);w[tag]=writer
        for (kind,name,key),values in sorted(data.items()):
            if kind=="bus":
                w["hourly_bus"].writerows(dict(hour=h,bus_id=name,vm_pu=v if v is not None else "NA") for h,v in enumerate(values))
                if name not in station: continue
                lo,hi=band[station[name]]
                n=sum(not lo<=v<=hi for v in values if v is not None) if any(v is not None for v in values) else "NA"; item="hours_outside_normal_voltage_band"; unit="h"
            elif kind in ("line","transformer"):
                w["hourly_branch"].writerows(dict(hour=h,branch_id=name,loading_percent=v if v is not None else "NA") for h,v in enumerate(values))
                lim=line_limit if kind=="line" else tr_limit
                n=sum(v>lim for v in values if v is not None) if any(v is not None for v in values) else "NA";item="hours_above_loading_limit";unit="h"
            elif kind in ("tap","shunt"):
                if any(abs(v-round(v))>1e-6 for v in values):
                    raise Stop("原生控制量不是整数位置",[name])
                w["hourly_controls"].writerows(dict(hour=h,element_id=name,quantity=key,value=round(v)) for h,v in enumerate(values))
                n=sum(a!=b for a,b in zip(values,values[1:]));item="tap_changes" if kind=="tap" else "capacitor_switchings";unit="次"
            else:continue
            w["summary"].writerow(dict(item=item,element_id=name,value=n,unit=unit))


def setup_grid_controls(ctx,mode,first_row,ldf,report):
    # This entry point also configures the same physical controllers as the package 2 load flow.
    try:
        from controlled_state import ControlledState
    except ModuleNotFoundError as exc:
        if exc.name!="controlled_state":raise
        from pkg2_native import ControlledState
    state=ControlledState(ctx)
    mode_row=next(r for r in ctx.read("modes.csv") if r["mode_id"]==mode)
    state.prepare(mode_row, dict(first_row, section_id="Y0001-hour0"), event_id="NONE")
    report["controls"]={"source":"pkg2_native.ControlledState.prepare","mode":mode,"base_hour":0}
    return state


def body(ctx):
    ids,rows,mode,epochs,curves=profiles(ctx)
    if getattr(ctx,"qds_probe_hours",None):
        rows=rows[:ctx.qds_probe_hours]
        epochs=epochs[:ctx.qds_probe_hours]
    report={"scope":"probe" if getattr(ctx,"qds_probe_hours",None) else "annual","mode":mode,"first_timestamp":rows[0]["timestamp"],"last_timestamp":rows[-1]["timestamp"],"planned":len(rows),"complete":False}
    outside=Path(ctx.exports);outside.mkdir(parents=True,exist_ok=True)
    grid=find_grid(ctx)
    ctx.require(ids,grid)
    study=ctx.app.GetActiveStudyCase()
    time_attr=native_settings(ctx,"pkg3")["study_time"]
    original_time=ctx.app.GetStudyTimeObject().GetAttribute(time_attr) if ctx.app.GetStudyTimeObject().HasAttribute(time_attr) else None
    active=scenario(ctx,mode)
    created=[]
    if ctx.app.GetActiveScenario():
        raise Stop("需要无活动场景的独立工作副本",[])
    try:
        if active.Activate()!=0 or ctx.app.GetActiveScenario()!=active:
            raise Stop("不能激活要求的运行场景",[mode])
        run(ctx,study,ids,rows,mode,epochs,curves,report,created)
    except Exception as exc:
        report["error"]=str(exc)
        report["details"]=getattr(exc,"items",[])
        raise
    finally:
        if ctx.app.GetActiveScenario()==active:
            active.Deactivate(0)
        for obj in reversed(created):
            obj.Delete()
        if isinstance(original_time,int) and original_time>0:
            study.SetStudyTime(original_time)
            report["restored_study_time"]=ctx.app.GetStudyTimeObject().GetAttribute(time_attr)
            if report["restored_study_time"]!=original_time:
                report["complete"]=False
                save(outside/"pkg3_run.json",report)
                raise Stop("未恢复场景研究时刻",[str(original_time),str(report["restored_study_time"])])
        report["scenario_released"]=ctx.app.GetActiveScenario() is None
        save(outside/"pkg3_run.json",report)


if __name__=="__main__":
    raise SystemExit(main("pkg3",body))
