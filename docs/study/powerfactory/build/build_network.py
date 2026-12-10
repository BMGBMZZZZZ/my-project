# -*- coding: utf-8 -*-
"""独立进程建网并复读已保存的工程，仅写入新建的工作库。"""
import argparse
import csv
import hashlib
import importlib
import json
import locale
import math
import os
from datetime import datetime
from pathlib import Path
import struct
import subprocess
import sys
import traceback

HERE = Path(__file__).resolve().parent
ORDER = ["bus","line","transformer","external_grid","synchronous_machine","static_generator","load","motor","shunt","earthing_transformer","switch"]


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False,default=str),encoding="utf-8")


def export(path, rows, keys):
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=keys,extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def readback(value):
    if hasattr(value,"GetFullName"):
        return value.GetFullName()
    if isinstance(value,(list,tuple)):
        return [readback(x) for x in value]
    return value


def matches(expected, actual):
    if isinstance(expected,(int,float)) and isinstance(actual,(int,float)):
        # Some PF inputs are persisted as IEEE binary32. Accept only equality
        # to the requested double or to its actual single-precision encoding.
        return actual==expected or actual==struct.unpack("f",struct.pack("f",expected))[0]
    return readback(expected)==readback(actual)


def snapshot():
    records=[]
    for filter in [["/fi","imagename eq PowerFactory.exe"],["/m","powerfactory.pyd"],["/m","digapi.dll"]]:
        cp=subprocess.run(["tasklist.exe",*filter,"/fo","csv","/nh"],check=True,capture_output=True,timeout=30)
        raw=cp.stdout.decode(locale.getpreferredencoding(False),errors="replace").strip()
        if raw.startswith('"'):
            pids=list(csv.reader(raw.splitlines()))
        elif raw.startswith(("INFO:","信息:","信息：","资讯:","資訊:")):
            pids=[]
        else:
            raise ValueError(raw)
        records.append(dict(time=datetime.now().astimezone().isoformat(),filter=filter,rows=pids,raw=raw))
    return records


class Build:
    def __init__(self,args,create):
        self.args=args
        self.out=args.out
        self.create=create
        self.config=load(args.interface)
        self.schema=self.config["build"]
        self.handover=Path(self.config["paths"]["handover"])
        self.workspace=args.workspace
        self.tables={kind:read_csv(self.handover/"build"/(kind+".csv")) for kind in ORDER}
        self.objects={}
        self.types={}
        self.cubicles={}
        self.journal=[]
        self.values=[]
        self.annotations=[]
        self.links=[]
        self.inventory={}
        self.observations=[]
        self.context={}
        self.diagnostics=[]
        self.declared={}
        self.native={}
        self.models=[importlib.import_module(n) for n in ("branch_plan","source_plan","load_plan")]

    def cls(self,kind):
        value=self.schema["classes"][kind]["value"]
        return value

    def attr(self,obj,sem):
        cl=obj.GetClassName()
        group=self.schema["fields"]
        return (group[cl][sem] if sem in group.get(cl,{}) else group["common"][sem])["value"]

    def new(self,parent,cl,name):
        matches_=[o for o in parent.GetContents("*."+cl,0) if o.loc_name==name]
        if self.create:
            if matches_:
                raise ValueError("Object name already exists: "+name)
            obj=parent.CreateObject(cl,name)
            if obj is None or obj.loc_name!=name or obj.GetClassName()!=cl:
                raise ValueError("Creation or identity failed: "+name+"."+cl)
            self.journal.append(dict(action="CreateObject",parent=parent.GetFullName(),class_name=cl,name=name,path=obj.GetFullName()))
            return obj
        if len(matches_)!=1:
            raise ValueError(f"Expected unique {name}.{cl} in {parent}, found {len(matches_)}")
        return matches_[0]

    def connect(self):
        root=self.args.pf_root
        if os.name!="nt" or sys.maxsize<2**32:
            raise RuntimeError("64-bit Windows Python is required")
        api=root/"Python"/f"{sys.version_info.major}.{sys.version_info.minor}"
        if not (api/"powerfactory.pyd").is_file():
            raise RuntimeError(str(api))
        self.dll=os.add_dll_directory(str(root))
        os.environ["PATH"]=str(root)+os.pathsep+os.environ["PATH"]
        sys.path.insert(0,str(api))
        pf=importlib.import_module(self.config["connect"]["module"]["value"])
        if self.create:
            self.workspace.mkdir(exist_ok=False,parents=True)
        self.app=pf.GetApplicationExt(None,None,f'/general.workspacedirectory "{self.workspace}"')
        if self.app is None or Path(self.app.GetWorkspaceDirectory()).resolve()!=self.workspace.resolve():
            raise RuntimeError("PowerFactory work database mismatch")
        if self.app.GetActiveProject() is not None and self.create:
            raise RuntimeError("Active project in new work database")
        self.context.update(workspace=self.app.GetWorkspaceDirectory(),py=sys.version,exe=sys.executable,pf_version=pf.__version__,api=pf.__file__,arguments=sys.argv)
        project=self.config["project"]["name"]
        case=self.config["project"]["study_case"]
        grid_name=project
        if self.create:
            prj=self.app.CreateProject(project,grid_name)
            if not prj or prj.loc_name!=project:
                raise RuntimeError("Cannot create fresh project")
        if self.app.ActivateProject(project)!=0:
            raise RuntimeError("Cannot activate "+project)
        self.prj=self.app.GetActiveProject()
        if self.prj is None or self.prj.loc_name!=project:
            raise ValueError("Project identity")
        study=self.app.GetProjectFolder(self.config["folders"]["study_cases"]["value"])
        case_class=self.config["folders"]["study_case_class"]["value"]
        cases=study.GetContents("*."+case_class,1)
        if self.create:
            if len(cases)!=1 or cases[0]!=self.app.GetActiveStudyCase():
                raise ValueError("Unexpected defaults in new project")
            cases[0].SetAttribute(self.attr(cases[0],"name"),case)
            self.journal.append(dict(action="rename new default case",to=case))
        self.context["available_cases"]=[readback(c) for c in cases]
        cases=[c for c in cases if c.loc_name==case]
        if len(cases)!=1:
            raise ValueError("Study case name mismatch: "+str(self.context["available_cases"]))
        if self.app.GetActiveStudyCase()!=cases[0]:
            self.context["case_activate_rc"]=cases[0].Activate()
        if self.app.GetActiveStudyCase()!=cases[0]:
            raise ValueError("Study case activation mismatch: "+str(self.context))
        grids=self.app.GetProjectFolder(self.schema["folders"]["network"]["value"]).GetContents(grid_name+"."+self.cls("network"),1)
        if len(grids)!=1:
            raise ValueError("Grid identity")
        self.grid=grids[0]
        if self.grid not in self.app.GetCalcRelevantObjects("*."+self.cls("network")):
            if self.grid.Activate() not in (0,None):
                raise RuntimeError("Grid activation failed")
        active=self.app.GetCalcRelevantObjects("*."+self.cls("network"))
        if self.grid not in active or any(g.GetContents("*."+self.cls("bus"),1) for g in active if g!=self.grid):
            raise ValueError("Unexpected active electrical grid")
        if self.app.GetActiveScenario() is not None:
            raise ValueError("Unexpected active scenario")
        self.equip=self.app.GetProjectFolder(self.schema["folders"]["equipment"]["value"])
        self.context.update(project=readback(self.prj),case=readback(cases[0]),grid=readback(self.grid),active_grids=readback(active),scenario=None)

    def prop(self,obj,semantic,desired,columns,conversion="",role="element"):
        attr=self.attr(obj,semantic)
        def resolve(value):
            if isinstance(value,str) and value.startswith("@"):
                return self.objects[value[1:]]
            if isinstance(value,(tuple,list)):
                return [resolve(x) for x in value]
            return value
        expected=resolve(desired)
        path=obj.GetFullName()
        rec=dict(kind=self.kind,id=self.id,role=role,object=path,cls=obj.GetClassName(),semantic=semantic,attribute=attr,columns=columns,conversion=conversion,requested=readback(expected),actual="",delta="",unit="",description="",result="未通过",error="")
        try:
            if not obj.HasAttribute(attr):
                raise ValueError("HasAttribute=0")
            rec.update(unit=obj.GetAttributeUnit(attr),description=obj.GetAttributeDescription(attr))
            if self.create:
                rec["before"]=readback(obj.GetAttribute(attr))
                rc=obj.SetAttribute(attr,expected)
                if rc not in (0,None):
                    raise ValueError("SetAttribute rc="+str(rc))
            raw=obj.GetAttribute(attr)
            rec["actual"]=readback(raw)
            if isinstance(expected,(float,int)) and isinstance(raw,(int,float)):
                rec["delta"]=raw-expected
            if not matches(expected,raw):
                raise ValueError("输入值与原生回读不匹配")
            rec["result"]="通过"
        except Exception as exc:
            rec["error"]=str(exc)
        self.values.append(rec)
        if self.create:
            self.journal.append(dict(action="SetAttribute",**rec))
        return rec

    def process(self,kind,row):
        self.kind=kind
        id=self.id=next(iter(row.values()))
        if id!=row["pf_name"] or id in self.objects:
            raise ValueError("ID mismatch "+id)
        self.declared[id]=row
        if kind=="switch":
            kindkey="switch_bus_bus" if row["kind"]=="bus_bus" else "switch_cubicle"
        else:
            kindkey=kind
        cl=self.cls(kindkey)
        if kindkey=="switch_cubicle":
            parent=self.cubicles[(row["element"],row["bus"])]
        else:
            parent=self.grid
        elem=self.new(parent,cl,id)
        self.objects[id]=elem
        if not self.create:
            self.prop(elem,"name",id,next(iter(row))+",pf_name",role="identity")
        typ=None
        def meta(columns,reason):
            self.annotations.append(dict(kind=kind,id=id,columns=columns,reason=reason))
        def put(target,semantic,value,columns,conversion=""):
            if target=="type" and typ is None:
                raise ValueError("Missing type for "+id)
            return self.prop(typ if target=="type" else elem,semantic,value,columns,conversion,target)
        meta(next(iter(row))+",pf_name","元件编号是原生对象名；同名唯一匹配。")
        meta("name,assumed","中文名称和交接假设保留在模型描述中。")
        self.prop(elem,"description",[row["name"],row["assumed"]],"name,assumed")
        if kind=="switch":
            self.prop(elem,"closed",int(row["default_closed"]),"default_closed")
            meta("kind","bus_bus 建在母线之间，element 建在指定元件端的间隔内。")
            meta("role","开关业务用途，由交接表与对象编号追溯。")
        tkey=kind+"_type"
        if tkey in self.schema["classes"]:
            typ=self.new(self.equip,self.cls(tkey),"T4_"+id)
            self.types[id]=typ
            self.prop(elem,"type",typ,"","每台元件独立类型")
        if kind=="bus":
            put("element","voltage",float(row["vn_kv"]),"vn_kv")
            meta("role,station","母线分组和场站归属供研究包按交接表筛选。")
        elif kind=="switch" and kindkey=="switch_cubicle":
            actual_parent=elem.GetParent()
            linked=actual_parent.GetAttribute(self.attr(actual_parent,"connected"))
            self.link("bus",row["bus"],actual_parent.GetParent())
            self.link("element",row["element"],linked)
            meta("other_bus","元件端开关只对应一条母线，另一侧为表中元件。")
        else:
            ports=self.schema["ports"][kindkey]
            for col,semantic in ports.items():
                bid=row[col]
                bus=self.objects[bid]
                cub=self.new(bus,self.cls("cubicle"),id+"_"+semantic)
                self.prop(cub,"connected",elem,col,role="cubicle")
                self.prop(elem,semantic,cub,col,role="connection")
                connected=elem.GetAttribute(self.attr(elem,semantic))
                actual_bus=connected.GetParent() if connected is not None else None
                self.link(col,bid,actual_bus)
                self.link(col+".cubicle_object",id,connected.GetAttribute(self.attr(cub,"connected")) if connected is not None else None)
                self.cubicles[id,bid]=cub
            if kind=="switch":
                meta("element","母线间开关仅连接 bus 与 other_bus。")
            else:
                group=self.schema["planners"][kind]
                inputs=dict(row)
                if "bus" in row:
                    inputs["_bus_vn_kv"]=self.declared[row["bus"]]["vn_kv"]
                if kind=="line":
                    inputs["_from_vn_kv"]=self.declared[row["from_bus"]]["vn_kv"]
                    inputs["_to_vn_kv"]=self.declared[row["to_bus"]]["vn_kv"]
                inputs["_decisions"]=self.config.get("build_decisions",{})
                self.models[group].plan(kind,inputs,put,meta)
        if "switch" in row:
            meta("switch","另按 switch.csv 的母线和元件端构造、回读；NA 表示无单独端开关。")
        if kind=="external_grid":
            meta("pcc_bus,pcc_switch","由独立 PCC 开关实际的两个端点复核。")

    def link(self,which,expected,actual):
        reference=self.objects.get(expected)
        self.links.append(dict(kind=self.kind,id=self.id,connection=which,expected=expected,actual=actual.loc_name if actual else "",path=readback(actual),result="通过" if reference is not None and actual==reference else "未通过"))

    def run(self):
        self.connect()
        self.kind,self.id="network",self.grid.loc_name
        hz=load(self.handover/"manifest.json")["bases"]["frequency_hz"]
        self.prop(self.grid,"frequency",hz,"manifest.bases.frequency_hz")
        self.kind,self.id="study_case",self.config["project"]["study_case"]
        case=self.app.GetActiveStudyCase()
        cmdclass=self.config["commands"]["load_flow"]["value"]
        commands=case.GetContents("*."+cmdclass,0)
        if self.create and not commands:
            command=self.new(case,cmdclass,"T4_Load_Flow")
        elif len(commands)==1:
            command=commands[0]
        else:
            raise ValueError(f"Expected one load flow command, found {len(commands)}")
        self.prop(command,"fixed_temperature",0,"line.r_ohm_per_km","用户选择固定阻抗，对应基准温度；本步仅配置，不执行潮流。")
        for kind in ORDER:
            for row in self.tables[kind]:
                self.process(kind,row)
        for kind,observed in {"line":["susceptance_readback"],"transformer":["resistance_readback","xr_readback","vector_readback"],"motor":["apparent_power_kva"]}.items():
            for row in self.tables[kind]:
                element_id=next(iter(row.values()))
                typ=self.types[element_id]
                for sem in observed:
                    attr=self.attr(typ,sem)
                    rec=dict(kind=kind,id=element_id,object=typ.GetFullName(),cls=typ.GetClassName(),semantic=sem,attribute=attr)
                    try:
                        if not typ.HasAttribute(attr):
                            raise ValueError("HasAttribute=0")
                        rec.update(actual=readback(typ.GetAttribute(attr)),unit=typ.GetAttributeUnit(attr),description=typ.GetAttributeDescription(attr))
                    except Exception as exc:
                        rec["error"]=str(exc)
                    self.observations.append(rec)
        if hasattr(self.models[0],"controller"):
            self.kind,self.id="controller","T4_OLTC"
            ctrl=self.new(self.grid,self.cls("tap_controller"),self.id)
            self.objects[self.id]=ctrl
            def cput(target,semantic,value,columns,conversion=""):
                target_obj=self.objects[target[1:]] if isinstance(target,str) and target.startswith("@") else ctrl
                return self.prop(target_obj,semantic,value,columns,conversion,role="controller")
            def cmeta(columns,reason):
                self.annotations.append(dict(kind=self.kind,id=self.id,columns=columns,reason=reason))
            self.models[0].controller(cput,cmeta,self.tables["transformer"])
        for kind in ORDER:
            cls=[self.cls(k) for k in (["switch_bus_bus","switch_cubicle"] if kind=="switch" else [kind])]
            self.inventory[kind]=[o.GetFullName() for c in cls for o in self.grid.GetContents("*."+c,1)]
        for kind in ORDER:
            for row in self.tables[kind]:
                self.kind,self.id=kind,next(iter(row.values()))
                if row.get("switch","NA")!="NA":
                    sw=self.objects[row["switch"]]
                    cub=sw.GetParent()
                    self.link("associated_switch.element",self.id,cub.GetAttribute(self.attr(cub,"connected")))
                    self.link("associated_switch.bus",row["bus"],cub.GetParent())
                if kind=="external_grid":
                    sw=self.objects[row["pcc_switch"]]
                    actual=[sw.GetAttribute(self.attr(sw,side)).GetParent() for side in ("end1","end2")]
                    for col in ("bus","pcc_bus"):
                        self.link("pcc_switch."+col,row[col],next((b for b in actual if b.loc_name==row[col]),None))
        if self.create and hasattr(self.app,"CommitTransaction"):
            self.context["commit_result"]=self.app.CommitTransaction()
        self.context["finished"]=True

    def dump(self):
        stage="build" if self.create else "readback"
        obj={"context":self.context,"values":self.values,"topology":self.links,"observations":self.observations,"annotations":self.annotations,"inventory":self.inventory,"errors":self.diagnostics}
        save(self.out/(stage+".json"),obj)
        if self.create:
            save(self.out/"build_log.json",self.journal)


def main():
    ap=argparse.ArgumentParser()
    for arg in ["out","workspace","interface","pf-root"]:
        ap.add_argument("--"+arg,type=Path,required=True)
    ap.add_argument("--worker",choices=["build","readback"])
    args=ap.parse_args()
    if not all(x.is_absolute() for x in (args.out,args.workspace,args.interface,args.pf_root)):
        raise ValueError("Use absolute paths")
    if args.worker:
        job=Build(args,args.worker=="build")
        try:
            job.run()
            return 0
        except Exception:
            job.diagnostics.append(traceback.format_exc())
            print(job.diagnostics[-1])
            return 1
        finally:
            job.dump()
    args.out.mkdir(parents=True,exist_ok=False)
    if args.workspace.exists():
        raise RuntimeError("Build requires a fresh work database")
    cfg=load(args.interface)
    hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((Path(cfg["paths"]["handover"])/"build").glob("*.csv"))}
    manifest=load(Path(cfg["paths"]["handover"])/"manifest.json")
    if any(manifest["files"]["build/"+name]["sha256"]!=digest for name,digest in hashes.items()) or set(hashes)!={kind+".csv" for kind in ORDER}:
        raise ValueError("Handover files do not match the registered manifest")
    save(args.out/"source_hashes.json",hashes)
    history=[]
    for stage in ("build","readback"):
        info={"stage":stage,"before":snapshot()}
        history.append(info)
        save(args.out/"processes.json",history)
        if any(x["rows"] for x in info["before"]):
            raise RuntimeError("PowerFactory seat occupied")
        cp=subprocess.run([sys.executable,"-B",str(Path(__file__).resolve()),*sys.argv[1:],"--worker",stage],capture_output=True)
        log=(cp.stdout+cp.stderr).decode(locale.getpreferredencoding(False),errors="replace")
        (args.out/(stage+".log")).write_text(log,encoding="utf-8")
        info.update(exitcode=cp.returncode,after=snapshot())
        info["released"]=not any(x["rows"] for x in info["after"])
        save(args.out/"processes.json",history)
        if cp.returncode or not info["released"]:
            print(log[-1400:])
            return cp.returncode or 1
    from evaluate_build import evaluate_run
    summary=evaluate_run(args.out,Path(cfg["paths"]["handover"]))
    print(json.dumps(summary,ensure_ascii=True))
    return 0 if summary["accepted"] else 2


if __name__=="__main__":
    raise SystemExit(main())

