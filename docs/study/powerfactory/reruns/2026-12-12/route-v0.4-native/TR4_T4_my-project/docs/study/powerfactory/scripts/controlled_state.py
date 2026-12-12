"""T4 native controlled power flow and contingency study."""
from controlled_interface import PF
import csv
import json
import math
from collections import defaultdict
from pathlib import Path

from pf_common import Stop, build_ids, scenario


def require(yes, message, *values):
    if not yes:
        raise Stop(message, [str(x) for x in values])


def write(obj, attr, value):
    old = obj.GetAttribute(attr)
    def same(a,b):
        if isinstance(a,(tuple,list)) and isinstance(b,(tuple,list)):
            return len(a)==len(b) and all(same(x,y) for x,y in zip(a,b))
        if isinstance(a,(float,int)) and isinstance(b,(float,int)):
            return math.isclose(a,b,abs_tol=1e-8,rel_tol=6e-8)
        return a==b
    if not same(old,value):
        rc = obj.SetAttribute(attr,value)
        require(rc in (0,None) and same(obj.GetAttribute(attr),value),"输入回读失败",obj.loc_name,attr,value)


def checked(obj,field,unit):
    require(obj.HasAttribute(field) and obj.GetAttributeUnit(field).strip()==unit,
            "实际结果通道或单位异常",obj.GetFullName(),field,unit)
    value = obj.GetAttribute(field)
    require(isinstance(value,(int,float)) and math.isfinite(value),"无效结果",obj.loc_name,field,value)
    return value


class ControlledState:
    def __init__(self,ctx):
        self.ctx = ctx
        self.app = ctx.app
        self.ids = build_ids(ctx)
        self.grid, = [g for g in self.app.GetCalcRelevantObjects(PF["network_filter"]) if g.loc_name==ctx.iface.v("project.name")]
        self.o = ctx.require(self.ids,grid=self.grid)
        self.ldf, = self.app.GetActiveStudyCase().GetContents("*."+ctx.iface.v("commands.load_flow"),0)
        self.tables = {key:ctx.read("build/"+key+".csv") for key in
                       ("switch","bus","load","motor","external_grid","static_generator","synchronous_machine","shunt","transformer","line","earthing_transformer")}
        self.rows = {key:{next(iter(r.values())):r for r in rows} for key,rows in self.tables.items()}
        self.events = {r["event_id"]:r for r in ctx.read("contingencies.csv")}
        self.actions = defaultdict(list)
        for r in ctx.read("post_actions.csv"):
            self.actions[r["mode_id"],r["event_id"]].append(r)
        self.mode = None
        self.owned_scenario = None
        self.parallel, = self.grid.GetContents(PF["synchronous_tap_controller"],0)
        self.secondary = {o.loc_name[len("Pkg2_Secondary_"):]:o for o in self.grid.GetContents(PF["owned_secondary_controllers"],0)}
        self.bess = [r["sgen_id"] for r in self.tables["static_generator"] if r["kind"]=="bess"]
        self.sharing = {o.loc_name:o for o in self.grid.GetContents(PF["owned_reactive_controllers"],0)}
        self.last = {}
        self.flags = {}

    def close(self):
        if self.owned_scenario and self.app.GetActiveScenario()==self.owned_scenario:
            self.owned_scenario.Deactivate(0)
        self.owned_scenario = None
        self.mode = None

    def activate(self,mid):
        if self.mode == mid:
            require(self.app.GetActiveScenario()==self.owned_scenario,"当前场景变化",mid)
            return
        self.close()
        self.owned_scenario = scenario(self.ctx,mid)
        if self.app.GetActiveScenario()!=self.owned_scenario:
            self.owned_scenario.Activate()
        require(self.app.GetActiveScenario()==self.owned_scenario,"不能激活场景",mid)
        self.mode = mid

    def prepare(self,mode_row,section_row,event_id="NONE"):
        mid=mode_row["mode_id"]
        self.activate(mid)
        events=self.actions[mid,event_id]
        require(events and list(map(lambda r:int(r["step"]),events))==list(range(1,len(events)+1)),
                "事故动作缺失或乱序",mid,event_id)
        self.last=dict(mode=mid,section=section_row["section_id"],event=event_id,
                       references=events[0]["references_after"].split(";"),topology_allowed=events[0]["allowed"]=="1")
        state={s:mode_row[s]=="1" for s in self.rows["switch"]}
        for gen,r in self.rows["synchronous_machine"].items():
            state[r["switch"]]=float(section_row[gen+"_p_mw"])!=0
        outaged=set()
        ev=self.events[event_id]
        if ev["kind"]=="bus":
            for s in ev["breakers_tripped_at_fault"].split():
                state[s]=False
            outaged.add(ev["dead_bus"])
        for r in events:
            if r["action"] in ("close","open"):
                state[r["switch"]]=r["action"]=="close"
            elif r["action"]=="out_of_service":
                outaged.add(r["switch"])
            else:
                require(r["action"]=="none","无法映射的动作",mid,event_id,r)
        for sid,v in state.items():
            write(self.o[sid],PF["switch_closed"],int(v))
        for typ in ("bus","line","transformer"):
            for oid in self.ids[typ]:
                write(self.o[oid],PF["out_of_service"],int(oid in outaged))
        # Determine which physical components retain a designated reference. Disconnected
        # converters must not create an artificial island in the PowerFactory base case.
        adj={b:set() for b in self.ids["bus"]}
        cut=set(s["element"] for s in self.tables["switch"] if s["kind"]=="element" and not state[s["switch_id"]])
        def edge(a,b):
            if a not in outaged and b not in outaged:
                adj[a].add(b)
                adj[b].add(a)
        for sid,r in self.rows["switch"].items():
            if r["kind"]=="bus_bus" and state[sid]:
                edge(r["bus"],r["other_bus"])
        for kind,ends in (("line",("from_bus","to_bus")),("transformer",("hv_bus","lv_bus"))):
            for oid,r in self.rows[kind].items():
                if oid not in outaged and oid not in cut:
                    edge(r[ends[0]],r[ends[1]])
        component={}
        for b in adj:
            if b in component:
                continue
            stack=[b]
            while stack:
                j=stack.pop()
                if j not in component:
                    component[j]=b
                    stack.extend(adj[j]-component.keys())
        sr={k:r for typ in ("static_generator","synchronous_machine","external_grid") for k,r in self.rows[typ].items()}
        refs={component[sr[x]["bus"]]:x for x in self.last["references"]}
        require(len(refs)==len(self.last["references"]),"同一分区含多个指定参考",self.last)
        kindmap={k:t for t in ("static_generator","synchronous_machine","external_grid") for k in self.ids[t]}
        enabled={}
        for oid,r in sr.items():
            typ=kindmap[oid]
            ref=refs.get(component[r["bus"]])
            active=bool(ref and oid not in cut)
            if typ=="external_grid":
                active=(oid==ref)
            enabled[oid]=active
            write(self.o[oid],PF["out_of_service"],int(not active))
            if typ=="external_grid":
                continue
            obj=self.o[oid]
            ref_machine=active and oid==ref
            write(obj,PF["reference_machine"],int(ref_machine))
            voltage_regulating=ref_machine or (active and typ=="synchronous_machine")
            write(obj,PF["generator_control_mode"],PF["constant_voltage"] if voltage_regulating else PF["constant_q"])
            write(obj,PF["generator_active_setpoint"],float(section_row[oid+"_p_mw"]))
            write(obj,PF["generator_reactive_setpoint"],0.)
            if voltage_regulating:
                write(obj,PF["voltage_target"],float(r.get("vm_setpoint_pu",1.)))
        for typ in ("load","motor"):
            for oid,r in self.rows[typ].items():
                active=component[r["bus"]] in refs and oid not in cut
                write(self.o[oid],PF["out_of_service"],int(not active))
                p=-float(section_row[oid+"_p_mw"])
                q=p*(float(r["q_rated_mvar"])/float(r["p_rated_mw"]) if typ=="load" else math.tan(math.acos(float(r["cos_phi"]))))
                write(self.o[oid],self.ctx.attr(typ+".p_mw"),p)
                write(self.o[oid],self.ctx.attr(typ+".q_mvar"),q)
        for typ in ("earthing_transformer","shunt"):
            for oid,r in self.rows[typ].items():
                active=component[r["bus"]] in refs and oid not in cut
                write(self.o[oid],PF["out_of_service"],int(not active))
        for oid,r in self.rows["transformer"].items():
            if r["oltc"]!="1":
                continue
            write(self.o[oid],PF["initial_tap"],int(r["tap_neutral"]))
            island_ref=refs.get(component[r["lv_bus"]],"")
            write(self.o[oid],PF["transformer_auto"],int(not island_ref.startswith("GEN_")))
        tr=["TR_MAIN_I","TR_MAIN_II"]
        group=state["SW_TIE_LOAD_10"] and all(t not in outaged|cut for t in tr) and all(
            not refs.get(component[self.rows["transformer"][t]["lv_bus"]],"").startswith("GEN_") for t in tr)
        write(self.parallel,PF["group_control_side"],2)
        write(self.parallel,PF["group_tap_auto"],int(group))
        write(self.parallel,PF["out_of_service"],int(not group))
        for oid,r in self.rows["shunt"].items():
            obj=self.o[oid]
            write(obj,PF["initial_shunt_steps"],0)
            write(obj,PF["switchable_shunt"],1)
            ref=refs.get(component[r["bus"]],"")
            if ref.startswith("GRID_"):
                write(obj,PF["shunt_control_mode"],"Pf")
                write(obj,PF["measurement_cubicle"],self.o[ref].GetAttribute(PF["first_cubicle"]))
                write(obj,PF["shunt_pf_min"],0.95)
                write(obj,PF["shunt_pf_max"],1.)
            else:
                write(obj,PF["shunt_control_mode"],"V")
                write(obj,PF["shunt_voltage_min"],0.95)
                write(obj,PF["shunt_voltage_max"],1.05)
        from controlled_reactive import configure
        configure(self,refs,component,sr,enabled,write)
        # Apply secondary control by rated active power, independently in each
        # island with BESS. The island's reference machine measures frequency.
        for c in self.secondary.values():
            write(c,PF["out_of_service"],1)
        for comp,ref in refs.items():
            if ref.startswith("GRID_"):
                continue
            members=[s for s in self.bess+list(self.rows["synchronous_machine"]) if enabled[s] and component[sr[s]["bus"]]==comp]
            if not members:
                continue
            if ref not in self.secondary:
                n="Pkg2_Secondary_"+ref
                old=self.grid.GetContents(n+PF["secondary_suffix"],0)
                self.secondary[ref]=old[0] if old else self.grid.CreateObject(PF["secondary_class"],n)
            ctrl=self.secondary[ref]
            write(ctrl,PF["secondary_mode"],0)
            write(ctrl,PF["controlled_bus"],self.o[sr[ref]["bus"]])
            write(ctrl,PF["participants"],[self.o[s] for s in members])
            write(ctrl,PF["distribution_mode"],1)
            weights=[float(sr[s]["p_max_mw"]) for s in members]
            write(ctrl,PF["active_shares"],[100*p/sum(weights) for p in weights])
            write(ctrl,PF["out_of_service"],0)
        for k,v in {PF["network_method"]:0,PF["temperature_method"]:0,PF["automatic_transformer_taps"]:1,PF["automatic_shunt_steps"]:1,PF["reactive_limits"]:1,
                    PF["tap_iteration_method"]:1,PF["max_taps_per_iteration"]:1,PF["outer_iteration_limit"]:100,
                    PF["active_balance"]:int(any(not ref.startswith("GRID_") for ref in refs.values()))}.items():
            write(self.ldf,k,v)
        self.flags=dict(switches=state,outaged=outaged,enabled=enabled,refs=refs,components=component,
                        shunt_control="PCC PF 0.95..1 grid; PF local voltage 0.95..1.05 island")
        return self.last

    def solve(self):
        win=self.app.GetOutputWindow()
        win.Clear()
        rc=self.ldf.Execute()
        valid=bool(self.app.IsLdfValid())
        self.last.update(rc=rc,valid=valid,messages=list(win.GetContent() or []))
        return rc==0 and valid

    def snapshot(self):
        require(self.app.IsLdfValid(),"潮流结果无效",self.last)
        values={"bus":{},"branch":{},"taps":{},"shunts":{},"source":{}}
        loss=[]
        def live(o):
            return not o.GetAttribute(PF["out_of_service"]) and o.IsEnergized()==1
        for oid in self.ids["bus"]:
            o=self.o[oid]
            values["bus"][oid]=checked(o,PF["measured_voltage"],"p.u.") if live(o) else None
        for typ in ("line","transformer"):
            for oid in self.ids[typ]:
                o=self.o[oid]
                active=live(o)
                values["branch"][oid]=checked(o,PF["measured_loading"],"%") if active else None
                if active:
                    loss.append(checked(o,PF["measured_active_loss"],"MW"))
                if typ=="transformer":
                    values["taps"][oid]=int(checked(o,PF["solved_tap"],"")) if active else None
        for oid in self.ids["shunt"]:
            o=self.o[oid]
            values["shunts"][oid]=int(checked(o,PF["solved_shunt_steps"],"")) if live(o) else None
        for typ in ("external_grid","static_generator","synchronous_machine"):
            for oid in self.ids[typ]:
                o=self.o[oid]
                if live(o):
                    values["source"][oid]=[checked(o,PF["measured_active_at_first_end"],"MW"),checked(o,PF["measured_reactive_at_first_end"],"Mvar")]
        values["loss_mw"]=math.fsum(loss)
        for i,k in enumerate(("grid_p_mw","grid_q_mvar")):
            values[k]=math.fsum(v[i] for oid,v in values["source"].items() if oid in self.ids["external_grid"])
        return values
