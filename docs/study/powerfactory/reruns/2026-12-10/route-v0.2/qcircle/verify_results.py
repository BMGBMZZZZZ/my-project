"""Verify native results against all-hour actual P/Q and the original physical case keys."""
import csv
import json
import math
from collections import Counter
from datetime import datetime
from pathlib import Path

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
OLD=ROOT/"outputs/tr4_t4_followup/run_20261210_142611_932075"
ANNUAL=HERE/"annual_native/exports"
MATRIX=HERE/"matrix_native/exports"
BESS=["BESS_"+g for g in "ABCD"]
SN=25.2


def read(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def dump(name,rows):
    with (HERE/name).open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def state(p,q):
    if q>abs(p)*math.tan(math.acos(0.95))+0.01:
        return "absorption_exceedance"
    return "reverse" if q<0 else "normal"


def yearly():
    old=read(OLD/"pkg3/exports/native_qds_pcc_GRID_35_MINE.csv")
    new=read(ANNUAL/"native_qds_pcc_GRID_35_MINE.csv")
    pqs=read(ANNUAL/"qds_measured_device_power.csv")
    inputs=read(ANNUAL/"pkg3_hourly_input_pf.csv")
    assert len(old)==len(new)==len(pqs)==len(inputs)==8760
    hourly=[]
    before=Counter()
    after=Counter()
    worst_s=0.
    max_injection_diff=0.
    max_cap_diff=0.
    for i,(prior,r,pq,scheduled) in enumerate(zip(old,new,pqs,inputs)):
        assert int(prior["hour"])==int(r["hour"])==int(pq["hour"])==i
        assert len({datetime.fromisoformat(entry["timestamp"]) for entry in (prior,r,pq,scheduled)})==1
        p0,q0=[float(prior["grid_"+key+"_injection_"+unit]) for key,unit in (("p","mw"),("q","mvar"))]
        p,q=[float(r["grid_"+key+"_injection_"+unit]) for key,unit in (("p","mw"),("q","mvar"))]
        assert p==float(pq["GRID_35_MINE_p_mw"]) and q==float(pq["GRID_35_MINE_q_mvar"])
        b=state(p0,q0)
        a=state(p,q)
        before[b]+=1
        after[a]+=1
        smax=0.
        for name in BESS:
            active,reactive=float(pq[name+"_p_mw"]),float(pq[name+"_q_mvar"])
            smax=max(smax,math.hypot(active,reactive))
            cap=math.sqrt(max(0,SN**2-active**2))
            for field,sign in (("q_min",-1),("q_max",1)):
                max_cap_diff=max(max_cap_diff,abs(float(scheduled[name+"_"+field])*SN - sign*cap))
            max_injection_diff=max(max_injection_diff,abs(active-float(scheduled[name+"_pgini"])))
        assert smax<=SN+1e-5
        worst_s=max(worst_s,smax)
        hourly.append(dict(hour=i,timestamp=r["timestamp"],old_pcc_p_mw=p0,old_pcc_q_mvar=q0,
            old_status=b,pcc_p_mw=p,pcc_q_mvar=q,new_status=a,worst_bess_s_mva=smax))
    assert max_cap_diff<0.0001 and max_injection_diff<0.0001
    assert before["absorption_exceedance"]==66 and before["reverse"]==56
    dump("annual_comparison.csv",hourly)
    run=json.loads((ANNUAL/"pkg3_run.json").read_text(encoding="utf8"))
    assert run["complete"] and run["scenario_released"] and run["planned"]==8760
    limits=read(ANNUAL/"pkg3_summary.csv")
    station=sum(float(r["value"]) for r in limits if r["item"]=="hours_outside_normal_voltage_band")
    thermal=sum(float(r["value"]) for r in limits if r["item"]=="hours_above_loading_limit" and r["value"]!="NA")
    return dict(hours=len(new),measured_bess_device_hours=len(new)*4,old=dict(before),new=dict(after),
        peak_measured_bess_mva=worst_s,max_p_minus_scheduled_mw=max_injection_diff,
        max_limit_minus_measured_p_circle_mvar=max_cap_diff,station_voltage_outside_bus_hours=station,
        thermal_outside_branch_hours=thermal,independent_ldf_anchor_hours=[r["hour"] for r in run["independent_anchor_checks"]])


def contingency():
    kcols=("mode_id","section_id","event_id")
    key=lambda r:tuple(r[c] for c in kcols)
    cases=read(MATRIX/"cases.csv")
    power=read(MATRIX/"bess_power.csv")
    network=read(MATRIX/"network.csv")
    bykey={key(r):r for r in cases}
    native={key(r):r for r in network}
    old=read(OLD/"contingency_research/case_screen.csv")
    assert len(cases)==len(network)==len(old)==5670 and bykey.keys()==native.keys()=={key(r) for r in old}
    eligible={k for k,r in bykey.items() if r["circle_status"]=="feasible"}
    over=set()
    max_by_case={}
    for r in power:
        k=key(r)
        p,q,s,sn=[float(r[a]) for a in ("p_mw","q_mvar","s_mva","sn_mva")]
        assert sn==SN and abs(s-math.hypot(p,q))<1e-8
        if s>sn+1e-5:over.add(k)
        max_by_case[k]=max(s,max_by_case.get(k,0))
    assert over==bykey.keys()-eligible and max_by_case.keys()==bykey.keys()
    for k,r in bykey.items():
        assert abs(max_by_case[k]-float(r["worst_bess_s_mva"]))<1e-8
    highs=[r for r in cases if float(r["old_peak_station_pu"])>2]
    bad=[r for r in cases if key(r) not in eligible]
    assert highs and all(key(r) in eligible for r in highs)
    dump("original_24_high_voltage_retest.csv",highs)
    dump("unmet_active_power_cases.csv",bad)
    sample=next(r for r in power if key(r)==("T4-M21","S001","BUSFAULT_BUS_NEW_35_I") and r["source"]=="BESS_C")
    oldsample=next(r for r in read(OLD/"contingency_initialization/paired_trials.csv") if r["mode_id"]=="T4-M21" and r["variant"]=="capOff")
    e=bykey[("T4-M19","S002","BUSFAULT_BUS_NEW_35_I")]
    return dict(cases=len(cases),native_commands=dict(Counter(r["native_command"] for r in cases)),
        circle_status=dict(Counter(r["circle_status"] for r in cases)),bess_pq_measurements=len(power),
        old_over2=len(highs),old_over2_retest_peak_range=[f(float(r["peak_station_pu"]) for r in highs) for f in (min,max)],
        feasible_over2=sum(float(bykey[k]["peak_station_pu"])>2 for k in eligible),
        feasible_station_peak=max(float(bykey[k]["peak_station_pu"]) for k in eligible),
        infeasible_also_adopted=sum(int(r["engine_adopted"]) for r in bad),
        original_paired_BESS_C=oldsample,new_sample_BESS_C=sample,
        new_sample_remaining_35kv_bus_pu=native[("T4-M21","S001","BUSFAULT_BUS_NEW_35_I")]["BUS_NEW_35_II"],
        S002_M19_mine_PCC_post_busfault=e)


def main():
    a=yearly()
    c=contingency()
    result={"annual":a,"contingencies":c}
    (HERE/"verification.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps({"annual":a,"cases":c["circle_status"]},ensure_ascii=False))


if __name__=="__main__":
    main()
