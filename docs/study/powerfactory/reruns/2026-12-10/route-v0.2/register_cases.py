"""Select distinct, reproducible T4 cases for the project test-case handbook."""
import csv
from pathlib import Path

OUT=Path(__file__).resolve().parent
HAND=OUT.parents[3]/"results/pf_handover/T4"
def read(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        yield from csv.DictReader(f)

def main():
    modes={r["mode_id"]:r for r in read(HAND/"modes.csv")}
    secs={r["section_id"]:r for r in read(HAND/"sections.csv")}
    rows=[]
    def add(typ,mid,sec,dist,ver,source,key,result,criterion,decision):
        m=modes[mid]
        rows.append(dict(case_id=f"C-T4-{len(rows)+1:03d}",category=typ,topology="TR4方案C/T4",mode=mid,section=sec,
             operating_state=secs[sec]["state"],PCC_mine=m["SW_PCC_MINE_35"],PCC_new=m["SW_PCC_NEW_35"],
             tie_new35=m["SW_TIE_NEW_35"],tie_load35=m["SW_TIE_LOAD_35"],tie_load10=m["SW_TIE_LOAD_10"],
             initial_switch_source="T4/modes.csv + sections.csv；事故动作 post_actions.csv",model_controls=ver,
             disturbance=dist,source_file=source,source_key=key,observed=result,criterion=criterion,conclusion=decision))
    # Sample real operating modes; distinct original sections and outages are retained even where both cables are symmetric.
    source="station_lines/line_end_flows.csv"
    for r in read(OUT/source):
        if r["in_service"]!="1" or r["mode"] not in ("T4-M19","T4-M20","T4-M21") or r["line"]!="LINE_STATION_II":
            continue
        if r["section"] not in (("S004","S006","S007") if r["mode"]=="T4-M21" else ("S001","S002","S003")):
            continue
        if r["event"] not in ("NONE","OUT_LINE_STATION_I"):
            continue
        key=" / ".join(r[k] for k in ("mode","section","event","line"))
        add("站间线基态" if r["event"]=="NONE" else "单回转供",r["mode"],r["section"],r["event"],"交接PFD/原控制；ComLdf",source,key,
            f'Ⅱ回最大端电流 {1000*max(float(r["I1_kA"]),float(r["I2_kA"])):.2f} A；负载率 {float(r["loading_pct"]):.3f}%',
            "单回电流≤700 A","此回路载流量筛查通过" if float(r["loading_pct"])<=100 else "超过载流量")
    source="qcircle/matrix_native/exports/cases.csv"
    for r in read(OUT/source):
        if r["mode_id"]!="T4-M21" or r["section_id"] not in ("S005","S007","S035","S036") or r["event_id"] not in ("SUP_OUT_LINE_PV_A","SUP_OUT_LINE_BESS_A"):
            continue
        key=" / ".join(r[k] for k in ("mode_id","section_id","event_id"))
        add("新能源单回退出",r["mode_id"],r["section_id"],r["event_id"],"PF/S圆；静态事故后态",source,key,
            f'站级最高电压 {float(r["peak_station_pu"]):.5f} pu；剩余储能最大 {float(r["worst_bess_s_mva"]):.3f} MVA',
            "每台在运储能 S≤25.2 MVA",r["circle_status"])
    source="k4/faults.csv"
    for r in read(OUT/source):
        if r["section"]!="S006" or r["fault_bus"] not in ("NEW35","LOAD10_I") or r["stage"]!="sustained" or r["neg_strategy"]!="admittance_0.5":
            continue
        key=" / ".join(r[k] for k in ("section","fault_bus","fault","stage","neg_strategy"))
        add("纯储能孤岛故障","T4-M21",r["section"],r["fault_bus"]+" "+r["fault"],"K4三序/持续1.1 In/负序导纳0.5/PV闭锁",
            source,key,f'最小故障相电流 {float(r["ik_min_faulted_phase_ka"]):.5f} kA',
            "数值校核及相限流；保护灵敏度另校","故障电流研究值")
    source="interlock/ats_20261210_173606_312035/exports/ats_locked_rotor.csv"
    for r in read(OUT/source):
        if r["section"]!="S003":
            continue
        key=" / ".join(r[k] for k in ("section","prefault_mode","transfer_mode","outage","motor"))
        add("备自投电机堵转快照",r["prefault_mode"],r["section"],r["outage"]+" → "+r["transfer_mode"],"PF/冻结电容与分接头/堵转6 In",source,key,
            f'受电段 {float(r["receiving_vm_locked_pu"]):.4f} pu；母联 {float(r["native_switch_ka"]):.4f} kA',
            "起动电压0.85 pu；借用启动电流1.210 kA、需另核连续0.9 s",
            "电压高于0.85 pu，母联电流超过比较门槛；动作时长另查RMS")
    source="interlock/rms_summary.csv"
    for r in read(OUT/source):
        key=f'Ta={r["tag_s"]} s / torque exponent {r["torque_exponent"]}'
        add("备自投再加速RMS","T4-M19","S003","0.20 s分Ⅰ段进线，0.70 s合母联","PF原生RMS/两对极/估计额定1470 rpm",source,key,
            f'峰值 {float(r["max_current_postclose_ka"]):.3f} kA；连续越1.210 kA最长 {float(r["longest_pickup_s"]):.4f} s',
            "与典型装置0.9 s延时作逻辑比较",
            "未达到该延时" if float(r["duration_upper_s"])<0.9 else "需核对时间边界")
    for gap, close_time, table in (("0.70", "0.90", "mid_gap"), ("1.00", "1.20", "long_gap")):
        source = f"interlock/rms_summary_{table}.csv"
        for r in read(OUT/source):
            key = f'Ta={r["tag_s"]} s / torque exponent {r["torque_exponent"]} / gap {gap} s'
            assert r["right_censored"] == "True" and float(r["duration_lower_s"]) > 0.9
            add("备自投再加速RMS", "T4-M19", "S003", f"0.20 s分Ⅰ段进线，{close_time} s合母联",
                "PF原生RMS/两对极/估计额定1470 rpm", source, key,
                f'6 s末转速 {float(r["final_speed_pu"]):.3f} pu，母联 {float(r["final_current_ka"]):.3f} kA；连续越1.210 kA至少 {float(r["duration_lower_s"]):.4f} s',
                "与典型装置0.9 s延时作逻辑比较", "电机未恢复，连续越限已超过比较延时")
    assert len(rows)==44 and len(set((r["source_file"],r["source_key"]) for r in rows))==len(rows)
    assert all((OUT/r["source_file"]).is_file() for r in rows)
    with (OUT/"工况登记.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(len(rows))
if __name__=="__main__":
    main()
