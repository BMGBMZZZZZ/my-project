# -*- coding: utf-8 -*-
"""包 0 固定注入潮流。初版未在 PowerFactory 中运行过，实测记录由每次运行产生。

PowerFactory functions: balanced Load Flow (ComLdf). Licence: Scripting and Automation.
"""

from collections import defaultdict
from contextlib import ExitStack
import json
import math
from pathlib import Path
import struct

from pf_common import Stop, build_ids, main, state_of


BRANCH = ("p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar", "i_from_ka", "i_to_ka", "loading_percent", "loss_mw")
BUS = {"vm_pu":"vm_pu", "va_degree":"va_degree", "u_kv":"u_kv"}
UNITS = {"vm_pu":"p.u.", "va_degree":"deg", "u_kv":"kV", "p_mw":"MW", "q_mvar":"Mvar",
         **{k:("MW" if k.endswith("_mw") else "Mvar" if k.endswith("_mvar") else "kA" if k.endswith("_ka") else "%") for k in BRANCH}}


def equal(a,b):
    return a==b or (isinstance(a,(int,float)) and isinstance(b,(int,float)) and struct.unpack("f",struct.pack("f",a))[0]==b)


def grouped(rows):
    result=defaultdict(list)
    for row in rows:
        result[row["cell_id"]].append(row)
    return result


def save(path,data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")


class Case:
    def __init__(self,ctx,cmd,cid):
        self.ctx,self.cmd,self.cid=ctx,cmd,cid
        self.undo={}
        self.record={"cell":cid,"inputs":[],"unobserved":[],"units":{},"status":"未求解"}

    def write(self,obj,attr,value):
        key=(obj.GetFullName(),attr)
        if not obj.HasAttribute(attr):
            raise Stop("工况输入通道缺失",list(key))
        old=obj.GetAttribute(attr)
        if key not in self.undo:
            self.undo[key]=(obj,old)
        if not equal(value,old):
            rc=obj.SetAttribute(attr,value)
            if rc not in (None,0):
                raise Stop("输入写入失败",[str(key),str(rc)])
        actual=obj.GetAttribute(attr)
        self.record["inputs"].append(dict(path=key[0],attr=attr,requested=value,actual=actual))
        if not equal(value,actual):
            raise Stop("输入回读不同",[str(key),str(value),str(actual)])

    def set(self,oid,key,value):
        self.write(self.ctx.obj(oid),self.ctx.attr(key),value)

    def restore(self):
        failures=[]
        for (_,attr),(obj,old) in reversed(self.undo.items()):
            try:
                if not equal(old,obj.GetAttribute(attr)):
                    obj.SetAttribute(attr,old)
            except Exception as exc:
                failures.append(str(exc))
        for (path,attr),(obj,old) in self.undo.items():
            if not equal(old,obj.GetAttribute(attr)):
                failures.append(path+"."+attr)
        self.record["restore_checked"]=len(self.undo)
        self.record["restore_failures"]=failures
        if failures:
            raise Stop("临时状态恢复或回读失败",failures)

    def solve(self):
        ctx=self.ctx
        opts=("balanced","auto_tap_off","auto_shunt_off","q_limits_off","active_power_control_dispatch")
        for key in opts:
            for name,v in ctx.opt("load_flow."+key).items():
                self.write(self.cmd,name,v)
        temperature=ctx.iface.v("build.fields.ComLdf.fixed_temperature")
        self.write(self.cmd,temperature,0)
        # Re-read every applied input after the final write to catch interdependent settings.
        for item in self.record["inputs"]:
            obj=self.undo[item["path"],item["attr"]][0]
            actual=obj.GetAttribute(item["attr"])
            if not equal(item["requested"],actual):
                raise Stop("求解前最终回读不同",[self.cid,item["path"],item["attr"],str(actual)])
        window=ctx.app.GetOutputWindow()
        before=list(window.GetContent() or [])
        rc=self.cmd.Execute()
        valid=bool(ctx.app.IsLdfValid())
        after=list(window.GetContent() or [])
        messages=after[len(before):] if after[:len(before)]==before else after
        self.record.update(rc=rc,valid=valid,messages=messages)
        if rc!=0 or not valid:
            self.record["status"]="潮流未收敛或结果无效"
            raise Stop(self.record["status"],[self.cid,str(rc),str(valid)])
        self.record["status"]="有效潮流"

    def result(self,oid,prefix,cols,required):
        obj=self.ctx.obj(oid)
        row={}
        for col,suffix in cols.items():
            attr=self.ctx.attr(prefix+"."+suffix)
            if not obj.HasAttribute(attr):
                if required:
                    raise Stop("带电且在运对象缺少本次结果",[self.cid,oid,attr])
                row[col]="NA"
                self.record["unobserved"].append([oid,attr])
                continue
            unit=obj.GetAttributeUnit(attr).strip()
            if unit!=UNITS[col]:
                raise Stop("结果单位不同",[oid,attr,unit,UNITS[col]])
            self.record["units"][obj.GetClassName()+"."+attr]=unit
            value=obj.GetAttribute(attr)
            if not isinstance(value,(float,int)) or not math.isfinite(value):
                raise Stop("原生结果值无效",[self.cid,oid,attr,str(value)])
            row[col]=value
        return row


def setup(f,cell,data,ids,source_kind,source_bus):
    cid=cell["cell_id"]
    sw,taps,caps=state_of(data["state"][cid][0],ids["switch_bus_bus"]+ids["switch_cubicle"],ids["transformer"],ids["shunt"])
    for values,attr in [(sw,"switch.closed"),(taps,"transformer.tap_pos"),(caps,"shunt.steps")]:
        for oid,value in values.items():
            f.set(oid,attr,int(value))
    event=data["events"].get(cell["event"],{})
    if event.get("kind")=="bus":
        f.set(event["dead_bus"],"common.out_of_service",1)
    for row in data["branch"][cid]:
        f.set(row["branch_id"],"common.out_of_service",int(row["in_service"]!="1"))
    buses={r["bus_id"]:r for r in data["bus"][cid]}
    for row in data["source"][cid]:
        oid,role=row["source_id"],row["pf_role"]
        f.set(oid,"common.out_of_service",int(role=="off"))
        if role=="off":
            continue
        kind=source_kind[oid]
        bus=buses[source_bus[oid]]
        if kind=="external_grid":
            if role!="slack":
                raise Stop("外网参考角色不符",[cid,oid,role])
            f.set(oid,"external_grid.bus_type",f.ctx.attr("external_grid.slack"))
            f.set(oid,"external_grid.v_setpoint_pu",float(bus["vm_pu"]))
            f.set(oid,"external_grid.angle_degree",float(bus["va_degree"]))
        else:
            slack=role=="slack"
            f.set(oid,"source.reference_machine",int(slack))
            f.set(oid,"source.control_mode",f.ctx.attr("source.control_mode_v" if slack else "source.control_mode_pq"))
            if slack:
                f.set(oid,"source.v_setpoint_pu",float(bus["vm_pu"]))
                f.set(oid,"source.angle_setpoint_degree",float(bus["va_degree"]))
            else:
                f.set(oid,"source.p_set_mw",float(row["p_mw"]))
                f.set(oid,"source.q_set_mvar",float(row["q_mvar"]))
    for row in data["load"][cid]:
        oid=row["load_id"]
        f.set(oid,"common.out_of_service",int(row["in_service"]!="1"))
        for k in ("p_mw","q_mvar"):
            f.set(oid,row["kind"]+"."+k,float(row[k]))


def collect(f,data,source_kind):
    ctx,cid=f.ctx,f.cid
    output={k:[] for k in ("bus","branch","source","summary")}
    status={}
    for r in data["bus"][cid]:
        oid=r["bus_id"]
        energized=ctx.obj(oid).IsEnergized()
        status[oid]={"reference":int(r["energized"]),"native":energized}
        if energized not in (0,1):
            raise Stop("母线带电标志未知",[cid,oid,str(energized)])
        vals=f.result(oid,"bus",BUS,True) if energized else {k:"NA" for k in BUS}
        output["bus"].append(dict(cell_id=cid,bus_id=oid,**vals))
    f.record["bus_status"]=status
    losses=[]
    branch_status={}
    for r in data["branch"][cid]:
        oid=r["branch_id"]
        obj=ctx.obj(oid)
        service=not obj.GetAttribute(ctx.attr("common.out_of_service"))
        energized=obj.IsEnergized() if service else 0
        branch_status[oid]={"in_service":service,"energized":energized}
        if service and energized:
            vals=f.result(oid,r["type"],{k:k for k in BRANCH},True)
            losses.append(vals["loss_mw"])
        else:
            vals={k:"NA" for k in BRANCH}
        output["branch"].append(dict(cell_id=cid,branch_id=oid,**vals))
    f.record["branch_status"]=branch_status
    for r in data["source"][cid]:
        oid=r["source_id"]
        service=not ctx.obj(oid).GetAttribute(ctx.attr("common.out_of_service"))
        cols={"p_mw":"p_mw","q_mvar":"q_mvar"}
        vals=f.result(oid,"external_grid" if source_kind[oid]=="external_grid" else "source",cols,True) if service else {k:"NA" for k in cols}
        output["source"].append(dict(cell_id=cid,source_id=oid,**vals))
    loads={}
    for r in data["load"][cid]:
        if r["in_service"]=="1":
            oid=r["load_id"]
            loads[oid]=f.result(oid,r["kind"],{"p_mw":"p_meas_mw","q_mvar":"q_meas_mvar"},True)
    f.record["load_measurements"]=loads
    f.record["shunt_measurements"]={r["cap_id"]:f.result(r["cap_id"],"shunt",{"q_mvar":"q_mvar"},True)["q_mvar"] for r in data["shunt"][cid] if r["in_service"]=="1"}
    output["summary"].append(dict(cell_id=cid,converged=1,loss_mw=math.fsum(losses)))
    return output


def body(ctx):
    out=Path(ctx.exports)
    out.mkdir(parents=True,exist_ok=True)
    ids=build_ids(ctx)
    net_folder=ctx.app.GetProjectFolder(ctx.iface.v("build.folders.network"))
    grid_class=ctx.iface.v("build.classes.network")
    grids=[g for g in net_folder.GetContents("*."+grid_class,1) if g.loc_name==ctx.iface.v("project.name")]
    if len(grids)!=1 or grids[0] not in ctx.app.GetCalcRelevantObjects("*."+grid_class):
        raise Stop("缺少唯一活动 T4 电网",[str(grids)])
    grid=grids[0]
    ctx.require(ids,grid)
    cells=ctx.read("reference/cells.csv")
    data={k:grouped(ctx.read("reference/"+k+".csv")) for k in ("state","bus","branch","source","load","shunt")}
    data["events"]={r["event_id"]:r for r in ctx.read("contingencies.csv")}
    source_kind={o:k for k in ("static_generator","synchronous_machine","external_grid") for o in ids[k]}
    source_bus={next(iter(r.values())):r["bus"] for k in ("static_generator","synchronous_machine","external_grid") for r in ctx.read("build/"+k+".csv")}
    cmdset=ctx.app.GetActiveStudyCase().GetContents("*."+ctx.iface.v("commands.load_flow"),0)
    if len(cmdset)!=1:
        raise Stop("需要唯一已验收潮流命令",[str(cmdset)])
    cmd=cmdset[0]
    if ctx.app.GetActiveScenario() is not None:
        raise Stop("工作副本已有活动运行场景",[ctx.app.GetActiveScenario().GetFullName()])
    folder=ctx.app.GetProjectFolder(ctx.iface.v("folders.scenarios"))
    scenario=folder.CreateObject(ctx.cls("scenario"),"Pkg0_Fixed_Injection")
    if scenario is None:
        raise Stop("不能创建包 0 临时运行场景",[])
    if ctx.app.GetActiveScenario()!=scenario:
        scenario.Activate()
    if ctx.app.GetActiveScenario()!=scenario:
        raise Stop("临时场景不能激活",[])
    readings=[]
    report={"workspace":ctx.app.GetWorkspaceDirectory(),"project":ctx.app.GetActiveProject().GetFullName(),"study_case":ctx.app.GetActiveStudyCase().GetFullName(),"grid":grid.GetFullName(),"scenario":scenario.GetFullName(),"study_time":ctx.app.GetStudyTimeObject().datetime,"objects":{k:v.GetFullName() for k,v in ctx._objects.items()},"planned":[r["cell_id"] for r in cells],"cells":readings}
    files={"bus":"pkg0_bus.csv","branch":"pkg0_branch.csv","source":"pkg0_source.csv","summary":"pkg0_summary.csv"}
    try:
        with ExitStack() as stack:
            writers={}
            for key,name in files.items():
                stream,writers[key]=ctx.writer(name)
                stack.enter_context(stream)
            for cell in cells:
                f=Case(ctx,cmd,cell["cell_id"])
                readings.append(f.record)
                try:
                    setup(f,cell,data,ids,source_kind,source_bus)
                    f.solve()
                    output=collect(f,data,source_kind)
                    for key,rows in output.items():
                        writers[key].writerows(rows)
                    f.record["exported"]={key:len(rows) for key,rows in output.items()}
                except Exception as exc:
                    f.record["error"]=str(exc)
                    if isinstance(exc,Stop):
                        f.record["details"]=exc.items
                    raise
                finally:
                    try:
                        f.restore()
                    finally:
                        save(out/"pkg0_run.json",report)
    finally:
        # Every cell has already restored its baseline; discard any scenario changes.
        try:
            if ctx.app.GetActiveScenario()==scenario:
                scenario.Deactivate(0)
            report["scenario_released"]=ctx.app.GetActiveScenario() is None
            if not report["scenario_released"]:
                raise Stop("未恢复基础场景",[scenario.GetFullName()])
        finally:
            save(out/"pkg0_run.json",report)


if __name__=="__main__":
    raise SystemExit(main("pkg0",body))
