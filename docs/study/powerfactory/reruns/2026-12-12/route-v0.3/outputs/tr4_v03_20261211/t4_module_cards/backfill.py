"""Update the single V0.3 register and preserve the previously issued review."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
SOURCE=ROOT/"docs/TR4-PF后续完整任务计划-v0.3.md"
NEW="../outputs/tr4_v03_20261211/t4_module_cards"

def patch(old,stat,card):
    lines=old.splitlines()
    num=stat["t1_points"]
    approve=[
    ("**18 项已逐行核对。","**18 项已逐行核对。15 项有条件销项，3 项结项后移交，整项正式签认 0 项。** T4 两张间隔卡已补第 7 步整定及第 8 步静态校验。[结项评审稿][print]摘录①至③，[模块卡证据][t4card]保留研究定值、失败工况和成立条件。"),
    ("- **2 号尚不能保证所有方式都选择性切清。**","- **2 号单 ES2 供Ⅱ段时，BC35 方向元件有单项窗口。** 1.5 In 下为 234.69–413.73 A，1.1 In 下为 234.69–303.40 A。旧下限把主变门槛直接乘 1.1，按同一故障下级临界动作时的实流复核仍待证。两小时电量对 2 号不适用。[三处判定复核][legacy]"),
    ("- **7 号仅剩 ES2 时，SOC 0.38","- **7 号的 44 个有效故障用例通过适用的动态判据，164 例证据不足。** 变频脱开复投保留为观察。有不中断要求的必保变频负荷，采购条件应包含低电压穿越。仅 ES2 且母联分位时，仍按实际供电路径判断Ⅱ段负荷失电。[旧波形重判][legacy]"),
    ("| 7　保护整定",f"| 7　保护整定 | T4 两张间隔卡已补 | [馈线、站间线整定][t4settings]使用 {num:,} 个 PF 原生短路点和 K4 不对称结果。相过流为重要 330 A、一般 770 A。35 kV 站间纵差采用 150 A、20% 制动研究值，方向后备 860 A | 全方式含站间线单相接地无统一窗口。弱馈、站端母差及跨主变 67 配合保留条件。2、7 号见[点名方案][legacy] |"),
    ("| 8　整定校验",f"| 8　整定校验 | T4 标准库继电器已回读 | [原生扫描和短路追踪][t4audit]中馈线相间出口并网 0.310 s、孤岛 0.210 s。站间相间 87L 两端出口 0.055 s，正常均另计 0.060 s 开断 | 两区定值按统一电流门槛切时间。拒动、失灵替代出口和 PCS 裕度按[逐故障证据][t4times]有条件判定。动态引用⑧、⑩ |"),
    ("**本轮执行范围**","**本轮执行范围**　以 [PR #20 保护输入][t4probe]和 PR #21 动态归档为起点，第 1–6 步沿用。T4 只补两张间隔卡整定、原生静态短路保护校验和适用包络。2、7 号只更新三处判定。"),
    ("**连续供电怎么判**","**连续供电怎么判**　必保 120 分钟仅用于并网方案非计划解列。按同一工况的设备状态和功率、电量核实际连续供电。7 号 E4 另按复压过流持续时间、末速、PCS 跳闸和起动压降判定，变频脱开复投作为观察。"),
    ("**范围冻结**","**范围冻结**　T4 仅两张间隔卡。上级及相邻保护只核配合。⑧、⑩为动态证据。接地热稳定和接入确认保留在王 4、张 2 原行。后续签认仍更新本表。"),
    ("| 楼2 ",f"| 楼2 | 多定值区 · 7–8 | T4 两区同门槛，馈线重要 330 A、一般 770 A，区 1/2 为 0.30/0.20 s。7 号研究值 270/370/410 A。2 号单源Ⅱ段 BC35 基准窗口 234.69–413.73 A | [T4 卡][t4card]、[D1][d1]、[点名复核][legacy] | T4 区 2 为失效默认研究逻辑，切区生效和驻留尚需装置证据。2 号同故障临界实流配合待证。 | 有条件销项 |"),
    ("| 楼3 ","| 楼3 | 构网限流与保护 · 6–8 | T4 原生短路追踪读回 60 ms 开断。孤岛一级后备最小名义 PCS 裕度 1.34 s。2 号双源 S1 时 1.31 s 为拒动叠加失灵预算。7 号 E4 44 个有效故障用例均通过适用判据 | [T4 时间链][t4times]、[⑩低穿][lvrt]、[旧波形重判][legacy] | T4 远跳、现场开断和 PCS 端低压持续须同工况证实。7 号 164 例证据不足。需不断电的变频设备将低穿列采购条件。 | 有条件销项 |"),
    ("| 王1 ","| 王1 | 双回分流 · 4–5、7–8 | T4 两回同阻抗时均分，S003/M20 单回转供 449.37 A，为额定 700 A 的 64.20%。站间Ⅰ回相间纵差通过已校范围 | [站间线][station]、[站间模块卡][t4card]、[图纸对照][draw] | 核实际开关位、单回检修和两端通信。双端 67 统一窗口未成立。 | 有条件销项 |"),
    ("| 王5 ","| 王5 | 负荷侧降压站 · 4–6、8 | T4 防并列联锁使旧校核超限由 12 降至 0。已补 M22、M23 一台主变退出后经母联的馈线校核。S003/M19 停电 0.50 s 后恢复，计中断 | [联锁与再加速][ats]、[T4 卡][t4card] | M22、M23 限先分退出主变低压进线，再合母联。核转供、开关实际状态及复电负荷。 | 有条件销项 |"),
    ("| 张3 ","| 张3 | 安全自动装置 · 4、7–8 | T4 两类间隔已有原生短路出口及开关动作。快切、备自投、解列、减载和失灵按实际供电路径逐级核 | [T4 原生校验][t4audit]、[WP4/5 §5][wp45]、[系统 RMS][sys] | 站端母差、远跳和 50BF 的外部出口及通讯应联调。16 项接口仍待签认。 | 有条件销项 |"),
    ("| 张5 ",f"| 张5 | 三序网络与整定 · 6–8 | T4 补 {num:,} 个 PF 点；岛内不对称采用 0.5 倍负序导纳的 K4。7 号 FX1 为 214–477 A。2 号 BC35 方向下限纠正为 234.69 A | [T4 整定][t4settings]、[原生校验][t4audit]、[D1][d1]、[BC35][legacy] | 馈线按 1 km 研究代理。10 kV 不接地约 13.13 A 是段总量。站间接地弱馈、CT 饱和和现场选线待证。 | 有条件销项 |"),
    ("| 楼4 ","| 楼4 | 运行特性与重要负荷 · 1、4–5、8 | 7 号仅 ES2 时 SOC 0.38 满足所核基准电量。7 号有效故障样本通过适用的 E4 判据，变频脱开复投是观察量。2 号两小时电量不适用 | [WP9-1][wp91]、[7 号电量][energy]、[点名复核][legacy] | 必保两小时限并网非计划解列。7 号母联分位Ⅱ段无电源，按保供范围另核。必保变频设备低穿能力纳入采购。 | 结项后 |"),
    ("3. **7 号研究门槛","3. **T4 两张间隔卡补齐第 7–8 步证据。** 10 kV 重要、一般馈线 330/770 A。35 kV 站间线相间纵差采用 150 A、20% 制动研究值。站间接地与两端 67 无统一窗口，弱馈需两端纵差或经验证的远跳。[T4 卡][t4card]"),
    ("4. **2 号不能用一组","4. **2 号 BC35 纠正躲负荷口径。** 单源Ⅱ段在 1.5 In 下为 234.69–413.73 A，在 1.1 In 下为 234.69–303.40 A。下级临界时的同期实流仍缺。双源故障段的本地电源联跳、失灵替代出口另需验证。[点名复核][legacy]、[E3 原时序][e3]"),
    ("5. **7 号单台起动","5. **7 号重判 44 个有效故障用例，164 例证据不足。** 复压和过流最长同时成立 0.2585 s，健全电机最低末速 0.9850 p.u.，PCS 未跳。0.5/1.0 MW 单台起动的 4 个有效样本达标。变频低穿列必保设备采购条件。[旧波形重判][legacy]"),
    ("8. **7 号基准电量足够","8. **7 号基准 SOC 0.38 对应两小时电量核算。** 可用 8.96 MWh，最不利需 8.81 MWh。2 号两小时电量不适用，必保两小时仅用于并网方案的非计划解列。[既有电量][energy]、[点名复核][legacy]"),
    ("**模型与覆盖。**","**模型与覆盖。** T4 馈线采用 1 km 研究代理。PF 孤岛不对称限流与 K4 不同。站间纵差短路追踪仅核所列试验，装置 CT 饱和、弱馈远跳、差动通道和失灵出口需要工程证据。单机 S 圆为条件参考，旧 PF 无功上限下的潮流异常保留。"),
    ("**保供与移交。**","**保供与移交。** 2 号两小时电量不适用。7 号动态和电量层使用不同负荷轨迹，变频脱开保留观察。必保两小时限并网非计划解列。楼 1、楼 4、孙 3 按原安排登记实际接收。"),
    ("[print]: ",f"[print]: <{NEW}/TR4-PF结项评审稿-T4第7至8步.pdf>"),
    ]
    for prefix,replacement in approve:
        ix=[i for i,line in enumerate(lines) if line.startswith(prefix)]
        if len(ix)==1:lines[ix[0]]=replacement
        elif replacement not in lines:raise ValueError(prefix)
    insert="4. **[T4 两张模块卡][t4card]已回填。** PF 原生静态校验和 K4 适用包络进入第 7–8 步。并网及孤岛按同组门槛、不同级差验证。"
    if insert not in lines:
        i=next(i for i,line in enumerate(lines) if line.startswith("3. **[E4 供电"))
        lines.insert(i+1,insert)
    additions={"t4probe":"probe_report.md","t4card":card,"t4settings":"T2_整定计算.md",
               "t4times":"time_chain.md","t4audit":"README.md","legacy":"2号7号判定复核.md"}
    for key,fname in additions.items():
        entry=f"[{key}]: <{NEW}/{fname}>"
        if entry not in lines:lines.append(entry)
    result="\n".join(lines).rstrip()+"\n"
    assert len(re.findall(r"^\| [楼王张孙]\d ",result,re.M))==18
    assert "425.18" not in result and "182 个" not in result
    return result

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--card",required=True)
    parser.add_argument("--apply",action="store_true")
    flags=parser.parse_args()
    summary=json.loads((HERE/"t4_verification_summary.json").read_text(encoding="utf-8-sig"))
    for path in (flags.card,"2号7号判定复核.md","README.md","T2_整定计算.md","time_chain.md"):
        assert (HERE/path).is_file(),path
    original=SOURCE.read_text(encoding="utf-8-sig")
    changed=patch(original,summary,flags.card)
    work=SOURCE if flags.apply else HERE/"v03_candidate.md"
    temporary=work.with_suffix(work.suffix+".tmp")
    temporary.write_text(changed,encoding="utf-8")
    temporary.replace(work)
    print("Register verified",hashlib.sha256(work.read_bytes()).hexdigest())
if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
