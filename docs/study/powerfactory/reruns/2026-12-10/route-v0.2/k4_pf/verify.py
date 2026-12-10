"""Audit Complete-method results and disaggregate native convergence and terminal-current evidence."""
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

HERE=Path(__file__).resolve().parent
PRIMARY=HERE/"native_s006_v2"
PAIR=HERE/"native_motor_pair"


def read(folder,name):
    with (folder/"exports"/name).open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def get(folder,name):
    return json.loads((folder/"exports"/name).read_text(encoding="utf8"))


def main():
    for run in (PRIMARY,PAIR):
        checks=json.loads((run/"checks.json").read_text(encoding="utf8"))
        assert checks["intact_source"]
        for name,digest in checks["exports"].items():
            assert hashlib.sha256((run/"exports"/name).read_bytes()).hexdigest()==digest
    cases=read(PRIMARY,"fault_currents.csv")
    sources=read(PRIMARY,"pcs_terminal_currents.csv")
    logs=get(PRIMARY,"commands.json")
    split=read(PAIR,"motor_matched_faults.csv")
    details=get(PAIR,"motor_matched_input_checks.json")
    assert len(cases)==len(logs)==80 and len(sources)==320 and len(split)==16
    assert all(len(x["errors"])==0 and x["valid"] and x["rc"]==0 for x in logs)
    warned=[x for x in logs if x["warnings"]]
    assert len(warned)==72 and all(x["fault"]!="3PH" and len(x["warnings"])==1 and
        "次瞬态迭代收敛于" in x["warnings"][0] and "瞬态迭代仍未收敛" in x["warnings"][0] for x in warned)
    groups={}
    prefixes=("archive","native_Z2_j0.2","native_Z2_j1000")
    for name in prefixes:
        for stage in ("short","sustained"):
            ss=[float(r["max_phase_pu"]) for r in sources if r["neg_model"]==name and r["stage"]==stage]
            groups[name+"_"+stage]=max(ss)
    bykey={(r["stage"],r["location"],r["motor_model"]):r for r in split}
    assert len(bykey)==16
    comparison=[]
    for stage in ("short","sustained"):
        for bus in ("NEW35","LOAD35","LOAD10_I","LOAD10_II"):
            orig=bykey[stage,bus,"rotating"]
            matched=bykey[stage,bus,"static_equal_pq"]
            assert orig["ikss_ka"] and matched["ikss_ka"]
            a,b,py=map(float,(orig["ikss_ka"],matched["ikss_ka"],matched["python_ka"]))
            comparison.append(dict(stage=stage,bus=bus,native_asm_ka=a,native_static_pq_ka=b,
                motor_model_delta_ka=a-b,python_k4_ka=py,native_static_minus_python_ka=b-py,
                native_static_vs_python_percent=(b/py-1)*100,
                static_native_warnings=int(matched["warnings"])))
    with (HERE/"motor_effect.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(comparison[0]))
        w.writeheader()
        w.writerows(comparison)
    value={"faults":len(cases),"pcs_records":len(sources),"error_free_rc0":len(logs),"warning_free_3ph":len(logs)-len(warned),
        "unbalanced_with_transient_nonconvergence":len(warned),"max_terminal_pu":groups,
        "paired_3ph_faults":len(split),"paired_3ph_warnings":Counter(r["warnings"] for r in split),
        "matched_prefault_vm_max_difference":max(r["pf_vm_max_delta"] for r in details["runs"].values()),
        "motor_model_comparison":comparison}
    (HERE/"verification.json").write_text(json.dumps(value,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    print(json.dumps(value,ensure_ascii=False))


if __name__=="__main__":main()
