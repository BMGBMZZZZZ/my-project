"""Summarise modelled PCS N-1 operating points and approximate the primary droop response."""
import csv
import json
import math
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "bess_loss"
SRC = HERE / "qcircle/matrix_native/exports"
HAND = HERE.parents[3] / "results/pf_handover/T4"
def read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)

def main():
    sections = {s["section_id"]:s for s in read(HAND/"sections.csv") if s["state"]=="I"}
    units = {r["sgen_id"]:r for r in read(HAND/"build/static_generator.csv") if r["kind"]=="bess"}
    cases = {(r["section_id"],r["event_id"]):r for r in read(SRC/"cases.csv") if r["mode_id"]=="T4-M21"}
    power = defaultdict(dict)
    for r in read(SRC/"bess_power.csv"):
        if r["mode_id"]=="T4-M21":
            power[r["section_id"],r["event_id"]][r["source"]]=r
    OUT.mkdir(exist_ok=True)
    rows=[]
    for sec,s in sections.items():
        base=power[sec,"NONE"]
        for unit in units:
            for kind in ("LINE","TR"):
                event="SUP_OUT_"+kind+"_"+unit
                native=power[sec,event]
                if unit in native:
                    assert abs(float(native[unit]["s_mva"]))<1e-6
                post={g:r for g,r in native.items() if g!=unit}
                case=cases[sec,event]
                assert set(post)==set(units)-{unit} and case["circle_status"]=="feasible"
                row=dict(section=sec,event=event,unit_out=unit,diesel_on=int(any(float(s[g+"_p_mw"])!=0 for g in ("GEN_A","GEN_B"))),
                         unit_loading_max_pct=max(100*float(p["s_mva"])/float(p["sn_mva"]) for p in post.values()))
                # Assume all remaining sources follow their specified droop; use the pre-event actuals as setpoints.
                # Invert each surviving PCS droop for the measured redistribution. This is an algebraic estimate, not PF frequency.
                df=[]
                for g,p in post.items():
                    dp=float(p["p_mw"])-float(base[g]["p_mw"])
                    df.append(-50*float(units[g]["droop_percent"])/100*dp/float(units[g]["p_max_mw"]))
                row.update(delta_f_est_hz=sum(df)/len(df),unit_df_spread_hz=max(df)-min(df))
                assert row["unit_df_spread_hz"]<1e-5
                rows.append(row)
    assert len(rows)==72 and len(sections)==9
    with (OUT/"pcs_trip.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    summary={"rows":len(rows),"worst_loading":max(rows,key=lambda x:x["unit_loading_max_pct"]),
             "lowest_delta_f":min(rows,key=lambda x:x["delta_f_est_hz"]),
             "highest_delta_f":max(rows,key=lambda x:x["delta_f_est_hz"]),
             "max_spread_hz":max(r["unit_df_spread_hz"] for r in rows),
             "beyond_0_5":sum(abs(r["delta_f_est_hz"])>0.5 for r in rows),
             "above_rating":sum(r["unit_loading_max_pct"]>100 for r in rows)}
    (OUT/"summary.json").write_text(json.dumps(summary,indent=2),encoding="utf8")
    print(json.dumps(summary))
if __name__=="__main__":
    main()
