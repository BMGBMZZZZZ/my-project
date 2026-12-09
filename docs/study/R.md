# R 报告：结果再利用（R1–R5）

> 中间成果，Markdown。数字全部取自 [results/r/](results/r/)，由 `python -m perunit_study r` 在 E3、E4、E5 的结果上生成。
> 依据：框架正文 v1.6（提交 `fb9e190`）；配置版本 1.6-R（提交 `aac0af2`，快照 SHA-256 `b097831921e4…`）；cases `7777b9c`；typical-operation-section `538d1bd`。取值登记见 [ASSUMPTIONS.md](ASSUMPTIONS.md) 第 16 节。
> **R 段只读已有结果：不解潮流、不算短路，不改判据、阈值和排序规则。存活矩阵（E3）、排序和判据表（E4）没有改动。** 框架正文 v1.6 没有 R 段的文字，口径由项目负责人 2026-12-09 给定或确认。

## 1 结论

| 项 | 结果 |
| --- | --- |
| R1 包络的分辨率 | **不是逐对象的值。** 已存结果每格只留全网最严值，短路扫描只留各电压等级的最严母线。每个对象拿到的是它所在电压等级的极值（偏安全的界）；只有线路和主变有负荷电流 |
| R1 最严苛的对象 | 10 kV 各对象：最大 Ik″ 30.47 kA，为额定 31.5 kA 的 96.7%（T2、T4，新能源站 35 kV Ⅰ段母线故障后）。其中 T2、T4 的两台主变低压侧在事故后自身负荷电流到额定的 101.6%～101.7%（事故后按 130% 判，通过） |
| R2 首要失效原因 | 四套拓扑都是**闭锁**（并网时分列运行，SPLIT_WHEN_GRID_CONNECTED），占不通过格子的 66%～89%；其次是 10 kV 短路电流超 31.5 kA（BUS_LOAD_10_I），再次是电源容量 |
| R2 杠杆（复用 E5 的九项） | 额定短路电流 40 kA、外网只按 711.2 MVA 各挽回 504 / 672 / 504 / 672 格（T1–T4），但覆盖率、暴露时长、排序都不变：这些格子所在的场景本来就有别的方式覆盖 |
| R3 过流保护不成立的对象数 | 并网 **0**，离网 **0**（四套拓扑，门槛 1.5）。最低比值并网 3.93、离网 3.44。**只有线路和主变共 14 个对象算得出比值**，其余对象没有负荷电流数据 |
| R4 无合法切换路径的方式对 | **0 / 3**（T4：M19、M24、M20）。每对方式的最短序列长度等于相差的开关数 |
| R5 年损耗电量 | 四套拓扑相同：Y0001 **1197.9 MWh**，Y0010 **1147.4 MWh**。无事故时四套拓扑的基准方式是同一张电气网络，网损不区分拓扑 |

三点需要你知道的局限：

1. R3 的“成立”很弱。比值用的是电压源的最小短路电流对**负荷电流**，没有考虑保护定值要躲过什么、也没有考虑延时。框架正文第 13 条已经写明离网 35 kV 的 Ik min 只有 1.86 kA、过流原理不够，这个判断不因本预筛而改变。
2. R3 末端按你的选择取所在母线，对线路和主变偏乐观。
3. R5 的并网潮流里外网是理想电压源，损耗不含上级电网；离网断面权重为 0，不进年值。

## 2 R1 间隔包络

### 2.1 对象与口径

- 数据里没有间隔定义（`network.json` 没有间隔表）。对象取“每个开关所连的支路或馈线元件”：T1–T4 各 29 / 30 / 30 / 31 个，其中母联和 PCC 开关本身算一个对象。没有自行划分间隔。
- 两档范围分别输出：全部通过的格子；只含最少方式集的通过格子。不通过的格子不计入。
- 每个极值都带出处，写作 `场景@方式`，场景 = 断面｜外网状态｜事故。
- 各列的含义：

| 列 | 取法 | 性质 |
| --- | --- | --- |
| `i_load_max_ka` | 通过格子里同类设备（线路或变压器）的最大负载率 × 本对象额定电流 | 上界。同类里最重的可能是别的设备 |
| `i_load_as_worst_element_ka` | 本对象被记为“最严设备”的那些格子里，它自己的负载率 × 额定电流 | 本对象的实际值，但只覆盖它是最严设备的格子 |
| `ik_max_ka` | 通过格子对应的“事故 × 方式”下，本电压等级的最大 Ik″ | 上界（最严母线的值） |
| `ik_min_grid_ka`、`ik_min_island_ka` | 同上，取本电压等级只计电压源的最小 Ik″，并网、离网分列；旁列该工况的变流器 Σk·In | 下界（最弱母线的值） |
| `vm_min_pu`、`vm_max_pu` | 通过格子里场站主母线（35 kV 和 10 kV 一起）的最低、最高电压 | 对任一场站母线都是界 |

- 额定电流：线路取 `max_i_ka` × 并列回数；主变取 Sn /（√3·该侧额定电压），25 MVA 主变 35 kV 侧 0.412 kA、10 kV 侧 1.443 kA。负荷、电动机、电容器、柴发、接地变、母联、PCC 在数据里没有额定电流，也没有逐元件电流，负荷电流一栏为空并注明。
- 明细里的负载率只有一位小数，所以 `i_load_as_worst_element_ka` 比 `i_load_max_ka` 略大万分之几属于舍入。

### 2.2 各电压等级的包络

Ik 单位 kA，电压单位 p.u.；括号位置是出处。

| 拓扑 | 范围 | kV | 通过格子数 | 最大 Ik″ | 最小 Ik″（并网） | 最小 Ik″（离网） | 最低电压 | 最高电压 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| T1 | 全部通过 | 35 | 5364 | 21.97 `S001｜BOTH｜NONE@T1-M01` | 9.46 `S001｜BOTH｜OUT_LINE_STATION_I@T1-M01` | 1.86 `S001｜BOTH｜OUT_LINE_STATION_I@T1-M03` | 0.9867 `S012｜BOTH｜OUT_TR_MAIN_I@T1-M04` | 1.0137 `S001｜BOTH｜OUT_TR_MAIN_I@T1-M04` |
| T1 | 全部通过 | 10 | 5364 | 29.79 `S001｜BOTH｜OUT_TR_MAIN_I@T1-M06` | 12.83 `S001｜BOTH｜OUT_LINE_STATION_I@T1-M02` | 4.99 `S001｜BOTH｜NONE@T1-M03` | 0.9867 `S012｜BOTH｜OUT_TR_MAIN_I@T1-M04` | 1.0137 `S001｜BOTH｜OUT_TR_MAIN_I@T1-M04` |
| T1 | 最少方式集 | 35 | 2768 | 21.97 `S001｜BOTH｜NONE@T1-M01` | 9.46 `S001｜BOTH｜OUT_LINE_STATION_I@T1-M01` | 1.87 `S001｜BOTH｜OUT_TR_MAIN_I@T1-M06` | 0.9871 `S032｜BOTH｜OUT_LINE_STATION_I@T1-M06` | 1.0131 `S021｜BOTH｜OUT_TR_MAIN_I@T1-M06` |
| T1 | 最少方式集 | 10 | 2768 | 29.79 `S001｜BOTH｜OUT_TR_MAIN_I@T1-M06` | 12.83 `S001｜BOTH｜OUT_LINE_STATION_I@T1-M02` | 10.38 `S001｜BOTH｜NONE@T1-M06` | 0.9871 `S032｜BOTH｜OUT_LINE_STATION_I@T1-M06` | 1.0131 `S021｜BOTH｜OUT_TR_MAIN_I@T1-M06` |
| T2 | 全部通过 | 35 | 10832 | 21.97 `S001｜BOTH｜NONE@T2-M01` | 8.92 `S001｜BOTH｜NONE@T2-M02` | 1.86 `S001｜BOTH｜NONE@T2-M03` | 0.9867 `S012｜BOTH｜OUT_TR_MAIN_I@T2-M04` | 1.0137 `S001｜BOTH｜OUT_TR_MAIN_I@T2-M04` |
| T2 | 全部通过 | 10 | 10832 | 30.47 `S001｜BOTH｜BUSFAULT_BUS_NEW_35_I@T2-M04` | 12.83 `S001｜BOTH｜NONE@T2-M02` | 4.99 `S001｜BOTH｜NONE@T2-M03` | 0.9867 `S012｜BOTH｜OUT_TR_MAIN_I@T2-M04` | 1.0137 `S001｜BOTH｜OUT_TR_MAIN_I@T2-M04` |
| T2 | 最少方式集 | 35 | 4660 | 21.97 `S001｜BOTH｜NONE@T2-M07` | 9.46 `S001｜BOTH｜OUT_LINE_STATION_I@T2-M07` | 1.86 `S001｜BOTH｜NONE@T2-M03` | 0.9871 `S032｜BOTH｜OUT_LINE_STATION_I@T2-M12` | 1.0131 `S021｜BOTH｜OUT_TR_MAIN_I@T2-M12` |
| T2 | 最少方式集 | 10 | 4660 | 29.79 `S001｜BOTH｜OUT_TR_MAIN_I@T2-M12` | 12.83 `S001｜BOTH｜OUT_LINE_STATION_I@T2-M08` | 4.99 `S001｜BOTH｜NONE@T2-M03` | 0.9871 `S032｜BOTH｜OUT_LINE_STATION_I@T2-M12` | 1.0131 `S021｜BOTH｜OUT_TR_MAIN_I@T2-M12` |
| T3 | 全部通过 | 35 | 11088 | 21.97 `S001｜BOTH｜NONE@T3-M07` | 2.20 `S001｜BOTH｜OUT_LINE_STATION_I@T3-M05` | 1.86 `S001｜BOTH｜NONE@T3-M03` | 0.9669 `S006｜BOTH｜OUT_LINE_STATION_I@T3-M06` | 1.0137 `S001｜BOTH｜OUT_LINE_STATION_II@T3-M04` |
| T3 | 全部通过 | 10 | 11088 | 29.79 `S001｜BOTH｜OUT_LINE_STATION_I@T3-M06` | 12.56 `S001｜BOTH｜NONE@T3-M01` | 4.91 `S001｜BOTH｜NONE@T3-M03` | 0.9669 `S006｜BOTH｜OUT_LINE_STATION_I@T3-M06` | 1.0137 `S001｜BOTH｜OUT_LINE_STATION_II@T3-M04` |
| T3 | 最少方式集 | 35 | 2840 | 21.97 `S001｜BOTH｜NONE@T3-M07` | 9.46 `S001｜BOTH｜OUT_LINE_STATION_I@T3-M07` | 1.86 `S001｜BOTH｜BUSFAULT_BUS_LOAD_35_I@T3-M12` | 0.9871 `S032｜BOTH｜OUT_LINE_STATION_I@T3-M12` | 1.0131 `S021｜BOTH｜OUT_TR_MAIN_I@T3-M12` |
| T3 | 最少方式集 | 10 | 2840 | 29.79 `S001｜BOTH｜OUT_TR_MAIN_I@T3-M12` | 12.83 `S001｜BOTH｜OUT_LINE_STATION_I@T3-M08` | 10.38 `S001｜BOTH｜NONE@T3-M12` | 0.9871 `S032｜BOTH｜OUT_LINE_STATION_I@T3-M12` | 1.0131 `S021｜BOTH｜OUT_TR_MAIN_I@T3-M12` |
| T4 | 全部通过 | 35 | 20398 | 21.97 `S001｜BOTH｜NONE@T4-M07` | 2.11 `S003｜BOTH｜NONE@T4-M05` | 1.86 `S001｜BOTH｜NONE@T4-M03` | 0.9669 `S006｜BOTH｜OUT_LINE_STATION_I@T4-M18` | 1.0159 `S015｜BOTH｜NONE@T4-M04` |
| T4 | 全部通过 | 10 | 20398 | 30.47 `S001｜BOTH｜BUSFAULT_BUS_NEW_35_I@T4-M10` | 12.56 `S001｜BOTH｜NONE@T4-M13` | 4.91 `S001｜BOTH｜NONE@T4-M15` | 0.9669 `S006｜BOTH｜OUT_LINE_STATION_I@T4-M18` | 1.0159 `S015｜BOTH｜NONE@T4-M04` |
| T4 | 最少方式集 | 35 | 2932 | 21.97 `S001｜BOTH｜NONE@T4-M19` | 9.46 `S001｜BOTH｜OUT_LINE_STATION_I@T4-M19` | 1.86 `S001｜BOTH｜BUSFAULT_BUS_LOAD_35_I@T4-M24` | 0.9871 `S032｜BOTH｜OUT_LINE_STATION_I@T4-M24` | 1.0131 `S021｜BOTH｜OUT_TR_MAIN_I@T4-M24` |
| T4 | 最少方式集 | 10 | 2932 | 29.79 `S001｜BOTH｜OUT_TR_MAIN_I@T4-M24` | 12.83 `S001｜BOTH｜OUT_LINE_STATION_I@T4-M20` | 10.38 `S001｜BOTH｜NONE@T4-M24` | 0.9871 `S032｜BOTH｜OUT_LINE_STATION_I@T4-M24` | 1.0131 `S021｜BOTH｜OUT_TR_MAIN_I@T4-M24` |

读法：

- 最少方式集把并网 35 kV 的最小 Ik″ 从 2.1～2.2 kA（T3、T4 全部通过格子）抬到 9.46 kA。低值出在 35 kV 母联分开、有一段 35 kV 母线只经主变和 10 kV 母联与外网相连的并网方式（如 T4-M05），这些方式不在最少方式集里。
- 离网 35 kV 的最小 Ik″ 在两档范围里都是 1.86～1.87 kA，最少方式集改善不了。
- 离网 10 kV 的最小 Ik″：T1、T3、T4 的最少方式集是 10.38 kA，T2 是 4.99 kA（T2 的方式集含 10 kV 分列的 M03）。

### 2.3 T4 线路和主变的负荷电流

单位 kA。

| 对象 | 范围 | 额定电流 | 负荷电流上界 | 作为最严设备时的自身值 | 出处 |
| --- | --- | --- | --- | --- | --- |
| SW_LINE_PV_A | 全部通过 | 0.555 | 0.426 | 0.426 | `S002｜BOTH｜NONE@T4-M03` |
| SW_LINE_PV_B | 全部通过 | 0.555 | 0.426 | 0.426 | `S002｜BOTH｜OUT_LINE_STATION_I@T4-M19` |
| SW_LINE_PV_C | 全部通过 | 0.555 | 0.426 | 0.426 | `S002｜BOTH｜NONE@T4-M06` |
| SW_LINE_PV_D | 全部通过 | 0.555 | 0.426 | 0.426 | `S002｜BOTH｜OUT_TR_MAIN_I@T4-M22` |
| SW_LINE_BESS_A | 全部通过 | 0.555 | 0.426 | 0.420 | `S007｜BOTH｜OUT_LINE_STATION_I@T4-M15` |
| SW_LINE_BESS_B | 全部通过 | 0.555 | 0.426 | 0.097 | `S001｜BOTH｜OUT_TR_MAIN_I@T4-M21` |
| SW_LINE_BESS_C | 全部通过 | 0.555 | 0.426 | 0.417 | `S020｜BOTH｜OUT_LINE_STATION_II@T4-M03` |
| SW_LINE_BESS_D | 全部通过 | 0.555 | 0.426 | — | — |
| SW_LINE_STATION_I | 全部通过 | 0.700 | 0.538 | 0.419 | `S001｜BOTH｜OUT_LINE_STATION_II@T4-M18` |
| SW_LINE_STATION_II | 全部通过 | 0.700 | 0.538 | 0.419 | `S001｜BOTH｜OUT_LINE_STATION_I@T4-M18` |
| SW_TR_MAIN_I_HV | 全部通过 | 0.412 | 0.419 | 0.419 | `S001｜BOTH｜OUT_LINE_STATION_II@T4-M18` |
| SW_TR_MAIN_I_LV | 全部通过 | 1.443 | 1.468 | 1.468 | `S001｜BOTH｜OUT_LINE_STATION_II@T4-M18` |
| SW_TR_MAIN_II_HV | 全部通过 | 0.412 | 0.419 | 0.419 | `S001｜BOTH｜OUT_LINE_STATION_I@T4-M18` |
| SW_TR_MAIN_II_LV | 全部通过 | 1.443 | 1.468 | 1.468 | `S001｜BOTH｜OUT_LINE_STATION_I@T4-M18` |
| SW_LINE_PV_A | 最少方式集 | 0.555 | 0.426 | 0.426 | `S002｜BOTH｜NONE@T4-M19` |
| SW_LINE_PV_B | 最少方式集 | 0.555 | 0.426 | 0.426 | `S002｜BOTH｜OUT_LINE_STATION_I@T4-M19` |
| SW_LINE_PV_C | 最少方式集 | 0.555 | 0.426 | 0.426 | `S002｜BOTH｜BUSFAULT_BUS_NEW_35_I@T4-M19` |
| SW_LINE_PV_D | 最少方式集 | 0.555 | 0.426 | 0.322 | `S035｜BOTH｜NONE@T4-M19` |
| SW_LINE_BESS_A | 最少方式集 | 0.555 | 0.426 | 0.420 | `S007｜BOTH｜BUSFAULT_BUS_LOAD_10_I@T4-M24` |
| SW_LINE_BESS_B | 最少方式集 | 0.555 | 0.426 | 0.097 | `S001｜BOTH｜BUSFAULT_BUS_LOAD_10_I@T4-M24` |
| SW_LINE_BESS_C | 最少方式集 | 0.555 | 0.426 | 0.386 | `S003｜BOTH｜BUSFAULT_BUS_NEW_35_I@T4-M24` |
| SW_LINE_BESS_D | 最少方式集 | 0.555 | 0.426 | — | — |
| SW_LINE_STATION_I | 最少方式集 | 0.700 | 0.538 | 0.419 | `S001｜BOTH｜BUSFAULT_BUS_LOAD_35_II@T4-M24` |
| SW_LINE_STATION_II | 最少方式集 | 0.700 | 0.538 | 0.419 | `S001｜BOTH｜BUSFAULT_BUS_LOAD_35_I@T4-M24` |
| SW_TR_MAIN_I_HV | 最少方式集 | 0.412 | 0.419 | 0.419 | `S001｜BOTH｜BUSFAULT_BUS_LOAD_35_II@T4-M24` |
| SW_TR_MAIN_I_LV | 最少方式集 | 1.443 | 1.468 | 1.468 | `S001｜BOTH｜BUSFAULT_BUS_LOAD_35_II@T4-M24` |
| SW_TR_MAIN_II_HV | 最少方式集 | 0.412 | 0.419 | 0.419 | `S001｜BOTH｜BUSFAULT_BUS_LOAD_35_I@T4-M24` |
| SW_TR_MAIN_II_LV | 最少方式集 | 1.443 | 1.468 | 1.468 | `S001｜BOTH｜BUSFAULT_BUS_LOAD_35_I@T4-M24` |

主变的负荷电流高于额定值（1.468 kA，101.7%）：一台主变或一回站间线路退出后，另一台主变带全部负荷，事故后主变按 130% 判，所以这些格子是通过的。LINE_BESS_D 从未被记为最严线路，所以没有自身值。

### 2.4 最严苛的 5 个对象

按“最大 Ik″ ÷ 额定开断电流”排，相同时按“自身负荷电流 ÷ 额定电流”排。10 kV 的对象共用同一个电压等级的 Ik″，所以这一项全部并列，次序只由负荷电流分开；第 5 名起是没有负荷电流数据的 10 kV 对象，彼此不分先后。

| 名次 | 拓扑 | 对象 | kV | 最大 Ik″（kA） | 占 31.5 kA | 自身负荷电流占额定 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | T4 | SW_TR_MAIN_II_LV | 10 | 30.47 | 96.7% | 101.7% |
| 2 | T4 | SW_TR_MAIN_I_LV | 10 | 30.47 | 96.7% | 101.7% |
| 3 | T2 | SW_TR_MAIN_II_LV | 10 | 30.47 | 96.7% | 101.6% |
| 4 | T2 | SW_TR_MAIN_I_LV | 10 | 30.47 | 96.7% | 101.6% |
| 5 | T2 | SW_CAP_LOAD_I | 10 | 30.47 | 96.7% | 无数据 |

## 3 R2 失效归因与设计杠杆

### 3.1 归因

不通过的格子按“起约束的判据”汇总：

| 拓扑 | 不通过格子数 | 按判据 |
| --- | --- | --- |
| T1 | 2028 | interlock 1344（66.3%）；pcc_power_factor 12（0.6%）；short_circuit 504（24.9%）；source_capacity 168（8.3%） |
| T2 | 3952 | interlock 3024（76.5%）；short_circuit 672（17.0%）；source_capacity 256（6.5%） |
| T3 | 3696 | interlock 3108（84.1%）；pcc_power_factor 12（0.3%）；short_circuit 504（13.6%）；source_capacity 72（1.9%） |
| T4 | 9170 | capacitor_step 62（0.7%）；interlock 8148（88.9%）；short_circuit 672（7.3%）；source_capacity 288（3.1%） |

按“起约束的判据 × 设备 × 事故类 × 外网状态”计数的前 10 项。闭锁类的“设备”一栏是闭锁规则名。

| 拓扑 | 名次 | 判据 | 设备 / 规则 | 事故类 | 外网状态 | 格子数 | 占比 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| T1 | 1 | interlock | SPLIT_WHEN_GRID_CONNECTED | 母线故障 | BOTH | 504 | 24.9% |
| T1 | 2 | interlock | SPLIT_WHEN_GRID_CONNECTED | 母线故障 | NEW_ONLY | 336 | 16.6% |
| T1 | 3 | interlock | SPLIT_WHEN_GRID_CONNECTED | 元件N-1 | BOTH | 168 | 8.3% |
| T1 | 4 | interlock | SPLIT_WHEN_GRID_CONNECTED | 母线故障 | MINE_ONLY | 168 | 8.3% |
| T1 | 5 | short_circuit | BUS_LOAD_10_I | 元件N-1 | BOTH | 168 | 8.3% |
| T1 | 6 | interlock | SPLIT_WHEN_GRID_CONNECTED | 元件N-1 | MINE_ONLY | 84 | 4.1% |
| T1 | 7 | interlock | SPLIT_WHEN_GRID_CONNECTED | 元件N-1 | NEW_ONLY | 84 | 4.1% |
| T1 | 8 | short_circuit | BUS_LOAD_10_I | 元件N-1 | MINE_ONLY | 84 | 4.1% |
| T1 | 9 | short_circuit | BUS_LOAD_10_I | 元件N-1 | NEW_ONLY | 84 | 4.1% |
| T1 | 10 | short_circuit | BUS_LOAD_10_I | 正常 | BOTH | 84 | 4.1% |
| T2 | 1 | interlock | SPLIT_WHEN_GRID_CONNECTED | 母线故障 | BOTH | 840 | 21.3% |
| T2 | 2 | interlock | SPLIT_WHEN_GRID_CONNECTED | 元件N-1 | BOTH | 672 | 17.0% |
| T2 | 3 | interlock | SPLIT_WHEN_GRID_CONNECTED | 母线故障 | NEW_ONLY | 504 | 12.8% |
| T2 | 4 | interlock | SPLIT_WHEN_GRID_CONNECTED | 元件N-1 | MINE_ONLY | 336 | 8.5% |
| T2 | 5 | interlock | SPLIT_WHEN_GRID_CONNECTED | 元件N-1 | NEW_ONLY | 336 | 8.5% |
| T2 | 6 | interlock | SPLIT_WHEN_GRID_CONNECTED | 母线故障 | MINE_ONLY | 336 | 8.5% |
| T2 | 7 | short_circuit | BUS_LOAD_10_I | 元件N-1 | BOTH | 168 | 4.3% |
| T2 | 8 | short_circuit | BUS_LOAD_10_I | 正常 | BOTH | 168 | 4.3% |
| T2 | 9 | short_circuit | BUS_LOAD_10_I | 元件N-1 | MINE_ONLY | 84 | 2.1% |
| T2 | 10 | short_circuit | BUS_LOAD_10_I | 元件N-1 | NEW_ONLY | 84 | 2.1% |
| T3 | 1 | interlock | SPLIT_WHEN_GRID_CONNECTED | 母线故障 | BOTH | 840 | 22.7% |
| T3 | 2 | interlock | SPLIT_WHEN_GRID_CONNECTED | 元件N-1 | BOTH | 504 | 13.6% |
| T3 | 3 | interlock | SPLIT_WHEN_GRID_CONNECTED | 母线故障 | NEW_ONLY | 504 | 13.6% |
| T3 | 4 | interlock | SPLIT_WHEN_GRID_CONNECTED | 母线故障 | MINE_ONLY | 336 | 9.1% |
| T3 | 5 | interlock | SPLIT_WHEN_GRID_CONNECTED | 元件N-1 | MINE_ONLY | 252 | 6.8% |
| T3 | 6 | interlock | SPLIT_WHEN_GRID_CONNECTED | 元件N-1 | NEW_ONLY | 252 | 6.8% |
| T3 | 7 | short_circuit | BUS_LOAD_10_I | 元件N-1 | BOTH | 168 | 4.5% |
| T3 | 8 | interlock | EM_RING_35_10 | 正常 | BOTH | 126 | 3.4% |
| T3 | 9 | interlock | EM_RING_35_10 | 正常 | MINE_ONLY | 84 | 2.3% |
| T3 | 10 | interlock | EM_RING_35_10 | 正常 | NEW_ONLY | 84 | 2.3% |
| T4 | 1 | interlock | SPLIT_WHEN_GRID_CONNECTED | 母线故障 | BOTH | 2016 | 22.0% |
| T4 | 2 | interlock | SPLIT_WHEN_GRID_CONNECTED | 元件N-1 | BOTH | 1680 | 18.3% |
| T4 | 3 | interlock | SPLIT_WHEN_GRID_CONNECTED | 母线故障 | NEW_ONLY | 1092 | 11.9% |
| T4 | 4 | interlock | SPLIT_WHEN_GRID_CONNECTED | 母线故障 | MINE_ONLY | 924 | 10.1% |
| T4 | 5 | interlock | SPLIT_WHEN_GRID_CONNECTED | 元件N-1 | MINE_ONLY | 840 | 9.2% |
| T4 | 6 | interlock | SPLIT_WHEN_GRID_CONNECTED | 元件N-1 | NEW_ONLY | 840 | 9.2% |
| T4 | 7 | short_circuit | BUS_LOAD_10_I | 元件N-1 | BOTH | 168 | 1.8% |
| T4 | 8 | short_circuit | BUS_LOAD_10_I | 正常 | BOTH | 168 | 1.8% |
| T4 | 9 | interlock | EM_RING_35_10 | 正常 | BOTH | 126 | 1.4% |
| T4 | 10 | interlock | EM_RING_35_10 | 正常 | MINE_ONLY | 84 | 0.9% |

- 闭锁占多数是矩阵的构造决定的：列是母联与 PCC 的全部组合，并网时分列运行的组合一律不允许。它说明的是“可选方式少”，不是设备能力不足。
- 设备能力类的首要原因是 10 kV 母线 BUS_LOAD_10_I 的短路电流超过 31.5 kA（10 kV 母联合上并网的方式），其次是储能的电源容量（离网、事故后）。
- 设备一栏取的是该判据明细里写的最严设备，一格只记一台。

### 3.2 杠杆

改动清单复用 E5 的 `sensitivity.cases`（九项假设扰动，每次只改一项）。这九项是假设值的扰动，其中只有额定短路电流、调压范围、PCC 功率因数目标算得上设计可改的量；配置里没有单独的设计改动清单，没有另拟。

四个数依次是 T1 / T2 / T3 / T4。覆盖率变化单位为百分点，暴露时长单位为 h。

| 改动项 | 取值 | 挽回的格子 | 丢掉的格子 | 等权覆盖率变化 | 加权暴露时长变化 | 排序是否改变 |
| --- | --- | --- | --- | --- | --- | --- |
| grid_short_circuit_power | only_711.2_mva | 504 / 672 / 504 / 672 | 0 / 0 / 0 / 0 | +0.00 / +0.00 / +0.00 / +0.00 | +0 / +0 / +0 / +0 | 否 |
| grid_short_circuit_power | only_1016_mva | 0 / 0 / 0 / 56 | 0 / 0 / 0 / 0 | +0.00 / +0.00 / +0.00 / +0.00 | +0 / +0 / +0 / +0 | 否 |
| rated_short_circuit_current | 25_ka | 0 / 0 / 0 / 0 | 2492 / 4488 / 5972 / 8242 | -15.80 / -11.47 / -22.62 / -0.87 | +122640 / +87600 / +175200 / +0 | 是：T4 > T2 > T3 > T1 |
| rated_short_circuit_current | 40_ka | 504 / 672 / 504 / 672 | 0 / 0 / 0 / 0 | +0.00 / +0.00 / +0.00 / +0.00 | +0 / +0 / +0 / +0 | 否 |
| tap_range | 2_steps_each_side | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 | +0.00 / +0.00 / +0.00 / +0.00 | +0 / +0 / +0 / +0 | 否 |
| tap_range | 4_steps_each_side | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 | +0.00 / +0.00 / +0.00 / +0.00 | +0 / +0 / +0 / +0 | 否 |
| motor_start_power_factor | 0.15 | — / — / — / — | — / — / — / — | +0.00 / +0.00 / +0.00 / +0.00 | +0 / +0 / +0 / +0 | 否 |
| motor_start_power_factor | 0.30 | — / — / — / — | — / — / — / — | +0.00 / +0.00 / +0.00 / +0.00 | +0 / +0 / +0 / +0 | 否 |
| bess_current_multiple | 1.2 | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 | +0.00 / +0.00 / +0.00 / +0.00 | +0 / +0 / +0 / +0 | 否 |
| bess_current_multiple | 2.0 | 0 / 0 / 0 / 0 | 1344 / 2016 / 2856 / 3696 | -6.93 / -2.60 / -2.65 / -0.38 | +52560 / +17520 / +17520 / +0 | 否 |
| pv_current_multiple | 1.1 | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 | +0.00 / +0.00 / +0.00 / +0.00 | +0 / +0 / +0 / +0 | 否 |
| pv_current_multiple | 1.5 | 0 / 0 / 0 / 0 | 840 / 1344 / 2184 / 2856 | -0.11 / -0.11 / -0.27 / -0.27 | +0 / +0 / +0 / +0 | 否 |
| pcc_power_factor | 0.90 | 0 / 0 / 0 / 4 | 0 / 0 / 0 / 0 | +0.00 / +0.00 / +0.00 / +0.00 | +0 / +0 / +0 / +0 | 否 |
| pcc_power_factor | 0.98 | 0 / 0 / 0 / 0 | 88 / 0 / 112 / 0 | +0.00 / +0.00 / +0.00 / +0.00 | +0 / +0 / +0 / +0 | 否 |
| voltage_35kv_normal | plus_minus_5_percent | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 | +0.00 / +0.00 / +0.00 / +0.00 | +0 / +0 / +0 / +0 | 否 |
| droop | 2_percent | — / — / — / — | — / — / — / — | — / — / — / — | — / — / — / — | 否 |
| droop | 5_percent | — / — / — / — | — / — / — / — | — / — / — / — | — / — / — / — | 否 |

- “—”表示该改动不改矩阵：电动机起动功率因数只重做起动校核，下垂系数只重做下垂潮流。
- 没有一项改动能提高覆盖率。能挽回格子的三项（40 kA、外网 711.2 MVA、PCC 功率因数 0.90）挽回的都是已被别的方式覆盖的场景。
- 覆盖率、暴露时长、排序三列直接取自 E5 的 `sensitivity.csv`，本段只新增“挽回 / 丢掉的格子”两列（基准矩阵与各变体矩阵逐格比较）。

## 4 R3 保护可行性预筛

口径：

- 比值 = 保护范围末端的最小短路电流 ÷ 该对象的最大负荷电流，逐对象、逐方式，并网、离网分列。门槛 1.5（配置 `reuse.r3.min_ratio`），低于即标“过流保护不成立”。
- 末端一律取对象所在母线（2026-12-09 确认）。受已存结果的分辨率限制，实际读的是该方式下本电压等级最弱母线的值，对所有允许的事故取最小。
- 最小短路电流沿用 E3 的口径：IEC 60909-0:2016 最小短路电流，只计电压源，变流器 Σk·In 另列、不计入比值。没有电压源结果的工况标“无数据”，不估算。
- 最大负荷电流取该方式通过格子里同类设备的最大负载率 × 本对象额定电流。
- **变流器限流倍数只持续 0.2 s，本预筛不考虑保护延时。**
- 这是预筛，只做标记，不进入存活矩阵的通过与否。

| 拓扑 | 外网状态 | 算得出比值的对象数 | 过流保护不成立的对象数 | 最低比值 | 标“无数据”的行数 | 部分事故没有电压源结果的行数 |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | 并网 | 14 | 0 | 9.40 | 0 | 0 |
| T1 | 离网 | 14 | 0 | 3.46 | 0 | 32 |
| T2 | 并网 | 14 | 0 | 9.29 | 0 | 0 |
| T2 | 离网 | 14 | 0 | 3.46 | 0 | 68 |
| T3 | 并网 | 14 | 0 | 4.09 | 0 | 0 |
| T3 | 离网 | 14 | 0 | 3.44 | 0 | 68 |
| T4 | 并网 | 14 | 0 | 3.93 | 0 | 0 |
| T4 | 离网 | 14 | 0 | 3.44 | 0 | 0 |

- 最低比值离网 3.44：T3-M03、T4-M15 的主变 10 kV 侧，4.91 kA 对 1.43 kA。离网 35 kV 最低 3.46：站间线路，1.86 kA 对 0.54 kA。
- 最后一列不为 0 的行：该方式在某些事故下 35 kV 退出运行（负荷站单独成岛）或没有电压源，这些事故没有 Ik min，比值取的是其余事故里的最小值。
- 负荷、电动机、电容器、柴发、接地变、母联、PCC 共 15～17 个对象没有负荷电流数据，标“无负荷电流数据”，不计入上表的对象数。

## 5 R4 运行方式转换图

节点是最优拓扑 T4 的最少方式集；边的权重是两个方式之间需要操作的开关数，含接地变开关。

| 方式 | PCC | PCC_MINE_35 | PCC_NEW_35 | TIE_LOAD_10 | TIE_LOAD_35 | TIE_NEW_35 | ZIG_I | ZIG_II |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| T4-M19 | MINE | 合 | 分 | 分 | 合 | 合 | 分 | 分 |
| T4-M24 | ISLAND | 分 | 分 | 合 | 合 | 合 | 合 | 分 |
| T4-M20 | NEW | 分 | 合 | 分 | 合 | 合 | 分 | 分 |

接地变开关的位置按接地联锁给出：并网全部退出，离网每岛投入一台（取编号小的）。

| 方式对 | 相差开关数 | 最短序列步数 | 序列 | 中间状态的接地情况 |
| --- | --- | --- | --- | --- |
| T4-M19 → T4-M24 | 3 | 3 | 分 SW_PCC_MINE_35 → 合 SW_TIE_LOAD_10 → 合 SW_ZIG_I | 接地过渡态（SW_ZIG_I 应合） | 接地过渡态（SW_ZIG_I 应合） |
| T4-M19 → T4-M20 | 2 | 2 | 分 SW_PCC_MINE_35 → 合 SW_PCC_NEW_35 | 接地过渡态（SW_ZIG_I 应合） |
| T4-M24 → T4-M19 | 3 | 3 | 分 SW_TIE_LOAD_10 → 分 SW_ZIG_I → 合 SW_PCC_MINE_35 | 接地符合联锁 | 接地过渡态（SW_ZIG_I 应合） |
| T4-M24 → T4-M20 | 3 | 3 | 分 SW_TIE_LOAD_10 → 分 SW_ZIG_I → 合 SW_PCC_NEW_35 | 接地符合联锁 | 接地过渡态（SW_ZIG_I 应合） |
| T4-M20 → T4-M19 | 2 | 2 | 分 SW_PCC_NEW_35 → 合 SW_PCC_MINE_35 | 接地过渡态（SW_ZIG_I 应合） |
| T4-M20 → T4-M24 | 3 | 3 | 分 SW_PCC_NEW_35 → 合 SW_TIE_LOAD_10 → 合 SW_ZIG_I | 接地过渡态（SW_ZIG_I 应合） | 接地过渡态（SW_ZIG_I 应合） |

- 三对方式（六个方向）都有合法路径，步数都等于相差的开关数。示意图见 [results/r/r4/graph.svg](results/r/r4/graph.svg)。
- 中间状态的合法性：按 `interlocks` 一节的闭锁规则判（无事故、全部设备在运），并且至多合一台 PCC 开关。M19 ↔ M20 因此只能先分后合，经过一个短时离网状态。
- 接地变联锁在中间状态只记录不判。并网转离网的序列里，分开 PCC 到合上接地变之间 35 kV 没有接地源；框架 7.4 已接受这一瞬间，列为待校核。
- 同样长的合法序列有多条时，按“先分后合、开关名排序”取第一条。它不代表工程上的优先次序：接地变是否应当紧跟 PCC 分闸投入，要在切换暂态校核时定。
- 所有序列的暂态（合环、并列、离网切换）都没有校核。

第 1 步状态机的运行状态 → 方式（无事故）：

| 运行状态 | 含义 | 外网状态 | 方式 | PCC | 适用断面 |
| --- | --- | --- | --- | --- | --- |
| G | 并网 | BOTH | T4-M19 | MINE | 42 / 42 |
| I | 离网 | NONE | T4-M24 | ISLAND | 42 / 42 |

运行状态取断面表的 `state` 列（G、I）。第 1 步状态机本身在 `fsm-mg` 仓库，本段没有读它；它若有更细的状态，对应表要另补。

## 6 R5 加权年网损

- 只取无事故场景。外网状态取断面自身的状态：并网断面取 BOTH，离网断面取 NONE。方式取各拓扑判据表给出的首选方式。
- 年损耗电量 = Σ（网损 × 该断面代表的小时数）。断面库有两个年组，各 8,760 h，分别求和，不相加。
- **补充比较量，不参与拓扑排序。**

| 拓扑 | Y0001（MWh） | Y0010（MWh） | 计入小时数 |
| --- | --- | --- | --- |
| T1 | 1197.9 | 1147.4 | 8760 / 8760 |
| T2 | 1197.9 | 1147.4 | 8760 / 8760 |
| T3 | 1197.9 | 1147.4 | 8760 / 8760 |
| T4 | 1197.9 | 1147.4 | 8760 / 8760 |

四套拓扑逐位相同。原因：无事故并网时四套拓扑的基准方式（T1-M01、T2-M07、T3-M07、T4-M19）都是母线全部连通、矿区侧并网，母联是理想开关，电气上是同一张网。年网损因此不能用来区分这四套拓扑。逐断面的数值在 [results/r/r5_sections.csv](results/r/r5_sections.csv)。

## 7 文件

| 文件 | 内容 |
| --- | --- |
| `r1_envelope.csv` | R1：一行一个“拓扑 × 范围 × 对象” |
| `r2_attribution.csv` | R2：各拓扑归因前 10 项 |
| `r2_levers.csv` | R2：一行一个“改动 × 取值 × 拓扑” |
| `r3_protection_screen.csv` | R3：一行一个“拓扑 × 方式 × 对象” |
| `r4/nodes.csv`、`r4/edges.csv`、`r4/state_to_mode.csv`、`r4/graph.svg` | R4：节点、边与开关序列、状态对应表、示意图 |
| `r5_annual_losses.csv`、`r5_sections.csv` | R5：按拓扑和年组的年损耗电量；逐断面明细 |
| `summary.json` | 汇总；输入文件的 SHA-256（E3 的 `cells.csv`、`matrix.csv`、`ik_max.csv`、`ik_min.csv`，E4 的 `cover.csv`、`criteria_table.csv`，E5 的 `sensitivity.csv` 和各变体矩阵）；配置全文快照；依据文件的版本号与提交号 |

E3 的 `cells.csv` 和 E5 的变体矩阵不入库。本次用的是在 cases `7777b9c`、typical-operation-section `538d1bd` 上重跑 E3、E4、E5 得到的那一份，重跑的结果表与入库的逐字节相同。

## 8 没有做的

- 逐对象的电流、电压、短路电流：需要重跑 E3 并多记几列，本次按确认不做。
- 设计改动清单之外的杠杆、多参数组合。
- 保护定值、配合校验、延时；检修方式；切换暂态。
