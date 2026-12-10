"""Re-evaluate selected v9 grounded-neutral and two-PT measures on drawing 2."""
import json
from unittest.mock import patch
from rerun import HERE, WF, M, SC, PR, finite, np, save


def discharge(y, net, i, z0):
    y[i,i]+=(net.kv[i]**2/SC.SB)/z0


def modified_sequence(plan, params):
    original=SC.SeqNet
    class Adjusted(original):
        def __init__(self,m,mode,th,linear):
            super().__init__(m,mode,th,linear)
            for ground in m.grounds:
                name=ground["id"]
                if name not in self.ground_info:
                    continue
                i=self.ix[ground["bus"]]
                par=params[name]
                if plan=="B":
                    # Undo precisely the original compensated shunt; retain the
                    # cables, their shunts and the separate network earth path.
                    bc=self.ground_info[name]["ic_a"]/(3*self.ibase[i]*1000)
                    self.Y[0][i,i]-=bc*(m.cfg["grounding"]["coil10"]["damping"]-1j*(1-th["coil_v"]))
                discharge(self.Y[0],self,i,complex(3*par["rOhm"],par["x0Ohm"]))
    return Adjusted


def get_params(plan,measures):
    measure=next(m for m in measures if m["id"]==("COIL-R" if plan=="A" else "LOW-R"))
    pars={}
    for change in measure["changes"]:
        if "append" in change:
            d=change["append"]
            if d.get("kind")=="ngr":
                pars[d["withGround"]]=d["params"]
        elif change["path"].endswith("].params"):
            key=change["path"].split("[id=")[-1].split("]")[0]
            pars[key]=change["value"]
        elif change["path"].endswith("grounding") and "value" in change:
            for d in change["value"]:
                if d["id"].startswith("GS10") and "params" in d:
                    pars[d["id"]]=d["params"]
    assert sorted(pars)==["GS10_1","GS10_2"],pars
    return pars


def main():
    from rerun import drawing_model
    cfg,m=drawing_model()
    mode=M.normal_mode(m,"island")
    params=json.loads((WF/"S2-base/case.json").read_text(encoding="utf-8"))["remedy"]["plans"]
    out,qa=[],{}
    fallback=[]
    for plan in ("original","A","B"):
        p={} if plan=="original" else get_params(plan,params[plan]["measures"])
        net=SC.SeqNet if not p else modified_sequence(plan,p)
        with patch.object(SC,"SeqNet",net):
            sc=SC.scan_mode(m,mode,SC.theta_samples(cfg))
        if plan!="original":
            # OR logic between the HV and LV undervoltage contacts. Minimise
            # per fault and per sample, before forming the worst-case envelope.
            rids=[r["id"] for r in sc["relays"]]
            for i in (1,2):
                h,l=rids.index(f"T{i}H"),rids.index(f"T{i}L")
                sc["Q"][:,:,:,h,PR.QVPP]=np.minimum(sc["Q"][:,:,:,h,PR.QVPP],sc["Q"][:,:,:,l,PR.QVPP])
        windows=PR.windows_for_mode(m,sc,{},"island")
        if plan=="B":
            orig={(r["relay"],r["formula"]):r for r in PR.windows_for_mode(m,sc,{},"island")}
            for w in windows:
                if w["formula"]=="V-2" and not w["feasible"]:
                    primary=orig.get((w["relay"],"V-1"))
                    fallback.append(dict(relay=w["relay"],retired="V-2",old_lo=w["lo"],old_hi=w["hi"],
                                         checked="V-1",lo=primary["lo"] if primary else "",hi=primary["hi"] if primary else "",
                                         static_three_phase_two_phase_LLG_coverage=bool(primary and primary["feasible"])))
        for w in windows:
            if not ((w["relay"] in ("T1H","T2H") and w["formula"]=="V-1") or
                    (w["relay"] in ("LF1","LF2","FX1","FX2") and w["formula"] in ("F-5","F-6","F-7"))):
                continue
            out.append(dict(plan=plan,relay=w["relay"],formula=w["formula"],unit=w["unit"],lo=finite(w["lo"]),
                            hi=finite(w["hi"]),within_window=w["feasible"],basis_lo=w["basis_lo"],basis_hi=w["basis_hi"]))
        qa[plan]=dict(selected=len([v for v in out if v["plan"]==plan]),
                      failed=sum(not v["within_window"] for v in out if v["plan"]==plan),
                      samples_failed=sc["nonconv"],neutral=p)
    save(HERE/"remedy_windows.csv",out)
    save(HERE/"plan_b_v2_fallback.csv",fallback)
    (HERE/"remedy_verification.json").write_text(json.dumps(qa,indent=2),encoding="utf-8")
    print(json.dumps(qa))


if __name__=="__main__":
    main()
