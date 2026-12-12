"""Check S7 LF2 and BC10 phase-to-phase permission against opposing PT bias."""
from pathlib import Path
import sys,csv
sys.stdout.reconfigure(encoding="utf-8")
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parents[2]/"outputs/tr4_remaining_20261211/s7_relays"))
from coordination import FAULTS,Points,SC,study

ref=next(x for x in study.cases() if x[:2]==("drawing_5_2_7","I01_ES2"))
config,model,mode,_,relays=study.topology(*ref)
params=next(t for t in study.samples(config,*ref[2:3],*ref[4:8]) if t["name"]=="sustained_y2")
net=SC.SeqNet(model,mode,params,False)
relay={r["id"]:r for r in relays if r["id"] in ("LF2","BC10")}
PICKUP={"LF2":330.,"BC10":332.}


def scan(pts,series,b,vtype,bias,name):
    def active(q,tag):
        item=q[tag]
        volt=item["local_vpp_pu"] if "minLL" in vtype else item["u1_pu"]
        gate=volt<b[tag][0] or ("47" in vtype and item["local_v2_pu"]>=b[tag][1])
        return item["i_A"]>=PICKUP[tag] and gate
    def lower(q):return active(q,"LF2")
    def upper(q):return active(q,"BC10")
    ok=[(rf,q) for rf,q in series if q is not None]
    end={}
    witness=[]
    for label,tester in (("LF2",lower),("BC10",upper)):
        bracket=next(((lo,hi) for (lo,o),(hi,n) in zip(ok,ok[1:]) if tester(o) and not tester(n)),None)
        end[label]=None
        if bracket is None:continue
        lo,hi=bracket
        for _ in range(23):
            mid=(lo+hi)/2
            p=pts.solve(mid)
            if p is None:break
            if tester(p):lo=mid
            else:hi=mid
        end[label]=lo
        witness.extend(((lo,pts.solve(lo)),(hi,pts.solve(hi))))
    mismatch=max(((rf,q) for rf,q in ok+witness if not lower(q) and upper(q)),
                 key=lambda v:v[1]["BC10"]["i_A"],default=None)
    return dict(site=pts.loc,fault=pts.fault,worst_opposing_bias=bias=="selectivity",threshold_corner=bias,gate=vtype,
        LF2_nominal_min_LL= name[0][0],LF2_nominal_U2=name[0][1],BC10_nominal_min_LL=name[1][0],BC10_nominal_U2=name[1][1],
        LF2_dropout_Rf_ohm=end["LF2"],BC10_dropout_Rf_ohm=end["BC10"],
        maximum_BC10_A_when_LF2_blocked=None if mismatch is None else mismatch[1]["BC10"]["i_A"],
        at_miscoordination_Rf_ohm=None if mismatch is None else mismatch[0],
        BC10_required_with_1p1_when_LF2_blocked_A=None if mismatch is None else 1.1*mismatch[1]["BC10"]["i_A"],
        LF2_start_bolted=lower(pts.solve(0.)),BC10_start_bolted=upper(pts.solve(0.)),
        numerical_gaps=len(series)-len(ok))


if __name__=="__main__":
    points=[Points(net,relay,loc,fault) for loc in ("F2","X2") for fault in FAULTS]
    rfs=[0.] + [.008*1.23**i for i in range(49)]
    rows=[]
    for pt in points:
        values=[(rf,pt.solve(rf)) for rf in rfs]
        for typ in ("minLL","minLL+47","U1","U1+47"):
            ld,up=(.40,.06),(.37,.09)
            corners={
                "nominal":dict(LF2=ld,BC10=up),
                "selectivity":dict(LF2=(.39,.07),BC10=(.38,.08)),
                "coverage":dict(LF2=(.41,.05),BC10=(.36,.10)),
            }
            for bias,levels in corners.items():
                rows.append(scan(pt,values,levels,typ,bias,(ld,up)))
    with (HERE/"bounds.csv").open("w",encoding="utf-8-sig",newline="") as handle:
        writer=csv.DictWriter(handle,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    for r in rows:
        if r["site"]!="F2" or r["gate"]!="minLL":continue
        print(r["gate"],r["threshold_corner"],r["fault"],"Rf",round(r["LF2_dropout_Rf_ohm"] or 0.,3),round(r["BC10_dropout_Rf_ohm"] or 0.,3),
              "factor-lower",round(r["BC10_required_with_1p1_when_LF2_blocked_A"] or 0.,2),flush=True)
