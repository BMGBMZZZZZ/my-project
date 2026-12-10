# TR4 T4 包 0 固定注入潮流验证

2026-12-10，PowerFactory 2024（24.0.2）在第 2 步已验收工作库的独立副本中完成 11 个参考工况的正序交流潮流。首轮和正式复跑分别从独立工作库副本完成 11/11 工况，两轮的四张 PF 导出表和四张仓库虚拟环境对照表均逐字节相同，文件 SHA-256 已核对。四张对照表共 627 个键，全部在两侧唯一匹配。首轮最大的电源无功差为 −0.000389715 Mvar，出现在 S009 的矿区外网。对该工况复查录入并收紧求解容差后，同一电源的无功差降至 −0.0000000822 Mvar。用户确认上述固定注入结果后，已完成包 1 五个运行方式的核对。[运行验收记录](verification/pkg0/acceptance.json) · [逐指标最大差异](verification/pkg0/maxima.csv)

## 实算工况和原生状态

工程和电网均为 `TR4_T4`，算例为 `TR4_T4_base`。在临时场景 `Pkg0_Fixed_Injection` 中逐工况设置开关、停运对象、分接位置、电容级数、负荷和电源。下表各行的 `ComLdf.Execute()` 均返回 0，`IsLdfValid()` 均为真。潮流命令对自动调档、自动补偿、无功限值和温度修正均取 0，有功不作二次分配。1366 个工况输入逐项回读，并在各工况结束时恢复和复读。原始工作库文件摘要一致，临时场景和 Engine 进程已释放。[逐工况证据](verification/pkg0/acceptance.json)

| 断面 | 外网可用性 | 事件 | 方式 | 牛顿迭代次数 |
| --- | --- | --- | --- | ---: |
| S001 | BOTH | BUSFAULT_BUS_LOAD_35_I | T4-M23 | 3 |
| S001 | BOTH | BUSFAULT_BUS_LOAD_35_II | T4-M22 | 3 |
| S001 | NEW_ONLY | OUT_TR_MAIN_I | T4-M23 | 3 |
| S001 | NONE | NONE | T4-M21 | 3 |
| S002 | BOTH | BUSFAULT_BUS_NEW_35_I | T4-M19 | 3 |
| S002 | NONE | BUSFAULT_BUS_LOAD_10_II | T4-M21 | 4 |
| S002 | NONE | BUSFAULT_BUS_LOAD_35_II | T4-M21 | 4 |
| S004 | NONE | NONE | T4-M21 | 3 |
| S009 | BOTH | NONE | T4-M19 | 2 |
| S012 | NEW_ONLY | NONE | T4-M20 | 2 |
| S036 | NONE | NONE | T4-M21 | 3 |

两个 S002 事故后潮流共出现三条原生警告。新能源 35 kV I 段故障时，PF 报告 `ZIG_I` 和 `CAP_NEW_I` 所连终端与计算无关。负荷 10 kV II 段故障时，`CAP_LOAD_II` 收到同类警告。三台设备均接在各自工况退出的母线上。新能源 35 kV I 段故障时，四台箱变 `TR_BESS_A/B`、`TR_PV_A/B` 保持在运标志，原生带电状态均为 0。负荷 35 kV II 段故障的离网工况由 PF 报告分成两个电气区域，交接值在各自岛内指定 `BESS_A` 和 `GEN_B` 为参考源。[工况清单](../results/pf_handover/T4/reference/cells.csv) · [原生记录摘要](verification/pkg0/acceptance.json)

## 首轮对照

仓库虚拟环境运行 `python -m perunit_study pf-compare`。按每个指标的绝对差取最大项，下表保留符号，方向为 PF 减引擎。相同绝对值的对象全部计入。负载率按百分点表示。表内 S009 对应上表矿区外网供电工况，S036 为离网正常工况，S002 均指负荷 10 kV II 段故障的 T4-M21 工况。[四张逐行对照表](../../study/results/pf_compare/T4/) · [最大项全精度数据和完整工况标识](verification/pkg0/maxima.csv)

| 对照表 | 指标 | 工况与对象 | 引擎 | PF | PF − 引擎 |
| --- | --- | --- | ---: | ---: | ---: |
| pkg0_bus | 电压幅值（p.u.） | S009 · BUS_LOAD_10_II | 1.00971248 | 1.00971307680 | +5.96800×10⁻⁷ |
| pkg0_bus | 相角（°） | S002 · BUS_PV_A_LV、BUS_PV_B_LV、BUS_PV_C_LV、BUS_PV_D_LV 并列 | 33.9833148 | 33.9833122697 | −2.53029×10⁻⁶ |
| pkg0_bus | 线电压（kV） | S036 · BUS_LOAD_35_II | 34.9715495 | 34.9715609406 | +1.14406×10⁻⁵ |
| pkg0_branch | 首端 P（MW） | S009 · TR_MAIN_II | 9.01271159 | 9.01270334033 | −8.24967×10⁻⁶ |
| pkg0_branch | 首端 Q（Mvar） | S009 · TR_MAIN_II | 5.19065087 | 5.19044774807 | −2.03122×10⁻⁴ |
| pkg0_branch | 末端 P（MW） | S009 · TR_MAIN_II | −9 | −8.99999202020 | +7.97980×10⁻⁶ |
| pkg0_branch | 末端 Q（Mvar） | S009 · TR_MAIN_II | −4.88242035 | −4.88222364484 | +1.96705×10⁻⁴ |
| pkg0_branch | 首端电流（kA） | S009 · TR_MAIN_II | 0.171564888 | 0.171563097480 | −1.79052×10⁻⁶ |
| pkg0_branch | 末端电流（kA） | S009 · TR_MAIN_II | 0.585465179 | 0.585459069926 | −6.10907×10⁻⁶ |
| pkg0_branch | 负载率（%） | S009 · TR_MAIN_II | 41.6022743 | 41.6018402155 | −4.34085×10⁻⁴ 个百分点 |
| pkg0_branch | 有功损耗（MW） | S009 · TR_MAIN_II | 0.0127115854 | 0.012711320125 | −2.65275×10⁻⁷ |
| pkg0_source | P（MW） | S009 · GRID_35_MINE | 18.0227669 | 18.0227514586 | −1.54414×10⁻⁵ |
| pkg0_source | Q（Mvar） | S009 · GRID_35_MINE | 4.3363486 | 4.33595888550 | −3.89715×10⁻⁴ |
| pkg0_summary | 全网支路有功损耗（MW） | S002 · 全网 | 1.51906491 | 1.51906459329 | −3.16711×10⁻⁷ |

`pkg0_summary.converged` 在 PF 原始导出的 11 行均为 1，`pf-compare` 对该表比较的数值字段为 `loss_mw`。算例没有约定工程验收容差。[汇总对照](../../study/results/pf_compare/T4/pkg0_summary.csv)

## NA 和停运对象

| 对照表 | 匹配行数 | 每项指标双方有数 | 双方 NA | 仅 PF 为 NA |
| --- | ---: | ---: | ---: | ---: |
| 母线 | 264 | 235 | 29 | 0 |
| 支路 | 220 | 203 | 16 | 1 |
| 电源 | 132 | 64 | 0 | 68 |
| 汇总 | 11 | 11 | 0 | 0 |

29 行母线均失电。支路在停运或失电时，PF 导出 NA。其中 S001、NEW_ONLY、OUT_TR_MAIN_I、T4-M23 的 `TR_MAIN_I` 在参考表中 `in_service=0`、`carries=1`，八项结果为 0，PF 保留停运状态下的 NA。68 行停运电源的参考 P/Q 均填 0，PF 也保留 NA。上述记录仍参与键匹配，逐指标最大值只从双方均有数的行计算。[缺值逐项清单](verification/pkg0/missing_values.csv) · [对照键数](verification/pkg0/key_counts.csv)

## 最大差异的录入核查与复算

S009 的 `TR_MAIN_II` 铭牌及 PF 类型回读均为 35/10 kV、25 MVA、Yd11、短路电压 7.5%、铜损约 77.2602921 kW。本工况高压侧分接 −1 档，10 kV 母联分闸，`CAP_LOAD_II` 投入级数为 0。两台柴油机停运，`GRID_35_MINE` 为参考源。线路电阻按交接值固定，`iopt_tem=0`。线路充电电容按交接的 50 Hz 电纳换算。用端口功率和电流交叉核查了 10 条线路和 10 台变压器。取 `TR_MAIN_II` 电流最大的共同工况，PF 和引擎均反算出低压侧串联阻抗约 0.01236165 + j0.29974521 Ω，与铭牌换算相符。[建网参数回读](verification/step2/parameter_readback.csv) · [20 条支路阻抗反算](verification/pkg0/highest_measured_current_per_branch.csv)

在 S009，`MOTOR_II` 的 P/Q 给定为 2.45 MW、1.71011052 Mvar，首轮端口实测为 2.450032699 MW、1.710076189 Mvar。把 `BUS_LOAD_10_II` 的三项实际负荷与主变低压端相加，得 +0.00004075024 MW、+0.00016230044 Mvar。参考表的对应节点无功残差约为 −3×10⁻⁹ Mvar。三项负荷合计无功比参考低约 0.000034405 Mvar，与节点残差一起解释了主变低压端 +0.000196705 Mvar 的差异。[负荷参考值](../results/pf_handover/T4/reference/load.csv) · [各节点功率平衡](verification/pkg0/terminal_power_balances.csv)

用另一份工作库副本重算 S009，保持设备参数和工况给定相同，仅将 `errlf`、`allowedBusErrMv`、`allowedBusErrLv` 和 `erreq` 四项容差各缩小 1000 倍，约从 1 kVA、1 kVA、0.01 kVA、0.1% 改为 0.001 kVA、0.001 kVA、0.00001 kVA、0.0001%。牛顿迭代从 2 次增至 3 次，`BUS_LOAD_10_II` 无功残差降至 +9.74×10⁻¹¹ Mvar，有功残差为 −1.12×10⁻⁸ MW。复算结束后已逐项恢复四个容差。[精度设置与复算读数](verification/pkg0/acceptance.json) · [收紧容差后的节点平衡](verification/pkg0/s009_tighter_terminal_balances.csv)

| S009 同一测点 | 首轮差 | 收紧容差后差 |
| --- | ---: | ---: |
| GRID_35_MINE 无功（Mvar） | −3.89715×10⁻⁴ | −8.21652×10⁻⁸ |
| TR_MAIN_II 高压端无功（Mvar） | −2.03122×10⁻⁴ | −2.76310×10⁻⁸ |
| TR_MAIN_II 低压端无功（Mvar） | +1.96705×10⁻⁴ | +4.86804×10⁻⁸ |
| TR_MAIN_II 负载率（百分点） | −4.34085×10⁻⁴ | +3.78143×10⁻⁷ |

复算显示，S009 的主要差异随潮流求解容差收紧而缩小。正式四张表及其最大差异均保留原始求解设置下的 11 个工况，包括 S009。[正式结果全部最大项](verification/pkg0/maxima.csv)

旧版 `pf-compare` 在 `COMPARE.md` 前言及 `compare.json.not_run_in_pf` 固定写入“未在 PowerFactory 中运行过”。该标签取自比较器源码中的常量。实算状态可由本次运行的命令返回码、有效性、原生收敛消息和逐工况回读核实。[命令运行证据](verification/pkg0/acceptance.json) · [旧版比较器源码](../../../python/perunit_study/pf/compare.py)
