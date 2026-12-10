"""Chronological E3 static controls with hourly state carry, on the unchanged Y0001 dispatch."""
import json
import math
from concurrent.futures import ProcessPoolExecutor
import engine_recheck as study


def run(revised):
    study.setup(revised)
    hourly=study.rows(study.DATA/"hourly/element_p_y0001.csv")
    assert len(hourly)==8760
    mode=study.inp.modes["T4-M19"]
    state=study.inp.network.initial_state(mode.switches,config=study.cfg)
    caps=sorted(state.capacitors)
    taps=["TR_MAIN_I","TR_MAIN_II"]
    trace=[]
    for i,row in enumerate(hourly):
        assert row["mode_id"]==mode.id and int(row["hour"])==i
        dispatch={k[:-5]:float(v) for k,v in row.items() if k.endswith("_p_mw")}
        result,state,log=study.controlled(study.inp.network,state,dispatch,study.events["NONE"],
            config=study.cfg,kernel=study.kernel,voltage_tier="normal")
        assert result.converged and log.converged and result.grid_pq.keys()=={"GRID_35_MINE"}
        p,q=result.grid_pq["GRID_35_MINE"]
        for k in study.BESS:
            if k not in result.source_pq:assert abs(dispatch[k])+abs(state.converter_q.get(k,0))<1e-9
        peak=max((math.hypot(*result.source_pq[k]) for k in study.BESS if k in result.source_pq),default=0.)
        if revised:assert peak<=25.2+1e-5
        trace.append(dict(hour=i,timestamp=row["timestamp"],p_mw=p,q_mvar=q,bess_peak_mva=peak,
            absorption_exceedance=int(q>abs(p)*math.tan(math.acos(.95))+.01),
            reverse_reactive=int(q<0),**{c:int(state.capacitors.get(c,False)) for c in caps},
            **{t:int(state.taps[t]) for t in taps}))
    name="engine_year_circle" if revised else "engine_year_original"
    study.put(study.OUT/(name+".csv"),trace)
    return name,dict(hours=len(trace),absorption_exceedance_hours=sum(r["absorption_exceedance"] for r in trace),
        reverse_reactive_hours=sum(r["reverse_reactive"] for r in trace),max_bess_mva=max(r["bess_peak_mva"] for r in trace),
        minimum_pcc_q_mvar=min(r["q_mvar"] for r in trace),maximum_pcc_q_mvar=max(r["q_mvar"] for r in trace),
        capacitor_switchings={c:sum(a[c]!=b[c] for a,b in zip(trace,trace[1:])) for c in caps})


if __name__=="__main__":
    with ProcessPoolExecutor(max_workers=2) as pool:
        values=dict(pool.map(run,[False,True]))
    (study.OUT/"annual_verification.json").write_text(json.dumps(values,indent=2)+"\n",encoding="utf8")
    print(json.dumps(values))
