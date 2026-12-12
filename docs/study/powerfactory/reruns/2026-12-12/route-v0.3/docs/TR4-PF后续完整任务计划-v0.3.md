# TR4 后续完整任务计划 V0.3｜八步方法链与结项销项表

**2026 年 12 月 11 日执行回填 · 12 月 12 日预审稿 · 12 月 31 日拟结项 · 接替 [V0.2][plan]**

**18 项已逐行核对。15 项有条件销项，3 项结项后移交，整项正式签认 0 项。** T4、2 号和 7 号的研究证据按工况登记。任务书交付对应及复算见[技术续核总入口][finalstudy]，可打印摘编见[结项评审稿][print]。

- **2 号 BC35 方向过流仍无共同窗口。** 单 ES2 1.1 In 的灵敏度上限 303.40 A，固定 T2H 时配合下限 467.94 A。改用分区母差与总校验区的外部判据，在 PF 验证两相及单相接地 96 条路径均隔离故障段。母联拒分有 12 条需联跳对侧。另用原接线 Yd 组别和独立接地支路在 PF RMS 取得两相、单相接地边界相量，S2 两相及单相接地由研究 87B 自主发跳令并切清，健全 S1 恢复到约 1.009 p.u.。L1/L2 四个区外故障均闭锁。实际 CT、母差和失灵联试待厂家资料。[2 号续核][s2next]、[原生 87B][s2rms]
- **7 号单 ES2、1.1 In 的 F2 金属性两相及两相接地已跑通原生主后备。** LF2/BC10 采用最小线电压 0.40/0.37 p.u. 许可。LF2 480 ms、BC10 680 ms 分位，较 D6 均晚 20 ms。最不利门误差和仅施加故障的对照复现。修正后首个故障侧采样峰值由 1,769.329 A 降至 604.788 A，低于 1.1 In 的 604.843 A。旧 E4 162 例证据不足。[F2 原始闭环][s7f2]、[修正后四例][s7f2cap]

**收口标准**　按同一方案和工况，从负荷与电源输入追到接线、故障量、保护动作和负荷端结果。T4 承担接线比选和系统验证，2、7 号分别做保护与保供算例。以实际供电通路为准，原图只作接线对照。新建议须注明验证范围，各方案的容量、接线、SOC 和结论分别引用。

## 一、八步做到哪里

| 步骤 | 做到哪 | 关键结果 | 下一步用什么，哪里仍有限制 |
| --- | --- | --- | --- |
| 1　状态机 8,760 h | 已有全年曲线 | [首年 Y0001、第 10 年 Y0010 及离网窗口][curves]已有有功、状态和 SOC | 按时刻选断面。事故预留看事故前 SOC，沿用原调度基线 |
| 2　典型断面 | 已交接 42 张 | [S001–S042][src]，7 张极值、26 张聚类、9 张方式补充 | [原表][section]含 SOC 和时段长度，[T4 交接表][handover]只传有功等字段。单点功率无法证明能持续两小时 |
| 3　主接线比选 | 基准排序已出 | [四方案][s3]的[原排序][s4]为 T4 ＞ T3 ＞ T2 ＞ T1，评分依次为 0.838、0.740、0.678、0.579 | T4 进入方式选择。原评分按全负荷统计，包含短停后备自投恢复，不能用作必保负荷连续率 |
| 4　运行方式 | 静态覆盖完成 | [T4 的 M19–M23][s4]覆盖 1,848/1,848 个场景，更新储能无功能力后结论保持 | 各方式依赖两台 35 kV 母联合环。7 是相对基准的开关位差异合计，[倒换过程][arr]仍有适用条件 |
| 5　时序潮流 | 原生全年、N−1 及转供候选已核 | 第 10 年 8,760 小时、离网窗口与恢复 106 点、两年逐时 N−1 175,200 点和离网 N−1 960 点均有有效解。12 个事故重点断面再调度恢复 PCC 进口。[第 5 步][new5] | 既有接线无负荷端绕行。新增必保板与常开联络的候选在 40 个稳态点恢复必保，H4303 恢复故障侧 5.445 MW。另核任一台储能退出等 40 个潮流点，同窗转供后 20 组两小时电量均通过，最低末端 SOC 20.825%。[转供电量][transfer2h] 先分后合存在中断。孤岛健全板进线最高 731.87 A，连续载流及实际起动待校。[转供][trnext] |
| 6　分方式短路 | K4 相域、断路器开断量和故障类型更正 | T4 1,296 与 2、7 号 5,040 个不对称点已独立复核。纠正 49 个历史追踪故障标签，补 98 次对照并按两相接地重算 396 条开断量。[第 6 步][new6]、[更正][earthnext] | 三相控制极值一致。无告警端子基准最高支路 Ib 21.414 kA、峰值 52.861 kA、Ith 24.624 kA。实际开断、直流及热限待项目设备数据。 |
| 7　保护整定 | 两区门槛、实流配合和 F2 容差复核 | T4 馈线 330/770 A，站线纵差 150 A、20% 制动。2 号 BC35 无共同窗，补分区母差和校验区。7 号 F2 LF2/BC10 330/332 A、最小线电压 0.40/0.37 p.u.。[2 号][s2next]、[7 号 F2][s7f2] | T4 接地及 2 号 CT 原限制保留。7 号带 ±0.01 p.u. 欠压门偏差对照时，两相 8 Ω、两相接地 4 Ω 四例闭环通过。较高电阻的适用边界见专项，装置仍待联试。[过渡电阻][s7rf] |
| 8　整定校验 | 原生扫描、隔离与指定故障闭环 | T4 有 24 方式及 73,728 条原生读回，2 号保留 96 条外部隔离路径，另验证 S2 两类不对称故障的 87B 自主出口及负载侧区外闭锁。[2 号原生验证][s2rms]7 号 F2 两类非对称共四例均在 PF 选择性分位。从故障投入至分位的各相 RMS 采样均满足 1.1 In，经减半步长和空库回导复核。[续核][remaining]、[7 号 F2][s7f2cap] | T4 补做弱馈、切组反例和失灵隔离，候选在 48 对原生用例达到预期选择性，其中 8 对保留 M21 告警。双 87L 退出时 67 可扩大停电。7 号含故障电阻的 78 例采样均限流。[T4 配合][t4guard]、[7 号过渡电阻][s7rf] |

按任务书归位。第 1–6 步支撑《典型一次设计方案》，第 6–8 步支撑《典型二次继保方案》，第 7–8 步的门槛、时限、适用方式和校验结论进入《定值整定书》。三册沿用 V2.2 研究稿。一次方案和整定书原数值以 1 号为主，本轮 T4、2、7 号证据在下表交叉引用，未改写或签发三册。

## 二、12 月 12 日至 31 日怎么收口

**12 月 12 日评审材料**　① 18 项意见逐条对照原回复、证据和缺口。② 一页核心结论与成立前提。③ 半页局限与移交。原估算约 6 人时，复算另计。

**执行范围**　[前轮][full]完成两张间隔卡、逐时潮流、短路及开断、定值与保护扫描和 H7674 同窗保供。[本轮续核][remaining]完成 10 kV 必保联络研究、站线单相接地、故障类型纠正、2 号两类外部隔离路径和 7 号定值容差。

1. **[E0 只读核对][e0]已完成。** 远端主分支为 PR #21 合并版本。六份阶段归档及 1,300 个文件的总包通过原核验，图 5.2-2 和图 5.2-7 与归档摘要相符。
2. **[E2 配合][e2]与[E3 时序][e3]已回填楼 2、楼 3、张 5。** 同一故障配对 792 组母联和主变高压侧 CT 量测。单源Ⅱ段串联，双源按分流折算。逐级核启动、方向、出口对象和电源隔离，拒动与失灵分列。
3. **[E4 供电与再加速][e4]已回填楼 2、楼 3。** 单源 60%、双源全负荷，按母联合、分位和 A1、B1 分列。[288 个基准组合][matrix]含 208 个独立带电算例、48 个无直起电机的复用组合和 32 个故障点失电组合。另核 32 个步长对照、6 个单台起动。未采用机械卸载或故障后联切静态负荷。
4. **[T4 两张模块卡][t4card]已回填。** 扩展到两段馈线、两条站间线和 24 种方式，5 个交接方式为主线。2 号临界实流与隔离路径、7 号保守限流和 H7674 连续保供一并回填。[补算复核][full]

**连续供电怎么判**　必保 120 分钟仅用于并网方案非计划解列。按同一工况的设备状态和功率、电量核实际连续供电。7 号 E4 另按复压过流持续时间、末速、PCS 跳闸和起动压降判定，变频脱开复投作为观察。

**回填节点**　12 月 15 日看两路首批结果，17 日汇总，18 日更新楼 2、王 3、王 4、张 2 及关联的张 5。23 日核张 3、张 4，25 日核楼 3，29 日核张 1，均在原行补已有证据。31 日按实际结果和签认确定状态，核对三册引用，摘录②③定稿。复算未出就保留待证，结果推翻估算时同步改结论，表的结构不变。

**报告边界**　T4 的正式方法示例为两张间隔卡。24 种方式含候选和禁止拓扑；上级及相邻保护用于校配合。⑧、⑩及新列专项各按其模型适用范围引用。实际签认继续维护在本表。

## ① 18 项专家意见销项总表｜唯一维护表

**日常只更新本表，②③在交稿时按本表摘录。** 编号和原回复见知识库原件复查页、V2.2 预审清单。楼 1、楼 3 为部分采纳，其余采纳。按处理方式排成三组，前 11 项由研究成果作答，中间 4 项由项目负责人登记，末 3 项已协调到结项后。

已对照原件复查、原待办、V2.2 预审清单和[归档记录][record]。**已销项 0 项，有条件销项 15 项，结项后 3 项。** 技术答复有依据但存在限制或缺签认时，保留“有条件销项”。收到确认件后在原行登记版号、图页或用例、确认人、实际日期与凭证。移交按本版计划，未把计划日期记为完成日。

| 编号 | 原意见 · 对应步骤 | 目前能回答什么 | 证据入口 | 成立条件或待补凭证 | 状态 |
| --- | --- | --- | --- | --- | --- |
| 楼2 | 多定值区 · 7–8 | T4 五个交接方式 1,296 对有效出口切区延时一致。异步时母联与主变进线曾同时在 670 ms 分位。上级保持长延时与增加站线级差的候选复验 48 对，40 对无警告。7 号欠压门偏差对照通过。 | [全方式][new78]、[补验][t4guard]、[F2][s7rf] | 实际切区回执、过渡时序及欠压许可需装置联试。 | 有条件销项 |
| 楼3 | 构网限流与保护 · 6–8 | T4 原生 60 ms 开断，2 号 96 条外部隔离路径已核。7 号 F2 首个故障侧采样峰值 604.788 A，LF2/BC10 仍为 480/680 ms 分位，健全侧恢复。 | [T4 时间链][t4times]、[2 号][s2next]、[F2][s7f2cap] | 2 号 87B 已验证 S2 两类不对称故障的自主动作，母差与失灵装置待实装。7 号欠压门偏差下验证两相 8 Ω、两相接地 4 Ω。较高电阻可延迟开断，实机首周波待校。旧 E4 162 例证据不足。[电阻扫查][s7rf] | 有条件销项 |
| 王1 | 双回分流 · 4–5、7–8 | T4 两回同阻抗时均分，S003/M20 单回转供 449.37 A，为额定 700 A 的 64.20%。站间Ⅰ回相间纵差通过已校范围 | [站间线][station]、[站间模块卡][t4card]、[图纸对照][draw] | 核实际开关位、单回检修和两端通信。双端 67 统一窗口未成立。已核强端首跳后，弱端尚有故障电流，追加分位可切清。[弱馈与远跳][t4guard] | 有条件销项 |
| 王3 | 母线主备与防逆流 · 5、7–8 | 故障段隔离后原调度最大反送 11.685 MW / 3.841 Mvar。12 个重点断面再调度恢复进口，H4303 候选联络恢复必保 5.445 MW。H7674/H7675 叠加单台储能退出或四台在线均有两小时转供终态余量。 | [第 5 步][new5]、[转供][trnext]、[转供电量][transfer2h] | 先分后合、接入许可、反送指令延迟及装置回执待试。 | 有条件销项 |
| 王4 | 接地设备选型 · 3、6 | T4 并网 8% 过补偿零序比选残流 2.09–8.46 A。三种接地方式共 3,600 个故障及区外对照。名义 400 A 接地档在离散 0–200 Ω 并网样本有 41.00–49.94 A 启动窗，按专用 3I₀ CT 单端 5% + 0.5 A 误差假设核算。线圈档无共同窗。 | [接地比选][gnd]、[接地与开断][earthnext]、[接地启动窗口][earthwindow] | **热稳定复核**按实际装置额定、敷设、直流分量和最长切除时间确认。 | 有条件销项 |
| 王5 | 负荷侧降压站 · 4–6、8 | 新增下游必保板及常开联络在 40 个稳态点恢复必保。健全板进线峰值 739.68 A，单台 3.0 In 起动筛查最大压降 6.46%。 | [转供][trnext]、[联锁][ats] | 既有母联不能绕过故障。转供开关时序、电机穿越、允许中断和设备短时能力待核。 | 有条件销项 |
| 张1 | 电压及电能质量 · 5 | T4-M19 首年和第 10 年正常态 PCC 无功吸收越限与反送均 0 h。M21 频扫有谐振敏感范围，事故反送另列。 | [D4][d4]、[第 5 步][new5]、[频扫][hr] | 谐波需实测源谱、频变阻抗和支路应力。限逆流联动按事故时标复验。 | 有条件销项 |
| 张2 | 并离网接地协调 · 4、6 | T4 线圈与名义 400 A 低电阻已按两个接地点对照。2 号接地变 CT 纳入 87B，漏接反例有 18 漏、384 误。 | [零序比选][gnd]、[T4][earthnext]、[2 号][s2next] | **接入方确认**实际电网中性点、主变组别、逐岛零序通路及接地选线。 | 有条件销项 |
| 张3 | 安全自动装置 · 4、7–8 | T4 补核 20 条馈线或站线失灵、弱端远跳的外部路径，复算隔离均成立，其中站线负荷端拒分有 5 例失去Ⅱ段。2 号 S2 自主动作和 96 条外部隔离路径见专项。[T4 路径][t4guard]、[2 号原生验证][s2rms] | [转供][trnext]、[保护路径][s2next] | 母差、远跳、50BF、减载及通信须现场联调。实际回执按接口表登记。 | 有条件销项 |
| 张4 | 同期与检无压 · 4、8 | 8 类合闸场景已区分。T4-M19 有 4 条记录。H7674 解列时 B1、2.5% 相对 A1、4% 的最大频偏降低 35.19%。 | WP6 §1、[交付 06][syn]、[频偏][dr] | 非计划回并在 3.0 s 将有功指令合计调高 20.46 MW。核两侧 PT、断线、残压识别、现场闭锁及许可记录。 | 有条件销项 |
| 张5 | 三序网络与整定 · 6–8 | T4 更正 49 个故障标签并重算 396 条开断量。7 号 F2 端口逐相限流复验，故障后约 50 ms 间隔 CT 666.0–666.3 A，ESS2 出口故障段峰值 604.788 A。 | [故障类型更正][earthnext]、[F2 逐项对照][s7f2cap] | D1 静态约 529.3 A，间隔 CT 与 ESS2 出口分列。首周波和实测负序待验证。 | 有条件销项 |
| 王2 | 故障录波 · 7–8 | 录波用于事故分析，实时控制另取测控、保护和 PCS 信号。成果 4 已列故障前 10 s、后 60 s 录波。 | 原件复查·王 2、二次方案 §3、WP1 §3 | 项目负责人登记受控图号、录波点表、配线、实时信号来源、对时接口和修订回执。 | 有条件销项 |
| 王6 | 定值成果用途 · 7–8 | 工具供内部复核，工程定值由有权专业单位签发。匿名报告第 28 页、文末及看板已有用途样张。 | 原件复查·王 6、整定书 §1、WP1 §3 | 项目负责人登记主计算书实际导出版用途声明、签发主体、审批及发放回执。 | 有条件销项 |
| 孙1 | 成果定位 · 1–8 | 三册研究稿可对应任务书中的方法、模块、选型原则及工程校核，文本可预审。 | 任务书、WP1 §2、一次、二次、定值 | 项目负责人登记各册版号、用途、编制、批准、发放与接收记录。 | 有条件销项 |
| 孙2 | 既有及新增能力 · 1–8 | 9 类工作已区分例行设计与本项目增量，有三方分工建议。 | WP1 §2.2 | 项目负责人登记系统方案、控制、PCS 三方逐项职责、接口与会签回执。 | 有条件销项 |
| 楼1 | 黑启动 · 4、8 | 2 号 ES2、ES4 可分别带段。7 号黑启动源 ES2 位于Ⅰ段。已有带电范围与恢复逻辑，未完成全程验证。 | WP6 §2–3、[2、7 号复核][schemes] | 设备与控制方接续全停辅电、2 号主变空充、建压稳压、分步带载及 7 号跨段同期许可。 | 结项后 |
| 楼4 | 运行特性与重要负荷 · 1、4–5、8 | H7674 三台储能两小时最低 SOC 20.862%。候选联络在同窗隔离任一段故障并叠加任一台储能退出后，最低末端 SOC 20.825%。7 号按 E4 幅值对齐归档曲线后，需 42% 研究预留。2 号两小时不适用。 | [同窗保供][news]、[转供电量][transfer2h]、[7 号电量][s7energy] | 切换计中断。7 号分位时Ⅱ段无源，实际工艺穿越、辅电和重启待签认。 | 结项后 |
| 孙3 | 成果工程化 · 1–8 | 已有 TR2 图册第 16 页回代示例。 | WP9-3 | 项目组用同一真实工程串联输入、选图、设备、定值、修订回验及接收发放记录。 | 结项后 |

## ② 核心结论与成立前提｜一页稿

1. **主接线优先 T4。** 四套接线均覆盖 1,848 个场景，T4 的原供电指标最高。成立条件包括两台 35 kV 母联合环、构网接管和模型额定值。原指标包含短停后恢复，不能作为必保负荷连续率。[比选与排序][s4]
2. **10 kV 故障段转供有候选接线。** 既有接线无绕行路径。新增独立必保板及联络在 40 个稳态点恢复所测必保，H4303 恢复 5.445 MW。转供终态再核任一台储能退出，最低末端 SOC 20.825%。先分后合仍计中断。[转供][trnext]、[转供电量][transfer2h]
3. **T4 接地类型已更正并复验。** 原 49 个错标点实际为两相接地，重算 396 条开断量。小电阻档 8 个并网中点单相接地双端 0.115 s 分位。低电阻档对并网离散 0–200 Ω 样本有研究窗口，条件为专用 3I₀ CT。线圈档无共同窗。[接地][earthnext]、[零序窗口][earthwindow]
4. **2 号母差替代隔离路径已复验。** BC35 的 1.1 In 配合下限 467.94 A 高于灵敏度上限 303.40 A。S2 两相、单相接地自主切清，四例区外闭锁。移除重复事件延时后，两类故障的 BC35/T2H 均由 150.25 ms 提前至 90.25 ms。保留 96 条外部隔离路径。[第 2 号][s2next]、[原生动作][s2rms]
5. **7 号 F2 两类不对称故障闭环已复验。** 单 ES2、1.1 In 的 LF2/BC10 分位为 480/680 ms，均较 D6 晚 20 ms。78 次含电阻扫描均满足分相 RMS 采样限流。欠压门偏差下，两相 8 Ω、两相接地 4 Ω 实测闭环，较高电阻的 BC10 样本分位超过 2 s 比较基准。[7 号 F2][s7f2cap]、[过渡电阻][s7rf]
6. **功频下垂研究值统一为 2.5%。** 在 T4-M19、H7674 最大进口解列样本中，以 A1、4% 为基线，B1 同为 4% 时最大频偏降低 4.30%，B1 改为 2.5% 后降低 35.19%。后者包含下垂调整贡献。[频偏对照][dr]
7. **35 kV 并网接地保留两类候选。** 按单相接地短时持续运行研究跟踪线圈，8% 过补偿时残流为 2.09–8.46 A。需快速切除时研究低电阻。孤岛须逐岛核验零序通路及接入条件。[接地比选][gnd]
8. **T4 两小时与秒级保供衔接。** H7674 切除一般负荷、三台储能继续运行后，RMS 最低频率 49.726 Hz，两小时终点最低 SOC 20.862%。7 号 38% 原预留对应 4.320 MW。按 E4 幅值 4.933 MW 复核为 42%，附加 2% 能耗为 43%。2 号必保 2 h 不适用。[专项][news]、[7 号电量][s7energy]

## ③ 局限与结项后事项｜半页稿

**模型与覆盖。** T4 故障类别已更正。低电阻纵差、2 号母差及 7 号保守门槛均限定研究条件。孤岛接地、失灵通信、装置延迟及 CT 饱和按现场数据校核。

**四项口径变化。** 下垂由 4% 调至 2.5%，效果限所列事件。7 号归档调度按 30% 至 38% 比较，光伏利用率从 92.71% 降至 89.87%，购电增 972 MWh。按 E4 幅值复核，预留需求为 42%，附加 2% 能耗为 43%。35 kV 并网接地候选按运行目标比选。第 1–6 步未按这四项整体重算。

**保供与移交。** 候选负荷侧联络按先分后合测试，实际工艺连续性、辅电和可用能量待确认。Q01–Q10 无回件凭证，18 项正式签认 0 项。

[plan]: <TR4-PF后续完整任务计划-v0.2.md>
[curves]: <https://github.com/BMGBMZZZZZ/typical-operation-section>
[src]: <https://github.com/BMGBMZZZZZ/typical-operation-section>
[section]: <https://github.com/BMGBMZZZZZ/typical-operation-section>
[handover]: <../../../../../results/pf_handover/T4/sections.csv>
[s3]: <../../../../../STEP3.md>
[s4]: <../../../../../STEP4.md>
[arr]: <../../../../../R.md>
[d4]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.11/d4_cap_rule/README.md>
[ats]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/interlock/README.md>
[k4]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/k4_pf/README.md>
[d1]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.11/d1_vcoc_s7/README.md>
[d2]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.11/d2_scheme2_single/README.md>
[d6]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.11/d6_time_chain/README.md>
[d7]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-followup/s7_reacceleration/README.md>
[energy]: <../outputs/tr4_v03_20261211/inputs/TR4-第3轮-必保2h储能预留核算-v0.1.md>




[round]: <../outputs/tr4_v03_20261211/inputs/TR4-编码代理提示词-第2轮-v0.1.md>
[route]: <../outputs/tr4_v03_20261211/inputs/TR4-PF后续开展路线-v0.12.md>


[record]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/review_closure/README.md>
[lvrt]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-followup/lvrt/README.md>
[station]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/station_lines/README.md>

[d5]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.11/d5_wang3/%E7%8E%8B3_PCC%E9%80%86%E5%8A%9F%E7%8E%87%E8%AE%BA%E8%AF%81.md>

[gnd]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-followup/grounding/README.md>
[hr]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-followup/harmonic/README.md>
[schemes]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/%E6%96%B9%E6%A1%882%E5%92%8C7%E5%A4%8D%E7%AE%97%E4%B8%8E%E9%94%80%E9%A1%B9.md>
[sys]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-followup/system_rms/README.md>

[syn]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-followup/%E4%BA%A4%E4%BB%9806_%E5%B9%B6%E7%A6%BB%E7%BD%91%E8%AE%B0%E5%BD%95.md>
[fx]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.11/d1_vcoc_s7/windows_k15_u40.csv>



[dr]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-11/route-v0.11-b1-frequency/t4/README.md>
[script]: <../outputs/tr4_v03_20261211/inputs/reserve_2h_check.py>
[run]: <../outputs/tr4_v03_20261211/README.md>
[e0]: <../outputs/tr4_v03_20261211/probe_report.md>
[e2]: <../outputs/tr4_v03_20261211/e2_scheme2_vcoc/README.md>
[chains]: <../outputs/tr4_v03_20261211/e2_scheme2_vcoc/chains.csv>
[e3]: <../outputs/tr4_v03_20261211/e3_time_chain/README.md>
[fail]: <../outputs/tr4_v03_20261211/e3_time_chain/bc35_failure.csv>
[e4]: <../outputs/tr4_v03_20261211/e4_s7_reaccel/README.md>
[strict]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.11/d4_cap_rule/annual_strict.csv>
[qc]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/qcircle/README.md>
[draw]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/review_closure/source_note.md>

[start]: <../outputs/tr4_v03_20261211/e4_s7_reaccel/direct_start.csv>
[capacity]: <../outputs/tr4_v03_20261211/e4_s7_reaccel/capacity.csv>
[matrix]: <../outputs/tr4_v03_20261211/e4_s7_reaccel/matrix.csv>
[print]: <../outputs/tr4_final_validation_20261211/TR4-PF结项评审稿-技术续核.pdf>
[finalstudy]: <../outputs/tr4_final_validation_20261211/README.md>
[t4probe]: <../outputs/tr4_v03_20261211/t4_module_cards/probe_report.md>
[t4card]: <../outputs/tr4_v03_20261211/t4_module_cards/module_cards.md>
[t4settings]: <../outputs/tr4_v03_20261211/t4_module_cards/T2_整定计算.md>
[t4times]: <../outputs/tr4_v03_20261211/t4_module_cards/time_chain.md>
[t4audit]: <../outputs/tr4_v03_20261211/t4_module_cards/README.md>
[legacy]: <../outputs/tr4_v03_20261211/t4_module_cards/2号7号判定复核.md>
[full]: <../outputs/tr4_full_closure_20261211/README.md>
[new5]: <../outputs/tr4_full_closure_20261211/step5/README.md>
[new6]: <../outputs/tr4_full_closure_20261211/step6/README.md>
[new78]: <../outputs/tr4_full_closure_20261211/step78/README.md>
[news]: <../outputs/tr4_full_closure_20261211/supply/README.md>
[remaining]: <../outputs/tr4_remaining_20261211/README.md>
[trnext]: <../outputs/tr4_remaining_20261211/t4_transfer/README.md>
[transfer2h]: <../outputs/tr4_final_validation_20261211/t4_transfer_energy/README.md>
[earthnext]: <../outputs/tr4_remaining_20261211/t4_earth/README.md>
[earthwindow]: <../outputs/tr4_final_validation_20261211/t4_earth_window/README.md>
[s2next]: <../outputs/tr4_remaining_20261211/s2_fallback/README.md>
[s2rms]: <../outputs/tr4_final_validation_20261211/s2_native/README.md>
[s7next]: <../outputs/tr4_remaining_20261211/s7_relays/README.md>

[s7f2]: <../outputs/tr4_s7_f2_closure_20261211/README.md>
[s7f2cap]: <../outputs/tr4_s7_f2_hardcap_20261211/README.md>
[s7rf]: <../outputs/tr4_final_validation_20261211/s7_f2_resistance/README.md>
[s7energy]: <../outputs/tr4_final_validation_20261211/s7_energy/README.md>
[t4guard]: <../outputs/tr4_final_validation_20261211/t4_protection/README.md>
