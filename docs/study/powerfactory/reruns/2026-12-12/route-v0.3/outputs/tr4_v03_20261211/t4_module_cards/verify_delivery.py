"""Offline audit of the T4 module-card deliverables and their retained inputs."""
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import re

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
PLAN=ROOT/"docs/TR4-PF后续完整任务计划-v0.3.md"
PFD=ROOT/"outputs/tr4_archive/TR4-PF-v0.11-2026-12-11/inputs/T4/TR4_T4_PF2024_IEC018.pfd"

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def model(name):
    return json.loads((HERE/name).read_text(encoding="utf-8-sig"))

def table(name):
    with (HERE/name).open(encoding="utf-8-sig",newline="") as reader:return list(csv.DictReader(reader))

def run():
    s=model("t4_verification_summary.json")
    assert s["t1_points"]==1080 and s["t4_measurements"]==6480 and s["trace_cases"]==157
    bench=table("t4_native_scan.csv")
    assert len(bench)==6480 and set(Counter(r["t1_line"] for r in bench).values())=={6}
    traces=table("t4_trace_verified.csv")
    assert len(traces)==157*6 and all(r["native_code"]=="0" for r in traces)
    assert any(r["breaker_blocked"]=="1" for r in traces)
    assert not any(r["breaker_blocked"]=="1" and r["trace_switch_confirmed_s"] for r in traces)
    proof=model("t4_pfd_reimport.json")
    assert len(proof)==2 and all(p["verified"] for p in proof.values())
    export=model("t4_pfd_export.json")
    assert sha(HERE/export["file"])==export["sha256"]
    assert sha(PFD)==model("probe_pf.json")["source_sha256"]==export["source_sha256"]
    legacy=model("legacy/verification.json")
    for name,digest in legacy["source_hashes"].items():assert sha(ROOT/name)==digest
    assert (legacy["fault_pass"],legacy["fault_evidence_insufficient"])==(44,164)
    t3=model("time_chain_summary.json")
    assert t3["points"]==2376 and t3["scenario_rows"]==7920 and len(table("time_chain.csv"))==7920
    plan=PLAN.read_text(encoding="utf-8-sig")
    statuses=re.findall(r"^\| [楼王张孙]\d [^\n]+ \| (有条件销项|结项后) \|$",plan,re.M)
    assert statuses==["有条件销项"]*15+["结项后"]*3
    assert "425.18" not in plan and "182 个" not in plan and "[t4card]:" in plan
    for filename in ["module_cards.md","README.md","time_chain.md","T2_整定计算.md","2号7号判定复核.md"]:
        doc=(HERE/filename).read_text(encoding="utf-8-sig")
        for path in re.findall(r"\[[^\]\n]+\]\(([^)\n#]+)(?:#[^)\n]*)?\)",doc):
            if re.match(r"(?:https?|mailto):",path):continue
            assert (HERE/path.strip("<>")).exists(),(filename,path)
    assert (HERE/"TR4-PF结项评审稿-T4第7至8步.pdf").stat().st_size>0
    result=dict(t1_points=1080,native_protection_readback=6480,trace_cases=157,
        t3_scenarios=7920,legacy_source_hashes_verified=len(legacy["source_hashes"]),
        v03_sha256=sha(PLAN),pfd_source_sha256=sha(PFD),pfd_delivery_sha256=export["sha256"],
        review_pdf_sha256=sha(HERE/"TR4-PF结项评审稿-T4第7至8步.pdf"),verified_pfd_projects=len(proof),
        blocked_switch_readbacks=sum(r["breaker_blocked"]=="1" for r in traces))
    (HERE/"delivery_checks.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(result)
if __name__=="__main__":
    run()
