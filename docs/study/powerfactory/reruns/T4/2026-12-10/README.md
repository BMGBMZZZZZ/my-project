# TR4 T4 PowerFactory 2024 复跑与专项研究

从已交付的 `TR4_T4_PF2024_IEC018.pfd` 导入空白工作库，回读工程、算例、电网、两台柴油机 IEC 电抗及 5 个运行方式，采用 64 位 CPython 3.10.11 调用 PowerFactory 24.0.2。PFD SHA-256 为 `ea67f4a2588096d494061e5941ead5b247b4709b61f8628c4fe2b70c5321f2c4`。开关的 155 个状态与交接一致。21 张原生表的工况键和逐字段数值全部复现，17 张逐字节一致，包 2 的四张表仅有行序变化。八张引擎对照表由仓库 Python 3.12 虚拟环境重新生成。[本轮导入核验与输入摘要](verification.json) · [前后逐表核对](replay_verification.json) · [与引擎配对核验](replay_verification.json)

| 研究包 | 执行覆盖 | 可回查的结果 |
| --- | --- | --- |
| 0 固定注入潮流 | 11 个工况，627 个引擎配对键 | [固定注入验收](../../../PKG0_VERIFICATION.md) |
| 1 运行方式 | 5 个方式，155 个开关位置 | [场景库回读](../../../../results/pf_exports/T4/pkg1_scenarios.csv) |
| 2 事故后潮流 | 5,670 个物理工况均取得有效数值解 | [逐工况筛查](contingency_research/case_screen.csv) |
| 3 全年准动态 | T4-M19 连续 8,760 小时 | [并网点全年逐时记录](annual_research/pcc_hourly_trace.csv) · [设备端 P/Q 的异常小时](annual_research/pcc_event_device_power.csv) |
| 4 短路 | 250 °C 终温与固定表阻两轮各 5,870 个有效点，各 5,370 个包络 | [本轮温度对照](short_circuit_research/currents_thermal_fixed_engine.csv) · [既有终温故障记录](../../../verification/pkg4/fault_acquisitions.jsonl) |
| 5 保护 | 继电器装置及类型均为 0，0 个故障完成动作校验 | [保护装置盘点](pkg5/exports/pkg5_status.json) |
| 6 PV 曲线 | 174 个工况均读到临界点，39,816 个母线采样值 | [曲线与临界点](../../../../results/pf_exports/T4/pkg6_nose.csv) |
| 7 静态起动 | 16 个物理工况有效，28 个引擎配对键 | [电压、电流及原生起动标志](../../../../results/pf_exports/T4/pkg7_motor.csv) |

## 事故后过压与并网控制

5,670 个工况中有 152 个出现过压，共 768 个场站主母线过压测点。正式事故中，拓扑允许组为 52/1,638，禁止组为 52/462。补充事故的允许组为 48/3,360。正式事故有 24 个工况的峰值超过 2.0 p.u.，允许和禁止拓扑各 12 个。4,368 个有并网点读数的工况中，有 66 个的功率因数幅值低于 0.95，按项目单侧吸收无功门限复核，越限工况为 0。[统计和适用口径](contingency_research/report.md) · [过压逐点排名](contingency_research/overvoltage_points.csv)

在本轮重导工程中独立重放 S001、M21 的新能源站 35 kV I 段母线故障。保持事故前两台主变初始档位均为 −1，保留同一无功限值及自动控制。仅改变 CAP_LOAD_I 的初始投切后，BUS_NEW_35_II 从 2.21544 p.u. 变为 1.00000 p.u.，BESS_C 的无功从约 +5.04 Mvar 变为 +4.50 Mvar。由此可见此稳态解对电容初始状态敏感，实际事故后的电压路径与设备动作时序仍需验证。[本轮初始状态对照](contingency_initialization/summary.md)

十一组参考工况中，S002/M19 的同类母线事故后，PF 并网点无功比引擎低 14.4323 Mvar，BUS_BESS_D_LV 电压高 0.01590 p.u.。复跑复现了这项已有控制差异。[十一参考工况对照](contingency_research/controlled_reference_cells.csv)

## 全年无功补偿与设备状态

六条场站主母线和二十条支路均无电压或负载率越限。母线电压为 0.98668～1.01224 p.u.，支路最高负载率 92.245%。两台主变各有 462 个整点档位变化，四组电容各有 130 个整点投切变化。

吸收无功越限 66 小时，分 64 个连续时段，超过项目门限的量按整点一小时累计为 32.58 Mvarh。无功反送 56 小时，分 52 个连续时段，累计反送 1,010.34 Mvarh。最大反送发生在 2026-05-28 10:00，Q = -18.5554 Mvar，同时 P = 1.1656 MW（进口）。两类时段四台储能合计均实测约 +20.16 Mvar。吸收越限时四组电容均退出，反送时均投入。所列时长和积分按小时离散采样。[月度汇总](annual_research/pcc_by_month.csv) · [事件窗口和峰值](annual_research/pcc_event_windows.csv) · [各异常整点的设备 P/Q](annual_research/pcc_event_device_power.csv)

## 10 kV 开断与电源端测量

78 个允许的 10 kV 三相最大电流母线键中，12 个超过交接开断额定值 31.5 kA，全部位于 M22 或 M23、两台主变在运及 10 kV 母联合闸的工况。等外网、等事故的母联对照显示，合闸时的 Ik″ 高 12.0684～12.7335 kA。最高 Ik″ 为 33.7880 kA，峰值最高 79.1514 kA，距交接假设的 80 kA 为 0.8486 kA。35 kV 的 483 个允许键均在开断上限内。固定表阻校核的最大工况电流一致，三相最小 Ik″ 相比 250 °C 终温最多增加 0.1562 kA。

对 12 个超额工况单独进行同方法复测，168 个源端测量位置中有 132 个在运设备端取得有效电流及相角，36 个位置对应设备退出。不同端口的电流按 35、10、0.80 和 0.69 kV 实际端电压分别记录。10 kV 实际单相接地电流水平仍取决于缺失的现场电缆零序电容。[技术说明与额定值口径](short_circuit_research/report.md) · [12 项母联分合对照](short_circuit_research/exceedance_topology_pairs.csv) · [源端电流及相角](short_circuit_research/source_acquisitions/source_terminal_observations.csv)

## PV 临界点与离网电机起动

原生 PV 扫描最低临界负荷倍数为 1.2250（M21 / S001）。它基于冻结分接头、电容与非参考源 P/Q，并由同一理想参考源承担新增负荷。16 个静态起动工况中，9 个满足两段 10 kV 母线均不低于 0.85 p.u.，7 个低于该值且均为 M21。

在 M21/S001 保持同一冻结运行点，分别扫描两台电机的 6、5、4、3 倍堵转电流。6 倍降到 3 倍后，电机所在母线从 0.463920 升至 0.637059 p.u.，实测电流从 0.538416 降至 0.369679 kA，另一段母线为 0.670448 p.u.。8 个试验组合均低于 0.85 p.u.，原生起动标志均为 0。另两次 6 倍复测复现基准。实际起动能力还取决于电机转矩、加速过程及构网控制数据。[测点和模型状态](motor_research/analysis.md) · [10 次原生测量](motor_research/measurements.csv)

## 汇报文件与原始证据

- [复跑关键数据工作簿](TR4_T4_复跑关键数据.xlsx) 包含覆盖、关键值、逐月无功、连续时段、过压、短路开断、PV 临界点、起动和复算核查。
- [全年并网无功](figures/01_全年并网无功.png) · [事故后过压](figures/02_事故后过压.png) · [10 kV 开断压力](figures/03_十千伏开断压力.png) · [静态电机起动](figures/04_静态电机起动.png) · [堵转电流倍数敏感性](figures/05_离网起动堵转倍数.png)
- [既有原生标准 CSV](../../../../results/pf_exports/T4/) · [既有引擎对照](../../../../results/pf_compare/T4/) · [本轮逐表复现核验](replay_verification.json)
- [导入核验与源摘要](verification.json) · [全年设备功率再跑验收](qds_device_power/acceptance.json)

工作簿中的文件路径按本轮运行目录记录。上表提供仓库内对应的原生表及专项证据。研究包的全量逐表复现和配对统计见[核验记录](replay_verification.json)。
