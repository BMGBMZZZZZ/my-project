"""Run the original CA/post-action protocol, then enforce the physical circle on measured P,Q."""
import csv
from contextlib import ExitStack
import math
from pathlib import Path
from controlled_interface import PF
from controlled_contingencies import Contingencies
from controlled_state import ControlledState
from run_native import circle_limits, qmax_pu


class WithPower(Contingencies):
    def __init__(self,state,mode):
        super().__init__(state,mode)
        for g in state.bess:
            for var in ("m:P:bus1","m:Q:bus1"):
                assert self.res.AddVariable(state.o[g],var) in (None,0)
                self.objects[g,var] = state.o[g]


def is_feasible(data, ratings):
    return all(math.hypot(*pair) <= ratings[g]+1e-5
               for g,pair in data["source"].items() if g in ratings)


def solve(state, ratings):
    # A solution to the relaxed control problem inside every disk is also feasible
    # with the disk limits. If a disk binds, update limits with actual secondary/reference P.
    if not state.solve():
        return {},0,"load_flow_failed"
    data=state.snapshot()
    if is_feasible(data,ratings):
        return data,1,"feasible"
    for iteration in range(2,22):
        limits={g:qmax_pu(p,ratings[g]) for g,(p,q) in data["source"].items() if g in ratings}
        circle_limits(state,limits)
        if not state.solve():
            return {},iteration,"load_flow_failed"
        data=state.snapshot()
        updated={g:qmax_pu(data["source"][g][0],ratings[g]) for g in limits}
        if max((abs(updated[g]-v)*ratings[g] for g,v in limits.items()),default=0) <= 1e-5:
            if is_feasible(data,ratings):
                return data,iteration,"feasible"
            if any(abs(p)>ratings[g]+1e-5 for g,(p,q) in data["source"].items() if g in ratings):
                return data,iteration,"active_power_exceeds_rating"
            return data,iteration,"reactive_limit_not_enforced"
    return data,iteration,"circle_iteration_limit"


def ca_data(state,r,grid):
    c=r["channels"]
    def get(name,var):
        return c.get(name,{}).get(var)
    sources={}
    for g in state.bess:
        p=get(g,"m:P:bus1")
        q=get(g,"m:Q:bus1")
        vm=get(state.rows["static_generator"][g]["bus"],"m:u")
        if p is None or q is None:
            if vm is not None and vm>1e-6:
                return {}
            continue
        sources[g]=[p,q]
    data={"bus":{g:get(g,"m:u") for g in state.ids["bus"]},"source":sources,
        "branch":{g:get(g,"c:loading") for g in state.ids["line"]+state.ids["transformer"]},
        "taps":{g:get(g,"c:nntap") for g in state.ids["transformer"]},
        "shunts":{g:get(g,"c:ncapa") for g in state.ids["shunt"]}}
    for i,field in enumerate(("grid_p_mw","grid_q_mvar")):
        vals=[get(g,("m:P:bus1","m:Q:bus1")[i]) for g in grid]
        data[field]=sum(vals) if all(v is not None for v in vals) else None
    return data


def calculate(ctx,old,job):
    state=ControlledState(ctx)
    ratings={g:float(state.rows["static_generator"][g]["sn_mva"]) for g in state.bess}
    stations=[r["bus_id"] for r in state.tables["bus"] if r["role"]=="station_main"]
    with (old/"contingency_research/case_screen.csv").open(encoding="utf-8-sig",newline="") as f:
        historic={(r["mode_id"],r["section_id"],r["event_id"]):r for r in csv.DictReader(f)}
    with ExitStack() as files:
        files.callback(state.close)
        def writer(name,fields):
            f=files.enter_context((Path(ctx.exports)/(name+".csv")).open("w",encoding="utf-8",newline=""))
            w=csv.writer(f)
            w.writerow(fields)
            return w
        keys=["mode_id","section_id","event_id"]
        cases=writer("cases",keys+["native_command","iterations","circle_status","old_peak_station_pu","peak_station_pu",
            "peak_station_bus","worst_bess_s_mva","old_grid_p_mw","grid_p_mw","old_grid_q_mvar","grid_q_mvar","topology_allowed","engine_adopted"])
        power=writer("bess_power",keys+["source","p_mw","q_mvar","sn_mva","s_mva","q_cap_mvar","headroom_absq_mvar"])
        network=writer("network",keys+state.ids["bus"]+state.ids["line"]+state.ids["transformer"]+state.ids["shunt"]+["tap_"+g for g in state.ids["transformer"]])
        seen=set()
        def emit(key,data,command,iteration,status):
            assert key not in seen
            seen.add(key)
            h=historic[key]
            volts=[(data["bus"][g],g) for g in stations if data and data["bus"].get(g) is not None]
            peak,bus=max(volts,default=(None,None))
            s_list=[]
            for g,(p,q) in data.get("source",{}).items():
                if g not in ratings:continue
                s=math.hypot(p,q)
                s_list.append(s)
                cap=ratings[g]*qmax_pu(p,ratings[g])
                power.writerow([*key,g,p,q,ratings[g],s,cap,cap-abs(q)])
            cases.writerow([*key,command,iteration,status,h["peak_pu"],peak,bus,max(s_list,default=None),
                h["p_mw"],data.get("grid_p_mw"),h["q_mvar"],data.get("grid_q_mvar"),h["topology_allowed"],h["engine_adopted"]])
            network.writerow([*key,*[data.get(kind,{}).get(g) for kind,objs in (
                ("bus",state.ids["bus"]),("branch",state.ids["line"]+state.ids["transformer"]),
                ("shunts",state.ids["shunt"]),("taps",state.ids["transformer"])) for g in objs]])
        for m in ctx.read("modes.csv"):
            mid=m["mode_id"]
            ca=None
            for section in ctx.read("sections.csv"):
                sid=section["section_id"]
                key=mid,sid,"NONE"
                state.prepare(m,section)
                data,n,status=solve(state,ratings)
                emit(key,data,"ComLdf base",n,status)
                if ca is None:ca=WithPower(state,m)
                # The CA command sees the same relaxed bounds used as the initial test in solve().
                # After a binding base solution use explicit LDF for its event states.
                raw=ca.execute()["cases"] if status=="feasible" and n==1 else {}
                for eid,e in state.events.items():
                    if eid=="NONE":continue
                    ref=state.actions[mid,eid][0]["references_after"]
                    key=mid,sid,eid
                    r=raw.get(eid,{})
                    data={}
                    if e["kind"]!="bus" and ref==m["references"] and r.get("converged"):
                        data=ca_data(state,r,[x for x in ref.split(";") if x.startswith("GRID_")])
                    if data and is_feasible(data,ratings):
                        emit(key,data,"ComSimoutage",1,"feasible")
                    else:
                        state.prepare(m,section,eid)
                        data,n,status=solve(state,ratings)
                        emit(key,data,"ComLdf post-actions",n,status)
            print(mid,len(seen),flush=True)
        assert len(seen)==5670 and seen==historic.keys()
