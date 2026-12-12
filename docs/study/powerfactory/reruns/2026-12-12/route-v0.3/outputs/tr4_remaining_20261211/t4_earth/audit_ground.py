"""Summarize the actual T4 pickup and its CT-error-limited envelope."""
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

HERE=Path(__file__).resolve().parent


def load(name):
    return json.loads((HERE/name).read_text(encoding="utf-8-sig"))


def check(rows):
    clean=[(i,r) for i,r in rows if r["valid"]=="True" and r["warnings"]=="0" and r["ideal_phase_diff_a"]]
    inside=[(i,r) for i,r in clean if r["classed"]=="internal" and r["fault"]=="LG"]
    outside=[(i,r) for i,r in clean if r["classed"]=="external"]
    earth_outer=[(i,r) for i,r in outside if r["fault"]=="LG"]
    rob=functional_window(inside,earth_outer)
    distances={}
    for r_ohm in (0.,10.,25.,50.,100.,200.,500.,1000.):
        at=[(i,r) for i,r in inside if float(r["rf_ohm"])==r_ohm]
        phases=[(i,r) for i,r in at if r["t87_new_s"] and r["t87_load_s"]]
        security=[(i,r) for i,r in phases if float(r["robust_phase_sensitivity"])>=1.5]
        distances[str(r_ohm)]=dict(valid=len(at), native_two_ended=len(phases), meets_ct_error_sensitivity=len(security),
                                   minimum_robust_sensitivity=extreme(at,"robust_phase_sensitivity",min),
                                   minimum_fault_current_a=extreme(at,"fault_current_a",min),
                                   maximum_fault_current_a=extreme(at,"fault_current_a",max),
                                   maximum_near_voltage_shift_pu=extreme(at,"u0_at_fault_pu",max))
    return dict(count=len(rows), clean_rows=len(clean), counts_by_quality=Counter(f'{r["valid"]}/w{r["warnings"]}' for _,r in rows),
                external_control_count=len(outside), external_lg_control_count=len(earth_outer),
                external_87_out_count=sum(bool(r["t87_new_s"] or r["t87_load_s"]) for _,r in outside),
                max_external_robust_ratio=extreme(outside,"robust_phase_stability_ratio",max),
                residual_earth_sweep=rob,
                contacts_by_rf=distances)


def extreme(rows,key,fn):
    values=[(float(r[key]),i) for i,r in rows if r.get(key)]
    if not values:
        return None
    v,i=fn(values,key=lambda p:p[0])
    return {"value":v,"csv_line":i}


def functional_window(inside,outside):
    low=extreme(outside,"residual_diff_high_a",max)
    ends={}
    for r_ohm in (0., 10., 25., 50., 100., 200., 500., 1000.):
        high=extreme([(i,r) for i,r in inside if float(r["rf_ohm"])<=r_ohm],"residual_diff_low_a",min)
        floor=1.2*low["value"] if low else None
        ceiling=high["value"]/1.5 if high else None
        ends[str(r_ohm)]=dict(minimum_pickup_a=floor,maximum_pickup_a=ceiling,outer_ctl=low,inner_ctl=high,
                             window=floor is not None and ceiling is not None and floor<=ceiling)
    return ends


def main():
    with (HERE/"native_earth_points.csv").open(encoding="utf-8-sig",newline="") as f:
        rows=list(enumerate(csv.DictReader(f),2))
    assert len(rows)==7200
    assert len({tuple(r[k] for k in ("mode","section","method","limit","neutral","neutral_bus","location","fault","rf_ohm")) for _,r in rows})==3600
    groups=defaultdict(list)
    for i,r in rows:
        groups[f'{r["mode"]}/{r["neutral"]}'].append((i,r))
        groups[f'{"island" if r["mode"]=="M21" else "grid"}/{r["neutral"]}'].append((i,r))
    data={k:check(values) for k,values in sorted(groups.items())}
    traces=[]
    for t in load("native_earth_traces.json"):
        case={k:t[k] for k in ("mode","method","limit","neutral","neutral_bus","location","confirmed_open_s")}
        case["warnings"]=len(t["raw"].get("begin",{}).get("warnings",[]))+sum(len(step["output"]["warnings"]) for step in t["raw"]["steps"])
        case["command"]=t["raw"]["code"]
        traces.append(case)
    (HERE/"verification.json").write_text(json.dumps(dict(fault_inputs=3600,devices=len(rows),groups=data,traces=traces),ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    for prefix in ("grid","island"):
        for variant in ("baseline","coil_49A","res_400A"):
            k=f"{prefix}/{variant}"
            t=data[k]
            print(k,"warnings",t["counts_by_quality"],"external",t["external_87_out_count"],"/",t["external_control_count"])
            for r,d in t["contacts_by_rf"].items():
                print(r, d["valid"], d["native_two_ended"], d["meets_ct_error_sensitivity"],
                      d["minimum_robust_sensitivity"],d["minimum_fault_current_a"],t["residual_earth_sweep"][r]["window"])
    print("Trace counts",len(traces),Counter((t["mode"],t["neutral"],len(t["confirmed_open_s"]),bool(t["warnings"])) for t in traces))


if __name__=="__main__":
    main()
