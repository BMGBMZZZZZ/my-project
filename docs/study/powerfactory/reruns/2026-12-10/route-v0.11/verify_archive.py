"""验证第 1 周归档的文件完整性和关键数值，可用 Python 3 标准库运行。"""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re

ROOT=Path(__file__).resolve().parent


def require(condition,message):
    if not condition:
        raise ValueError(message)


def digest(path):
    sha=hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda:handle.read(1024*1024),b""):
            sha.update(chunk)
    return sha.hexdigest()


def csv_rows(path):
    with path.open(encoding="utf-8-sig",newline="") as handle:
        return list(csv.DictReader(handle))


def json_data(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def path_key(name):
    item=PurePosixPath(name)
    require(not item.is_absolute() and item.as_posix()==name and name not in ("",".","manifest.json")
            and ".." not in item.parts and not any(c in name for c in ("\\",":","\x00")),f"Invalid path {name!r}")
    return item


def archive_files(root):
    return {p.relative_to(root).as_posix():p for p in root.rglob("*")
            if p.is_file() and p != root/"manifest.json"}


def write_manifest(root):
    records=[]
    for name,path in sorted(archive_files(root).items()):
        path_key(name)
        records.append(dict(path=name,bytes=path.stat().st_size,sha256=digest(path)))
    manifest=dict(format_version=1,study="TR4 PowerFactory route v0.11 week 1",
                  archive_date="2026-12-10",files=records)
    (root/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


def check_manifest(root):
    records=json_data(root/"manifest.json")["files"]
    paths=archive_files(root)
    require(len(records)==len(paths),"Archive file count differs")
    checked=set()
    for record in records:
        name=record["path"]
        path_key(name)
        require(name in paths and name not in checked,f"Missing or duplicated path {name}")
        sha=record["sha256"]
        require(re.fullmatch("[0-9a-f]{64}",sha) is not None and digest(paths[name])==sha
                and paths[name].stat().st_size==record["bytes"],f"Byte count or digest mismatch {name}")
        checked.add(name)
    return len(checked)


def check_engineering(root,baseline):
    d0=csv_rows(root/"d0_submissions/d0_trace.csv")
    require(len(d0)==27 and len({r["report"] for r in d0})==3,"D0 source references")
    if baseline is not None:
        for r in d0:
            source=baseline.joinpath(*path_key(r["evidence_file"]).parts)
            if source.suffix==".json":
                value=json_data(source)
                for section in r["row_key"].split("."):
                    value=value[int(section)] if isinstance(value,list) else value[section]
            else:
                filters=dict(p.split("=",1) for p in r["row_key"].split("/"))
                values=[x[r["field"]] for x in csv_rows(source) if all(x.get(k)==v for k,v in filters.items())]
                require(len(values)==1,f"D0 source key is ambiguous {r['row_key']}")
                value=values[0]
            require(str(value)==r["raw_value"],f"D0 source value differs {r['row_key']}")
    d1=csv_rows(root/"d1_vcoc_s7/appendix_c_comparison.csv")
    require(len(d1)==464 and all(r["within_tolerance"]=="True" and not r["flag_mismatches"]
                                and float(r["max_numeric_delta"])<=0.1 for r in d1),"Appendix C mismatch")
    grid=csv_rows(root/"d1_vcoc_s7/g01_relay_measurements_k15.csv")
    bc=min(float(r["i_A"]) for r in grid if r["relay"]=="BC10" and r["sample"]=="min"
           and r["fault_bus"]=="L2" and r["fault_type"] in ("2ph","2phg"))
    require(abs(bc-731.132)<0.01 and abs(bc/1.5-487.421)<0.01,"G01 BC10 bound")
    d2=json_data(root/"d2_scheme2_single/verification.json")
    require(d2["regression_points"]==960 and d2["regression_failures_retained"]==12
            and d2["simulated_faults"]==4928 and d2["unsolved"]==0,"D2 coverage")
    low=[r for r in csv_rows(root/"d2_scheme2_single/island_intersection.csv") if r["relay"]=="T1L" and r["limit_pu"]=="1.5"]
    require(len(low)==1 and float(low[0]["vcoc_lower_a"])>float(low[0]["upper_a"]),"D2 low-side constraint")
    ref=json_data(root/"d3_regfm/reference_checks.json")
    require(len(ref["cases"])>=14 and ref["passing"]==sum(r["accepted"] for r in ref["cases"]),"D3 reference check")
    require(json_data(root/"d3_regfm/dsl_native_check.json")["rc"]==0,"PF DSL compile check")
    n3=json_data(root/"d3_regfm/native_metrics.json")
    native_baseline=[r for r in n3 if r["scenario"] in ("no_event","cleared_fault")]
    require(len(native_baseline)==4 and all(r.get("flat_pass",r.get("level_pass",False)) for r in native_baseline),
            "D3 native no-event and current plateau archive")
    require(any(r["mode"]=="B1" and r["scenario"]=="cleared_fault" and r["recovered_after_s"] is None
                for r in native_baseline),"D3 B1 baseline outcome")
    require(any(r["scenario"]=="load_step" and r["rocof_pass"] for r in n3),"D3 B1 native RoCoF test")
    require(sum(r.get("no_trip_while_limiting",False) for r in n3)==2,"D3 native nonfault limiting tests")
    require(sum(r.get("level_pass",False) for r in n3)==6,"D3 native fault-platform tests")
    d4=root/"d4_cap_rule"
    for tag in ("annual","annual_strict"):
        f=d4/(tag+".csv")
        if not f.is_file() and tag=="annual_strict":
            continue
        summary=json_data(d4/(tag+"_verification.json"))
        rows=csv_rows(f)
        require(len(rows)==8760 and [int(r["hour"]) for r in rows]==list(range(8760)),"Y0001 coverage")
        require(summary["reverse_q_hours"]==sum(float(r["pcc_q_mvar"])<0 for r in rows),"Y0001 reverse count")
        require(summary["absorption_hours"]==sum(float(r["pcc_q_mvar"])>abs(float(r["pcc_p_mw"]))*math.tan(
            math.acos(0.95))+0.01 for r in rows),"Y0001 reactive tolerance")
    s006=csv_rows(d4/"s006_ground_capacitance.csv")
    capped=[row for row in s006 if float(row["c_each_phase_uf"])>0]
    require(len(s006)==4 and len(capped)==2 and all(
        int(r["native_rc"])==0 and abs(float(r["deviation_pct"]))<=2 for r in capped),"S006 10 kV C0 comparison")
    pack4=csv_rows(d4/"pkg4_single_phase.csv")
    require(len(pack4)==2144 and sum(r["ik_ka"]!="NA" for r in pack4)==2104,"Package 4 single-phase parity")
    d5=csv_rows(root/"d5_wang3/pcc_distribution.csv")
    require(sum(int(r["hours"]) for r in d5)==8760 and int(d5[0]["hours"])==0 and int(d5[1]["hours"])==5394,
            "D5 annual power distribution")
    d6=json_data(root/"d6_time_chain/verification.json")
    require(d6["timing_rows"]==len(csv_rows(root/"d6_time_chain/fault_clearance_times.csv"))
            and d6["pcs_rows"]==len(csv_rows(root/"d6_time_chain/pcs_2s_margins.csv")),"D6 row counts")
    min_case=d6["nominal_worst_with_failure"]
    require(math.isclose(min_case["nominal_clear_s"]+min_case["pcs_margin_to_2s"],2),"D6 2 s budget")
    d7=json_data(root/"d7_motor_prep/verification.json")
    require(d7["planned"]==d7["accepted"]==12 and all(
        all(c["rc"]==0 and not c["errors"] for c in r["commands"]) for r in d7["cases"]),"D7 native acceptance")
    require((root/"d7_motor_prep/S7_motor_cases.pfd").stat().st_size>0,"D7 exported PFD")
    require(json_data(root/"d7_motor_prep/pfd_readback.json")["project_count"]==12,"D7 independent import")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline",type=Path,help="已核验的 PR #20 route-v0.2 目录，用于追溯 D0 原值")
    parser.add_argument("--write-manifest",action="store_true",help="确认最终结果后重建文件清单")
    args=parser.parse_args()
    check_engineering(ROOT,args.baseline)
    if args.write_manifest:
        write_manifest(ROOT)
    print(f"Verified {check_manifest(ROOT)} files with SHA-256 and the archived engineering checks.")


if __name__=="__main__":
    main()
