"""Index selected engineering-drawing cases without mixing them with the T4 register."""
import csv
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def main():
    entries=[]
    def add(scheme,mode,topology,disturbance,source,query,fields,criterion):
        with (ROOT/source).open(encoding="utf-8-sig",newline="") as f:
            found=[r for r in csv.DictReader(f) if all(r.get(k)==v for k,v in query.items())]
        assert len(found)==1,(source,query)
        row=found[0]
        entries.append(dict(工况=f"D{scheme}-{len(entries)+1:03d}",图号=f"5.2-{scheme}",研究方式=mode,
            开关与电源条件=topology,试验=disturbance,结果=" / ".join(f"{name}={row[name]}" for name in fields),
            判读依据=criterion,数据文件=source,行键=" / ".join(f"{k}={v}" for k,v in query.items())))
    for scheme,project,label,topo,loc in [
        (2,"S2_Drawing2","blackstart","BC35合，BC10分，ES2与ES4","X1"),
        (2,"S2_Drawing2_Split","blackstart","两级母联均分，ES2与ES4","X2"),
        (2,"S2_Drawing2_Split","single_ess2_sensitivity","两级母联均分，仅ES2","X1"),
        (7,"S7_Drawing7","blackstart","PCC分，BC10合，仅ES2","X1"),
        (7,"S7_Drawing7","all_ess","PCC分，BC10合，ES1与ES2","X2"),
        (7,"S7_Drawing7_Split","blackstart","PCC分，BC10分，仅ES2","X1"),
    ]:
        add(scheme,"PF纯储能",topo,"三相金属性故障",
            "schemes_pf/run_20261210_193331_959568/faults.csv",
            dict(project=project,fleet=label,limit_pu="1.1",fault_bus=loc),
            ["ik_ka","right_energized"],"初始对称电流与Ⅱ段带电状态")
    for typ in ["3ph","2ph","2phg","1ph"]:
        add(2,"I01","纯离网，BC35合，BC10分，15个源侧参数样本","X1末端"+typ,
            "scheme2/fault_envelopes.csv",dict(variant="drawing2_direct",bus="X1",fault=typ),
            ["min_ka","max_ka","solved","samples"],"收敛样本范围")
        add(7,"I01_ES2","PCC分，BC10合，GS1投，仅ES2","X1末端"+typ,
            "scheme7/faults.csv",dict(layout="drawing_5_2_7",state="I01_ES2",sample="sustained_y2",fault_bus="X1",fault_type=typ),
            ["ik_ka","three_i0_A","converged"],"金属性故障，1.1 In限流和负序导纳假设")
    for ms,relay in [("MS-01","FX1"),("MS-02","ESS2"),("MS-06","LF1"),("MS-07","BC10")]:
        add(7,ms,"BC10合，依用例切换PCC或储能组合","本端CT交叉代入",
            "mode_checks/s7_mismatch.csv",dict(ms=ms,relay=relay),
            ["from_state","to_state","candidate_a","valid_in_design","i_min_measured_a","k_sen"],
            "越过候选值、Ksen≥1.5及来源区有效性分别判断")
    with (ROOT/"两方案工况登记.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(entries[0]))
        w.writeheader()
        w.writerows(entries)
    assert len(entries)==18


if __name__=="__main__":
    main()
