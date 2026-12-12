"""Native AC contingency identity and post-event channels."""
from controlled_interface import PF
from collections import defaultdict
from controlled_state import write, require


class Contingencies:
    def __init__(self,state,mode):
        self.state=state
        self.mode=mode["mode_id"]
        ctx=state.ctx
        # Each mode has its own action set in a dedicated command in the isolated copy.
        case=state.app.GetActiveStudyCase()
        self.ca=case.CreateObject(ctx.iface.v("commands.contingency_analysis"),"Pkg2_"+self.mode)
        self.cases={}
        self.objects={}
        for key,value in {PF["ac_contingency_method"]:0,PF["event_method"]:0,PF["specific_phase"]:0,PF["regenerate_event_sets"]:0,PF["standard_ac_solution"]:1,
                          PF["linear_sensitivities"]:0,PF["parallel_contingencies"]:0,PF["record_above_loading"]:0.,PF["record_below_voltage"]:2.,PF["record_above_voltage"]:2.}.items():
            write(self.ca,key,value)
        self.res=case.CreateObject(PF["result_class"],"Pkg2_AC_"+self.mode)
        write(self.res,PF["result_type"],13)
        write(self.ca,PF["ac_contingency_results"],self.res)
        # Additional result monitors are necessary for post-contingency controls
        # and injections (default contingency monitors only include buses/branches).
        for kind,fields in [("bus",[PF["measured_voltage"]]),("line",[PF["measured_loading"],PF["measured_active_loss"]]),("transformer",[PF["measured_loading"],PF["measured_active_loss"],PF["solved_tap"]]),
                            ("shunt",[PF["solved_shunt_steps"]]),("external_grid",[PF["measured_active_at_first_end"],PF["measured_reactive_at_first_end"]])]:
            for oid in state.ids[kind]:
                for field in fields:
                    rc=self.res.AddVariable(state.o[oid],field)
                    require(rc in (None,0),"无法注册事故结果变量",oid,field,rc)
                    self.objects[oid,field]=state.o[oid]
        for num,(eid,event) in enumerate(((k,v) for k,v in state.events.items() if k!="NONE"),1):
            obj=self.ca.CreateObject(ctx.cls("contingency"),eid)
            write(obj,PF["event_method"],"use")
            write(obj,PF["contingency_number"],num)
            element=state.o[event["elements"]]
            disconnected=[element]
            if event["kind"]=="bus":
                bus=event["dead_bus"]
                disconnected=[]
                for family,ends in (("line",("from_bus","to_bus")),("transformer",("hv_bus","lv_bus"))):
                    disconnected.extend(state.o[oid] for oid,r in state.rows[family].items() if bus in [r[f] for f in ends])
                disconnected.extend(state.o[oid] for oid,r in state.rows["switch"].items()
                                    if r["kind"]=="bus_bus" and bus in (r["bus"],r["other_bus"]) and mode[oid]=="1")
            rc=obj.SetObjs(disconnected)
            require(rc in (None,0),"中断元件无法绑定",eid,rc)
            require(obj.GetObject(0) in disconnected,"中断元件不一致",eid)
            actions=state.actions[self.mode,eid]
            sw=[]
            if event["kind"]=="bus":
                sw.extend((o.loc_name,False) for o in disconnected)
                sw.extend((s,False) for s in event["breakers_tripped_at_fault"].split())
            else:
                sw.append((event["elements"],False))
            for a in actions:
                item=(a["switch"],a["action"]=="close")
                if a["action"] in ("open","close") and item not in sw:
                    sw.append(item)
            for ix,(target,closed) in enumerate(sw,1):
                evt=obj.CreateObject(ctx.cls("event_switch"),"S%02d_%s"%(ix,target))
                write(evt,PF["event_target"],state.o[target])
                write(evt,PF["switch_action"],int(closed))
                # Only relative sequence is prescribed. The final steady state
                # includes all actions, with no assumed physical relay delays.
                write(evt,PF["event_time"],0. if not closed else 1.)
            self.cases[num]=eid

    def execute(self):
        win=self.state.app.GetOutputWindow()
        win.Clear()
        rc=self.ca.Execute()
        messages=list(win.GetContent() or [])
        result={"rc":rc,"messages":messages,"cases":{},"identity":[]}
        if rc:
            return result
        res=self.ca.GetAttribute(PF["ac_contingency_results"])
        require(res==self.res,"事故命令变更了结果对象",self.mode)
        require(res.Load() in (None,0),"事故结果无法加载",res.GetFullName())
        try:
            n=res.GetNumberOfRows()
            binding={name:res.FindColumn(res,name) for name in (PF["event_identity_channel"],PF["event_failure_channel"],PF["event_phase_channel"])}
            require(min(binding.values())>=0,"事故结果缺识别号、时相或收敛标志",binding)
            columns={key:res.FindColumn(obj,key[1]) for key,obj in self.objects.items()}
            for row in range(n):
                ident={k:res.GetValue(row,c) for k,c in binding.items()}
                num=ident[PF["event_identity_channel"]]
                if num[0]!=0 or num[1]<0:
                    continue
                number=int(num[1])
                require(num[1]==number and number in self.cases,"事故结果的识别号未与工况配对",num)
                eid=self.cases[number]
                require(eid not in result["cases"],"稳态事故结果重号",self.mode,eid)
                ok=ident[PF["event_failure_channel"]]
                phase=ident[PF["event_phase_channel"]]
                require(ok[0]==0 and phase[0]==0,"无收敛或时相元数据",self.mode,eid,ident)
                result["identity"].append([row,number,eid,phase[1],ok[1]])
                case={"converged":ok[1]==0,"channels":{}}
                if case["converged"]:
                    for (oid,attr),col in columns.items():
                        value=res.GetValue(row,col) if col>=0 else (None,None)
                        if value[0]==0:
                            case["channels"].setdefault(oid,{})[attr]=value[1]
                result["cases"][eid]=case
            result["registered"]=len(columns)
            result["found_columns"]=sum(v>=0 for v in columns.values())
            result["missing_ids"]=sorted(set(self.cases.values())-result["cases"].keys())
            return result
        finally:
            res.Release()
