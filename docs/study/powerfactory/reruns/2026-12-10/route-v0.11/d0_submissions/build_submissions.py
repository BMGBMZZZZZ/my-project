"""将已核验的路线 v0.2 证据转成三份答复初稿与逐值出处。"""
import argparse
import csv
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    sys.path.insert(0, str(args.archive.resolve()))
    from verify_archive import Archive, PF_RUN, select_one

    archive = Archive(args.archive)
    archive.verify_manifest()
    trace = []

    def cite(report, path, key, name, raw, fmt):
        shown = format(float(raw), fmt) if fmt else str(raw)
        trace.append(dict(report=report, evidence_file=path, row_key=key,
                          field=name, raw_value=raw, displayed=shown))
        return f"{shown}（`{path}` · {key} · {name}）"

    def j(path, key, fmt=""):
        value = archive.data(path)
        for part in key.split("."):
            value = value[int(part)] if isinstance(value, list) else value[part]
        return cite(report, path, key, key.split(".")[-1], value, fmt)

    def c(path, field, fmt="", **conditions):
        value = select_one(archive.rows(path), **conditions)[field]
        key = "/".join(f"{k}={v}" for k, v in conditions.items())
        return cite(report, path, key, field, value, fmt)

    def write(name, content):
        (args.output / name).write_text(content, encoding="utf-8")

    report = "王 1"
    station = "station_lines/verification.json"
    write("王1_双回站间线分流.md", f"""# 王 1 · T4 双回站间线分流与单回转供

按模型采取的每回 {j(station, "rating_per_line_ka", ".2f")} kA 载流量，单回退出后最高负载率为 {j(station, "max_loading.loading_pct", ".2f")}%。

- 归档覆盖 {j(station, "n_cases")} 个原生潮流，其中双回基态 {j(station, "n_base")} 个，单回退运 {j(station, "n_single_outage")} 个。双回在运时，负荷站端最大有功差为 {j(station, "base_max_end1_asymmetry.P1_MW", ".3e")} MW。
- 最大转供为 S003 / T4-M20 / Ⅰ回退出、Ⅱ回在运。同一Ⅱ回的负荷站端电流由 {j(station, "same_line_base.I1_kA", ".5f")} kA 升至 {j(station, "max_loading.I1_kA", ".5f")} kA。原生逐端 P、Q、I 见 `station_lines/line_end_flows.csv` 的同断面同方式双回基态及 `OUT_LINE_STATION_I / LINE_STATION_II` 键。
- 载流量结论采用本轮电缆模型。实际电缆型号、敷设热限和开关实位由一次和运行专业核对。
""")

    report = "王 5"
    interlock = "interlock/verification.json"
    rms = "interlock/rms_summary.csv"
    rms_mid = "interlock/rms_summary_mid_gap.csv"
    rms_long = "interlock/rms_summary_long_gap.csv"
    worst = dict(tag_s="1.0", torque_exponent="0.0")
    write("王5_并网备自投联锁与再加速.md", f"""# 王 5 · T4 并网备自投联锁与再加速

备自投应先回读退出主变的低压进线分位，再许可母联合闸。归档短路筛查中，超过筛查值的母线键从 {j(interlock, "above_before")} 个降到 {j(interlock, "above_after")} 个。键来自 M22、M23 的事故组合，逐模式见 `interlock/by_mode.csv`。

- 在 {j(interlock, "ats_count")} 组并网备自投堵转快照中，母联电流为 {j(interlock, "ats_tie_current_ka.0", ".4f")} 至 {j(interlock, "ats_tie_current_ka.1", ".4f")} kA，均超过归档比较门槛（比较值及组数见 `interlock/verification.json` 的 `above_1p210_ka` 键）。
- S003 / T4-M19 并网正序 RMS，失电间隔用归档基准 `interlock/README.md` 的「王 5 的并网备自投 RMS 曲线」。恒转矩、较小惯量样本的母联峰值为 {c(rms, "max_current_postclose_ka", ".3f", **worst)} kA，最长连续拾取 {c(rms, "longest_pickup_s", ".3f", **worst)} s，末端转速 {c(rms, "final_speed_pu", ".3f", **worst)} p.u.。直接读取原生曲线见 `interlock/rms_20261210_180401_826203/exports/traces.csv`。
- 延长分合间隔的两组同转矩样本，仿真末端仍未复归，连续拾取时长下界分别为 {c(rms_mid, "duration_lower_s", ".4f", **worst)} s 和 {c(rms_long, "duration_lower_s", ".4f", **worst)} s。实际备自投反馈、运动负荷参数、装置复归和开断电流应按现场资料复核。
""")

    report = "张 5"
    s2 = "scheme2/fault_envelopes.csv"
    s7 = "scheme7/windows.csv"
    s2_key = dict(variant="drawing2_direct", bus="X1", fault="2ph")
    s7_key = dict(layout="drawing_5_2_7", relay="FX1", formula="F-3")
    s7_closed = dict(s7_key, state="I01_ES2")
    s7_open = dict(s7_key, state="Iopen_ES2")
    s2_native = dict(project="S2_Drawing2", fleet="blackstart", limit_pu="1.1", fault_bus="X1")
    s7_native = dict(project="S7_Drawing7", fleet="blackstart", limit_pu="1.1", fault_bus="X1")
    write("张5_两方案故障与整定窗口.md", f"""# 张 5 · 2 号和 7 号故障与整定窗口

按图接线的 PowerFactory 原生数据独立回验了三相故障。不对称故障及其窗口沿用 Python 三序单模型，保留故障点电流与继保安装处 CT 电流。

- 2 号正常孤岛，X1 两相故障点电流为 {c(s2, "min_ka", ".3f", **s2_key)} 至 {c(s2, "max_ka", ".3f", **s2_key)} kA，包络取已收敛样本。X1 三相纯储能原生对照为 {c(PF_RUN + "faults.csv", "ik_ka", ".4f", **s2_native)} kA。
- 7 号仅 ES2 供电时，FX1 的过流窗口母联合位为 {c(s7, "lower_A", ".1f", **s7_closed)} 至 {c(s7, "upper_A", ".1f", **s7_closed)} A。母联分位后上限为 {c(s7, "upper_A", ".1f", **s7_open)} A，低于沿用的负荷下限 {c(s7, "lower_A", ".1f", **s7_open)} A。合母联 X1 三相纯储能原生对照为 {c(PF_RUN + "faults.csv", "ik_ka", ".4f", **s7_native)} kA。
- S006 的 PowerFactory 不对称组合中有 {j("k4_pf/verification.json", "unbalanced_with_transient_nonconvergence")} 个瞬态迭代未收敛。两套工具的负序及总相电流限幅口径有差异，张 5 的不对称结果目前依赖单模型。详见 `k4_pf/README.md` 的「不对称故障和负序模型」。
""")
    with (args.output / "d0_trace.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(trace[0]))
        writer.writeheader()
        writer.writerows(trace)
    print(f"D0 verified evidence references: {len(trace)}")


if __name__ == "__main__":
    main()
