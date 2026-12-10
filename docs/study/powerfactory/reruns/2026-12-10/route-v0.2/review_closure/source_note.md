# 2、7 号主接线与继保试算输入对照

2026-12-10 核读 12 月 9 日 10:43 工程化修订版 §5.2、§5.4 和内嵌原图。**项目负责人本轮确认，2 号和 7 号均只向地面负荷供电。** 该确认限定负荷范围。具体地面作业场所、是否允许接地选线跳闸、允许停电时长及开关当时的实位，仍由项目资料确定。依据《矿山微电网电气一二次方案及系统仿真建模》项目系统方案设计报告 TR4 工作稿 1209 第 5 章工程化修订版（§5.2、§5.4）。完整报告由项目方保存。

## 2 号单站纯离网

| 图上对象 | Ⅰ段 | Ⅱ段 |
|---|---|---|
| 35 kV 集电及负荷 | PV1、PV2、ES1、ES2、35 kV 负荷 1 | PV3、PV4、ES3、ES4、35 kV 负荷 2 |
| 建压源、主变及公网 | ES2 标黑启动，1 号 25 MVA 主变直连 35／10 kV Ⅰ段。远期公网进线 RS-IN1 | ES4 标黑启动，2 号 25 MVA 主变直连 35／10 kV Ⅱ段。远期公网进线 RS-IN2 |
| 35 kV 无功及接地 | 1 号 SVG，1 号小电阻接地兼站用变 | 2 号 SVG，2 号小电阻接地兼站用变 |
| 10 kV 出线与应急 | 本段一、二、三级负荷及电机，备用储能馈线 SP-ES1，柴油 DG1，补偿支路及本段消弧线圈接地兼站用变 | 本段一、二、三级负荷及电机，备用储能馈线 SP-ES2，柴油 DG2，补偿支路及本段消弧线圈接地兼站用变 |

35 kV 和 10 kV 各有一处分段隔离与母联开关。两台主变均直挂本段 35 kV 母线。图 5.4-6、5.4-7 及正文要求空母线建压前核实本段接地变在运，分别建压的两岛带电合闸需检同期。站间线长度、实际定值区、故障时柴油状态及闭锁时序需按试算具体取值记录。[图 5.2-2 一次全图原件](fig_5_2_2.png) · 工程化修订版 §5.4

S2 典型固定输入在 `link35.basis` 已记明，为延续 R2 历史断面保留 2 回各 1.5 km 的 S–H 线路，本轮图纸主变端无需这两段阻抗。现场三序参数、35 kV 两回负荷及 10 kV 各馈线实际分配需另行对应。已有 35 kV 小电阻和 10 kV 线圈模板参数的取值来源登记在 `base.json`，其中接地电阻、线圈失谐度和线路电容均属假设输入。[S2 拓扑及保留原因](https://github.com/BMGBMZZZZZ/cases/blob/db74192b72d0fa40a12c8371b75938935f40ec91/projects/tr4-typical/schemes/S2.json) · [公共参数与依据](https://github.com/BMGBMZZZZZ/cases/blob/db74192b72d0fa40a12c8371b75938935f40ec91/projects/tr4-typical/schemes/base.json)

## 7 号 10 kV 并离网直配

| 图上对象 | Ⅰ段 | Ⅱ段 |
|---|---|---|
| 光储与公网 | 四回集电 PV1、ES1、PV2、ES2 均在本段。ES2 标黑启动。第二进线 RS-IN1 预留 | 公网进线 IN1 实装。无集中 35／10 kV 主变 |
| 柴油、补偿、接地 | DG1、VC1、GS1，各自有本段间隔 | DG2、VC2、GS2，各自有本段间隔 |
| 负荷与备用 | 1 号负荷等 | 分级负荷、负荷侧备用储能接口 SP-ES1 及备用馈线等 |

**GS1、GS2 均是消弧线圈接地变兼站用变。** §5.2 正文列出设备全称，图 5.2-7、图 5.4-16 各段各画一支，图 5.4-17 的 GS1 局部可直接读出“1#消弧线圈接地兼站用变”。两支均画为设计配置。图纸明确写预留的是另一公网进线和相应备用类接口。一次图不能给出某一工况下两支接地变的实际投运组合，计算里应分别记录“图示配置”和“当次接地点”。DG1/2 接于 10 kV 母线，图 5.4-17 局部标出其发电机保护、测量及计量 CT，未给柴油机容量铭牌或故障暂态电抗。[图 5.2-7 一次全图](fig_5_2_7.png) · [图 5.4-16 保护全图](fig_5_4_16.png) · [图 5.4-17 原图局部](fig_5_4_17.png)

§5.4 的接地原则要求母线分列时每个独立带电岛均有有效接地点。母联合上后，多支路分流会使中性点 CT 测量与故障点总电流不同，馈线整定取本线路的零序电流。退出最后一个有效接地点前应核实剩余带电范围，接地变检修时保证站用和保护直流充电供电。仅从设备图不能确定线圈失谐度、电缆电容、调谐速度、保护延时和接地支路实际状态。工程化修订版 §5.4

已有典型数据的 10 kV 模型额定电压取 10.5 kV。原 `network.json` 中 L1 接 PV1、ESS1 和 PCC，L2 接 PV2、ESS2。图纸则将四回集电放在Ⅰ段，实装 PCC 在Ⅱ段。原 `provenance.json` 的 G01 和 I01 都合母联，分别闭合或断开 PCC，均仅投 GS10_1。馈线的 LF1/LF2、FX1/FX2 属计算模型的分组，实装支路与保护测点需按图挂接。双列带电、柴油并网、失一接地点、同一地故障的本线与健全线零序量均应另给开关及设备状态。[源 S7 定义](https://github.com/BMGBMZZZZZ/cases/blob/db74192b72d0fa40a12c8371b75938935f40ec91/projects/tr4-typical/schemes/S7.json) · [既有电气网络](https://github.com/BMGBMZZZZZ/workflow/blob/231e9ff8233d857c4ac8e23a7eea54b49a4c62de/cases/tr4-typical/S7-island-base/network.json) · [方式、开关和接地点](https://github.com/BMGBMZZZZZ/workflow/blob/231e9ff8233d857c4ac8e23a7eea54b49a4c62de/cases/tr4-typical/S7-island-base/provenance.json)

固定来源为 cases 提交 `db74192b72d0fa40a12c8371b75938935f40ec91`、workflow 提交 `231e9ff8233d857c4ac8e23a7eea54b49a4c62de`。Word 文件 SHA-256 为 `8BB5B0D39B93C440AA9A09025D05604DD21DDF50E6806CF8FBADADF0CCCFF3F2`。本页四张 PNG 依次取自该文件的 `word/media/image58.png`、`image63.png`、`image80.png`、`image81.png`，保留原始字节。[cases 固定输入](https://github.com/BMGBMZZZZZ/cases/tree/db74192b72d0fa40a12c8371b75938935f40ec91/projects/tr4-typical) · [workflow 固定算例](https://github.com/BMGBMZZZZZ/workflow/tree/231e9ff8233d857c4ac8e23a7eea54b49a4c62de/cases/tr4-typical)

## 归档图像完整性

| 工程图 | Word 内的媒体项 | 归档 PNG 的 SHA-256 |
| --- | --- | --- |
| [图 5.2-2](fig_5_2_2.png) | `word/media/image58.png` | `ac1b92c358b552bd56961801bd1cc71d72ed5752c0144b78230226a796e6ecc2` |
| [图 5.2-7](fig_5_2_7.png) | `word/media/image63.png` | `2a52086e6c8af3214f34d37c4ec69ff4831cd9cb785881c1debc8ad727ce157d` |
| [图 5.4-16](fig_5_4_16.png) | `word/media/image80.png` | `19b5bc0a7f8d5ca227dabb1ea2999c09c8240128379c3b6d158f20e9b178642b` |
| [图 5.4-17](fig_5_4_17.png) | `word/media/image81.png` | `7dd63d3d57b9ea31b46022da9ad28020926849227eeb5c48fc61a9bf8b4159c9` |
