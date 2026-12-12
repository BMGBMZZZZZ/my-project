# T4 两张间隔模块卡 · 只读探查

2026-12-11 · 第 7 步整定和第 8 步校验 · 10 kV 负荷馈线、35 kV 站间Ⅰ回

本机 PowerFactory 24.0.2 已在独立工作库导入归档的 TR4_T4 工程，并识别潮流、短路命令及 5 个交接运行场景。导入前源 PFD 的 SHA-256 和对象清点见原生记录。原工程未配置继电器。 [PF 导入核查][probe] · 源 PFD

## 所述、实际与处理

| 所述 | 实际 | 本轮处理 |
| --- | --- | --- |
| T4 主线第 1–6 步、PR #20 和 PR #21 是已有成果 | V0.3 为当前唯一维护表。PR #20 已提供模块输入和离网初筛，原交接工程包含 5 个方式。PR #21 给出 ⑧ 系统 RMS 与 ⑩ 时序研究 | 承接既有输入。两张卡之外仅核直接配合关系，V0.3 原表与评审稿在校验后按实际证据回填。 [V0.3][v03] · [PR #20 保护输入及初筛][protection] · [PR #21 汇总][followup] |
| 10 kV 馈线末端短路，测首端 CT、电压 | 四条负荷集中接入两段母线。交接输入有各负荷间隔开关和负荷，无实体负荷馈线及末端距离、序阻抗、分馈线电容、CT 的实际安装点。原 K4 的 10 kV 故障在母线 | 在工作副本明确首端和末端的研究模型。新增阻抗、对地电容、测点、CT 比率及相邻开关必须有单独记录。实际馈线资料缺项时，门槛与灵敏度仅适用于研究参数及其已核范围。 [负荷表][loads] · [支路表][lines] · [间隔开关表][switches] · [K4 点位与限制][k4] |
| 最大负荷取原馈线数据 | 原表为 M19 首年 8,760 h 及 M21 八个无柴发离网断面。重要馈线两模式最大分别约 172.36、172.55 A，一般馈线分别约 402.17、402.61 A。Ⅰ、Ⅱ段对应负荷统计相同；事故转供的电源路径可能不对称 | 每类馈线取原包络较大值做研究下限，追加代表方式并记录主变和母联潮流方向。其他运行方式的全年最大值仍需对应资料。 [负荷原表][feeder_max] · [母联与主变联锁][interlock] |
| 35 kV 站间线继承 PR #20 区内、区外故障 | 原试验为站间Ⅰ回，电缆长 1 km，区内从新能源站端取 5%、50%、95%。区外是新能源站 35 kV、负荷站 35 kV 与负荷站 10 kV Ⅰ/Ⅱ段母线，CT 电流参考方向均流入电缆。原表有 896 个 M21 量测，未覆盖四个并网方式。1.1 In、负序导纳 0.5 的已归档相间样本给出负荷站端最弱 45.69 A、最大区外理想差流 4.17 A、最小区内差流 1,583.94 A | 补 M19、M20、M22、M23 的 IEC 最大、最小，保持区内外量测定义。差流叠加两个端点的一次相量，辨别是否已经计入电缆充电，防止重复加算。原表理想 CT 的源数据须保留。两端 CT 误差和饱和、制动曲线及通信缺资料时，记录为研究校验边界。 [原量测][station_measure] · [原筛查][station_screen] · [生成口径][module_inputs] |
| 孤岛按 1.5 In、1.1 In 对照，负序导纳为正序 0.5 倍 | 早期 K4 以 1.5/1.1 In 表示两个时段，本轮依据既定后续口径将 1.5 In 作为单段基准，1.1 In 为保守对照。PF 原生完全法已对 M21/S006 三相回验；同 P/Q 静态负荷的 8 个点和 K4 偏差 +0.121% 至 +0.195%。PF 与 K4 对不对称故障的限流实现不同。原生完全法测试负序 j0.2 p.u. 时，两档最大相电流分别可至 2.980、2.262 p.u. | 原生 IEC 或完全法和 K4 三序结果分别登记。负序抑制只作不合规对照。按实际三相最大电流检验限流条件，不对超过限幅的 PF 量测作 K4 合格证据。 [假设登记][assumptions] · [K4 三序说明][k4] · [原完全法配对][k4pf] |
| 10 kV 单相接地约 13.13 A，按现接地方式做选线或告警 | 10 kV 主变低压侧为三角形，中性点不接地。13.13 A 是 M21/S006 以每段每相约 2.389 µF 对地电容计算的母线单相金属性接地电流。原交接 PFD 不含这项附加电容，后续 D4 加电容后为 13.177 A 初始值，留有瞬态迭代告警 | 用每段电容核母线零序量级。馈线选择性还需分支对地电容、接地电流方向、CT 误差及 3U₀/3I₀ 实测，记录告警或选线条件。参照 35 kV 线路的本侧 CT 不同测点逐端取值。 [K4 零序][k4] · [D4 接地回算][d4] · [零序比较][grounding] |
| 用 PF 继电器读回和原有动态证据完成第 8 步 | 源模型未配置继电器。PF 短路跟踪支持读回启动设备、预计及已动作时间、开关动作时刻，并能闭锁指定开关。已有 ⑧/⑩ 对工况和时间有独立假设 | 在 T4 副本配置 PF 标准类型或等效，扫 T1 故障集，分列原生测量、元件启动、出口、断路器开断、计算代替项及相应条件。 [PF 原生核查][probe] · PF Python 手册 ComShctrace 章节 |

## T4 方式、电源、间隔位置和接地

表中三列母联依次为新能源站 35 kV、负荷站 35 kV、负荷站 10 kV。T4 保护区包括 **负荷站 10 kV Ⅰ段的重要及一般馈线代表间隔**，分别是 LOAD_I_IMPORTANT、LOAD_I_GENERAL 所在柜，以及 **LINE_STATION_I** 两端 CT 间的 35 kV 站间Ⅰ回。Ⅱ段对应负荷间隔同构。两回电缆及四条负荷的投运和故障隔离仍按各样本的拓扑复读。 [全 24 种拓扑开关位][all_modes] · [5 种 PF 交接方式][pf_modes] · [接线与覆盖][step4] · [设备接地表][zig]

| 方式 | 类别 | 三母联基位 | 电源路径及两间隔关系 | 35 kV 模型有效接地点 |
| --- | --- | --- | --- | --- |
| M19 | 采用 · 并网 | 合 / 合 / 分 | 矿区负荷站 35 kV Ⅰ段 PCC 接外网。双回站间线并列；两台主变分别供两段 10 kV | 站内 ZIG 全退，原外网按零序开路 |
| M20 | 采用 · 并网 | 合 / 合 / 分 | 新能源站 35 kV Ⅰ段 PCC 接外网。外网经双回站间线供负荷站，两台主变分别供两段 10 kV | 同 M19 |
| M22 | 采用 · 并网转供 | 合 / 合 / 合 | 矿区 PCC，可接入双回站间线。10 kV 合位只用于退出一台主变低压进线后转供。正常两低压进线合位，联锁将母联置分 | 同 M19 |
| M23 | 采用 · 并网转供 | 合 / 合 / 合 | 新能源 PCC，经双回站间线或在运回送电。10 kV 母联按与 M22 相同的进线联锁 | 同 M19 |
| M03 | 孤岛候选 | 分 / 分 / 分 | Ⅰ、Ⅱ各成一岛；分别由 BESS A/B 或 C/D 构网，柴发 A 或 B 可按各断面投。站间Ⅰ回和 10 kV 两个代表间隔落在Ⅰ岛 | Ⅰ岛 ZIG_I，Ⅱ岛 ZIG_II |
| M06 | 孤岛候选 | 分 / 分 / 合 | 一个岛，Ⅰ、Ⅱ通过 10 kV 母联及两主变连通。BESS A–D 可按调度在运，站间两回分别接本段 35 kV 母线 | ZIG_I |
| M09 | 孤岛候选 | 分 / 合 / 分 | 一个岛，由负荷站 35 kV 母联连通，两端 35 kV 各段仍保留不同接线位置，两台主变分别供 10 kV 分段 | ZIG_I |
| M12 | 孤岛候选 | 分 / 合 / 合 | 一个岛，两台主变均合时处于并列拓扑。两类间隔仍在原物理位置 | ZIG_I |
| M15 | 孤岛候选 | 合 / 分 / 分 | 一个岛，由新能源站 35 kV 母联连通。两条站间线分别向负荷站各段 35 kV 送电，两台主变分别供 10 kV 分段 | ZIG_I |
| M18 | 孤岛候选受限 | 合 / 分 / 合 | 一个岛，网表源规则标记 35/10 kV 电磁环；不可作常态合规定值适用证明 | ZIG_I，按单岛规则推得 |
| M21 | 采用 · 孤岛基准 | 合 / 合 / 分 | 一个岛，双回站间线并列，两台主变分别供段。S006：BESS A–D 各出力 4.375 MW，PV、柴发停运 | ZIG_I |
| M24 | 孤岛候选受限 | 合 / 合 / 合 | 一个岛，双站母联成环且两台主变并列。按原网表候选记录，未列入 5 种交接方式 | ZIG_I，按单岛规则推得 |

- 并网方式仅一路公网接入，新能源站侧 BESS/PV 集电支路按各场景接入，PCS、PV、柴发的实际投退由断面决定。孤岛 M06/M09/M12/M15/M18/M21/M24 的构网候选为 BESS A–D 及 GEN A/B，PV 可跟网。S004 由 GEN_A 供电，不能混入纯储能的 S006。站间全部候选均保留电缆物理位置，运行电流方向随源及故障位置变化。 [交接断面][sections] · [集电及站间线路][lines]
- 35 kV 接地变的已归档中性点电阻为 50.5 Ω，零序漏抗 40 Ω。M03 等非交接方式的有效接地点依据“离网每岛一台，取编号小者”的原模型规则推得，实际故障后的分岛与接地变切换需另有联锁状态证据。各方式原 10 kV 均不接地。 [设备接地表][zig] · [假设登记][assumptions]
- 全方式旧拓扑枚举标记双 35 kV 母联成环，V0.3 采用的 5 个方式以交接网表、覆盖方式及既有联锁回验为准。M03 等额外方式属于候选覆盖，需明确是否带电以及仅作拓扑检查、运行样本还是排除。 [全方式表][all_modes] · [STEP4][step4] · [母联联锁回读][interlock]

## ⑧、⑩可引用的动态证据及成立条件

| 归档 | 直接可引用的实测结果 | 条件及与本轮的接口 |
| --- | --- | --- |
| ⑧ M21/S007 失去 BESS A | 最大频偏 A1 0.359 Hz、B1 0.341 Hz，六站级母线最低约 0.975 p.u. | 按模型事件从集电线及本地 PCS 联跳切除 BESS A，余三台构网。S007 故障前每台 BESS 吸收 18.25 MW，每个 PV 单元出力 22.25 MW。该记录是失一台后的系统证据；本轮需另保留仅余一台及其实际供电负荷。 [⑧ 系统报告][system] · [S007 断面][sections] |
| ⑧ M19/H7048、H7674 解列，M21/S006 电机起动 | 计划与最大进口解列超前设定本地构网参考，0.5 s 分 PCC 后各带电母线保持高于 0.90 p.u.。M21 单台、分批起动站级最低约 0.917、0.920 p.u. | H7674 公网初始进口 22.546 MW。M21 使用相应预带负荷、单笼电机及转速平方转矩，分批试验 0.5/4.0 s 投入。引用接管及设备启动响应时一并注明开断和投入由仿真事件触发。 [⑧ 系统报告][system] · [交付 06][handover06] |
| ⑩ K4 残压与持续时间 | 256 故障和 512 端子残压配 6 种时长，形成 3,072 条。三相 BESS 中 192 个残压低于 0.3 p.u. 的组合，2 s 名义余量 0.50–1.74 s | 旧时长来自其他时序预算及 D3 对照。实际两间隔需按故障点、PCS 端电压量、限流档和 T3 切除时间重新配对。不对称的最小线电压不能直接代入正序控制器计时。 [⑩ 时序][lvrt] · [逐键残压][voltage_duration] |
| ⑩ 原多机深故障及已有修正 | 原 M21/S006 10 kV Ⅱ段三相、0.26/0.66 s 故障内四台 PCS 约 1.5 In；开断后出现 4.29–4.53 p.u. 和求解告警。后续保留同故障，在连续径向限流并将最终调制指令限幅 1.15 p.u. 后，A1、B1 原生 5/2.5 ms 对照无告警，约 25.4–25.8 ms 恢复，均未跳闸 | 原结果仅用于故障期电流平台。修正后的恢复适用于相同四 PCS、故障位置、两种切除时长和给定调制限幅。站间线差动通道、方向极化、非对称限流和厂家低穿还需与对应试验记录匹配。 [⑩ 原始复核][lvrt] · [后续修正原生记录][fault_closure] |

[probe]: <probe_pf.json>

[v03]: <../../../docs/TR4-PF后续完整任务计划-v0.3.md>

[protection]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/protection/README.md>
[station_measure]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/protection/station_line_measurements.csv>
[station_screen]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/protection/station_line_screen.csv>
[feeder_max]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/protection/feeder_load_max.csv>
[module_inputs]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/protection/module_inputs.py>
[k4]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/k4/README.md>
[k4pf]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/k4_pf/README.md>
[interlock]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/interlock/README.md>
[followup]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-followup/README.md>
[system]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-followup/system_rms/README.md>
[handover06]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-followup/%E4%BA%A4%E4%BB%9806_%E5%B9%B6%E7%A6%BB%E7%BD%91%E8%AE%B0%E5%BD%95.md>
[lvrt]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-followup/lvrt/README.md>
[voltage_duration]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-followup/lvrt/voltage_duration.csv>
[grounding]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-followup/grounding/README.md>
[fault_closure]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-fault-closure/t4/README.md>
[d4]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.11/d4_cap_rule/README.md>
[assumptions]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/ASSUMPTIONS_PF.md>
[all_modes]: <https://github.com/BMGBMZZZZZ/typical-operation-section>
[pf_modes]: <../../../../../../../results/pf_handover/T4/modes.csv>
[step4]: <../../../../../../../STEP4.md>
[sections]: <../../../../../../../results/pf_handover/T4/sections.csv>
[loads]: <../../../../../../../results/pf_handover/T4/build/load.csv>
[lines]: <../../../../../../../results/pf_handover/T4/build/line.csv>
[switches]: <../../../../../../../results/pf_handover/T4/build/switch.csv>
[zig]: <../../../../../../../results/pf_handover/T4/build/earthing_transformer.csv>
