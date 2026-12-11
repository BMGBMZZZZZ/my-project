# TR4-PF · B1 最大进口解列频偏复验

原 T4-M19／H7674 最大进口断面在独立 PowerFactory 2024 工作库复跑。B1 的功频下垂由 4% 改为 **2.5%**，最大频偏从同一步长 A1 基准的 **0.366695 Hz** 降至 **0.237658 Hz**，降幅 **35.19%**。原断面、约 22.546 MW 初始进口、0.5 s PCC 开断、设备初始调度及 B1 的 H=2 s、10 ms 有功滤波均保留。 [解列对照](t4/README.md)

| 复核 | 原定验收口径 | 原生结果入口 |
| --- | --- | --- |
| 最大进口非计划解列 | 相对 A1 最大频偏降低至少 30%，并保持原电压与频率条件 | [逐例对照](t4/unplanned_frequency_comparison.csv) · [波形图](t4/unplanned_frequency_comparison.png) |
| T4 四机三相故障 | 0.26 s／0.66 s、故障期间约 1.5 In、切除后电压频率共同恢复、PCS 不跳 | 三条通过，最高站压 1.00045 p.u.，联合恢复约 25–26 ms。 [故障回归表](regression_summary.csv) |
| 7 号单源故障 | 原保护时长、复压过流保持小于 0.4 s、留运电机末速 ≥0.90 p.u.、PCS 不跳 | 九条通过，健全电机最低末速 0.98756 p.u.，最长复压过流 0.270 s。 [九条 B1 原生记录](s7/mp0p025/native.json) |
| B1 单机 1.5 s 零电压 | 原限流平台、PCS 不跳，切除后频率、有功和功角共同恢复 | 两条通过，联合恢复约 2.082 s。原 4% 归档约 3.884 s。 [D3 两步长复验](d3/d3_metrics.json) |

本次整定适用于原生 RMS 研究。2.5% 下垂进入设备仍需核对实际可设范围及多机调度。7 号回归保留了已验证的机械卸载与原转矩分级复载。 [上一轮故障闭环](../route-v0.11-fault-closure/README.md) · [工程假设登记](../../../ASSUMPTIONS_PF.md)

## 归档校验

~~~powershell
python -I -B .\verify_archive.py
~~~

[校验程序](verify_archive.py) · [SHA-256 清单](manifest.json)
