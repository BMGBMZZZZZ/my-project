"""Audit both line ends, outage masks and base/contingency pairings in the native 12/11 study."""
import csv
import json
import math
from pathlib import Path

OUT = Path(__file__).resolve().parent / "station_lines"
def main():
    with (OUT/"line_end_flows.csv").open(encoding="utf-8-sig") as fp:
        rows=list(csv.DictReader(fp))
    keys={(r["section"],r["mode"],r["event"],r["line"]):r for r in rows}
    assert len(rows)==len(keys)==1260
    base=[r for r in rows if r["event"]=="NONE" and r["line"]=="LINE_STATION_I"]
    n1=[r for r in rows if r["event"]!="NONE" and r["in_service"]=="1"]
    assert len(base)==210 and len(n1)==420
    for r in rows:
        live=r["event"]!="OUT_"+r["line"]
        assert int(r["in_service"])==live and int(r["ldf_valid"])==1
        if not live:
            assert all(r[v]=="" for v in ["P1_MW","I1_kA","loading_pct","archived_loading_pct"])
            continue
        assert abs(float(r["loading_pct"])-100*max(float(r["I1_kA"]),float(r["I2_kA"]))/0.70)<1e-4
        assert float(r["P1_MW"])+float(r["P2_MW"])> -1e-7
    paired=[(r,keys[(r["section"],r["mode"],"NONE","LINE_STATION_II")]) for r in base]
    balance={q:max(abs(float(a[q])-float(b[q])) for a,b in paired) for q in ("P1_MW","Q1_Mvar","I1_kA")}
    def maximum(rs):
        return max(rs,key=lambda r:float(r["loading_pct"]))
    peak=maximum(n1)
    before=keys[(peak["section"],peak["mode"],"NONE",peak["line"])]
    approved=[r for r in n1 if r["engine_selected"]==r["dispatch_match"]==r["topology_allowed"]=="1"]
    report={"n_cases":630,"n_base":len(base),"n_single_outage":len(n1),"n1_selected_aligned":len(approved),
            "rating_per_line_ka":0.7,"max_loading":peak,"max_selected_aligned":maximum(approved),"same_line_base":before,
            "base_max_end1_asymmetry":balance,"max_delta_vs_prev_loading_pct_point":max(abs(float(r["loading_pct"])-float(r["archived_loading_pct"])) for r in rows if r["in_service"]=="1"),
            "n1_loading_violations":sum(float(r["loading_pct"])>100 for r in n1)}
    (OUT/"verification.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
    print(json.dumps(report,ensure_ascii=False))
if __name__=="__main__":
    main()
