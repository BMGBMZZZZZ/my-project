"""用 Y0001 的 PCC 原生逐时数据复算功率分布与逆功率测量边界。"""
import argparse
import csv
import math
from pathlib import Path
from statistics import median


def write(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("annual", type=Path)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    with args.annual.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if [int(row["hour"]) for row in rows] != list(range(8760)):
        raise ValueError("Y0001 小时键不完整")
    readings = [(float(row["pcc_p_mw"]), float(row["pcc_q_mvar"]), row["hour"]) for row in rows]
    if any(not math.isfinite(p) or not math.isfinite(q) for p, q, _ in readings):
        raise ValueError("PCC 量测存在非有限值")
    reverse = [p for p, _, _ in readings if p < 0]
    low = [p for p, _, _ in readings if 0 < p < 0.1]
    zero = sum(p == 0 for p, _, _ in readings)
    data = []
    for lo, hi in ((-math.inf, 0), (0, 0.1), (0.1, 0.5), (0.5, 1), (1, 5), (5, math.inf)):
        band = [(p, q) for p, q, _ in readings if lo <= p < hi]
        data.append(dict(p_from_mw=lo, p_to_mw=hi, hours=len(band),
                         max_abs_q_mvar=max((abs(q) for _, q in band), default="")))
    write(args.output / "pcc_distribution.csv", data)
    minimum_p, _, minimum_hour = min(readings)
    peak_p, _, peak_hour = max(readings)
    low_q = max(abs(q) for p, q, _ in readings if 0 <= p < 0.1)
    annual_q = max(abs(q) for _, q, _ in readings)
    control_deadband_mw = 0.05
    scenarios = []
    for current, gain, degrees in ((400, 0.01, 0.5), (800, 0.02, 1.0), (1200, 0.03, 2.0)):
        s_ref = math.sqrt(3) * 35 * current / 1000
        delta = math.radians(degrees)
        power = control_deadband_mw
        for name, q_bound in (("PCC进口低于0.1MW", low_q), ("全年无功包络", annual_q)):
            error = (gain * power + (1 + gain) * (
                power * (1 - math.cos(delta)) + q_bound * math.sin(delta)) + 0.002 * s_ref)
            minimum_pickup = power + error
            scenarios.append(dict(q_case=name, ct_primary_a=current, vt_primary_kv=35,
                                  s_ref_mva=s_ref, gain_error=gain, phase_error_deg=degrees,
                                  instrument_error_fraction=0.002, q_bound_mvar=q_bound,
                                  assumed_reverse_control_band_mw=power, measurement_error_mw=error,
                                  strict_pickup_floor_mw=minimum_pickup, at_1pct_mw=0.01*s_ref,
                                  at_2pct_mw=0.02*s_ref, one_pct_above_floor=0.01*s_ref > minimum_pickup,
                                  two_pct_above_floor=0.02*s_ref > minimum_pickup))
    write(args.output / "pickup_sensitivity.csv", scenarios)
    typical = scenarios[3]
    report = f"""# 王 3 · PCC 逆功率论证

Y0001 的 {len(readings):,} 个整点中，PCC 有功反送 {len(reverse)} 小时。进口在 0 和 0.1 MW 之间的有 {len(low):,} 小时（{len(low)/len(readings):.1%}），恰为零 {zero} 小时。最小进口 {minimum_p:.6f} MW（hour={minimum_hour}），最大 {peak_p:.3f} MW（hour={peak_hour}），中位数 {median(p for p, _, _ in readings):.3f} MW。功率方向约定为从电网取电为正，数据取 PR #20 的 qcircle/annual_comparison.csv 中 pcc_p_mw 与 pcc_q_mvar。 [逐档统计](pcc_distribution.csv)

## 门槛与测量误差

**逆功率拾取幅值 > 控制允许反送死区 + 最不利有功测量误差**。靠近零有功时，CT/PT 总相位误差 δ 会把约 |Q|sinδ 折入有功读数，还需计入幅值误差和装置绝对误差。低进口组最大 |Q| 为 {low_q:.4f} Mvar，全年最大为 {annual_q:.4f} Mvar。若需保证检出幅值为 R 的最小异常反送，还须满足 **拾取幅值 < R − 对应测量误差**。两侧都满足才形成窗口。

例如按 35 kV、800 A CT 基准、总增益误差 2%、总相位误差 1°、装置绝对误差为基准功率的 0.2%、允许反送死区 0.05 MW 的研究假设，全年无功包络下拾取下界为 {typical["strict_pickup_floor_mw"]:.3f} MW。基准功率的 1% 和 2% 分别为 {typical["at_1pct_mw"]:.3f} 和 {typical["at_2pct_mw"]:.3f} MW。应使用实际 CT/PT 低电流误差、负担、装置单位和最低测量电流重新核算。 [误差敏感性](pickup_sensitivity.csv)

## 延时与控制配合

连续越过拾取门槛后启动延时。延时的下界取 PCS 功率恢复与方向测量滤波的最慢持续越限，加装置计时裕量。延时上界取允许持续反送或并列的时间，扣除跳闸出口和断路器开断时间。可用 1.5、2.0、3.0 s 作二次注入敏感性候选，记录正常调节、接近零功率、CT 极性及真实反送时的计时与复归。整点数据支持分布和门槛筛查，秒级延时需要动态或注入证据。

装置可设范围示例见 ABB REG630 产品指南的 DOPPDPR 表。项目装置参数待选型确认。 [ABB 产品指南](https://library.e.abb.com/public/6dc60344748f4d33a1a99098944f4395/REG630_pg_757583_ENc.pdf)
"""
    (args.output / "王3_PCC逆功率论证.md").write_text(report, encoding="utf-8")
    print(f"D5: {len(readings)} hours, {len(reverse)} reverse, {len(low)} low import")


if __name__ == "__main__":
    main()
