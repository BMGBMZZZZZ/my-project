"""Test the two selected single-transformer states, one-DG contingencies and GFL blocking."""
import json
from rerun import HERE, SRC, M, SC, PR, read, save, finite, np


def main():
    archived={r["mode"]:r for r in read(SRC/"results/S2/02_modes.csv")}
    raw,win,checks=[],[],[]
    for label in ("I05_one_T1","I09_one_T2","I01_DG1_conditional","I01_DG2_conditional"):
        dg="DG" in label
        cfg=M.load_scheme("S2",{"link35":None,"diesel":{"enabled":dg}})
        m=M.build(cfg)
        if dg:
            selected=label.split("_")[1]
            m.sources=[s for s in m.sources if s["kind"]!="dg" or s["id"]==selected]
        mode={s["id"]:int(archived[label[:3]][s["id"]]) for s in m.switches}
        samples=SC.theta_samples(cfg)
        scan=SC.scan_mode(m,mode,samples)
        F=scan["F"][2:,:,:,0]
        for j,b in enumerate(scan["buses"]):
            for t,typ in enumerate(SC.FAULTS):
                v=F[:,j,t]
                raw.append(dict(state=label,bus=b,fault=typ,min_ka=finite(np.nanmin(v)),max_ka=finite(np.nanmax(v)),
                                n_solved=int(np.isfinite(v).sum()),n_samples=len(v)))
        for r in PR.windows_for_mode(m,scan,{},"island"):
            if r["formula"] in ("F-5","F-6","F-7","V-1","V-2","BUS-1","GS-3","GS-4","C-5"):
                win.append(dict(state=label,relay=r["relay"],formula=r["formula"],unit=r["unit"],lo=finite(r["lo"]),
                                hi=finite(r["hi"]),within_window=r["feasible"]))
        checks.append(dict(state=label,nodes=len(scan["buses"]),sample_failures=scan["nonconv"],switches=mode))
    cfg=M.load_scheme("S2",{"link35":None})
    m=M.build(cfg)
    mode=M.normal_mode(m,"island")
    smp={s["name"]:s for s in SC.theta_samples(cfg)}
    blocked=[]
    for r in read(HERE/"sample_results.csv"):
        if r["variant"]!="drawing2_direct" or r["converged"]!="False":
            continue
        s=dict(smp[r["sample"]],pv_on=False)
        result=SC.SeqNet(m,mode,s,False).solve(r["bus"],r["fault"])
        blocked.append(dict(bus=r["bus"],fault=r["fault"],sample=r["sample"],pv_on=False,
                            solved=result["ok"],ik_ka=finite(result.get("ik_ka"))))
    save(HERE/"mode_faults.csv",raw)
    save(HERE/"mode_windows.csv",win)
    save(HERE/"blocked_pv_counterfactual.csv",blocked)
    with (HERE/"mode_checks.json").open("w",encoding="utf-8") as f:
        json.dump(dict(states=checks,pv_blocked_attempts=len(blocked),pv_blocked_solved=sum(bool(r["solved"]) for r in blocked)),f,indent=2)
    print(checks,flush=True)


if __name__=="__main__":
    main()
