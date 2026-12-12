"""Join archived Scheme 7 static screens and independent PF RMS evidence."""
import csv
from collections import Counter
from pathlib import Path


HERE = Path(__file__).resolve().parent
OUTPUTS = HERE.parents[1]
D1 = OUTPUTS / (
    "tr4_archive/TR4-PF-v0.11-2026-12-11/docs/study/powerfactory/reruns/"
    "2026-12-10/route-v0.11/d1_vcoc_s7"
)
E4 = OUTPUTS / "tr4_v03_20261211/e4_s7_reaccel/native_cases.csv"

STATE = {
    "G01": ("并网", "合", "公网与并网样本光储", "Ⅰ、Ⅱ段"),
    "I01_PV_2ESS": ("孤岛", "合", "双光伏和双储能", "Ⅰ、Ⅱ段"),
    "I01_2ESS": ("孤岛", "合", "双储能", "Ⅰ、Ⅱ段"),
    "I01_ES2": ("孤岛", "合", "仅ES2", "Ⅰ、Ⅱ段"),
    "Iopen_2ESS": ("孤岛", "分", "双储能均在Ⅰ段", "Ⅰ段，Ⅱ段无源"),
    "Iopen_ES2": ("孤岛", "分", "仅ES2在Ⅰ段", "Ⅰ段，Ⅱ段无源"),
    "Iclosed_DG1_2ESS": ("孤岛", "合", "双储能和DG1", "Ⅰ、Ⅱ段"),
    "Iclosed_DG2_2ESS": ("孤岛", "合", "双储能和DG2", "Ⅰ、Ⅱ段"),
}


NATIVE_RMS = {
    "FX1": "X1 主保护，保护退出对照",
    "LF1": "X1 近后备与复归",
    "LF2": "F2 主保护，保护退出对照",
    "BC10": "F2 后备与复归",
}


def read_table(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def write_table(path, records):
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, records[0].keys())
        writer.writeheader()
        writer.writerows(records)


def main():
    e4 = read_table(E4)
    refined = read_table(HERE / "s7_step_refinement.csv")
    counts = Counter((row["state"], row["quality"] == "有效") for row in e4)
    assert sum(counts.values()) == 208 and sum(n for k, n in counts.items() if k[1]) == 44
    confirmed = Counter(
        (row["state"], row["parent_case"]) for row in refined
        if row["original_quality"] != "有效" and row["quality"] == "有效"
        and row["gate"] == "符合原 E4 故障判据"
    )
    output = []
    for tag, limit in (("k15", 1.5), ("k11", 1.1)):
        settings = read_table(D1 / f"settings_{tag}.csv")
        for state, (mode, bus_tie, supply, area) in STATE.items():
            for kind in ("grid",) if mode == "并网" else ("y2", "suppressed"):
                group = [r for r in settings if r["state"] == state and r["family"] == kind]
                assert group and len({r["relay"] for r in group}) == len(group)
                names = {r["relay"]: r for r in group}
                dynamic = kind == "y2" and limit == 1.5
                for relay, row in names.items():
                    output.append({
                        "方式": state,
                        "并孤网": mode,
                        "BC10状态": bus_tie,
                        "电源": supply,
                        "带电范围": area,
                        "PCS对照档_In": limit,
                        "D1三序口径": kind,
                        "保护": relay,
                        "使用定值_A": row["pickup_a"],
                        "端部故障主保护灵敏系数": row["main_sensitivity"],
                        "BC10远后备灵敏系数": row["bc10_remote_sensitivity"],
                        "D1已收敛相间样本定值检查": row["adequate_from_solved_samples"],
                        "该行区末未收敛点": row["unresolved_end_phase"],
                        "该行区外未收敛点": row["unresolved_external_phase"],
                        "真继电器三相闭环": (
                            NATIVE_RMS.get(relay, "无记录") if dynamic and state == "I01_ES2" else "无记录"
                        ),
                        "真继电器不对称闭环": "无完整通过证据",
                        "1.1_In原生补算_方式级": (
                            "X1和F2的代表三相、两相与接地，另见原生补算"
                            if limit == 1.1 and state == "I01_ES2" else ""
                        ),
                        "E4旧有效点_方式级": counts[state, True] if dynamic and counts[state, True] else "",
                        "E4旧无效点_方式级": counts[state, False] if dynamic and counts[state, False] else "",
                        "E4同物理量两步长新增可判读_方式级": (
                            sum(n >= 2 for (mode_ref, _), n in confirmed.items() if mode_ref == state)
                            if dynamic and counts[state, False] else ""
                        ),
                        "D1源表": f"settings_{tag}.csv",
                    })
    write_table(HERE / "s7_coverage.csv", output)


if __name__ == "__main__":
    main()
